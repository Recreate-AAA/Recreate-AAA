"""Depth-layout similarity: does the build's frame have the same 3D shape as the reference frame?

The frame metric (SSIM, edge orientation, Lab colour) drops when a build changes materials or art style
even if its space is right. Relative depth from a monocular model mostly ignores texture and colour: a
narrow causeway with a median and a tower on the right has the same depth pattern in any style, and a
wide boulevard does not. Per review moment this runs Depth Anything V2 Small (``cv_spatial`` in the CV
environment) on both halves of the pair image and reports

- ``spearman``: rank correlation of the two nearness maps on a 32x18 grid (style-invariant shape);
- ``grid``: 1 - mean absolute difference of the 6x4 cell medians (where near and far things are);

and ``score`` = max(0, spearman). That rank correlation is coarse: any two "floor ahead" frames agree.
So each moment also gets a room scan of both halves (``space_scan``): how far the nearest wall is in
nine directions, the sideways clearance and the ceiling height, in metres when the contract gives the
camera's field of view and height. ``room.score`` compares the two scans and is what tells a 4 m
corridor from an open hall. Both sit beside the reviewers' space scores and never decide completion.
Without the CV runtime the metric reports ``unavailable``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import subprocess
from typing import Any

METRIC_ID = "depth-layout.v1"
_PAIR_LEFT = (0, 26, 640, 386)      # independent_review._render_pair: reference half
_PAIR_RIGHT = (646, 26, 1286, 386)  # build half
_GRID = (32, 18)
_CELLS = (6, 4)
TIMEOUT_SECONDS = 900
ROOM_MISMATCH = 0.5     # room scores below this are reported to the builder
PLAN_SHEETS = 8         # top-down sheets drawn for the worst moments


def _ranks(values):
    import numpy as np

    order = np.argsort(values, kind="stable")
    ranks = np.empty(len(values), float)
    ranks[order] = np.arange(len(values), dtype=float)
    return ranks


def compare_depth(reference, build) -> dict[str, float]:
    """Similarity of two nearness maps (2D arrays in 0..1, any equal size)."""
    import numpy as np
    from PIL import Image

    def pooled(array, size):
        return np.asarray(Image.fromarray((array * 255).astype(np.uint8)).resize(size, Image.BILINEAR), float) / 255

    a, b = pooled(reference, _GRID).ravel(), pooled(build, _GRID).ravel()
    if a.std() < 1e-6 or b.std() < 1e-6:
        spearman = 0.0
    else:
        spearman = float(np.corrcoef(_ranks(a), _ranks(b))[0, 1])
    cells_a = _cell_medians(reference)
    cells_b = _cell_medians(build)
    grid = 1.0 - float(np.mean(np.abs(cells_a - cells_b)))
    return {"spearman": round(spearman, 3), "grid": round(grid, 3), "score": round(max(0.0, spearman), 3)}


def _cell_medians(array):
    import numpy as np

    height, width = array.shape
    columns, rows = _CELLS
    return np.array([[float(np.median(array[r * height // rows:(r + 1) * height // rows,
                                            c * width // columns:(c + 1) * width // columns]))
                      for c in range(columns)] for r in range(rows)])


def depth_layout(pairs: Mapping[float, Path], work: Path, *, runner: Any = None,
                 camera: Callable[[float], tuple[float, float] | None] | None = None) -> dict[str, Any]:
    """Depth-layout similarity and room scans per moment (``pairs``: time -> review pair image).

    ``camera(t)`` returns the reference camera's (horizontal FOV in degrees, height above the floor in
    metres, or 1.0 for unknown: distances are then in camera heights), or None for a moment that has no
    floor to scan (2D games, menus)."""
    import numpy as np
    from PIL import Image

    from bench_builder.video_agent_inventory import cv_runtime

    python, _model = cv_runtime()
    if runner is None and not python.is_file():
        return {"id": METRIC_ID, "status": "unavailable",
                "reason": f"CV runtime missing ({python}); see docs/video2game-workflow-guide.md 8.5"}
    frames = work / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    items, keys = [], []
    for t, pair in sorted(pairs.items()):
        try:
            with Image.open(pair) as image:
                halves = image.crop(_PAIR_LEFT), image.crop(_PAIR_RIGHT)
        except OSError:
            continue
        for side, half in zip(("ref", "build"), halves):
            path = frames / f"{t:06.1f}-{side}.png"
            half.convert("RGB").save(path)
            items.append({"frame_path": str(path), "boxes": [], "depth_path": str(frames / f"{t:06.1f}-{side}-depth.png"),
                          "raw_path": str(frames / f"{t:06.1f}-{side}-raw.npy")})
        keys.append(t)
    if not keys:
        return {"id": METRIC_ID, "status": "error", "reason": "no readable pair images"}
    (work / "frames.json").write_text(json.dumps(items), encoding="utf-8")
    command = [str(python), str(Path(__file__).with_name("cv_spatial.py")), str(work / "frames.json"),
               "--output", str(work / "depth"), "--device", os.environ.get("GBB_CV_DEVICE", "auto")]
    try:
        completed = (runner or subprocess.run)(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return {"id": METRIC_ID, "status": "error", "reason": f"depth model did not finish in {TIMEOUT_SECONDS} s"}
    if completed.returncode != 0:
        return {"id": METRIC_ID, "status": "error", "reason": (completed.stderr or "")[-300:]}
    samples, details = {}, {}
    for t in keys:
        try:
            maps = [np.asarray(Image.open(frames / f"{t:06.1f}-{side}-depth.png").convert("L"), float) / 255
                    for side in ("ref", "build")]
        except OSError:
            continue
        result = compare_depth(*maps)
        samples[t] = result["score"]
        details[t] = result
    scores = list(samples.values())
    return {"id": METRIC_ID, "status": "measured", "model": "depth-anything/Depth-Anything-V2-Small-hf",
            "mean": round(sum(scores) / len(scores), 3) if scores else None,
            "samples": {f"{t:g}": v for t, v in samples.items()},
            "details": {f"{t:g}": v for t, v in details.items()},
            "room": _room_scans(keys, frames, work, camera)}


def room_layout(frame_pairs: Mapping[float, tuple[Path, Path]], work: Path, *, runner: Any = None,
                camera: Callable[[float], tuple[float, float] | None] | None = None) -> dict[str, Any]:
    """Room scans of loose frame pairs (time -> (reference frame, build frame)): the builder's own replay
    gets the same room comparison the review makes, without waiting for a review round."""
    from PIL import Image

    from bench_builder.video_agent_inventory import cv_runtime

    python, _model = cv_runtime()
    if runner is None and not python.is_file():
        return {"id": "room-scan.v1", "status": "unavailable", "reason": f"CV runtime missing ({python})"}
    frames = work / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    items, keys = [], []
    for t, pair in sorted(frame_pairs.items()):
        if camera is not None and camera(t) is None:
            continue
        try:
            for side, source in zip(("ref", "build"), pair):
                with Image.open(source) as image:
                    image.convert("RGB").resize((640, 360)).save(frames / f"{t:06.1f}-{side}.png")
        except (OSError, TypeError, AttributeError):
            continue
        for side in ("ref", "build"):
            items.append({"frame_path": str(frames / f"{t:06.1f}-{side}.png"), "boxes": [],
                          "depth_path": str(frames / f"{t:06.1f}-{side}-depth.png"),
                          "raw_path": str(frames / f"{t:06.1f}-{side}-raw.npy")})
        keys.append(t)
    if not keys:
        return {"id": "room-scan.v1", "status": "skipped", "reason": "no frame pairs with a floor to scan"}
    (work / "frames.json").write_text(json.dumps(items), encoding="utf-8")
    command = [str(python), str(Path(__file__).with_name("cv_spatial.py")), str(work / "frames.json"),
               "--output", str(work / "depth"), "--device", os.environ.get("GBB_CV_DEVICE", "auto")]
    try:
        completed = (runner or subprocess.run)(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return {"id": "room-scan.v1", "status": "error", "reason": f"depth model did not finish in {TIMEOUT_SECONDS} s"}
    if completed.returncode != 0:
        return {"id": "room-scan.v1", "status": "error", "reason": (completed.stderr or "")[-300:]}
    return {"status": "measured", **_room_scans(keys, frames, work, camera)}


def room_summary(room: Mapping[str, Any], limit: int = 6) -> dict[str, Any]:
    """The room comparison as a short report: the mean and the worst moments in words."""
    from bench_builder.space_scan import describe

    if room.get("status") != "measured":
        return {key: room[key] for key in ("status", "reason") if key in room}
    worst = sorted(((float(t), m) for t, m in room["moments"].items() if m.get("status") == "ok"),
                   key=lambda item: item[1]["score"])
    return {"status": "measured", "mean": room["mean"], "measured": room["measured"],
            "moments_total": room["moments_total"],
            "worst": [{"t": t, "match": m["score"], "confidence": m["confidence"],
                       "reference": describe(m["reference"]), "build": describe(m["build"]),
                       **({"top_down": room["plan_sheets"][f"{t:g}"]} if f"{t:g}" in room.get("plan_sheets", {}) else {})}
                      for t, m in worst[:limit] if m["score"] < ROOM_MISMATCH]}


_SCAN_KEYS = ("status", "unit", "forward", "left", "right", "ceiling", "longest", "pitch_deg", "ranges", "open",
              "method", "confidence")


def _room_scans(keys: Sequence[float], frames: Path, work: Path,
                camera: Callable[[float], tuple[float, float] | None] | None) -> dict[str, Any]:
    """Room scans of both halves of every moment, their comparison, and plan sheets for the worst ones."""
    import numpy as np
    from PIL import Image

    from bench_builder import space_scan

    moments: dict[float, dict[str, Any]] = {}
    drawn: dict[float, tuple] = {}
    for t in keys:
        lens = camera(t) if camera else (space_scan.DEFAULT_HFOV, 1.0)
        if lens is None:
            continue
        hfov, height = lens
        try:
            with Image.open(frames / f"{t:06.1f}-ref.png") as reference_frame:
                masked = space_scan.masked_out(reference_frame)
            raws = [np.load(frames / f"{t:06.1f}-{side}-raw.npy").astype(float) for side in ("ref", "build")]
        except (OSError, ValueError):
            continue
        # A privacy mask blanks part of the reference only: leave the same pixels out of both halves.
        valid = space_scan.resize_mask(masked, raws[0].shape)
        scans = [space_scan.scan(raw, hfov_deg=hfov, height_m=height, valid=valid) for raw in raws]
        compared = space_scan.compare_scans(*scans)
        moments[t] = {"reference": {k: scans[0][k] for k in _SCAN_KEYS if k in scans[0]},
                      "build": {k: scans[1][k] for k in _SCAN_KEYS if k in scans[1]}, **compared}
        if compared.get("status") == "ok":
            drawn[t] = (raws, scans, valid, height)
    measured = {t: m["score"] for t, m in moments.items() if m.get("status") == "ok"}
    plans = work / "plans"
    sheets = {}
    for t in sorted((t for t in measured if measured[t] < ROOM_MISMATCH and moments[t]["confidence"] == "medium"),
                    key=measured.get)[:PLAN_SHEETS]:
        raws, scans, valid, height = drawn[t]
        extent = min(max([r for s in scans for r in s["ranges"] if r is not None]) * 1.2, 30 * height)
        tiles = [space_scan.top_down(raw, s, height_m=height, valid=valid, extent=extent) for raw, s in zip(raws, scans)]
        if None in tiles:
            continue
        plans.mkdir(parents=True, exist_ok=True)
        sheet = Image.new("RGB", (tiles[0].width * 2 + 6, tiles[0].height), (0, 0, 0))
        sheet.paste(tiles[0], (0, 0))
        sheet.paste(tiles[1], (tiles[0].width + 6, 0))
        path = plans / f"plan_{t:06.1f}.jpg"
        sheet.save(path, quality=88)
        sheets[f"{t:g}"] = str(path)
    return {"id": "room-scan.v1", "measured": len(measured), "moments_total": len(keys),
            "mean": round(sum(measured.values()) / len(measured), 3) if measured else None,
            "samples": {f"{t:g}": v for t, v in measured.items()},
            "moments": {f"{t:g}": m for t, m in moments.items()}, "plan_sheets": sheets}


def room_feedback(depth: Mapping[str, Any] | None, limit: int = 8) -> list[str]:
    """Feedback lines for the moments whose room shape differs most from the reference."""
    from bench_builder.space_scan import describe

    room = (depth or {}).get("room") if isinstance(depth, Mapping) else None
    if not isinstance(room, Mapping) or not room.get("measured"):
        return []
    # Only moments where both scans found a floor and a ceiling: the others are too uncertain to act on.
    worst = sorted((float(t), m) for t, m in room["moments"].items()
                   if m.get("status") == "ok" and m["score"] < ROOM_MISMATCH and m.get("confidence") == "medium")
    worst.sort(key=lambda item: item[1]["score"])
    if not worst:
        return []
    lines = ["", "### Rooms that are a different shape from the reference", "",
             f"Measured from the frames of both games ({room['measured']} moments, mean room match {room['mean']}; "
             "1 = the same free space in every direction). Distances are from the camera at that moment: how far "
             "the wall ahead is, the sideways clearance to each wall, and the ceiling height. Rebuild the walls so "
             "the same replay sees the same distances; do not move the camera to hide the difference.", ""]
    for t, moment in worst[:limit]:
        sheet = room.get("plan_sheets", {}).get(f"{t:g}")
        lines.append(f"- {t:g} s (match {moment['score']:g}): reference {describe(moment['reference'])}; "
                     f"build {describe(moment['build'])}."
                     + (f" Top-down of both: `{Path(sheet).name}` (reference left, build right)." if sheet else ""))
    if len(worst) > limit:
        lines.append(f"- and {len(worst) - limit} more moments below {ROOM_MISMATCH:g}.")
    return lines


def correlation_with(scores: Mapping[str, float], reviewer: Sequence[Mapping[str, Any]], key: str = "space") -> float | None:
    """Spearman correlation between depth-layout scores and the reviewers' per-moment ``key`` scores."""
    from bench_builder.replay_fidelity import spearman

    paired = [(scores[f"{float(s['t']):g}"], float(s[key])) for s in reviewer
              if key in s and f"{float(s['t']):g}" in scores]
    if len(paired) < 4:
        return None
    rho = spearman([a for a, _ in paired], [b for _, b in paired])
    return round(rho, 3) if rho is not None else None
