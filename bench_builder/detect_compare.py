"""Detected layout: where an object detector finds the contract's objects in the reference and in the build.

The scene probe (``spatial_compare``) is the build's own account of where its objects are, and the
contract's reference boxes are single frames. This module looks at the pixels instead: per review
moment it runs YOLOE (``cv_detect_pairs`` in the CV environment, one model load for every frame, the
same confidence on both sides) on both halves of the pair image and reports

- per moment and class, each reference detection against a build detection of that class: ``match``,
  ``off`` (centre or height beyond the ``spatial_compare`` thresholds), ``missing_in_build``,
  ``extra_in_build``;
- motion: detections linked over consecutive moments into tracks, and for an object both sides show at
  three or more moments whether it moves in the same direction at a similar speed;
- a probe audit: whether the detector finds each object the build's probe reports where the probe says
  it is.

Detections are proposals from prompts, not verified identities: the detector misses dark or stylised
objects and fires on look-alikes, so this sits beside the review and never decides completion. Without
the CV runtime it reports ``unavailable``.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from bench_builder.layout_metric import _PAIR_LEFT, _PAIR_RIGHT
from bench_builder.spatial_compare import _CENTRE_OFF, _SIZE_OFF, _box, _centre, _iou

METRIC_ID = "detect-layout.v1"
MAX_CLASSES = 40
# Below this the proposals on review frames are mostly look-alikes (HUD panels, duplicates of one box).
CONFIDENCE = 0.25
TIMEOUT_SECONDS = 900
_SKIP_CATEGORY_WORDS = {"ui", "hud", "text", "overlay"}
# A box this much of the frame is a whole space, not an object with a place in it.
_FRAME_FILLING = 0.9
_PROBE_SECONDS = 0.3        # a probe sample this close to a moment stands for it
_PROBE_IOU = 0.3            # a probe box overlapping a detection this much is where the frame shows it
_TRACK_GAP = 2              # a track may skip one moment
_TRACK_LINK = 0.3           # and move at most this fraction of the frame between sightings,
_TRACK_SECONDS = 3.0        # which are at most this far apart: later it may be another object or shot
_TRACK_MOMENTS = 3
_DIRECTION_COSINE = 0.5
_SPEED_RATIO = 1.6
_STILL = 0.01               # mean step (fraction of the frame) below which an object is standing still


def catalog_classes(contract: Mapping[str, Any], package_dir: Path | None = None) -> list[dict[str, Any]]:
    """Detector classes from the contract's object catalog: the things that have a place in the scene.

    UI, HUD, text and overlay categories are skipped, and so are whole spaces (category ``environment``):
    a space comes back as a frame-sized box on every frame. ``prompt`` is the name without its
    parenthetical notes. With ``package_dir`` (the Video Agent package that exemplar paths are relative
    to) a class also carries its first exemplar, which the detector uses as a visual prompt."""
    classes = []
    for entry in contract.get("object_catalog") or []:
        if not isinstance(entry, Mapping) or not entry.get("type_id") or entry.get("reference_only"):
            continue
        category = str(entry.get("category") or "").lower()
        if category == "environment" or _SKIP_CATEGORY_WORDS & set(re.split(r"[^a-z]+", category)):
            continue
        name = re.sub(r"\s*\([^)]*\)", "", str(entry.get("name") or entry["type_id"]))
        item: dict[str, Any] = {"type_id": str(entry["type_id"]),
                                "prompt": " ".join(name.replace("'", " ").replace('"', " ").split()).lower()}
        exemplar = next(iter(entry.get("exemplars") or []), None)
        if package_dir is not None and isinstance(exemplar, Mapping) and _box(exemplar.get("bbox_xyxy")):
            frame = Path(package_dir) / str(exemplar.get("frame_path") or "")
            if frame.is_file():
                item["exemplar"] = {"frame_path": str(frame.resolve()), "bbox_xyxy": list(exemplar["bbox_xyxy"])}
        classes.append(item)
    return classes[:MAX_CLASSES]


# Matching ------------------------------------------------------------------------------------

def _pair_row(t: float, reference: Mapping[str, Any], build: Mapping[str, Any]) -> dict[str, Any]:
    ref, box = reference["box"], build["box"]
    (rx, ry), (bx, by) = _centre(ref), _centre(box)
    size = (box[3] - box[1]) / max(ref[3] - ref[1], 1e-6)
    off = math.dist((rx, ry), (bx, by)) > _CENTRE_OFF or not 1 / _SIZE_OFF <= size <= _SIZE_OFF
    return {"t": t, "type_id": reference["type_id"], "status": "off" if off else "match",
            "reference_box": list(ref), "build_box": list(box),
            "dx": round(bx - rx, 3), "dy": round(by - ry, 3), "height_ratio": round(size, 3),
            "iou": round(_iou(ref, box), 3), **_side(reference, "reference"), **_side(build, "build")}


def _side(detection: Mapping[str, Any], side: str) -> dict[str, Any]:
    return {f"{side}_{key}": detection[key] for key in ("confidence", "track") if detection.get(key) is not None}


def match_detections(reference: Sequence[Mapping[str, Any]], build: Sequence[Mapping[str, Any]],
                     t: float) -> list[dict[str, Any]]:
    """One moment's reference detections against the build's, class by class.

    Detections are ``{"type_id", "box", "confidence"?, "track"?}`` with boxes normalised 0..1. Within a
    class, pairs are taken greedily by overlap and then, for boxes that do not overlap, by centre
    distance; what is left over is ``missing_in_build`` or ``extra_in_build``."""
    rows = []
    for type_id in sorted({d["type_id"] for d in (*reference, *build)}):
        refs = [d for d in reference if d["type_id"] == type_id]
        builds = [d for d in build if d["type_id"] == type_id]
        order = sorted(((r, b) for r in range(len(refs)) for b in range(len(builds))),
                       key=lambda pair: (-_iou(refs[pair[0]]["box"], builds[pair[1]]["box"]),
                                         math.dist(_centre(refs[pair[0]]["box"]), _centre(builds[pair[1]]["box"]))))
        used_refs, used_builds = set(), set()
        for r, b in order:
            if r not in used_refs and b not in used_builds:
                used_refs.add(r)
                used_builds.add(b)
                rows.append(_pair_row(t, refs[r], builds[b]))
        rows += [{"t": t, "type_id": type_id, "status": "missing_in_build", "reference_box": list(d["box"]),
                  **_side(d, "reference")} for r, d in enumerate(refs) if r not in used_refs]
        rows += [{"t": t, "type_id": type_id, "status": "extra_in_build", "build_box": list(d["box"]),
                  **_side(d, "build")} for b, d in enumerate(builds) if b not in used_builds]
    return rows


# Motion --------------------------------------------------------------------------------------

def link_tracks(moments: Sequence[Sequence[Mapping[str, Any]]],
                times: Sequence[float] | None = None) -> list[list[dict[str, Any]]]:
    """Copies of one side's detections (one list per moment, in time order), each with a ``track`` id.

    A detection continues the track of its class whose last centre is nearest, if that track was seen
    at most ``_TRACK_GAP`` moments ago (and, with ``times``, at most ``_TRACK_SECONDS`` ago) and within
    ``_TRACK_LINK`` of the frame; otherwise it starts one."""
    last: dict[str, tuple[str, int, tuple[float, float]]] = {}
    counts: dict[str, int] = defaultdict(int)
    linked_moments = []
    for index, detections in enumerate(moments):
        linked = [dict(d) for d in detections]
        for d in linked:
            d.pop("track", None)
        candidates = sorted((math.dist(_centre(d["box"]), centre), n, track)
                            for n, d in enumerate(linked) for track, (type_id, seen, centre) in last.items()
                            if type_id == d["type_id"] and index - seen <= _TRACK_GAP
                            and (times is None or times[index] - times[seen] <= _TRACK_SECONDS))
        taken = set()
        for distance, n, track in candidates:
            if distance <= _TRACK_LINK and "track" not in linked[n] and track not in taken:
                linked[n]["track"] = track
                taken.add(track)
        for d in linked:
            if "track" not in d:
                counts[d["type_id"]] += 1
                d["track"] = f"{d['type_id']}#{counts[d['type_id']]}"
            last[d["track"]] = (d["type_id"], index, _centre(d["box"]))
        linked_moments.append(linked)
    return linked_moments


def compare_tracks(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Motion of each object both sides show: one row per reference track paired with one build track.

    ``rows`` are ``match_detections`` rows of tracked detections. A pair of tracks matched at
    ``_TRACK_MOMENTS`` or more moments gets its mean per-step displacement on each side, and the flags
    ``direction`` (the two moves point apart) and ``speed`` (one side moves much further per step)."""
    paired: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("status") in ("match", "off") and row.get("reference_track") and row.get("build_track"):
            paired[(row["type_id"], row["reference_track"], row["build_track"])].append(row)
    tracks = []
    for (type_id, reference_track, build_track), items in paired.items():
        if len(items) < _TRACK_MOMENTS:
            continue
        items = sorted(items, key=lambda row: row["t"])
        steps = len(items) - 1

        def step(key: str) -> tuple[float, float]:
            (x0, y0), (x1, y1) = _centre(items[0][key]), _centre(items[-1][key])
            return (x1 - x0) / steps, (y1 - y0) / steps

        ref, build = step("reference_box"), step("build_box")
        ref_speed, build_speed = math.hypot(*ref), math.hypot(*build)
        moving = ref_speed >= _STILL and build_speed >= _STILL
        cosine = (ref[0] * build[0] + ref[1] * build[1]) / (ref_speed * build_speed) if moving else None
        # Standing still on one side counts as the slowest speed that still reads as moving.
        ratio = max(build_speed, _STILL) / max(ref_speed, _STILL)
        flags = (["direction"] if cosine is not None and cosine < _DIRECTION_COSINE else []) + \
                (["speed"] if max(ratio, 1 / ratio) > _SPEED_RATIO else [])
        tracks.append({"type_id": type_id, "reference_track": reference_track, "build_track": build_track,
                       "moments": [row["t"] for row in items],
                       "reference_step": [round(v, 3) + 0.0 for v in ref],  # + 0.0: no "-0.0"
                       "build_step": [round(v, 3) + 0.0 for v in build],
                       "cosine": round(cosine, 2) if cosine is not None else None,
                       "speed_ratio": round(ratio, 2), "flags": flags, "status": "off" if flags else "match"})
    return tracks


# Probe audit ---------------------------------------------------------------------------------

def audit_probe(build: Mapping[float, Sequence[Mapping[str, Any]]], probe_samples: Sequence[Mapping[str, Any]],
                class_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Each visible probe object of a detector class, against the detections on the build's own frame.

    ``build``: moment -> build-side detections. ``confirmed``: a detection of that class overlaps the
    probe box (IoU >= ``_PROBE_IOU``); ``displaced``: the class is detected, but elsewhere; ``unseen``:
    the class is not detected on that frame at all (not drawn, or not recognisable to the detector)."""
    class_ids = set(class_ids)
    samples = [s for s in probe_samples if isinstance(s, Mapping) and isinstance(s.get("t"), (int, float))]
    rows = []
    for t, detections in sorted(build.items()):
        sample = min(samples, key=lambda item: abs(item["t"] - t), default=None)
        if sample is None or abs(sample["t"] - t) > _PROBE_SECONDS:
            continue
        for item in sample.get("objects") or []:
            if not isinstance(item, Mapping) or not item.get("visible", True) or item.get("type_id") not in class_ids:
                continue
            box = _box(item.get("box"))
            # The detector only sees the part of the box that is on screen.
            box = _box([max(0.0, box[0]), max(0.0, box[1]), min(1.0, box[2]), min(1.0, box[3])]) if box else None
            if box is None:
                continue
            row = {"t": t, "probe_t": sample["t"], "type_id": item["type_id"],
                   "instance_id": str(item.get("instance_id") or ""), "probe_box": [round(v, 4) for v in box]}
            same = [d for d in detections if d["type_id"] == item["type_id"]]
            if not same:
                rows.append({**row, "status": "unseen"})
                continue
            found = max(same, key=lambda d: _iou(box, d["box"]))
            overlap = _iou(box, found["box"])
            rows.append({**row, "status": "confirmed" if overlap >= _PROBE_IOU else "displaced",
                         "detected_box": list(found["box"]), "iou": round(overlap, 3)})
    return rows


# The metric ----------------------------------------------------------------------------------

def _detections(frame: Mapping[str, Any], class_ids: set[str], confidence: float) -> list[dict[str, Any]]:
    kept = []
    for item in frame.get("detections") or []:
        box = _box(item.get("box")) if isinstance(item, Mapping) else None
        if (box and item.get("type_id") in class_ids and float(item.get("confidence") or 0) >= confidence
                and (box[2] - box[0]) * (box[3] - box[1]) < _FRAME_FILLING):
            kept.append({"type_id": item["type_id"], "box": [round(v, 4) for v in box],
                         "confidence": round(float(item["confidence"]), 3)})
    return kept


def _summary(moments: Mapping[float, Sequence[Mapping[str, Any]]], tracks: Sequence[Mapping[str, Any]],
              probe: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    rows = [row for items in moments.values() for row in items]
    count = lambda status: sum(row["status"] == status for row in rows)  # noqa: E731
    matched, off, missing = count("match"), count("off"), count("missing_in_build")
    return {"moments": len(moments), "pairs_matched": matched, "off": off, "missing_in_build": missing,
            "extra_in_build": count("extra_in_build"),
            # Share of the reference's detected objects the build shows in the same place at the same size.
            "placement_score": round(matched / (matched + off + missing), 3) if matched + off + missing else None,
            "probe": None if probe is None else {
                "checked": len(probe), **{status: sum(row["status"] == status for row in probe)
                                          for status in ("confirmed", "displaced", "unseen")}},
            "tracks": {"compared": len(tracks), **{flag: sum(flag in track["flags"] for track in tracks)
                                                   for flag in ("direction", "speed")}}}


def detection_layout(pairs: Mapping[float, Path], work: Path, classes: Sequence[Mapping[str, Any]], *,
                     probe_samples: Sequence[Mapping[str, Any]] | None = None, runner: Any = None,
                     confidence: float = CONFIDENCE) -> dict[str, Any]:
    """Detected layout per moment (``pairs``: time -> review pair image; ``classes``: ``catalog_classes``).

    ``probe_samples`` (``spatial_compare.load_probe_log``) adds the probe audit. ``runner`` replaces
    ``subprocess.run`` in tests; it must write the detections file named after ``--output``."""
    from PIL import Image

    from bench_builder.video_agent_inventory import cv_runtime

    classes = [dict(item) for item in classes if isinstance(item, Mapping) and item.get("type_id")][:MAX_CLASSES]
    if not classes:
        return {"id": METRIC_ID, "status": "error", "reason": "no detector classes"}
    python, model = cv_runtime()
    if runner is None and not (python.is_file() and model.is_file()):
        missing = python if not python.is_file() else model
        return {"id": METRIC_ID, "status": "unavailable",
                "reason": f"CV runtime missing ({missing}); see docs/video2game-workflow-guide.md 8.5"}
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
            path = frames / f"{t:g}-{side}.png"
            half.convert("RGB").save(path)
            items.append({"frame_path": str(path)})
        keys.append(t)
    if not keys:
        return {"id": METRIC_ID, "status": "error", "reason": "no readable pair images"}
    (work / "request.json").write_text(json.dumps({"frames": items, "classes": classes}), encoding="utf-8")
    output = work / "detections.json"
    output.unlink(missing_ok=True)
    command = [str(python), str(Path(__file__).with_name("cv_detect_pairs.py")), str(work / "request.json"),
               "--output", str(output), "--model", str(model),
               "--device", os.environ.get("GBB_CV_DEVICE", "auto"), "--conf", str(confidence)]
    started = time.perf_counter()
    try:
        completed = (runner or subprocess.run)(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return {"id": METRIC_ID, "status": "error", "reason": f"detector did not finish in {TIMEOUT_SECONDS} s"}
    if completed.returncode != 0:
        return {"id": METRIC_ID, "status": "error", "reason": (completed.stderr or "")[-300:]}
    try:
        payload = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"id": METRIC_ID, "status": "error", "reason": "detector wrote no readable detections"}
    prompted = set(payload.get("prompted") or [])
    if not prompted:
        return {"id": METRIC_ID, "status": "unavailable",
                "reason": "no class could be prompted: text prompts need the MobileCLIP text encoder in the CV "
                          "runtime; give the classes exemplars (catalog_classes(contract, package_dir))"}
    by_path = {frame.get("frame_path"): frame for frame in payload.get("frames") or [] if isinstance(frame, Mapping)}
    if any(item["frame_path"] not in by_path for item in items):
        return {"id": METRIC_ID, "status": "error", "reason": "detector did not return every frame"}
    sides = {side: link_tracks([_detections(by_path[str(frames / f"{t:g}-{side}.png")], prompted, confidence)
                                for t in keys], keys) for side in ("ref", "build")}
    moments = {t: match_detections(sides["ref"][n], sides["build"][n], t) for n, t in enumerate(keys)}
    tracks = compare_tracks(row for rows in moments.values() for row in rows)
    probe = None if probe_samples is None else audit_probe(dict(zip(keys, sides["build"])), probe_samples, prompted)
    return {"id": METRIC_ID, "status": "measured", "model": payload.get("model") or model.name,
            "confidence": confidence, "prompts": payload.get("prompts"),
            "unprompted": list(payload.get("unprompted") or []),
            "seconds": round(time.perf_counter() - started, 1),
            "detections": {"reference": sum(map(len, sides["ref"])), "build": sum(map(len, sides["build"]))},
            "summary": _summary(moments, tracks, probe),
            "moments": {f"{t:g}": rows for t, rows in moments.items()}, "tracks": tracks,
            **({} if probe is None else {"probe": probe})}


# Feedback ------------------------------------------------------------------------------------

def _box_text(box: Sequence[float]) -> str:
    x, y = _centre(box)
    return f"({x:.2f}, {y:.2f}) height {box[3] - box[1]:.2f}"


def _severity(row: Mapping[str, Any]) -> float:
    """How far past the thresholds an ``off`` row is (1 = at the threshold)."""
    return max(math.hypot(row["dx"], row["dy"]) / _CENTRE_OFF,
               abs(math.log(max(row["height_ratio"], 1e-6))) / math.log(_SIZE_OFF))


def _correction(row: Mapping[str, Any]) -> str:
    """What the build must do to its object to land on the reference box."""
    parts = []
    if abs(row["dx"]) >= 0.02:
        parts.append(f"move {'left' if row['dx'] > 0 else 'right'} {abs(row['dx']):.2f}")
    if abs(row["dy"]) >= 0.02:
        parts.append(f"{'move ' if not parts else ''}{'up' if row['dy'] > 0 else 'down'} {abs(row['dy']):.2f}")
    ratio = row["height_ratio"]
    if ratio and not 1 / _SIZE_OFF <= ratio <= _SIZE_OFF:
        parts.append(f"{1 / ratio:.1f}x taller" if ratio < 1 else f"{ratio:.1f}x shorter")
    return ", ".join(parts)


def detection_feedback(result: Mapping[str, Any] | None, limit: int = 10) -> list[str]:
    """Markdown lines for the builder: the largest detected placement and motion differences, worst first."""
    if not result or result.get("status") != "measured":
        return []
    summary = result.get("summary") or {}
    lines = ["", "### Detected layout (an object detector on the reference frame and on your frame)", "",
             f"Reference objects the build shows in place: {summary.get('pairs_matched', 0)}; off: "
             f"{summary.get('off', 0)}; not detected in the build: {summary.get('missing_in_build', 0)}; only in "
             f"the build: {summary.get('extra_in_build', 0)}. Screen coordinates run 0-1 from the top-left."]
    probe = summary.get("probe")
    if probe and probe.get("checked"):
        line = (f"- probe: {probe['confirmed']} of {probe['checked']} reported objects are where the build's frame "
                f"shows them ({probe['displaced']} detected elsewhere, {probe['unseen']} not detected at all)")
        if probe["confirmed"] < probe["checked"] / 2:
            line += " — the probe boxes are not computed from the rendered meshes"
        lines.append(line)
        worst = sorted((row for row in result.get("probe") or [] if row["status"] == "displaced"),
                       key=lambda row: row["iou"])[:2]
        lines += [f"- probe t={row['t']:g} s `{row['instance_id'] or row['type_id']}`: probe box "
                  f"{_box_text(row['probe_box'])}; the frame shows it at {_box_text(row['detected_box'])}"
                  for row in worst]
    bullets = []
    for track in sorted((t for t in result.get("tracks") or [] if t.get("flags")),
                        key=lambda t: ("direction" not in t["flags"], -max(t["speed_ratio"], 1 / t["speed_ratio"])))[:3]:
        (rx, ry), (bx, by) = track["reference_step"], track["build_step"]
        parts = []
        if "direction" in track["flags"]:
            parts.append("it moves the wrong way")
        if "speed" in track["flags"]:
            ratio = track["speed_ratio"]
            parts.append(f"it moves {ratio:.1f}x too fast" if ratio > 1 else f"it moves {1 / ratio:.1f}x too slowly")
        bullets.append(f"- t={track['moments'][0]:g}-{track['moments'][-1]:g} s `{track['type_id']}`: reference moves "
                       f"({rx:+.2f}, {ry:+.2f}) per step; build ({bx:+.2f}, {by:+.2f}) — " + ", ".join(parts))
    rows = [row for items in (result.get("moments") or {}).values() for row in items]
    for row in sorted((r for r in rows if r["status"] == "off"), key=_severity, reverse=True):
        bullets.append(f"- t={row['t']:g} s `{row['type_id']}`: reference box centre {_box_text(row['reference_box'])}; "
                       f"build {_box_text(row['build_box'])} — {_correction(row)}")
    for row in sorted((r for r in rows if r["status"] == "missing_in_build"),
                      key=lambda r: -r.get("reference_confidence", 0.0)):
        bullets.append(f"- t={row['t']:g} s `{row['type_id']}`: reference box centre {_box_text(row['reference_box'])}; "
                       "nothing of that kind detected in the build frame")
    return lines + bullets[:limit]
