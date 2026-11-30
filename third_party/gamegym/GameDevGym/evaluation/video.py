from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from .api import ALL_VISUAL_METRICS, DEFAULT_VISUAL_METRICS, evaluate_visual_sequences
from .models import MetricSpec

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".mov", ".webm"}
DEFAULT_SECONDS = 10.0
DEFAULT_FPS = 5.0
DEFAULT_SS = "0"


def _parse_metric(value: str) -> MetricSpec:
    name, separator, raw_weight = value.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError("Metric must use NAME=WEIGHT")
    try:
        weight = float(raw_weight)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Metric weight must be a number") from error
    return MetricSpec(name=name, weight=weight)


def resolve_video_path(path: str | Path) -> Path:
    candidate = Path(path)
    if not candidate.exists():
        raise FileNotFoundError(candidate)

    if candidate.is_file():
        if candidate.suffix.lower() not in VIDEO_EXTENSIONS:
            supported = ", ".join(sorted(VIDEO_EXTENSIONS))
            raise ValueError(f"Unsupported video extension for {candidate}; expected one of: {supported}")
        return candidate

    if not candidate.is_dir():
        raise ValueError(f"Input is neither a file nor directory: {candidate}")

    videos = sorted(
        item
        for item in candidate.iterdir()
        if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS
    )
    if len(videos) != 1:
        supported = ", ".join(sorted(VIDEO_EXTENSIONS))
        raise ValueError(
            f"Directory {candidate} must contain exactly one supported video file "
            f"({supported}); found {len(videos)}"
        )
    return videos[0]


def _fraction_to_float(value: str | None) -> float | None:
    if not value or value == "0/0":
        return None
    try:
        result = float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return None
    if result <= 0:
        return None
    return result


def parse_start_seconds(value: str | float | int) -> float:
    text = str(value).strip()
    if not text:
        raise ValueError("--ss must not be empty")

    try:
        seconds = float(text)
    except ValueError:
        parts = text.split(":")
        if len(parts) not in {2, 3}:
            raise ValueError("--ss must be seconds or ffmpeg-style HH:MM:SS[.fraction]")
        try:
            parsed = [float(part) for part in parts]
        except ValueError as error:
            raise ValueError("--ss must be seconds or ffmpeg-style HH:MM:SS[.fraction]") from error
        if len(parsed) == 2:
            minutes, seconds_part = parsed
            seconds = minutes * 60.0 + seconds_part
        else:
            hours, minutes, seconds_part = parsed
            seconds = hours * 3600.0 + minutes * 60.0 + seconds_part

    if seconds < 0:
        raise ValueError("--ss must be non-negative")
    return seconds


def probe_video_fps(video_path: Path) -> float | None:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=avg_frame_rate,r_frame_rate",
        "-of",
        "json",
        str(video_path),
    ]
    result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    data = json.loads(result.stdout)
    streams = data.get("streams") or []
    if not streams:
        return None
    stream = streams[0]
    return _fraction_to_float(stream.get("avg_frame_rate")) or _fraction_to_float(stream.get("r_frame_rate"))


def _rename_extracted_frames(
    output_dir: Path,
    *,
    raw_prefix: str,
    interval_seconds: float,
    start_seconds: float = 0.0,
) -> list[Path]:
    raw_paths = sorted(output_dir.glob(f"{raw_prefix}*.png"))
    renamed: list[Path] = []
    for index, raw_path in enumerate(raw_paths):
        timestamp = start_seconds + index * interval_seconds
        target = output_dir / f"shot_{index:06d}_t{timestamp:07.3f}.png"
        raw_path.rename(target)
        renamed.append(target)
    return renamed


def extract_seconds(
    video_path: Path,
    output_dir: Path,
    *,
    seconds: float,
    fps: float,
    ss: str | float | int = DEFAULT_SS,
) -> list[Path]:
    if seconds <= 0:
        raise ValueError("--seconds must be positive")
    if fps <= 0:
        raise ValueError("--fps must be positive")
    start_seconds = parse_start_seconds(ss)

    output_dir.mkdir(parents=True, exist_ok=True)
    raw_prefix = "raw_"
    output_pattern = output_dir / f"{raw_prefix}%06d.png"
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(ss),
        "-i",
        str(video_path),
        "-t",
        f"{seconds:.6f}",
        "-vf",
        f"fps={fps:.8g}",
        str(output_pattern),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    frames = _rename_extracted_frames(
        output_dir,
        raw_prefix=raw_prefix,
        interval_seconds=1.0 / fps,
        start_seconds=start_seconds,
    )
    if not frames:
        raise ValueError(f"No frames were extracted from {video_path}")
    return frames


def extract_frames(
    video_path: Path,
    output_dir: Path,
    *,
    frame_count: int,
    ss: str | float | int = DEFAULT_SS,
) -> list[Path]:
    if frame_count <= 0:
        raise ValueError("--frames must be positive")
    start_seconds = parse_start_seconds(ss)

    output_dir.mkdir(parents=True, exist_ok=True)
    raw_prefix = "raw_"
    output_pattern = output_dir / f"{raw_prefix}%06d.png"
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(ss),
        "-i",
        str(video_path),
        "-frames:v",
        str(frame_count),
        str(output_pattern),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    fps = probe_video_fps(video_path)
    interval_seconds = 1.0 / fps if fps else 1.0
    frames = _rename_extracted_frames(
        output_dir,
        raw_prefix=raw_prefix,
        interval_seconds=interval_seconds,
        start_seconds=start_seconds,
    )
    if not frames:
        raise ValueError(f"No frames were extracted from {video_path}")
    return frames


def _prepare_output_root(keep_frames: Path | None) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    if keep_frames is None:
        temporary = tempfile.TemporaryDirectory(prefix="gamegym-video-eval-")
        return Path(temporary.name), temporary

    if keep_frames.exists() and any(keep_frames.iterdir()):
        raise FileExistsError(f"--keep-frames directory must be empty: {keep_frames}")
    keep_frames.mkdir(parents=True, exist_ok=True)
    return keep_frames, None


def evaluate_videos(
    candidate: str | Path,
    reference: str | Path,
    *,
    seconds: float = DEFAULT_SECONDS,
    fps: float = DEFAULT_FPS,
    frames: int | None = None,
    ss: str | float | int = DEFAULT_SS,
    specs: list[MetricSpec] | tuple[MetricSpec, ...] = DEFAULT_VISUAL_METRICS,
    keep_frames: str | Path | None = None,
) -> dict:
    candidate_video = resolve_video_path(candidate)
    reference_video = resolve_video_path(reference)
    frame_root, temporary = _prepare_output_root(Path(keep_frames) if keep_frames is not None else None)
    try:
        candidate_frames = frame_root / "candidate"
        reference_frames = frame_root / "reference"
        if frames is None:
            extract_seconds(candidate_video, candidate_frames, seconds=seconds, fps=fps, ss=ss)
            extract_seconds(reference_video, reference_frames, seconds=seconds, fps=fps, ss=ss)
        else:
            extract_frames(candidate_video, candidate_frames, frame_count=frames, ss=ss)
            extract_frames(reference_video, reference_frames, frame_count=frames, ss=ss)

        return evaluate_visual_sequences(candidate_frames, reference_frames, specs=specs).to_dict()
    finally:
        if temporary is not None:
            temporary.cleanup()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare two video files with GameGym visual metrics")
    parser.add_argument("candidate", type=Path, help="Candidate video file, or directory containing one video")
    parser.add_argument("reference", type=Path, help="Reference video file, or directory containing one video")
    parser.add_argument(
        "--seconds",
        type=float,
        default=None,
        help=f"Seconds to sample from the start of each video. Default: {DEFAULT_SECONDS}",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=DEFAULT_FPS,
        help=f"Frame sampling rate used with --seconds. Default: {DEFAULT_FPS}",
    )
    parser.add_argument(
        "--ss",
        default=DEFAULT_SS,
        help="Start position, matching ffmpeg -ss syntax: seconds or HH:MM:SS[.fraction]. Default: 0",
    )
    parser.add_argument(
        "--frames",
        type=int,
        help="Extract the first N decoded frames instead of sampling by time.",
    )
    parser.add_argument(
        "--all-metrics",
        action="store_true",
        help="Evaluate all visual metrics with weight 1. Overrides defaults and --metric.",
    )
    parser.add_argument("--metric", action="append", type=_parse_metric, dest="metrics")
    parser.add_argument("--output", type=Path, help="Write the JSON report to this file")
    parser.add_argument(
        "--keep-frames",
        type=Path,
        help="Preserve extracted frames under this directory instead of using a temporary directory",
    )
    args = parser.parse_args()
    if args.frames is not None and args.seconds is not None:
        parser.error("--frames and --seconds are mutually exclusive")
    if args.seconds is None:
        args.seconds = DEFAULT_SECONDS
    return args


def main() -> None:
    args = parse_args()
    if args.all_metrics:
        specs = ALL_VISUAL_METRICS
    elif args.metrics:
        specs = tuple(args.metrics)
    else:
        specs = DEFAULT_VISUAL_METRICS
    payload = evaluate_videos(
        args.candidate,
        args.reference,
        seconds=args.seconds,
        fps=args.fps,
        frames=args.frames,
        ss=args.ss,
        specs=specs,
        keep_frames=args.keep_frames,
    )
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
