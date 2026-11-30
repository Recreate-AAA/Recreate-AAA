"""Audit a Video Agent contract before anything is built against it.

The completion gate assumes every requirement can be checked against the reference and
reached by a build that replays the recorded inputs. Two kinds of rows break that. Some
cite reference frames that never show what they ask for (T-Bug's hair under a privacy
mask), so reviewers can only ever call them partial. Others demand frames that line up
with the reference, although the input trace does not determine the camera: in a
first-person clip the recorded keys explain only part of the camera's turning. This module
labels the first kind with fresh read-only reviewers, measures the second from the footage
and the input trace, and records both in the contract, so builders, reviewers and the
completion gate work from the same, reachable checklist.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

import numpy as np

SCHEMA = "gamedevbench.contract-audit.v1"
EVIDENCE_QUALITIES = ("clear", "weak", "not_visible")
# The audit's frames, reviewer replies and report live beside analysis/, outside the Builder handoff.
AUDIT_DIR = "contract-audit"
STATUS_NAME = "status.json"
# When the Video Agent finishes: "on" (default) audits with reviewers, "checks" without them, "off" skips it.
ENABLE_ENV = "GBB_CONTRACT_AUDIT"
DEFAULT_REVIEWERS = 4
MAX_FRAMES_PER_ROW = 6
CONTEXT_FRAMES = 6
# Row fields the audit owns; they are recomputed from scratch on every audit.
ROW_FIELDS = ("evidence_quality", "evidence_quality_reason", "evidence_note", "informational",
              "attainability_note")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Gate --------------------------------------------------------------------------------------

def is_informational(row: Mapping[str, Any]) -> bool:
    """Kept for builders and reviewers, but outside the completion gate (its evidence is not visible)."""
    return row.get("informational") is True


def audit_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """The audit annotations a progress catalog or a review packet carries along with a row."""
    note = " ".join(str(row[key]) for key in ("evidence_note", "attainability_note") if row.get(key))
    return {**({"informational": True} if is_informational(row) else {}),
            **({"evidence_quality": row["evidence_quality"]}
               if row.get("evidence_quality") in EVIDENCE_QUALITIES else {}),
            **({"note": note} if note else {}),
            **{key: row[key] for key in ("fidelity_scoring", "fidelity_target") if key in row}}


def fidelity_pass_mark(rows: Iterable[Mapping[str, Any]], default: float) -> float:
    """``default``, lowered to the pass mark the contract's audited replay-fidelity windows carry."""
    marks = [float(row["fidelity_target"]) for row in rows
             if isinstance(row.get("fidelity_target"), (int, float)) and not isinstance(row["fidelity_target"], bool)]
    return min([default, *marks])


# Camera attainability ----------------------------------------------------------------------
#
# Port of the Cyberpunk yaw/input analysis: phase correlation between consecutive frames of
# the reference measures the camera's per-frame image shift (yaw rate horizontally, pitch
# rate vertically); input models predict it from the trace, each allowed a 0-6 frame lag.

CAMERA_SIZE = (256, 144)
# Central region (y0, y1, x0, x1 as fractions): away from corner HUD, minimaps and privacy boxes.
CAMERA_CROP = (0.18, 0.72, 0.18, 0.74)
HFOV_DEGREES = 90.0
MAX_LAG_FRAMES = 6
STICK_DEADZONE = 0.12
STICK_CURVES = (0.5, 0.75, 1.5, 2.0, 2.5, 3.0)
DRIFT_WINDOW_SECONDS = 10.0
# One frame's shift is mostly measurement jitter (a pixel is 0.35 degrees at 256 px and 90 degrees,
# typical turning a fifth of that), so models are scored on the heading change over 5 s, the
# scale at which a viewer sees the camera turn; per-frame R² is kept as a diagnostic.
HEADING_WINDOW_SECONDS = 5.0
# Mean heading change below this (degrees per second) is a fixed camera: framing does not depend on
# inputs. Measurement jitter alone sums to about 0.1 degrees per second; the Cyberpunk clip turns 2.
STATIC_CAMERA_DEG_PER_S = 0.5
# Explained share of the camera's turning from which frames can line up with the reference.
CAMERA_DETERMINED_R2 = 0.8
# Moment score the review rubric gives the right area seen with the wrong framing.
FRAMING_LOST_SCORE = 1.0


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _gray_frames(video: Path, size: tuple[int, int] = CAMERA_SIZE,
                 max_seconds: float | None = None) -> Iterator[np.ndarray]:
    """Every frame as float32 luma, decoded once by one low-priority FFmpeg thread."""
    width, height = size
    # A live build may be replaying on this machine; never compete with it for a core.
    polite = ("nice", "-n", "10") if os.name == "posix" and shutil.which("nice") else ()
    limit = ("-t", f"{max_seconds:.3f}") if max_seconds else ()
    process = subprocess.Popen(
        [*polite, _ffmpeg(), "-nostdin", "-loglevel", "error", "-threads", "1", *limit, "-i", str(video),
         "-vf", f"scale={width}:{height},format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        size_bytes = width * height
        while True:
            buffer = process.stdout.read(size_bytes)
            if len(buffer) < size_bytes:
                break
            yield np.frombuffer(buffer, np.uint8).reshape(height, width).astype(np.float32)
    finally:
        process.stdout.close()
        if process.poll() is None:  # the caller stopped early
            process.kill()
        process.wait(timeout=60)


def _phase_shift(a: np.ndarray, b: np.ndarray, window: np.ndarray) -> tuple[float, float, float]:
    """Translation from ``b`` back to ``a`` (sub-pixel in x) and the correlation peak (confidence).

    Content that moves 5 px right between ``a`` and ``b`` gives x = -5."""
    spectrum = np.fft.fft2(a * window) * np.conj(np.fft.fft2(b * window))
    spectrum /= np.abs(spectrum) + 1e-6
    correlation = np.fft.ifft2(spectrum).real
    y, x = np.unravel_index(int(np.argmax(correlation)), correlation.shape)
    peak = float(correlation[y, x])
    height, width = correlation.shape
    row = correlation[y]
    left, centre, right = row[(x - 1) % width], row[x], row[(x + 1) % width]
    denominator = left - 2 * centre + right
    sub = 0.5 * (left - right) / denominator if abs(denominator) > 1e-9 else 0.0
    if y > height // 2:
        y -= height
    if x > width // 2:
        x -= width
    return x + sub, float(y), peak


def camera_motion(video: Path, *, hfov_degrees: float = HFOV_DEGREES,
                  max_seconds: float | None = None) -> dict[str, np.ndarray]:
    """Per-frame yaw and pitch rate (degrees) of the reference camera and how confident each is."""
    width, height = CAMERA_SIZE
    y0, y1, x0, x1 = (int(height * CAMERA_CROP[0]), int(height * CAMERA_CROP[1]),
                      int(width * CAMERA_CROP[2]), int(width * CAMERA_CROP[3]))
    window = np.outer(np.hanning(y1 - y0), np.hanning(x1 - x0)).astype(np.float32)
    shifts, peaks, previous = [(0.0, 0.0)], [0.0], None
    for frame in _gray_frames(video, max_seconds=max_seconds):
        crop = frame[y0:y1, x0:x1]
        crop = crop - crop.mean()
        if previous is not None:
            dx, dy, peak = _phase_shift(previous, crop, window)
            shifts.append((dx, dy))
            peaks.append(peak)
        previous = crop
    if previous is None:
        raise ValueError(f"{video.name} has no decodable frames")
    shifts_array, peaks_array = np.array(shifts[:len(peaks)]), np.array(peaks)
    degrees_per_pixel = hfov_degrees / width
    # Drop the least confident fifth (cuts, blur, dark frames) like the original analysis.
    confident = (peaks_array > np.percentile(peaks_array[1:], 20) if len(peaks_array) > 2
                 else np.zeros(len(peaks_array), bool))
    confident[0] = False
    # Positive yaw is the camera turning LEFT (content moving right gives a negative shift). The fits in
    # explain_camera learn their gains and try both key orders, so the sign never changes a score.
    return {"yaw": -shifts_array[:, 0] * degrees_per_pixel,
            "pitch": shifts_array[:, 1] * degrees_per_pixel, "confident": confident}


def _events(session: Path) -> list[dict[str, Any]]:
    events = []
    for line in (session / "input.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            event = json.loads(line)
            if isinstance(event, dict) and isinstance(event.get("time_ns"), (int, float)):
                events.append(event)
    return sorted(events, key=lambda event: event["time_ns"])


def _frame_rate(session: Path) -> float:
    metadata = json.loads((session / "session_metadata.json").read_text(encoding="utf-8"))
    for section in ("video", "timing"):
        raw = str((metadata.get(section) or {}).get("frame_rate") or "")
        try:
            numerator, _, denominator = raw.partition("/")
            rate = float(numerator) / float(denominator or 1)
        except ValueError:
            continue
        if rate > 0:
            return rate
    return 30.0


def input_signals(session: Path, frames: int, rate: float) -> dict[str, dict[str, np.ndarray]]:
    """What the replay can send, frame by frame: held keys and mouse motion; plus the analog stick
    of an imported gamepad trace, which the replay cannot send (shown as an upper bound)."""
    mouse = np.zeros((frames, 2))
    held: set[str] = set()
    events, index = _events(session), 0
    keys = {str(e.get("code") or e.get("key")): np.zeros(frames)
            for e in events if e.get("event") in ("key_press", "key_release")}
    for frame in range(frames):
        start = frame * 1e9 / rate
        while index < len(events) and events[index]["time_ns"] <= start:
            event = events[index]
            code = str(event.get("code") or event.get("key"))
            if event.get("event") == "key_press":
                held.add(code)
            elif event.get("event") == "key_release":
                held.discard(code)
            elif event.get("event") == "mouse_move":
                # Motion since the previous frame start turns the camera between that frame and this one,
                # which is the image shift recorded at this frame.
                mouse[frame] += (float(event.get("dx") or 0), float(event.get("dy") or 0))
            index += 1
        for code in held:
            keys[code][frame] = 1.0
    result: dict[str, dict[str, np.ndarray]] = {"keys": keys, "mouse": {}, "stick": {}}
    if np.abs(mouse).sum() > 0:
        result["mouse"] = {"x": mouse[:, 0], "y": mouse[:, 1]}
    pad_path = session / "nitrogen" / "gamepad.jsonl"
    if pad_path.is_file():
        stick = np.zeros((frames, 2))
        for line in pad_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            pad = json.loads(line)
            frame = int(round(float(pad.get("time_ns", 0)) * rate / 1e9))
            if 0 <= frame < frames and pad.get("right_stick"):
                stick[frame] = pad["right_stick"][:2]
        result["stick"] = {"x": stick[:, 0], "y": stick[:, 1]}
    return result


def _camera_key_pairs(session: Path) -> dict[str, tuple[str, str]]:
    """The keys an imported gamepad trace maps the right stick to: {axis: (negative, positive)}."""
    try:
        bindings = json.loads((session / "nitrogen" / "controls.json").read_text(encoding="utf-8"))["mapping"]["bindings"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    pairs = {"yaw": ("right_stick_left", "right_stick_right"), "pitch": ("right_stick_up", "right_stick_down")}
    return {axis: (bindings[negative], bindings[positive]) for axis, (negative, positive) in pairs.items()
            if bindings.get(negative) and bindings.get(positive)}


def _lagged(signal: np.ndarray, lag: int) -> np.ndarray:
    shifted = np.roll(signal, lag, axis=0)
    shifted[:lag] = 0
    return shifted


def _r2(target: np.ndarray, prediction: np.ndarray, mask: np.ndarray) -> float:
    residual = ((target[mask] - prediction[mask]) ** 2).sum()
    total = ((target[mask] - target[mask].mean()) ** 2).sum()
    return float(1 - residual / total) if total > 0 else 0.0


def _single_input_model(name: str, signal: np.ndarray, target: np.ndarray, mask: np.ndarray,
                        *, replayable: bool) -> dict[str, Any]:
    """Best lag for ``rate = gain * input``."""
    best: dict[str, Any] | None = None
    for lag in range(MAX_LAG_FRAMES + 1):
        shifted = _lagged(signal, lag)
        gain = float(shifted[mask] @ target[mask] / max(1e-9, shifted[mask] @ shifted[mask]))
        prediction = gain * shifted
        r2 = _r2(target, prediction, mask)
        if best is None or r2 > best["r2"]:
            best = {"model": name, "r2": r2, "gain": gain, "lag_frames": lag, "replayable": replayable,
                    "prediction": prediction}
    return best  # type: ignore[return-value]


def _joint_input_model(channels: Mapping[str, np.ndarray], target: np.ndarray, mask: np.ndarray,
                       rate: float) -> dict[str, Any] | None:
    """Least squares on every replayable channel at one shared lag, scored on held-out blocks.

    Alternate 10 s blocks are fitted on the other half, so many channels cannot buy R² by
    overfitting; the reported R² is the held-out one. No constant term: turning without
    input is exactly what the inputs do not explain.
    """
    names = [name for name, signal in channels.items() if signal[mask].std() > 0]
    if not names:
        return None
    block = (np.arange(len(target)) // max(1, int(rate * DRIFT_WINDOW_SECONDS))) % 2 == 0
    best: dict[str, Any] | None = None
    for lag in range(MAX_LAG_FRAMES + 1):
        design = np.column_stack([_lagged(channels[name], lag) for name in names])
        prediction = np.zeros(len(target))
        for train in (block, ~block):
            fit = mask & train
            if fit.sum() <= len(names):
                return None
            coefficients, *_ = np.linalg.lstsq(design[fit], target[fit], rcond=None)
            prediction[~train] = design[~train] @ coefficients
        r2 = _r2(target, prediction, mask)
        if best is None or r2 > best["r2"]:
            best = {"model": "all replayed inputs", "r2": r2, "lag_frames": lag, "replayable": True,
                    "channels": len(names), "prediction": prediction}
    return best


def _heading_changes(rates: np.ndarray, mask: np.ndarray, rate: float) -> np.ndarray:
    """Net turning (degrees) over 5 s windows starting every second, counting confident frames only."""
    span, step = max(1, int(round(rate * HEADING_WINDOW_SECONDS))), max(1, int(round(rate)))
    total = np.concatenate([[0.0], np.cumsum(np.where(mask, rates, 0.0))])
    starts = np.arange(0, len(rates) - span + 1, step)
    return total[starts + span] - total[starts]


def _heading_r2(target: np.ndarray, prediction: np.ndarray, mask: np.ndarray, rate: float) -> float:
    measured, predicted = _heading_changes(target, mask, rate), _heading_changes(prediction, mask, rate)
    total = ((measured - measured.mean()) ** 2).sum()
    return float(1 - ((measured - predicted) ** 2).sum() / total) if total > 0 else 0.0


def _drift(target: np.ndarray, prediction: np.ndarray, mask: np.ndarray, rate: float) -> tuple[float, float]:
    """Median and 90th percentile of the integrated angle error over 10 s windows (5 s apart)."""
    span, step, errors = int(rate * DRIFT_WINDOW_SECONDS), int(rate * DRIFT_WINDOW_SECONDS / 2), []
    for start in range(0, len(target) - span, max(1, step)):
        window = slice(start, start + span)
        measured = np.cumsum(np.where(mask[window], target[window], prediction[window]))
        errors.append(float(np.abs(measured - np.cumsum(prediction[window])).max()))
    if not errors:
        return 0.0, 0.0
    return float(np.median(errors)), float(np.percentile(errors, 90))


def explain_camera(motion: Mapping[str, np.ndarray], signals: Mapping[str, Mapping[str, np.ndarray]],
                   rate: float, camera_keys: Mapping[str, tuple[str, str]] | None = None) -> dict[str, Any]:
    """How much of the reference camera's motion the input trace explains, per axis.

    Every model is fitted per frame (gain and lag, as the original analysis) and scored on 5 s
    heading changes (``r2``) next to the per-frame score (``r2_per_frame``). ``explained_r2`` is
    the best model the replay can actually send; the analog stick of an imported gamepad trace
    is reported beside it as an upper bound.
    """
    mask = np.asarray(motion["confident"], bool)
    keys = signals.get("keys") or {}
    result: dict[str, Any] = {}
    for axis, stick_axis in (("yaw", "x"), ("pitch", "y")):
        target = np.asarray(motion[axis], float)

        def scored(model: dict[str, Any] | None) -> dict[str, Any] | None:
            if model is not None:
                model["r2_per_frame"] = model.pop("r2")
                model["r2"] = _heading_r2(target, model["prediction"], mask, rate)
            return model

        models: list[dict[str, Any]] = []
        pair = (camera_keys or {}).get(axis)
        candidates = [pair] if pair and all(code in keys for code in pair) else [
            (negative, positive) for negative in keys for positive in keys if negative != positive]
        key_models = [(scored(_single_input_model(f"keys {negative}/{positive}", keys[positive] - keys[negative],
                                                  target, mask, replayable=True)), (negative, positive))
                      for negative, positive in candidates]
        camera_keys_used: tuple[str, ...] = ()
        if key_models:
            key_model, camera_keys_used = max(key_models, key=lambda item: item[0]["r2"])
            models.append(key_model)
        mouse = (signals.get("mouse") or {}).get(stick_axis)
        if mouse is not None:
            models.append(scored(_single_input_model("mouse", mouse, target, mask, replayable=True)))
        channels = {f"key {code}": signal for code, signal in keys.items()}
        channels.update({f"mouse {name}": signal for name, signal in (signals.get("mouse") or {}).items()})
        joint = scored(_joint_input_model(channels, target, mask, rate))
        if joint is not None:
            models.append(joint)
        stick = (signals.get("stick") or {}).get(stick_axis)
        if stick is not None:
            dead = np.where(np.abs(stick) < STICK_DEADZONE, 0.0, stick)
            models.append(scored(_single_input_model("analog stick (linear)", dead, target, mask, replayable=False)))
            models.append(max((scored(_single_input_model(f"analog stick (curve p={p:g})",
                                                          np.sign(dead) * np.abs(dead) ** p, target, mask,
                                                          replayable=False)) for p in STICK_CURVES),
                              key=lambda model: model["r2"]))
        replayable = [model for model in models if model["replayable"]]
        best = max(replayable, key=lambda model: model["r2"]) if replayable else None
        # Turning the replay sends nothing for: no camera key held and the mouse still.
        idle = np.ones(len(target), bool)
        for code in camera_keys_used:
            idle &= keys[code] == 0
        if mouse is not None:
            idle &= mouse == 0
        turning = np.abs(target) * mask
        headings = np.abs(_heading_changes(target, mask, rate))
        entry: dict[str, Any] = {
            "mean_rate_deg_per_s": round(float(headings.mean()) / HEADING_WINDOW_SECONDS if headings.size else 0.0, 2),
            "explained_r2": round(max(0.0, best["r2"]), 3) if best else 0.0,
            "best_model": best["model"] if best else None,
            "camera_keys": list(camera_keys_used),
            "idle_turning_share": (round(float(turning[idle].sum() / turning.sum()), 3)
                                   if turning.sum() > 0 and (camera_keys_used or mouse is not None) else None),
        }
        if stick is not None and turning.sum() > 0:
            entry["stick_centred_turning_share"] = round(float(turning[np.abs(stick) < STICK_DEADZONE].sum()
                                                               / turning.sum()), 3)
        for model in models:
            median, p90 = _drift(target, model.pop("prediction"), mask, rate)
            model.update(r2=round(model["r2"], 3), r2_per_frame=round(model["r2_per_frame"], 3),
                         drift_deg_median_10s=round(median, 1), drift_deg_p90_10s=round(p90, 1))
            if "gain" in model:
                model["gain"] = round(model["gain"], 3)
        entry["models"] = models
        result[axis] = entry
    result["frames"] = int(len(mask))
    result["confident_frames"] = int(mask.sum())
    return result


def camera_attainability(session: Path, video: Path | None = None, *,
                         hfov_degrees: float = HFOV_DEGREES) -> dict[str, Any]:
    """Measure whether replaying ``session``'s inputs can put the camera where the reference has it.

    ``video`` defaults to the session's own recording: the file its metadata's ``video.filename``
    names (an OBS ``.mkv``, a ``.webm``, ...), else a standard ``recording.*`` file.
    """
    from bench_builder.recording_media import session_video
    from bench_builder.replay_compare_tools import MAX_SECONDS

    rate = _frame_rate(session)
    if not _events(session):
        # No input at all (a cinematic source such as a trailer): nothing the player does moves the
        # camera, so the build scripts every shot itself and its frames can line up with the reference.
        return {"status": "measured", "session": session.name, "frame_rate": rate, "hfov_degrees": hfov_degrees,
                "camera": "scripted", "camera_explained_r2": 1.0, "camera_determined": True}
    video = video or session_video(session)
    # Only the replayed span matters: the evaluator replays at most MAX_SECONDS of the trace.
    motion = camera_motion(video, hfov_degrees=hfov_degrees, max_seconds=float(MAX_SECONDS))
    signals = input_signals(session, len(motion["yaw"]), rate)
    analysis = explain_camera(motion, signals, rate, _camera_key_pairs(session))
    yaw = analysis["yaw"]
    static = yaw["mean_rate_deg_per_s"] < STATIC_CAMERA_DEG_PER_S
    return {"status": "measured", "session": session.name, "frame_rate": rate, "hfov_degrees": hfov_degrees,
            "camera": "static" if static else "moving",
            "camera_explained_r2": yaw["explained_r2"],
            "camera_determined": static or yaw["explained_r2"] >= CAMERA_DETERMINED_R2,
            **analysis}


def derived_fidelity_target(explained_r2: float, base: float) -> float:
    """Pass mark for a window's mean moment score when the inputs explain only part of the camera.

    Where the camera follows the inputs a faithful build can reach the usual mark (``base``);
    where it cannot, the build shows the right area with the framing lost, which the review
    rubric scores ``FRAMING_LOST_SCORE``. The mark weights the two by the explained share,
    counting the camera as fully explained from ``CAMERA_DETERMINED_R2``.
    """
    share = min(1.0, max(0.0, explained_r2) / CAMERA_DETERMINED_R2)
    return round(FRAMING_LOST_SCORE + share * (max(base, FRAMING_LOST_SCORE) - FRAMING_LOST_SCORE), 1)


def fidelity_policy(attainability: Mapping[str, Any] | None, base: float) -> dict[str, Any] | None:
    """How this contract's replay-fidelity windows are scored, and why (None when unmeasured)."""
    if not attainability or attainability.get("status") != "measured":
        return None
    yaw = attainability.get("yaw") or {}
    r2 = float(attainability.get("camera_explained_r2") or 0.0)
    common = {"fidelity_scoring": "moment_similarity", "camera_explained_r2": round(r2, 3),
              "session": attainability.get("session")}
    if attainability.get("camera") == "scripted":
        return {**common, "fidelity_target": base,
                "reason": f"The reference has no input trace (an edited, non-interactive source), so the build "
                          f"scripts its own camera for every shot and replayed frames can line up with the "
                          f"reference; windows keep the usual pass mark of {base:g}/3."}
    if attainability.get("camera") == "static":
        return {**common, "fidelity_target": base,
                "reason": f"The reference camera hardly turns ({yaw.get('mean_rate_deg_per_s', 0):.1f}° per second), "
                          f"so framing does not depend on the recorded inputs; windows keep the usual pass mark of "
                          f"{base:g}/3."}
    if attainability.get("camera_determined"):
        return {**common, "fidelity_target": base,
                "reason": f"The recorded inputs explain {r2:.0%} of the reference camera's heading changes "
                          f"(R² {r2:.2f} over 5 s), so replayed frames can line up with the reference; windows keep "
                          f"the usual pass mark of {base:g}/3."}
    target = derived_fidelity_target(r2, base)
    best = next((model for model in yaw.get("models") or [] if model.get("model") == yaw.get("best_model")), {})
    idle = yaw.get("idle_turning_share")
    return {**common, "fidelity_target": target,
            "reason": f"The recorded inputs explain only {r2:.0%} of the reference camera's heading changes "
                      f"(R² {r2:.2f} over 5 s" + (f"; {idle:.0%} of its turning happens with no camera input held"
                                                  if isinstance(idle, (int, float)) else "")
                      + "), so a replayed build cannot keep its frames in line with the reference"
                      + (f" (median drift {best['drift_deg_median_10s']:.0f}° within 10 s)"
                         if isinstance(best.get("drift_deg_median_10s"), (int, float)) else "")
                      + f". Windows are judged by the reviewers' mean moment score with pass mark {target:g}/3: "
                        f"the usual {base:g}/3 weighted by the explained share and {FRAMING_LOST_SCORE:g}/3 (right "
                        f"area, framing lost) by the rest."}


def fidelity_policy_for_run(run_dir: Path, base_contract: Mapping[str, Any], base: float) -> dict[str, Any] | None:
    """Scoring of a run's replay-fidelity windows: the contract audit's, else measured now.

    A contract audited without an input trace (a gameplay-video task) is measured at build
    start against the run's public recording; any failure leaves the windows unchanged.
    """
    from bench_builder.replay_compare_tools import recording_sessions

    sessions = recording_sessions(run_dir)
    if not sessions:
        return None
    audited = (base_contract.get("contract_audit") or {}).get("fidelity_policy")
    if isinstance(audited, Mapping) and audited.get("session") == sessions[0].name:
        return dict(audited)
    try:
        return fidelity_policy(camera_attainability(sessions[0]), base)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


# Rows that need exact alignment ------------------------------------------------------------

LONG_SPAN_SECONDS = 30.0
_FRAME_ALIGNMENT = (
    re.compile(r"\bframe[- ](?:by|for)[- ]frame\b|\bpixel[- ](?:exact|perfect|accurate)\b"
               r"|\b(?:identical|exact|same) framing\b", re.I),
    re.compile(r"\b(?:every|each|all)\s+(?:sampled\s+|replay(?:ed)?\s+)?frames?\b[^.;]*?"
               r"\b(?:match(?:es)?|same|identical)\b", re.I),
    re.compile(r"\bcamera (?:facing|pointing|looking) the same way\b|\bsame (?:camera|viewing) (?:direction|angle)\b",
               re.I),
)
_NUMBER = r"(?:\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_EXACT_COUNT = re.compile(rf"\bexactly\b|\ball {_NUMBER}\b|\bnone (?:is|are) (?:skipped|missing|reordered)\b", re.I)


def _row_text(row: Mapping[str, Any]) -> str:
    observations = row.get("expected_observations") or []
    return " ".join([str(row.get("acceptance") or ""), *(str(item) for item in observations if isinstance(item, str))])


def fragile_rows(rows: Sequence[Mapping[str, Any]], contract: Mapping[str, Any],
                 camera_determined: bool | None) -> dict[str, dict[str, Any]]:
    """Rows a replay cannot honestly meet: exact frame alignment, or exact counts over long spans.

    Frame alignment is only reachable when the recorded inputs determine the camera
    (``camera_determined``; None when no input trace was measured). An exact count or a
    complete sequence over 30 s or more fails on one missed or extra trigger anywhere in it.
    """
    from bench_builder.independent_review import requirement_times

    flagged: dict[str, dict[str, Any]] = {}
    for row in rows:
        text = _row_text(row)
        if camera_determined is not True and any(pattern.search(text) for pattern in _FRAME_ALIGNMENT):
            why = ("the recorded inputs do not determine the camera here" if camera_determined is False
                   else "a replay only reaches that when the recorded inputs determine the camera")
            flagged[str(row["id"])] = {
                "kind": "frame_alignment",
                "note": f"Asks for frames that line up with the reference; {why}. Reviewers judge the content at "
                        "the cited moments, not the framing."}
            continue
        times = requirement_times(row, contract)
        span = times[-1] - times[0] if times else 0.0
        if span >= LONG_SPAN_SECONDS and _EXACT_COUNT.search(text):
            flagged[str(row["id"])] = {
                "kind": "exact_count_long_span", "span_seconds": round(span, 1),
                "note": f"Counts or orders every one of a set of events across {span:.0f} s of replay, so one missed "
                        "or extra trigger anywhere fails it; reviewers grade each cited moment."}
    return flagged


# Cited reference frames --------------------------------------------------------------------

def evidence_indexes(contract: Any) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    """The contract's evidence by id and reference instances by instance id."""
    if not isinstance(contract, Mapping):
        return {}, {}
    evidence = {str(item.get("id")): item for item in contract.get("evidence") or [] if isinstance(item, Mapping)}
    instances = {str(item.get("instance_id")): item for item in contract.get("reference_instances") or []
                 if isinstance(item, Mapping)}
    return evidence, instances


def evidence_time(item: Mapping[str, Any] | None) -> float | None:
    value = (item or {}).get("timestamp_seconds")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _spread(times: Sequence[float], limit: int) -> list[float]:
    if len(times) <= limit:
        return list(times)
    return [times[round(index * (len(times) - 1) / (limit - 1))] for index in range(limit)]


def _source_size(evidence: Mapping[str, Mapping[str, Any]]) -> tuple[float, float]:
    boxes = [item.get("source_bbox_xyxy") for item in evidence.values()]
    boxes = [box for box in boxes if isinstance(box, list) and len(box) == 4]
    if not boxes:
        return 0.0, 0.0
    return float(max(box[2] for box in boxes)), float(max(box[3] for box in boxes))


def _where_to_look(row: Mapping[str, Any], times: Sequence[float], evidence: Mapping[str, Mapping[str, Any]],
                   instances: Mapping[str, Mapping[str, Any]], frame_size: tuple[int, int]) -> list[str]:
    """Target instances shown in the row's frames, with their box scaled to the frame a reviewer opens."""
    source_width, source_height = _source_size(evidence)
    hints = []
    for key in row.get("target_instance_ids") or []:
        instance = instances.get(str(key)) or {}
        item = evidence.get(str(instance.get("evidence_ref"))) or {}
        at = evidence_time(item)
        if at is None or not any(abs(at - t) < 0.06 for t in times):
            continue
        label = str(instance.get("type_id") or key) + (f" ({instance['state']})" if instance.get("state") else "")
        box, size, crop = instance.get("bbox_xyxy"), item.get("image_size"), item.get("source_bbox_xyxy")
        if (source_width and isinstance(box, list) and len(box) == 4 and isinstance(size, list) and len(size) == 2
                and isinstance(crop, list) and len(crop) == 4 and size[0] and size[1]):
            sx, sy = (crop[2] - crop[0]) / size[0], (crop[3] - crop[1]) / size[1]
            fx, fy = frame_size[0] / source_width, frame_size[1] / source_height
            x0, y0 = (crop[0] + box[0] * sx) * fx, (crop[1] + box[1] * sy) * fy
            x1, y1 = (crop[0] + box[2] * sx) * fx, (crop[1] + box[3] * sy) * fy
            label += f" near x {x0:.0f}-{x1:.0f}, y {y0:.0f}-{y1:.0f} of the {frame_size[0]}x{frame_size[1]} frame"
        hints.append(f"{at:g} s: {label}")
    return hints[:3]


def frame_name(at: float) -> str:
    return f"frames/ref_{at:06.1f}.jpg"


def _render_reference(video: Path, at: float, output: Path) -> bool:
    """The reference half of a review pair (same decode, size and label), alone."""
    from PIL import Image, ImageDraw, ImageFont

    from bench_builder.independent_review import _PAIR_SIZE
    from bench_builder.replay_fidelity import grab

    frame = grab(video, at, _PAIR_SIZE)
    width, height = _PAIR_SIZE
    image = Image.new("RGB", (width, height + 26), (14, 16, 20))
    image.paste(Image.fromarray(frame) if frame is not None else Image.new("RGB", _PAIR_SIZE, (60, 0, 0)), (0, 26))
    try:
        font = ImageFont.load_default(size=16)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    ImageDraw.Draw(image).text((8, 4), f"REFERENCE  t={at:g}s", fill=(230, 232, 236), font=font)
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, quality=86)
    return frame is not None


def audit_rows(contract: Mapping[str, Any], duration: float) -> list[dict[str, Any]]:
    """Each requirement with the reference frames a reviewer opens for it (``times``, ``frames``).

    These are the frames the completion review pairs for the row (``requirement_times``); a row
    citing none, which completion reviewers judge from their window's samples alone
    (``cites_no_frames``), gets frames spread over the clip.
    """
    from bench_builder.independent_review import _PAIR_SIZE, requirement_times

    evidence, instances = evidence_indexes(contract)
    last = max(0.0, duration - 0.5)
    context = [round(duration * (index + 0.5) / CONTEXT_FRAMES, 1) for index in range(CONTEXT_FRAMES)]
    rows = []
    for row in contract.get("observable_requirements") or []:
        cited = requirement_times(row, contract)
        times = _spread(sorted({round(min(max(0.0, t), last), 1) for t in cited or context}), MAX_FRAMES_PER_ROW)
        rows.append({
            "id": str(row["id"]), "category": row.get("category") or "uncategorized",
            "attribute": row.get("attribute") or row["id"], "acceptance": row.get("acceptance") or "",
            "expected_observations": [item for item in row.get("expected_observations") or [] if isinstance(item, str)],
            "times": times, "frames": [frame_name(t) for t in times],
            "look_at": _where_to_look(row, times, evidence, instances, _PAIR_SIZE),
            "cites_no_frames": not cited,
        })
    return rows


def render_frames(video: Path, rows: Sequence[Mapping[str, Any]], root: Path, *, workers: int = 2,
                  renderer: Callable[[Path, float, Path], bool] = _render_reference) -> list[float]:
    """Render every frame the rows cite once; returns the times that could not be decoded."""
    times = sorted({t for row in rows for t in row["times"]})
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        decoded = list(pool.map(lambda t: renderer(video, t, root / frame_name(t)), times))
    return [t for t, ok in zip(times, decoded) if not ok]


# Observability reviewers -------------------------------------------------------------------

def observability_prompt(rows: Sequence[Mapping[str, Any]]) -> str:
    payload = [{key: row[key] for key in ("id", "category", "attribute", "acceptance", "expected_observations",
                                          "frames") if row.get(key)}
               | ({"where_to_look": row["look_at"]} if row.get("look_at") else {}) for row in rows]
    return (
        "You are auditing the test checklist for a AAA-quality web game built from a recorded game clip, before anything is "
        "built. Later, independent reviewers will grade a build on each requirement below by comparing it with the "
        "reference recording at the times the requirement cites. The reference frames they will have are the "
        "images listed under \"frames\" (REFERENCE t=... in the top bar). Decide, for each requirement, whether "
        "those frames show enough to check it. Black rectangles are privacy masks: whatever they cover is not "
        "visible. Only the Read tool is available: open the listed image paths directly; shell commands are "
        "denied.\n\n"
        "- clear: the frames plainly show what the acceptance text asks for; a reviewer could pass or fail a build "
        "on it.\n"
        "- weak: only partly checkable: small, dark, blurred, brief, partly masked or covered, or shown in only "
        "some of the frames, so part of the acceptance text would be a guess.\n"
        "- not_visible: no frame shows it: hidden, masked, off-screen, too small to read, or known only from "
        "outside sources such as a wiki.\n\n"
        "Judge visibility only, not whether the requirement matters or is easy to build. Where a requirement says "
        "where to look, look there first.\n\n"
        "Reply with only one JSON object, no prose:\n"
        '{"requirements":[{"id":"...","evidence_quality":"clear|weak|not_visible","reason":"..."}]}\n'
        "reason: one line naming what is or is not visible, and in which frame. Every requirement id below must "
        "appear exactly once.\n\n## Requirements\n\n" + json.dumps(payload, ensure_ascii=False, indent=1))


def review_observability(rows: Sequence[Mapping[str, Any]], root: Path, command: Any, *, duration: float,
                         reviewers: int = DEFAULT_REVIEWERS,
                         reviewer_runner: Callable[[Any, Path, str], dict[str, Any]] | None = None,
                         ) -> tuple[dict[str, dict[str, str]], list[str]]:
    """``{id: {evidence_quality, reason}}`` from fresh read-only reviewers, plus reviewer errors.

    Rows are batched per reviewer like the completion review's windows; rows a reviewer
    skips get one more reviewer of their own.
    """
    from bench_builder.independent_review import IndependentReviewError, ReviewPacket, run_reviewer, split_windows

    runner = reviewer_runner or run_reviewer
    replies_dir = root / "replies"
    replies_dir.mkdir(parents=True, exist_ok=True)
    labels: dict[str, dict[str, str]] = {}
    errors: list[str] = []

    def review(batch: Sequence[Mapping[str, Any]], name: str) -> None:
        try:
            reply = runner(command, root, observability_prompt(batch))
        except IndependentReviewError as exc:
            errors.append(f"{name}: {exc}"[:400])
            return
        (replies_dir / f"{name}.json").write_text(json.dumps(reply, indent=1, ensure_ascii=False) + "\n",
                                                  encoding="utf-8")
        wanted = {row["id"] for row in batch}
        for item in reply.get("requirements") or []:
            if not isinstance(item, Mapping):
                continue
            key, quality = str(item.get("id")), str(item.get("evidence_quality", "")).strip().lower()
            if key in wanted and quality in EVIDENCE_QUALITIES:
                labels[key] = {"evidence_quality": quality, "reason": " ".join(str(item.get("reason", "")).split())[:300]}

    packet = ReviewPacket(root, duration, (), tuple(dict(row) for row in rows))
    batches = [list(batch) for _start, _end, batch in split_windows(packet, reviewers) if batch]
    with ThreadPoolExecutor(max_workers=max(1, len(batches))) as pool:
        list(pool.map(lambda item: review(item[1], f"reviewer-{item[0] + 1:02d}"), enumerate(batches)))
    missing = [row for row in rows if row["id"] not in labels]
    if missing:
        review(missing, "reviewer-retry")
    return labels, errors


def documented_labels(contract: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Labels for requirements a Wiki article supports and no reference frame shows.

    No reviewer is asked about them: the recording cannot show them, so a frame review can only fail
    them. They stay in the contract for the Builder, outside the frame gate, and the note says what
    does test them: their rule probes, whose pass share is part of the play score."""
    from bench_builder.rule_probes import documented_only

    probes: dict[str, list[str]] = {}
    for probe in contract.get("rule_probes") or []:
        if isinstance(probe, Mapping) and probe.get("id"):
            probes.setdefault(str(probe.get("requirement_id")), []).append(str(probe["id"]))
    labels = {}
    for row in documented_only(contract):
        tested = probes.get(str(row.get("id")))
        labels[str(row.get("id"))] = {
            "evidence_quality": "not_visible",
            "reason": "documented by the Wiki only; the recording never shows it",
            "note": ("Documented rule the recording never plays: frame reviewers do not grade it. Rule "
                     f"probe{'s' if len(tested) > 1 else ''} {', '.join(f'`{key}`' for key in tested)} "
                     + ("test it by script and count" if len(tested) > 1 else "tests it by script and counts")
                     + " in the play score. "
                     "Builders: implement it and keep the probed `window.__gameState` paths current."
                     if tested else
                     "Documented by the Wiki only and without a rule probe: informational for builders, "
                     "outside the completion gate."),
        }
    return labels


# Contract annotations ----------------------------------------------------------------------

def strip_audit(contract: Mapping[str, Any]) -> dict[str, Any]:
    """The contract as the Video Agent wrote it: every audit annotation removed."""
    clean = json.loads(json.dumps(contract))
    clean.pop("contract_audit", None)
    for row in clean.get("observable_requirements") or []:
        if isinstance(row, dict):
            for key in ROW_FIELDS:
                row.pop(key, None)
    return clean


def content_digest(contract: Mapping[str, Any]) -> str:
    clean = strip_audit(contract)
    return hashlib.sha256(json.dumps(clean, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def annotate(contract: Mapping[str, Any], labels: Mapping[str, Mapping[str, str]],
             fragile: Mapping[str, Mapping[str, Any]], audit: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of ``contract`` with the audit's row annotations and its summary block."""
    annotated = strip_audit(contract)
    for row in annotated.get("observable_requirements") or []:
        label = labels.get(str(row.get("id")))
        if label:
            quality, reason = label["evidence_quality"], label["reason"]
            row["evidence_quality"] = quality
            row["evidence_quality_reason"] = reason
            reason = reason.rstrip(". ")
            if quality == "not_visible":
                row["informational"] = True
                row["evidence_note"] = label.get("note") or (
                    "Informational only, outside the completion gate: the cited reference frames "
                    f"do not show this ({reason}).")
            elif quality == "weak":
                row["evidence_note"] = (f"Weak reference evidence ({reason}). Builders: match what the cited frames "
                                        "show. Reviewers: grade only what they show.")
        if str(row.get("id")) in fragile:
            row["attainability_note"] = fragile[str(row["id"])]["note"]
    annotated["contract_audit"] = dict(audit)
    return annotated



# Audit -------------------------------------------------------------------------------------

class ContractAuditCancelled(RuntimeError):
    """The Video Agent job was cancelled while its contract was being audited."""


def _status_of(labels: Mapping[str, Any], rows: Sequence[Any], reviewed: bool) -> str:
    if not reviewed:
        return "checks_only"
    return "done" if len(labels) == len(rows) else "partial"


def audit_contract(contract: Mapping[str, Any], *, video: Path, duration: float, output: Path,
                   session: Path | None = None, command: Any = None, reviewers: int = DEFAULT_REVIEWERS,
                   reviewer_runner: Callable[[Any, Path, str], dict[str, Any]] | None = None,
                   renderer: Callable[[Path, float, Path], bool] | None = None,
                   attainability: Mapping[str, Any] | None = None, base_fidelity: float | None = None,
                   skipped_reason: str = "", wiki_coverage: Mapping[str, Any] | None = None,
                   progress: Callable[[str], None] = lambda message: None,
                   cancelled: Callable[[], bool] = lambda: False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Annotated copy of ``contract`` and the full report (also written to ``output/report.json``).

    ``command`` (a ReviewerCommand) runs the observability reviewers; without one only the
    deterministic checks run. ``session`` (a recording with an input trace) adds the camera
    attainability measurement unless ``attainability`` is given. ``wiki_coverage`` (the systems-table
    report of a job with Wiki research, ``bench_builder.wiki_systems``) is recorded in the audit.
    """
    from bench_builder.independent_review import DEFAULT_MIN_FIDELITY, write_review_status

    base = DEFAULT_MIN_FIDELITY if base_fidelity is None else base_fidelity
    output.mkdir(parents=True, exist_ok=True)

    def step(state: str, message: str) -> None:
        if cancelled():
            raise ContractAuditCancelled("the Video Agent job was cancelled during the contract audit")
        write_review_status(output, state, message)
        progress(message)

    clean = strip_audit(contract)
    rows = audit_rows(clean, duration)
    # Wiki-only rows with no frame to look at are labelled without a reviewer, in every audit mode.
    frameless = {row["id"] for row in rows if row["cites_no_frames"]}
    documented = {key: label for key, label in documented_labels(clean).items() if key in frameless}
    shown = [row for row in rows if row["id"] not in documented]
    labels: dict[str, dict[str, str]] = {}
    errors: list[str] = []
    undecodable: list[float] = []
    if command is not None:
        frames = len({t for row in shown for t in row["times"]})
        step("rendering", f"Contract audit: rendering {frames} reference frames for {len(shown)} requirements")
        undecodable = render_frames(video, shown, output, renderer=renderer or _render_reference)
        step("reviewing", f"Contract audit: reviewers check whether the cited frames show each of {len(shown)} "
                          "requirements")
        labels, errors = review_observability(shown, output, command, duration=duration, reviewers=reviewers,
                                              reviewer_runner=reviewer_runner)
    labels.update(documented)
    if attainability is None:
        if session is None:
            attainability = {"status": "no_input_trace",
                             "reason": "No recording with an input trace is bound to this contract yet; the camera "
                                       "is measured against the run's recording when a build starts."}
        else:
            step("measuring", "Contract audit: measuring how much of the camera the recorded inputs explain")
            try:
                attainability = camera_attainability(session)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                attainability = {"status": "error", "session": session.name, "error": f"{type(exc).__name__}: {exc}"[:300]}
    policy = fidelity_policy(attainability, base)
    measured = attainability.get("status") == "measured"
    fragile = fragile_rows(clean.get("observable_requirements") or [], clean,
                           bool(attainability.get("camera_determined")) if measured else None)
    order = [row["id"] for row in rows]
    by_quality = {quality: [key for key in order if labels.get(key, {}).get("evidence_quality") == quality]
                  for quality in EVIDENCE_QUALITIES}
    observability: dict[str, Any] = {
        "status": "skipped" if command is None else "reviewed" if len(labels) == len(rows) else "partial",
        "counts": {**{quality: len(ids) for quality, ids in by_quality.items()}, "unreviewed": len(rows) - len(labels)},
        "not_visible": by_quality["not_visible"], "weak": by_quality["weak"],
        "cites_no_frames": [row["id"] for row in rows if row["cites_no_frames"]],
        **({"documented_only": [key for key in order if key in documented]} if documented else {}),
    }
    if command is not None:
        observability["reviewer"] = {"agent": getattr(command, "agent", None), "model": getattr(command, "model", None),
                                     "reviewers": reviewers}
    if errors:
        observability["errors"] = errors
    if command is None and skipped_reason:
        observability["skipped_reason"] = skipped_reason
    audit = {
        "schema": SCHEMA, "created_at": _now(), "content_sha256": content_digest(clean),
        "status": _status_of(labels, rows, command is not None),
        **({"wiki_coverage": {key: value for key, value in wiki_coverage.items() if key != "open_rows"}}
           if wiki_coverage else {}),
        "observability": observability, "attainability": attainability, "fidelity_policy": policy,
        "fragile_rows": [{"id": key, **value} for key, value in fragile.items()],
        "excluded_from_gate": by_quality["not_visible"],
        "report": f"{AUDIT_DIR}/report.json",
    }
    annotated = annotate(clean, labels, fragile, audit)
    report = {**audit, "video": video.name, "duration_seconds": duration, "undecodable_frames": undecodable,
              "rows": [{"id": row["id"], "times": row["times"], "frames": row["frames"],
                        "cites_no_frames": row["cites_no_frames"], **({"where_to_look": row["look_at"]} if row["look_at"] else {}),
                        **labels.get(row["id"], {}), **({"fragile": fragile[row["id"]]["kind"]} if row["id"] in fragile else {})}
                       for row in rows]}
    (output / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    write_review_status(output, "done", summary_line(audit))
    return annotated, report


def summary_line(audit: Mapping[str, Any]) -> str:
    counts = (audit.get("observability") or {}).get("counts") or {}
    parts = []
    if (audit.get("observability") or {}).get("status") != "skipped":
        parts.append(f"{counts.get('clear', 0)} clear, {counts.get('weak', 0)} weak, "
                     f"{counts.get('not_visible', 0)} not visible"
                     + (f", {counts['unreviewed']} unreviewed" if counts.get("unreviewed") else ""))
    policy = audit.get("fidelity_policy") or {}
    if policy:
        parts.append(f"replay fidelity pass mark {policy['fidelity_target']:g}/3 "
                     f"(inputs explain R² {policy['camera_explained_r2']:.2f} of the camera)")
    fragile = len(audit.get("fragile_rows") or [])
    if fragile:
        parts.append(f"{fragile} {'row needs' if fragile == 1 else 'rows need'} exact alignment or counts")
    if audit.get("wiki_coverage"):
        from bench_builder.wiki_systems import summary

        parts.append(summary(audit["wiki_coverage"]))
    return "Contract audit: " + ("; ".join(parts) if parts else "no findings")


# Video Agent finalization ------------------------------------------------------------------

def audit_mode() -> str:
    """``on`` (reviewers and checks), ``checks`` (no reviewers) or ``off``, from GBB_CONTRACT_AUDIT."""
    value = str(os.environ.get(ENABLE_ENV) or "on").strip().casefold()
    return value if value in {"on", "checks", "off"} else "on"


def reviewer_command(job: Any) -> Any:
    """Use the selected video agent and model for the read-only contract audit."""
    from bench_builder.harness_plugins.acpx import _resolve_acpx_command
    from bench_builder.independent_review import ReviewerCommand

    acpx = _resolve_acpx_command()
    if acpx is None:
        return None
    config = getattr(job, "harness_config", None) or {}
    if config.get("plugin_id") == "codex_goals":
        agent = "codex"
    elif config.get("plugin_id") == "acpx":
        agent = (config.get("options") or {}).get("agent") or "codex"
    else:
        return None
    return ReviewerCommand(acpx=acpx, agent=agent, model=getattr(job, "model", None) or None,
                           subscription_only=(config.get("options") or {}).get("subscription_only") == "on")


def _package_video(package: Path) -> tuple[Path, float]:
    manifest = json.loads((package / "input-manifest.json").read_text(encoding="utf-8"))
    video = (manifest.get("input_videos") or [None])[0]
    if not isinstance(video, Mapping) or not video.get("path"):
        raise ValueError("the Video Agent package lists no input video")
    return package / str(video["path"]), float(video.get("duration_seconds") or 0.0)


def task_session(task_dir: Path) -> Path | None:
    """The task's first recording with an input trace and a video (recordings tasks), if any."""
    root = task_dir / "recordings"
    if not root.is_dir():
        return None
    return next((path for path in sorted(root.iterdir())
                 if (path / "input.jsonl").is_file() and (path / "session_metadata.json").is_file()
                 and _has_session_video(path)), None)


def _has_session_video(session: Path) -> bool:
    """Whether the session has a video where the importer finds one (``video.filename``, else recording.*)."""
    from bench_builder.recording_media import session_video

    try:
        session_video(session)
    except (OSError, ValueError):
        return False
    return True


def audit_video_agent_job(job: Any, *, mode: str | None = None, command: Any = None,
                          reviewer_runner: Callable[[Any, Path, str], dict[str, Any]] | None = None,
                          renderer: Callable[[Path, float, Path], bool] | None = None,
                          progress: Callable[[str], None] = lambda message: None,
                          cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any] | None:
    """Audit a finished Video Agent contract in place, before Builder can be started on it.

    The annotated ``game_design.json`` replaces the Video Agent's; frames, reviewer replies and
    the report go to ``<package>/contract-audit/``, outside the Builder handoff. An unchanged
    contract that was already audited is not audited again.
    """
    from bench_builder import wiki_systems

    mode = mode or audit_mode()
    if mode == "off":
        return None
    package = Path(job.input_package)
    contract_path = Path(job.analysis_dir) / "game_design.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8-sig"))
    previous = contract.get("contract_audit") or {}
    if previous.get("content_sha256") == content_digest(contract) and (
            previous.get("status") == "done" or (mode == "checks" and previous.get("status") == "checks_only")):
        return previous
    video, duration = _package_video(package)
    skipped = ""
    if mode == "on" and command is None:
        command = reviewer_command(job)
        skipped = "" if command is not None else "acpx is unavailable; install Node.js or set GBB_ACPX_BINARY"
    annotated, _ = audit_contract(
        contract, video=video, duration=duration, output=package / AUDIT_DIR, session=task_session(package.parent),
        command=command if mode == "on" else None, reviewer_runner=reviewer_runner, renderer=renderer,
        skipped_reason=skipped or ("reviewers skipped (GBB_CONTRACT_AUDIT=checks)" if mode == "checks" else ""),
        wiki_coverage=wiki_systems.package_coverage(package, contract),
        progress=progress, cancelled=cancelled)
    temporary = contract_path.with_name(f".{contract_path.name}.audit.tmp")
    temporary.write_text(json.dumps(annotated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(contract_path)
    return annotated["contract_audit"]


# Summaries for the task API and pages ------------------------------------------------------

def contract_audit_summary(contract: Mapping[str, Any] | None, status: Mapping[str, Any] | None = None,
                           run_policy: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Compact view of a contract's audit; ``run_policy`` is how a build's windows are actually scored."""
    audit = (contract or {}).get("contract_audit")
    audit = audit if isinstance(audit, Mapping) else {}
    if not audit and not status and not run_policy:
        return None
    observability = audit.get("observability") or {}
    policy = run_policy or audit.get("fidelity_policy") or {}
    return {
        "state": str((status or {}).get("state") or audit.get("status") or "unaudited"),
        "message": str((status or {}).get("message") or (summary_line(audit) if audit else "")),
        "createdAt": audit.get("created_at"),
        "reviewed": observability.get("status") in ("reviewed", "partial"),
        "counts": observability.get("counts"),
        "notVisible": list(observability.get("not_visible") or [])[:30],
        "weak": len(observability.get("weak") or []),
        "citesNoFrames": len(observability.get("cites_no_frames") or []),
        "fragile": [{"id": item.get("id"), "kind": item.get("kind")} for item in audit.get("fragile_rows") or []][:30],
        "excludedFromGate": len(audit.get("excluded_from_gate") or []),
        "attainability": (audit.get("attainability") or {}).get("status"),
        "fidelity": {"target": policy.get("fidelity_target"), "explainedR2": policy.get("camera_explained_r2"),
                     "reason": policy.get("reason", "")} if policy else None,
    }


def video_agent_audit_summary(package: Path, analysis_dir: Path) -> dict[str, Any] | None:
    """The audit of a Video Agent package: live status while it runs, then the contract's record."""
    try:
        status = json.loads((package / AUDIT_DIR / STATUS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = None
    try:
        contract = json.loads((analysis_dir / "game_design.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        contract = None
    if not isinstance(status, Mapping) or status.get("state") == "done":
        status = None  # once finished, the contract's record is the final word
    return contract_audit_summary(contract if isinstance(contract, Mapping) else None, status)


def run_contract_audit_summary(run_dir: Path) -> dict[str, Any] | None:
    """The audit of the contract a build runs against, and how its replay-fidelity windows are scored."""
    from bench_builder.independent_review import _base_contract

    base = _base_contract(run_dir)
    try:
        contract = json.loads(base.read_text(encoding="utf-8-sig")) if base else None
    except (OSError, ValueError):
        return None
    return contract_audit_summary(contract if isinstance(contract, Mapping) else None, None,
                                  run_fidelity_policy(run_dir))


def run_fidelity_policy(run_dir: Path) -> dict[str, Any] | None:
    """The scoring policy a run's replay-fidelity windows were created with, if any."""
    from bench_builder.independent_review import HARNESS_REVISION_ID

    try:
        additions = json.loads((run_dir / "requirement_additions.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    revisions = additions.get("revisions") if isinstance(additions, Mapping) else None
    revision = next((item for item in revisions or []
                     if isinstance(item, Mapping) and item.get("id") == HARNESS_REVISION_ID), {})
    policy = revision.get("fidelity_policy")
    return dict(policy) if isinstance(policy, Mapping) and "fidelity_target" in policy else None
