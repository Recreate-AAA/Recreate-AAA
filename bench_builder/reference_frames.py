"""Export a public frame sequence from a curator reference recording.

A single final screenshot is not enough to recreate a game: the agent needs to
see the whole session, including which inputs produced which state.  This module
turns one recording into an ordered, deterministic PNG sequence with the input
context drawn on top, using the FFmpeg binary bundled with ``imageio-ffmpeg`` so
no host PATH dependency is introduced.

The bucketing and overlay behaviour follows GameGym's footage exporter; the
frame budget, the fixed output size, and the ordered digest are new because the
sequence becomes part of a published benchmark input.
"""

from __future__ import annotations

import json
import math
import statistics
import subprocess
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from bench_builder.util.digest import json_digest, sha256_file
from bench_builder.util.text import iter_text_lines


FRAME_SEQUENCE_SCHEMA = "program-bench.reference-frame-sequence.v1"
DEFAULT_INTERVAL_SECONDS = 0.2
# GameGym captures one screenshot every 0.2 seconds for a 1-5 minute take.
# Extraction happens after recording, so this does not compete with live play.
DEFAULT_MAX_FRAMES = 1800
DEFAULT_WIDTH = 640
DEFAULT_HEIGHT = 360
DEFAULT_TRIM_START_SECONDS = 0.5
DEFAULT_TRIM_END_SECONDS = 0.5
DESIGN_STILL_NAME = "design-still.png"
DEFAULT_STILL_WIDTH = 1280
DEFAULT_STILL_HEIGHT = 720
# The selection thumbnail matches the evaluator's own 160x90 downsample so the
# frame chosen here is judged on the same evidence the metrics later use.
_SELECTION_WIDTH = 160
_SELECTION_HEIGHT = 90
_OVERLAY_WINDOW_BEFORE = 0.5
_OVERLAY_WINDOW_AFTER = 0.5
_MAX_KEYBOARD_LINES = 12
_KEY_ALIASES = {
    " ": "Space",
    "ArrowUp": "Up",
    "ArrowDown": "Down",
    "ArrowLeft": "Left",
    "ArrowRight": "Right",
    "Control": "Ctrl",
    "Escape": "Esc",
}


class ReferenceFrameError(RuntimeError):
    """Raised when a public frame sequence cannot be exported deterministically."""


@dataclass(frozen=True)
class ReferenceFrame:
    """One exported frame with its ordered identity and input context."""

    index: int
    name: str
    timestamp_seconds: float
    sha256: str
    size_bytes: int
    held_keys: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "timestamp_seconds": round(self.timestamp_seconds, 6),
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "held_keys": list(self.held_keys),
        }


@dataclass(frozen=True)
class DesignStill:
    """The single frame published as the design target, taken from play.

    This still is not a convenience thumbnail: it is the visual-goal scoring
    target and the source image the anti-cheat probes repaint.  It is exported
    without the input overlay because that overlay is our annotation, not part of
    the game being recreated.
    """

    index: int
    name: str
    timestamp_seconds: float
    sha256: str
    size_bytes: int
    width: int
    height: int
    motion: float
    held_keys: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "timestamp_seconds": round(self.timestamp_seconds, 6),
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "width": self.width,
            "height": self.height,
            "motion": round(self.motion, 6),
            "held_keys": list(self.held_keys),
        }


@dataclass(frozen=True)
class ReferenceFrameSequence:
    """A complete, digest-bound frame sequence ready for curator approval."""

    session_id: str
    output_dir: Path
    interval_seconds: float
    duration_seconds: float
    width: int
    height: int
    overlay_inputs: bool
    frames: tuple[ReferenceFrame, ...]
    sequence_sha256: str
    design_still: DesignStill | None = None

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def total_bytes(self) -> int:
        return sum(frame.size_bytes for frame in self.frames)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": FRAME_SEQUENCE_SCHEMA,
            "session_id": self.session_id,
            "interval_seconds": round(self.interval_seconds, 6),
            "duration_seconds": round(self.duration_seconds, 6),
            "width": self.width,
            "height": self.height,
            "overlay_inputs": self.overlay_inputs,
            "frame_count": self.frame_count,
            "total_bytes": self.total_bytes,
            "sequence_sha256": self.sequence_sha256,
            "design_still": (
                self.design_still.to_dict() if self.design_still is not None else None
            ),
            "frames": [frame.to_dict() for frame in self.frames],
        }


def sequence_sha256(
    session_id: str,
    frames: Sequence[ReferenceFrame],
    design_still: DesignStill | None = None,
) -> str:
    """Bind the ordered frame identities so a reordered sequence cannot pass.

    The design still is bound alongside them because it is a graded target: a
    swapped still would change what the candidate is scored against.
    """

    return json_digest(
        {
            "schema": FRAME_SEQUENCE_SCHEMA,
            "session_id": session_id,
            "design_still": (
                {
                    "index": design_still.index,
                    "name": design_still.name,
                    "sha256": design_still.sha256,
                }
                if design_still is not None
                else None
            ),
            "frames": [
                {"index": frame.index, "name": frame.name, "sha256": frame.sha256}
                for frame in frames
            ],
        }
    )


def _selection_thumbnail(path: Path) -> bytes:
    from PIL import Image

    with Image.open(path) as image:
        return (
            image.convert("RGB")
            .resize((_SELECTION_WIDTH, _SELECTION_HEIGHT), Image.Resampling.BILINEAR)
            .tobytes()
        )


def _thumbnail_distance(left: bytes, right: bytes) -> float:
    import numpy as np

    if len(left) != len(right):
        relation = "shorter" if len(right) < len(left) else "longer"
        raise ValueError(f"zip() argument 2 is {relation} than argument 1")
    difference = np.frombuffer(left, dtype=np.uint8).astype(np.int16)
    difference -= np.frombuffer(right, dtype=np.uint8)
    squared = int(np.square(difference, dtype=np.int32).sum(dtype=np.int64))
    return (squared / len(left)) ** 0.5


def frame_motion(thumbnails: Sequence[bytes]) -> tuple[float, ...]:
    """Score each frame by how much the picture moves around it."""

    count = len(thumbnails)
    if count < 2:
        return (0.0,) * count
    adjacent = tuple(
        _thumbnail_distance(thumbnails[index - 1], thumbnails[index])
        for index in range(1, count)
    )
    return (adjacent[0], *(max(left, right) for left, right in zip(adjacent, adjacent[1:])), adjacent[-1])


def select_design_still_index(
    thumbnails: Sequence[bytes], *, motion: Sequence[float] | None = None
) -> int:
    """Pick the frame that represents play, not whatever outlived the session.

    A plain medoid is the wrong rule: menus and loading screens are held the
    longest, so "most typical frame" resolves to "most static frame".  On the
    obstacle-course recording that picked the title card, and taking the last
    frame instead picked the post-game menu, whose motion score was 0.41 against
    20-200 across the play segment.  So gate on motion first and only then look
    for a representative frame inside the moving part.  Representative here means
    closest to the mean of that part, which costs O(n) instead of a true medoid's
    O(n^2) and agrees with it whenever one segment dominates.
    """

    if not thumbnails:
        raise ReferenceFrameError("cannot select a design still from an empty sequence")
    if len(thumbnails) == 1:
        return 0
    import numpy as np

    motion = frame_motion(thumbnails) if motion is None else motion
    threshold = statistics.median(motion)
    moving = [index for index, value in enumerate(motion) if value > threshold]
    if not moving:
        moving = list(range(len(thumbnails)))
    totals = np.frombuffer(thumbnails[moving[0]], dtype=np.uint8).astype(np.uint64)
    for index in moving[1:]:
        totals += np.frombuffer(thumbnails[index], dtype=np.uint8)
    mean = (totals // len(moving)).astype(np.uint8).tobytes()
    return min(
        moving, key=lambda index: (_thumbnail_distance(thumbnails[index], mean), index)
    )


def _key_label(event: Mapping[str, Any]) -> str:
    key = str(event.get("key") or event.get("code") or "?")
    return _KEY_ALIASES.get(key, key.upper() if len(key) == 1 else key)


def load_input_events(path: Path) -> tuple[dict[str, Any], ...]:
    """Read a judge-compatible input trajectory in video time order."""

    if not path.is_file():
        return ()
    events: list[dict[str, Any]] = []
    for number, line in enumerate(iter_text_lines(path), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReferenceFrameError(f"invalid input event at line {number}") from exc
        if not isinstance(event, Mapping) or event.get("time_ns") is None:
            continue
        record = dict(event)
        record["video_time_seconds"] = int(event["time_ns"]) / 1_000_000_000
        events.append(record)
    events.sort(key=lambda item: (float(item["video_time_seconds"]), int(item.get("seq", 0))))
    return tuple(events)


def _held_keys(events: Sequence[Mapping[str, Any]], target: float) -> tuple[str, ...]:
    held: "OrderedDict[str, None]" = OrderedDict()
    for event in events:
        if event.get("event") not in {"key_press", "key_release"}:
            continue
        if float(event["video_time_seconds"]) > target:
            break
        if event.get("event") == "key_press":
            held[_key_label(event)] = None
        else:
            held.pop(_key_label(event), None)
    return tuple(held)


def _keyboard_context(
    events: Sequence[Mapping[str, Any]],
    target: float,
    before: float,
    after: float,
) -> list[str]:
    start = target - before
    end = target + after
    held: "OrderedDict[str, None]" = OrderedDict()
    changes: list[tuple[float, str]] = []
    initial = "--none--"
    for event in events:
        if event.get("event") not in {"key_press", "key_release"}:
            continue
        event_time = float(event["video_time_seconds"])
        label = _key_label(event)
        if event_time < start:
            if event.get("event") == "key_press":
                held[label] = None
            else:
                held.pop(label, None)
            continue
        if event_time > end:
            break
        if not changes:
            initial = ", ".join(held) or "--none--"
        if event.get("event") == "key_press":
            held[label] = None
        else:
            held.pop(label, None)
        changes.append((event_time - target, ", ".join(held) or "--none--"))
    if not changes:
        initial = ", ".join(held) or "--none--"
    lines = [f"{-before:+6.2f}  {initial}"]
    lines.extend(f"{offset:+6.2f}  {state}" for offset, state in changes)
    return lines[:_MAX_KEYBOARD_LINES]


def _event_position(
    event: Mapping[str, Any],
    *,
    width: int,
    height: int,
    metadata: Mapping[str, Any],
) -> tuple[float, float] | None:
    if event.get("normalized_x") is not None and event.get("normalized_y") is not None:
        return float(event["normalized_x"]) * width, float(event["normalized_y"]) * height
    canvas = metadata.get("canvas") if isinstance(metadata.get("canvas"), Mapping) else {}
    viewport = metadata.get("viewport") if isinstance(metadata.get("viewport"), Mapping) else {}
    css_width = float(canvas.get("css_width") or viewport.get("width") or width)
    css_height = float(canvas.get("css_height") or viewport.get("height") or height)
    if event.get("canvas_x") is not None and event.get("canvas_y") is not None:
        page_x = float(canvas.get("css_x", 0.0)) + float(event["canvas_x"])
        page_y = float(canvas.get("css_y", 0.0)) + float(event["canvas_y"])
        viewport_width = float(viewport.get("width") or width)
        viewport_height = float(viewport.get("height") or height)
        return page_x / viewport_width * width, page_y / viewport_height * height
    if event.get("x") is not None and event.get("y") is not None:
        return float(event["x"]) / css_width * width, float(event["y"]) / css_height * height
    return None


def _alpha(delta: float, before: float, after: float) -> int:
    extent = max(before if delta < 0 else after, 1e-6)
    return round(140 + 110 * (1.0 - min(abs(delta) / extent, 1.0)))


def _font(size: int) -> Any:
    from PIL import ImageFont

    for candidate in (
        "C:/Windows/Fonts/consola.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
    ):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_overlay(
    frame: Any,
    events: Sequence[Mapping[str, Any]],
    metadata: Mapping[str, Any],
    target: float,
    before: float,
    after: float,
) -> Any:
    from PIL import Image, ImageDraw

    result = frame.convert("RGBA")
    overlay = Image.new("RGBA", result.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    previous: tuple[float, float] | None = None
    for event in events:
        if event.get("event") not in {"mouse_move", "mouse_press", "mouse_release", "wheel"}:
            continue
        event_time = float(event["video_time_seconds"])
        if not target - before <= event_time <= target + after:
            continue
        position = _event_position(
            event, width=result.width, height=result.height, metadata=metadata
        )
        if position is None:
            continue
        x, y = position
        opacity = _alpha(event_time - target, before, after)
        if previous is not None:
            draw.line((previous[0], previous[1], x, y), fill=(55, 135, 255, opacity), width=3)
        kind = event.get("event")
        if kind == "mouse_move":
            draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(55, 135, 255, opacity))
        elif kind == "mouse_press":
            draw.ellipse((x - 14, y - 14, x + 14, y + 14), outline=(255, 55, 55, opacity), width=4)
        elif kind == "mouse_release":
            draw.ellipse((x - 9, y - 9, x + 9, y + 9), outline=(255, 215, 0, opacity), width=3)
        else:
            draw.line((x, y - 12, x, y + 12), fill=(80, 255, 170, opacity), width=4)
        previous = (x, y)
    result = Image.alpha_composite(result, overlay)
    lines = _keyboard_context(events, target, before, after)
    if lines:
        keyboard = Image.new("RGBA", result.size, (0, 0, 0, 0))
        keyboard_draw = ImageDraw.Draw(keyboard, "RGBA")
        font = _font(max(10, round(result.height / 30)))
        boxes = [keyboard_draw.textbbox((0, 0), line, font=font) for line in lines]
        width = max(box[2] - box[0] for box in boxes) + 24
        line_height = max(box[3] - box[1] for box in boxes) + 4
        height = line_height * len(lines) + 16
        keyboard_draw.rounded_rectangle(
            (10, 10, 10 + width, 10 + height), radius=6, fill=(0, 0, 0, 135)
        )
        for index, line in enumerate(lines):
            keyboard_draw.text(
                (22, 18 + index * line_height), line, font=font, fill=(245, 245, 245, 255)
            )
        result = Image.alpha_composite(result, keyboard)
    return result.convert("RGB")


def plan_frame_timestamps(
    duration_seconds: float,
    *,
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    max_frames: int = DEFAULT_MAX_FRAMES,
    trim_start_seconds: float = DEFAULT_TRIM_START_SECONDS,
    trim_end_seconds: float = DEFAULT_TRIM_END_SECONDS,
) -> tuple[float, tuple[float, ...]]:
    """Spread at most ``max_frames`` samples across the whole trimmed recording.

    Short recordings keep the requested interval; long ones are bucketed so the
    sequence still covers the session end to end instead of stopping early.
    """

    if interval_seconds <= 0 or not 1 <= max_frames <= 1800:
        raise ReferenceFrameError("frame interval and budget are outside safe bounds")
    span = duration_seconds - trim_start_seconds - trim_end_seconds
    if not math.isfinite(span) or span <= 0:
        raise ReferenceFrameError("recording is too short for a public frame sequence")
    planned = max(1, min(max_frames, int(math.floor(span / interval_seconds))))
    covered = planned * interval_seconds
    effective = interval_seconds if abs(covered - span) < 1e-9 else span / planned
    timestamps = tuple(
        trim_start_seconds + (index + 0.5) * effective for index in range(planned)
    )
    return effective, timestamps


def _extract_frame(
    ffmpeg: str,
    video: Path,
    destination: Path,
    timestamp: float,
    *,
    width: int,
    height: int,
) -> None:
    completed = subprocess.run(
        (
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{timestamp:.6f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            (
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"
            ),
            "-map_metadata",
            "-1",
            "-y",
            str(destination),
        ),
        capture_output=True,
        timeout=120,
        check=False,
    )
    if completed.returncode != 0 or not destination.is_file():
        raise ReferenceFrameError("FFmpeg could not extract a reference frame")


def export_reference_frame_sequence(
    *,
    session_id: str,
    video_path: Path,
    trajectory_path: Path | None,
    metadata_path: Path | None,
    output_dir: Path,
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    max_frames: int = DEFAULT_MAX_FRAMES,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    overlay_inputs: bool = True,
    trim_start_seconds: float = DEFAULT_TRIM_START_SECONDS,
    trim_end_seconds: float = DEFAULT_TRIM_END_SECONDS,
    still_width: int = DEFAULT_STILL_WIDTH,
    still_height: int = DEFAULT_STILL_HEIGHT,
) -> ReferenceFrameSequence:
    """Export ``frame-NNNN.png`` for one recording and bind the ordered digest."""

    import imageio_ffmpeg

    if not 64 <= width <= 1920 or not 64 <= height <= 1080:
        raise ReferenceFrameError("frame size is outside safe bounds")
    if not 64 <= still_width <= 1920 or not 64 <= still_height <= 1080:
        raise ReferenceFrameError("design still size is outside safe bounds")
    if video_path.is_symlink() or not video_path.is_file():
        raise ReferenceFrameError("reference recording video is missing or linked")
    events = load_input_events(trajectory_path) if trajectory_path is not None else ()
    metadata: Mapping[str, Any] = {}
    if metadata_path is not None and metadata_path.is_file():
        try:
            loaded = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReferenceFrameError("reference recording metadata is unreadable") from exc
        if isinstance(loaded, Mapping):
            metadata = loaded
    _frames, seconds = imageio_ffmpeg.count_frames_and_secs(str(video_path))
    duration = float(seconds)
    effective, timestamps = plan_frame_timestamps(
        duration,
        interval_seconds=interval_seconds,
        max_frames=max_frames,
        trim_start_seconds=trim_start_seconds,
        trim_end_seconds=trim_end_seconds,
    )
    if output_dir.exists():
        for stale in sorted(output_dir.glob("*.png")):
            stale.unlink()
        (output_dir / "frame-manifest.json").unlink(missing_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    from PIL import Image

    frames: list[ReferenceFrame] = []
    for index, timestamp in enumerate(timestamps):
        name = f"frame-{index:04d}.png"
        target = output_dir / name
        raw = output_dir / f".raw-{index:04d}.png"
        try:
            _extract_frame(ffmpeg, video_path, raw, timestamp, width=width, height=height)
            if overlay_inputs and events:
                with Image.open(raw) as image:
                    rendered = _draw_overlay(
                        image,
                        events,
                        metadata,
                        timestamp,
                        _OVERLAY_WINDOW_BEFORE,
                        _OVERLAY_WINDOW_AFTER,
                    )
                rendered.save(target, format="PNG", optimize=False, compress_level=9)
            else:
                with Image.open(raw) as image:
                    image.convert("RGB").save(
                        target, format="PNG", optimize=False, compress_level=9
                    )
        finally:
            raw.unlink(missing_ok=True)
        frames.append(
            ReferenceFrame(
                index=index,
                name=name,
                timestamp_seconds=timestamp,
                sha256=sha256_file(target),
                size_bytes=target.stat().st_size,
                held_keys=_held_keys(events, timestamp),
            )
        )
    thumbnails = [_selection_thumbnail(output_dir / frame.name) for frame in frames]
    motion = frame_motion(thumbnails)
    chosen = select_design_still_index(thumbnails, motion=motion)
    del thumbnails
    still_path = output_dir / DESIGN_STILL_NAME
    raw_still = output_dir / ".raw-design-still.png"
    try:
        _extract_frame(
            ffmpeg,
            video_path,
            raw_still,
            frames[chosen].timestamp_seconds,
            width=still_width,
            height=still_height,
        )
        with Image.open(raw_still) as image:
            image.convert("RGB").save(
                still_path, format="PNG", optimize=False, compress_level=9
            )
    finally:
        raw_still.unlink(missing_ok=True)
    design_still = DesignStill(
        index=chosen,
        name=DESIGN_STILL_NAME,
        # Rounded here, not only on serialisation, so a reloaded manifest compares
        # equal to the sequence that produced it.
        timestamp_seconds=round(frames[chosen].timestamp_seconds, 6),
        sha256=sha256_file(still_path),
        size_bytes=still_path.stat().st_size,
        width=still_width,
        height=still_height,
        motion=round(motion[chosen], 6),
        held_keys=frames[chosen].held_keys,
    )
    sequence = ReferenceFrameSequence(
        session_id=session_id,
        output_dir=output_dir,
        interval_seconds=effective,
        duration_seconds=duration,
        width=width,
        height=height,
        overlay_inputs=bool(overlay_inputs and events),
        frames=tuple(frames),
        sequence_sha256=sequence_sha256(session_id, frames, design_still),
        design_still=design_still,
    )
    (output_dir / "frame-manifest.json").write_text(
        json.dumps(sequence.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return sequence


def load_frame_manifest(output_dir: Path) -> ReferenceFrameSequence | None:
    """Recover a previously exported sequence, verifying every frame digest."""

    manifest = output_dir / "frame-manifest.json"
    if not manifest.is_file() or manifest.is_symlink():
        return None
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping) or payload.get("schema") != FRAME_SEQUENCE_SCHEMA:
        return None
    raw_frames = payload.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames:
        return None
    frames: list[ReferenceFrame] = []
    for index, item in enumerate(raw_frames):
        if not isinstance(item, Mapping) or item.get("index") != index:
            return None
        name = str(item.get("name") or "")
        target = output_dir / name
        if name != f"frame-{index:04d}.png" or not target.is_file() or target.is_symlink():
            return None
        digest = sha256_file(target)
        if digest != str(item.get("sha256") or ""):
            return None
        frames.append(
            ReferenceFrame(
                index=index,
                name=name,
                timestamp_seconds=float(item.get("timestamp_seconds") or 0.0),
                sha256=digest,
                size_bytes=target.stat().st_size,
                held_keys=tuple(str(key) for key in item.get("held_keys") or ()),
            )
        )
    session_id = str(payload.get("session_id") or "")
    raw_still = payload.get("design_still")
    design_still: DesignStill | None = None
    if raw_still is not None:
        if not isinstance(raw_still, Mapping):
            return None
        index = raw_still.get("index")
        still_path = output_dir / DESIGN_STILL_NAME
        if (
            not isinstance(index, int)
            or not 0 <= index < len(frames)
            or str(raw_still.get("name") or "") != DESIGN_STILL_NAME
            or not still_path.is_file()
            or still_path.is_symlink()
        ):
            return None
        still_digest = sha256_file(still_path)
        if still_digest != str(raw_still.get("sha256") or ""):
            return None
        design_still = DesignStill(
            index=index,
            name=DESIGN_STILL_NAME,
            timestamp_seconds=float(raw_still.get("timestamp_seconds") or 0.0),
            sha256=still_digest,
            size_bytes=still_path.stat().st_size,
            width=int(raw_still.get("width") or 0),
            height=int(raw_still.get("height") or 0),
            motion=float(raw_still.get("motion") or 0.0),
            held_keys=tuple(str(key) for key in raw_still.get("held_keys") or ()),
        )
    digest = sequence_sha256(session_id, frames, design_still)
    if digest != str(payload.get("sequence_sha256") or ""):
        return None
    return ReferenceFrameSequence(
        session_id=session_id,
        output_dir=output_dir,
        interval_seconds=float(payload.get("interval_seconds") or 0.0),
        duration_seconds=float(payload.get("duration_seconds") or 0.0),
        width=int(payload.get("width") or 0),
        height=int(payload.get("height") or 0),
        overlay_inputs=payload.get("overlay_inputs") is True,
        frames=tuple(frames),
        sequence_sha256=digest,
        design_still=design_still,
    )


__all__ = [
    "DEFAULT_HEIGHT",
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_MAX_FRAMES",
    "DEFAULT_WIDTH",
    "FRAME_SEQUENCE_SCHEMA",
    "ReferenceFrame",
    "ReferenceFrameError",
    "ReferenceFrameSequence",
    "export_reference_frame_sequence",
    "load_frame_manifest",
    "load_input_events",
    "plan_frame_timestamps",
    "sequence_sha256",
]
