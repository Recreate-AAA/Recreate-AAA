from __future__ import annotations

import json
import math
import subprocess
from collections import OrderedDict
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


def probe_video(video_path: Path) -> dict[str, Any]:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate:format=duration",
        "-of",
        "json",
        str(video_path),
    ]
    result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
    payload = json.loads(result.stdout)
    streams = payload.get("streams") or []
    if not streams:
        raise ValueError(f"No video stream found in {video_path}")
    stream = streams[0]
    raw_fps = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1"
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": float(Fraction(raw_fps)),
        "duration_seconds": float(payload.get("format", {}).get("duration") or 0.0),
    }


def _load_events(path: Path) -> list[dict[str, Any]]:
    events = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid input event at {path}:{line_number}") from exc
        if event.get("time_ns") is None:
            continue
        event["video_time_seconds"] = int(event["time_ns"]) / 1_000_000_000
        events.append(event)
    return sorted(
        events,
        key=lambda event: (
            float(event["video_time_seconds"]),
            int(event.get("seq", 0)),
        ),
    )


def _event_position(
    event: dict[str, Any],
    *,
    video_width: int,
    video_height: int,
    metadata: dict[str, Any],
) -> tuple[float, float] | None:
    if event.get("normalized_x") is not None and event.get("normalized_y") is not None:
        return (
            float(event["normalized_x"]) * video_width,
            float(event["normalized_y"]) * video_height,
        )
    canvas = metadata.get("canvas", {})
    css_width = float(canvas.get("css_width") or metadata.get("viewport", {}).get("width") or video_width)
    css_height = float(canvas.get("css_height") or metadata.get("viewport", {}).get("height") or video_height)
    css_x = float(canvas.get("css_x", 0.0))
    css_y = float(canvas.get("css_y", 0.0))
    if event.get("canvas_x") is not None and event.get("canvas_y") is not None:
        page_x = css_x + float(event["canvas_x"])
        page_y = css_y + float(event["canvas_y"])
        viewport = metadata.get("viewport", {})
        viewport_width = float(viewport.get("width") or video_width)
        viewport_height = float(viewport.get("height") or video_height)
        return page_x / viewport_width * video_width, page_y / viewport_height * video_height
    if event.get("x") is not None and event.get("y") is not None:
        return float(event["x"]) / css_width * video_width, float(event["y"]) / css_height * video_height
    return None


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _key_label(event: dict[str, Any]) -> str:
    key = str(event.get("key") or event.get("code") or "?")
    aliases = {
        " ": "Space",
        "ArrowUp": "↑",
        "ArrowDown": "↓",
        "ArrowLeft": "←",
        "ArrowRight": "→",
        "Control": "Ctrl",
        "Escape": "Esc",
    }
    return aliases.get(key, key.upper() if len(key) == 1 else key)


def _keyboard_context(
    events: list[dict[str, Any]],
    target: float,
    before: float,
    after: float,
) -> list[str]:
    start = target - before
    end = target + after
    held: OrderedDict[str, None] = OrderedDict()
    changes: list[tuple[float, str]] = []
    initial = "--n/a--"
    for event in events:
        event_type = event.get("event")
        if event_type not in {"key_press", "key_release"}:
            continue
        event_time = float(event["video_time_seconds"])
        label = _key_label(event)
        if event_time < start:
            if event_type == "key_press":
                held[label] = None
            else:
                held.pop(label, None)
            continue
        if event_time > end:
            break
        if not changes:
            initial = ", ".join(held) or "--n/a--"
        if event_type == "key_press":
            held[label] = None
        else:
            held.pop(label, None)
        changes.append((event_time - target, ", ".join(held) or "--n/a--"))
    if not changes:
        initial = ", ".join(held) or "--n/a--"
    lines = [f"{-before:+6.2f}  {initial}"]
    lines.extend(f"{offset:+6.2f}  {state}" for offset, state in changes)
    return lines[:12]


def _alpha(delta: float, before: float, after: float) -> int:
    extent = max(before if delta < 0 else after, 1e-6)
    closeness = 1.0 - min(abs(delta) / extent, 1.0)
    return round(140 + 110 * closeness)


def _draw_overlay(
    frame: Image.Image,
    events: list[dict[str, Any]],
    metadata: dict[str, Any],
    target: float,
    before: float,
    after: float,
) -> Image.Image:
    result = frame.convert("RGBA")
    overlay = Image.new("RGBA", result.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    mouse_events: list[tuple[dict[str, Any], tuple[float, float]]] = []
    for event in events:
        if event.get("event") not in {"mouse_move", "mouse_press", "mouse_release", "wheel"}:
            continue
        event_time = float(event["video_time_seconds"])
        if not target - before <= event_time <= target + after:
            continue
        position = _event_position(
            event,
            video_width=result.width,
            video_height=result.height,
            metadata=metadata,
        )
        if position is not None:
            mouse_events.append((event, position))

    previous: tuple[float, float] | None = None
    for event, (x, y) in mouse_events:
        event_time = float(event["video_time_seconds"])
        opacity = _alpha(event_time - target, before, after)
        event_type = event.get("event")
        if previous is not None:
            draw.line((previous[0], previous[1], x, y), fill=(55, 135, 255, opacity), width=3)
        if event_type == "mouse_move":
            radius = 4
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(55, 135, 255, opacity))
        elif event_type == "mouse_press":
            draw.ellipse((x - 14, y - 14, x + 14, y + 14), outline=(255, 55, 55, opacity), width=4)
        elif event_type == "mouse_release":
            draw.ellipse((x - 9, y - 9, x + 9, y + 9), outline=(255, 215, 0, opacity), width=3)
        elif event_type == "wheel":
            draw.line((x, y - 12, x, y + 12), fill=(80, 255, 170, opacity), width=4)
        previous = (x, y)

    result = Image.alpha_composite(result, overlay)
    lines = _keyboard_context(events, target, before, after)
    if lines:
        keyboard = Image.new("RGBA", result.size, (0, 0, 0, 0))
        keyboard_draw = ImageDraw.Draw(keyboard, "RGBA")
        font = _font(max(10, round(result.height / 60)))
        boxes = [keyboard_draw.textbbox((0, 0), line, font=font) for line in lines]
        width = max(box[2] - box[0] for box in boxes) + 24
        line_height = max(box[3] - box[1] for box in boxes) + 4
        height = line_height * len(lines) + 16
        keyboard_draw.rounded_rectangle((10, 10, 10 + width, 10 + height), radius=6, fill=(0, 0, 0, 135))
        for index, line in enumerate(lines):
            keyboard_draw.text((22, 18 + index * line_height), line, font=font, fill=(245, 245, 245, 255))
        result = Image.alpha_composite(result, keyboard)
    return result


def _extract_bucket_frames(
    video_path: Path,
    output_dir: Path,
    *,
    start: float,
    duration: float,
    interval: float,
    count: int,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    pattern = output_dir / "raw_%06d.png"
    command = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{start:.6f}",
        "-t",
        f"{duration:.6f}",
        "-i",
        str(video_path),
        "-vf",
        f"fps=1/{interval:.8g}",
        "-frames:v",
        str(count),
        str(pattern),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=300)
    return sorted(output_dir.glob("raw_*.png"))


def export_evaluation_buckets(
    *,
    video_path: Path,
    input_path: Path,
    metadata_path: Path,
    output_root: Path,
    bucket_length_seconds: float = 60.0,
    screenshot_interval_seconds: float = 0.2,
    trim_start_seconds: float = 1.0,
    trim_end_seconds: float = 1.0,
    window_before: float = 0.5,
    window_after: float = 0.5,
    expose_input_trace: bool = True,
) -> dict[str, Any]:
    if bucket_length_seconds <= 0 or screenshot_interval_seconds <= 0:
        raise ValueError("Bucket length and screenshot interval must be positive")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    events = _load_events(input_path)
    video = probe_video(video_path)
    start = trim_start_seconds
    end = float(video["duration_seconds"]) - trim_end_seconds
    if end <= start:
        raise ValueError(
            f"Trimmed range is empty for {video_path}: duration={video['duration_seconds']:.3f}s"
        )
    output_root.mkdir(parents=True, exist_ok=True)
    bucket_count = max(1, math.ceil((end - start) / bucket_length_seconds))
    summary: dict[str, Any] = {"bucket_count": bucket_count, "total_screenshots": 0, "buckets": []}
    for bucket_index in range(bucket_count):
        bucket_start = start + bucket_index * bucket_length_seconds
        bucket_end = min(end, bucket_start + bucket_length_seconds)
        bucket_dir = output_root / f"bucket_{bucket_index:04d}"
        screenshots_dir = bucket_dir / "screenshots"
        bucket_dir.mkdir(parents=True, exist_ok=True)
        bucket_events = [
            event
            for event in events
            if bucket_start <= float(event["video_time_seconds"]) < bucket_end
        ]
        clipped_events = []
        for event in bucket_events:
            clipped = {key: value for key, value in event.items() if key != "video_time_seconds"}
            clipped["bucket_relative_time_seconds"] = round(
                float(event["video_time_seconds"]) - bucket_start, 6
            )
            clipped_events.append(clipped)
        trajectory_path = bucket_dir / "input_clipped.jsonl"
        if expose_input_trace:
            trajectory_path.write_text(
                "".join(
                    json.dumps(event, separators=(",", ":")) + "\n"
                    for event in clipped_events
                ),
                encoding="utf-8",
            )
        planned_count = max(1, math.ceil((bucket_end - bucket_start) / screenshot_interval_seconds))
        raw_frames = _extract_bucket_frames(
            video_path,
            screenshots_dir,
            start=bucket_start,
            duration=bucket_end - bucket_start,
            interval=screenshot_interval_seconds,
            count=planned_count,
        )
        screenshots = []
        for frame_index, raw_path in enumerate(raw_frames):
            timestamp = bucket_start + frame_index * screenshot_interval_seconds
            with Image.open(raw_path) as frame:
                rendered = (
                    _draw_overlay(
                        frame,
                        events,
                        metadata,
                        timestamp,
                        window_before,
                        window_after,
                    )
                    if expose_input_trace
                    else frame.convert("RGBA")
                )
                target = screenshots_dir / f"shot_{frame_index:04d}_t{timestamp:08.3f}.png"
                rendered.save(target)
            raw_path.unlink(missing_ok=True)
            screenshots.append(target)
        summary["total_screenshots"] += len(screenshots)
        bucket_summary = {
            "bucket_index": bucket_index,
            "start_seconds": bucket_start,
            "end_seconds": bucket_end,
            "screenshot_count": len(screenshots),
            "screenshots_dir": str(screenshots_dir),
        }
        if expose_input_trace:
            bucket_summary["trajectory_path"] = str(trajectory_path)
        summary["buckets"].append(bucket_summary)
    summary["output_root"] = str(output_root)
    return summary
