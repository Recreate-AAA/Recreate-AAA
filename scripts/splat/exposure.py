"""Take a recording's changing exposure out of the frames before splats are trained on them.

    python scripts/splat/exposure.py DATA [--build BUILD]

Run after depth.py. A game that adapts its exposure shows the same wall brighter in one frame than in the next.
Splats are one fixed scene: trained on such frames they settle on the average and fill the difference with haze
(a third of a stop either way cost 6.7 dB on frames left out of training; this gets 4.6 of them back). The triangulated points say how much
each frame was brightened: a point is the same surface in every frame that shows it, so its brightness there
over its usual brightness is that frame's gain. Gains within 15% are left alone: glossy surfaces and a turning
view alone make a frame's points 2 to 5% darker or lighter. Otherwise DATA/images are divided by the gains (the
frames as filmed are kept in DATA/images_as_filmed), and BUILD/exposure.json lists the gain at each frame's
time, for the game to put back.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import cv2
import numpy as np
from scipy import sparse
from scipy.sparse.linalg import lsqr


def gains(data: Path):
    """Each frame's gain from the brightness of the matched points it sees."""
    cameras, seen = json.loads((data / "poses.json").read_text()), np.load(data / "points.npz")
    frames, W, H, f = cameras["poses"], cameras["width"], cameras["height"], cameras["focal"]
    source = data / ("images_as_filmed" if (data / "images_as_filmed").is_dir() else "images")
    mask = cv2.resize(cv2.imread(str(data / "mask.png"), cv2.IMREAD_GRAYSCALE), (W, H)) > 0
    image, point, light = [], [], []
    some = np.random.default_rng(0).permutation(len(seen["points"]))[:8000]                           # plenty, and quick to solve
    for i, frame in enumerate(frames):
        # Every point the frame shows, not only those matched in it: matches last a second or two, and gains passed
        # along such short links wander over a recording. Where the frame has a depth map, a point is shown if it lies
        # at the depth seen there. A frame without one (too few points for it) takes its gain from its neighbours.
        depth = data / "depth" / (Path(frame["name"]).stem + ".npy")
        if not depth.is_file():
            continue
        at = (seen["points"][some] - np.array(frame["centre"])) @ np.array(frame["rotation"])        # in the camera: x right, y down, z ahead
        z = np.maximum(at[:, 2], 1e-6); u, v = np.round(f * at[:, 0] / z + W / 2).astype(int), np.round(f * at[:, 1] / z + H / 2).astype(int)
        ok = (at[:, 2] > 0) & (u >= 2) & (u < W - 2) & (v >= 2) & (v < H - 2)
        depth = np.load(depth).astype(np.float32)
        there = depth[np.minimum(v[ok] * depth.shape[0] // H, depth.shape[0] - 1), np.minimum(u[ok] * depth.shape[1] // W, depth.shape[1] - 1)]
        ok[ok] &= np.abs(there - z[ok]) < 0.1 * z[ok]
        grey = cv2.blur(cv2.resize(cv2.imread(str(source / frame["name"]), cv2.IMREAD_GRAYSCALE), (W, H)).astype(np.float32), (5, 5))
        ok[ok] &= mask[v[ok], u[ok]] & (grey[v[ok], u[ok]] > 10) & (grey[v[ok], u[ok]] < 240)        # not on a HUD, not clipped
        own = data / "ignore" / (Path(frame["name"]).stem + ".png")                                   # nor on a banner drawn over this frame
        if own.is_file():
            ok[ok] &= (cv2.resize(cv2.imread(str(own), cv2.IMREAD_GRAYSCALE), (W, H), interpolation=cv2.INTER_NEAREST) > 0)[v[ok], u[ok]]
        image.append(np.full(ok.sum(), i)); point.append(np.flatnonzero(ok)); light.append(np.log(grey[v[ok], u[ok]]))
    image, point, light = np.concatenate(image), np.concatenate(point), np.concatenate(light)
    # log brightness = the frame's gain + the point's own: one sparse system over every sighting, solved as a whole.
    # (Passing gains along from frame to frame through the points they share takes hundreds of rounds to cross a
    # recording.) Sightings that disagree (a highlight, a wrong match) are weighed down and it is solved again.
    count, rows = len(frames), np.arange(len(light))
    system = sparse.csr_matrix((np.ones(2 * len(light)), (np.tile(rows, 2), np.concatenate([image, count + point]))), shape=(len(light), count + len(some)))
    steady = sparse.csr_matrix((np.tile([10.0, -10.0], count - 1), (np.repeat(np.arange(count - 1), 2), np.arange(1, 2 * count - 1) // 2)),
                               shape=(count - 1, system.shape[1]))             # a frame with next to nothing to go by follows its neighbours
    weight = np.ones(len(light))
    for _ in range(4):
        answer = lsqr(sparse.vstack([sparse.diags(weight) @ system, steady]), np.concatenate([weight * light, np.zeros(count - 1)]),
                      atol=1e-8, btol=1e-8, iter_lim=2000)[0]
        weight = np.minimum(1.0, 0.05 / np.maximum(np.abs(light - system @ answer), 1e-9))
    gain = answer[:count] - np.median(answer[:count])
    return frames, np.exp(gain)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path); parser.add_argument("--build", type=Path, default=None)
    args = parser.parse_args()
    frames, gain = gains(args.data)
    swing = float(np.percentile(np.abs(np.log(gain)), 95))
    if swing < np.log(1.15):
        print(f"exposure is steady (frames within {100 * (np.exp(swing) - 1):.1f}% of each other)"); return 0
    filmed = args.data / "images_as_filmed"
    if not filmed.is_dir():
        shutil.copytree(args.data / "images", filmed)
    for frame, g in zip(frames, gain):
        picture = cv2.imread(str(filmed / frame["name"])).astype(np.float32) / g
        cv2.imwrite(str(args.data / "images" / frame["name"]), np.clip(picture, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 95])
    if args.build:
        (args.build / "exposure.json").write_text(json.dumps({"gains": [[round(frame["t"], 3), round(float(g), 4)] for frame, g in zip(frames, gain)]}) + "\n")
    print(f"exposure changes over the recording: gains from {gain.min():.2f} to {gain.max():.2f}; taken out of the training frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
