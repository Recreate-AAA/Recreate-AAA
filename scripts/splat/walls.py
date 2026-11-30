"""Where the place is solid: a map of what stands in a walker's way, from the packed splats.

    python scripts/splat/walls.py DATA BUILD

Run after pack.py. The controller walks a flat floor and goes through anything; the recording's player was
stopped by what stood there, and from then on the two are in different places. The splats are the place's
surfaces, already in the game's frame: a cell of the floor plan is solid where opaque surface between knee and
eye height covers it once over, from the side (its upright part against the cell's upright face: a wall, a
post) or from above (its level part against the cell's floor: a table top). Where the camera itself went
(in third person: where the character went, ahead of the camera on its arm)
nothing is solid, whatever stood there at another moment (a door since opened, something picked up, a stray
splat). (Keeping such cells solid until the moment the camera first reached them, so that a walker who gets to
a door sooner waits as the player did, cost 0.02 of the scene on a recording without doors: a walker a little
to one side of the recorded path was held at stray cells and stayed behind from then on.)

Writes BUILD/walls.json: {"cell": metres, "radius": metres, "solid": [[i, j], ...]}, cell (i, j) being the
square from (i, j) * cell to (i + 1, j + 1) * cell in the game's x and z, and radius the walker's: a quarter
of the eye's height, as bodies in games go. controller.js and scripts/probe.py push the walker out of solid
cells after every step. What the recording never showed is not in it, nor is a wall that cannot be seen.
"""

from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path

import numpy as np

CELL = 0.1                           # metres
LOW, HIGH = 0.25, 0.9                # in a walker's way: between these parts of the eye's height
FAR = 4.0                            # eye heights from the camera's path: further off the splats are guesses
RADIUS = 0.25                        # the walker's, in eye heights


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path); parser.add_argument("build", type=Path)
    args = parser.parse_args()
    placed = json.loads((args.build / "splats.json").read_text()); turn, shift, scale = np.array(placed["turn"]), np.array(placed["shift"]), placed["scale"]
    numbers = json.loads((args.build / "controller.json").read_text()); eye = numbers["eye_m"]; low, high, radius = LOW * eye, HIGH * eye, RADIUS * eye
    frames = json.loads((args.data / "poses.json").read_text())["poses"]
    path = np.array([scale * turn @ np.array(frame["centre"]) + shift for frame in frames])[:, [0, 2]]
    if numbers.get("view") == "third":                      # the walker is the character, ahead of the camera on its arm: where it went is what was walked
        right, ahead = (np.array([turn @ np.array(frame["rotation"])[:, k] for frame in frames])[:, [0, 2]] for k in (0, 2))
        path = path - numbers.get("shoulder_m", 0.0) * right / np.maximum(np.linalg.norm(right, axis=1, keepdims=True), 1e-9) + numbers.get("orbit_m", 0.0) * ahead
    raw = (args.build / "splats.bin").read_bytes(); n = struct.unpack("<I", raw[:4])[0]       # as pack.py wrote them
    at, sizes = (np.frombuffer(raw, "<f4", 3 * n, 4 + 12 * n * k).reshape(n, 3).astype(np.float64) for k in (0, 1))
    w, x, y, z = np.frombuffer(raw, "<f4", 4 * n, 4 + 24 * n).reshape(n, 4).astype(np.float64).T
    alpha = np.frombuffer(raw, np.uint8, 4 * n, 4 + 40 * n).reshape(n, 4)[:, 3] / 255.0
    axes = np.stack([np.stack([1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)], 1),      # each splat's own axes in the game's frame
                     np.stack([2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)], 1),
                     np.stack([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)], 1)], 1)
    some = np.flatnonzero((at[:, 1] > low - 3 * sizes.max(1)) & (at[:, 1] < high + 3 * sizes.max(1)))
    order = np.argsort(sizes[some], 1)                                          # a splat is a flat patch: its two long axes, and the short one across it
    long, wide, across = (axes[some, order[:, k]] for k in (2, 1, 0)); a, b = sizes[some, order[:, 2]], sizes[some, order[:, 1]]
    # A patch lays down 2 pi a b of opacity at full strength. It is spread over the cells it lies on as points drawn from it.
    count = np.clip(np.ceil(2 * np.pi * a * b / (CELL / 2) ** 2), 1, 64).astype(int); which = np.repeat(np.arange(len(some)), count)
    drawn = np.random.default_rng(0).normal(size=(len(which), 2))
    point = at[some][which] + drawn[:, :1] * a[which, None] * long[which] + drawn[:, 1:] * b[which, None] * wide[which]
    laid = (2 * np.pi * a * b * alpha[some] / count)[which]
    inside = (point[:, 1] > low) & (point[:, 1] < high) & (np.abs(point[:, [0, 2]] - path.mean(0)).max(1) < np.abs(path - path.mean(0)).max() + FAR * eye)
    point, laid, across = point[inside], laid[inside], across[which][inside]
    cell = np.floor(point[:, [0, 2]] / CELL).astype(int); corner = cell.min(0)
    upright, level = np.zeros(cell.max(0) - corner + 1), np.zeros(cell.max(0) - corner + 1)
    np.add.at(upright, tuple((cell - corner).T), laid * np.sqrt(1 - across[:, 1] ** 2)); np.add.at(level, tuple((cell - corner).T), laid * np.abs(across[:, 1]))
    cells = np.argwhere((upright >= CELL * (high - low)) | (level >= CELL ** 2)) + corner
    gap = np.array([np.sqrt((np.maximum(np.abs(path - (c + 0.5) * CELL) - CELL / 2, 0) ** 2).sum(1).min()) for c in cells])      # from each to the camera's path
    walked = int((gap < radius).sum()); cells = cells[(gap >= radius) & (gap < FAR * eye)]
    (args.build / "walls.json").write_text(json.dumps({"cell": CELL, "radius": round(radius, 2), "solid": cells.tolist()}) + "\n")
    print(f"{len(cells)} solid cells of {CELL} m around the path ({walked} more where the camera itself went); the walker's radius {radius:.2f} m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
