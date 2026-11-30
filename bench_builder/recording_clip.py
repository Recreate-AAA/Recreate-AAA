"""Non-destructive, integrity-bound trimming for retained browser recordings."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from bench_builder.util.digest import sha256_file as _sha256_file
from bench_builder.util.text import iter_text_lines

ACTIVE_CLIP_SCHEMA = "program-bench.active-recording-clip.v1"
CLIP_SCHEMA = "program-bench.recording-clip.v1"
ACTIVE_CLIP_NAME = "active-recording-clip.json"
CLIPS_DIR_NAME = "clips"
MIN_CLIP_SECONDS = 0.5
_MAX_VIDEO_BYTES = 512 * 1024 * 1024
_MAX_TEXT_BYTES = 16 * 1024 * 1024


class RecordingClipError(RuntimeError):
    """Raised when a recording clip cannot be created or verified."""


@dataclass(frozen=True)
class RecordingClip:
    session_id: str
    clip_id: str
    start_seconds: float
    end_seconds: float
    duration_seconds: float
    clip_dir: Path
    manifest_path: Path
    video_path: Path
    input_path: Path
    metadata_path: Path
    screenshot_path: Path


def _read_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RecordingClipError(f"{label} is unreadable") from exc
    if not isinstance(payload, dict):
        raise RecordingClipError(f"{label} is malformed")
    return payload


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{uuid.uuid4().hex[:8]}.tmp"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _direct_file(path: Path, *, parent: Path, label: str, max_bytes: int) -> Path:
    parent = parent.resolve()
    resolved = path.resolve()
    if (
        path.is_symlink()
        or not path.is_file()
        or resolved.parent != parent
        or path.stat().st_size > max_bytes
    ):
        raise RecordingClipError(f"{label} is missing, linked, misplaced, or too large")
    return resolved


def _artifact_record(path: Path) -> dict[str, Any]:
    return {"sha256": _sha256_file(path), "size_bytes": path.stat().st_size}


def video_duration_seconds(path: Path) -> float:
    """Return a finite positive media duration using the bundled FFmpeg runtime."""

    import imageio_ffmpeg

    try:
        _frames, seconds = imageio_ffmpeg.count_frames_and_secs(str(path))
        duration = float(seconds)
    except (OSError, RuntimeError, ValueError) as exc:
        raise RecordingClipError("recording duration could not be inspected") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise RecordingClipError("recording duration must be finite and positive")
    return duration


def _run_ffmpeg(command: tuple[str, ...], *, label: str) -> None:
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=300,
            check=False,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RecordingClipError(f"{label} could not run") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()[-1000:]
        raise RecordingClipError(f"{label} failed" + (f": {detail}" if detail else ""))


def _clip_input_log(
    source: Path,
    destination: Path,
    *,
    start_seconds: float,
    end_seconds: float,
) -> None:
    start_ns = round(start_seconds * 1_000_000_000)
    end_ns = round(end_seconds * 1_000_000_000)
    temporary = destination.with_name(f".{destination.name}-{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as output:
            sequence = 0
            for number, line in enumerate(iter_text_lines(source), start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise RecordingClipError(f"input log line {number} is invalid") from exc
                if not isinstance(event, Mapping):
                    raise RecordingClipError(f"input log line {number} is malformed")
                timestamp = event.get("time_ns")
                if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
                    continue
                timestamp_ns = round(float(timestamp))
                if start_ns <= timestamp_ns <= end_ns:
                    clipped = dict(event)
                    clipped["time_ns"] = max(0, timestamp_ns - start_ns)
                    clipped["seq"] = sequence
                    output.write(json.dumps(clipped, ensure_ascii=False, separators=(",", ":")) + "\n")
                    sequence += 1
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _clip_metadata(
    source: Path,
    destination: Path,
    *,
    clip_id: str,
    start_seconds: float,
    end_seconds: float,
) -> None:
    payload = _read_json(source, label="recording metadata")
    duration = end_seconds - start_seconds
    payload["clip"] = {
        "schema": CLIP_SCHEMA,
        "clip_id": clip_id,
        "start_seconds": round(start_seconds, 3),
        "end_seconds": round(end_seconds, 3),
        "duration_seconds": round(duration, 3),
    }
    for key in ("timing", "video"):
        current = payload.get(key)
        if isinstance(current, Mapping):
            payload[key] = {**current, "duration_seconds": round(duration, 3)}
    _atomic_write_json(destination, payload)


def _manifest_artifact(
    manifest: Mapping[str, Any],
    name: str,
    *,
    clip_dir: Path,
    max_bytes: int,
) -> Path:
    artifacts = manifest.get("artifacts")
    record = artifacts.get(name) if isinstance(artifacts, Mapping) else None
    if not isinstance(record, Mapping):
        raise RecordingClipError(f"recording clip is missing {name}")
    path = _direct_file(
        clip_dir / name,
        parent=clip_dir,
        label=f"recording clip {name}",
        max_bytes=max_bytes,
    )
    if (
        record.get("sha256") != _sha256_file(path)
        or record.get("size_bytes") != path.stat().st_size
    ):
        raise RecordingClipError(f"recording clip {name} failed integrity verification")
    return path


def load_active_clip(session_dir: Path, *, session_id: str) -> RecordingClip | None:
    """Load and fully verify the active non-destructive clip, if one is selected."""

    session_dir = session_dir.resolve()
    pointer_path = session_dir / ACTIVE_CLIP_NAME
    if not pointer_path.exists():
        return None
    _direct_file(
        pointer_path,
        parent=session_dir,
        label="active recording clip pointer",
        max_bytes=_MAX_TEXT_BYTES,
    )
    pointer = _read_json(pointer_path, label="active recording clip pointer")
    clip_id = str(pointer.get("clip_id") or "")
    if (
        pointer.get("schema") != ACTIVE_CLIP_SCHEMA
        or pointer.get("session_id") != session_id
        or not clip_id
        or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in clip_id)
    ):
        raise RecordingClipError("active recording clip pointer is invalid")
    clips_root = session_dir / CLIPS_DIR_NAME
    clip_dir = (clips_root / clip_id).resolve()
    if (
        clips_root.is_symlink()
        or clip_dir.parent != clips_root.resolve()
        or clip_dir.is_symlink()
        or not clip_dir.is_dir()
    ):
        raise RecordingClipError("active recording clip directory is invalid")
    manifest_path = _direct_file(
        clip_dir / "clip.json",
        parent=clip_dir,
        label="recording clip manifest",
        max_bytes=_MAX_TEXT_BYTES,
    )
    if pointer.get("manifest_sha256") != _sha256_file(manifest_path):
        raise RecordingClipError("active recording clip manifest digest changed")
    manifest = _read_json(manifest_path, label="recording clip manifest")
    if (
        manifest.get("schema") != CLIP_SCHEMA
        or manifest.get("session_id") != session_id
        or manifest.get("clip_id") != clip_id
    ):
        raise RecordingClipError("recording clip manifest identity is invalid")

    source = manifest.get("source")
    if not isinstance(source, Mapping):
        raise RecordingClipError("recording clip source binding is invalid")
    for name, max_bytes in (
        ("recording.webm", _MAX_VIDEO_BYTES),
        ("input.jsonl", _MAX_TEXT_BYTES),
        ("session_metadata.json", _MAX_TEXT_BYTES),
    ):
        raw = _direct_file(
            session_dir / name,
            parent=session_dir,
            label=f"source {name}",
            max_bytes=max_bytes,
        )
        record = source.get(name)
        if (
            not isinstance(record, Mapping)
            or record.get("sha256") != _sha256_file(raw)
            or record.get("size_bytes") != raw.stat().st_size
        ):
            raise RecordingClipError(f"source {name} changed after clipping")
    attestation_digest = str(source.get("reference_browser_attestation_sha256") or "")
    if attestation_digest:
        attestation = _direct_file(
            session_dir / "reference-browser-attestation.json",
            parent=session_dir,
            label="source browser attestation",
            max_bytes=_MAX_TEXT_BYTES,
        )
        if _sha256_file(attestation) != attestation_digest:
            raise RecordingClipError("source browser attestation changed after clipping")

    trim = manifest.get("trim")
    if not isinstance(trim, Mapping):
        raise RecordingClipError("recording clip trim range is invalid")
    try:
        start_seconds = float(trim["start_seconds"])
        end_seconds = float(trim["end_seconds"])
        duration_seconds = float(trim["duration_seconds"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RecordingClipError("recording clip trim range is invalid") from exc
    if (
        not all(math.isfinite(value) for value in (start_seconds, end_seconds, duration_seconds))
        or start_seconds < 0
        or end_seconds <= start_seconds
        or abs(duration_seconds - (end_seconds - start_seconds)) > 0.01
    ):
        raise RecordingClipError("recording clip trim range is inconsistent")

    video_path = _manifest_artifact(
        manifest, "recording.webm", clip_dir=clip_dir, max_bytes=_MAX_VIDEO_BYTES
    )
    input_path = _manifest_artifact(
        manifest, "input.jsonl", clip_dir=clip_dir, max_bytes=_MAX_TEXT_BYTES
    )
    metadata_path = _manifest_artifact(
        manifest,
        "session_metadata.json",
        clip_dir=clip_dir,
        max_bytes=_MAX_TEXT_BYTES,
    )
    screenshot_path = _manifest_artifact(
        manifest, "recording.png", clip_dir=clip_dir, max_bytes=_MAX_VIDEO_BYTES
    )
    return RecordingClip(
        session_id=session_id,
        clip_id=clip_id,
        start_seconds=start_seconds,
        end_seconds=end_seconds,
        duration_seconds=duration_seconds,
        clip_dir=clip_dir,
        manifest_path=manifest_path,
        video_path=video_path,
        input_path=input_path,
        metadata_path=metadata_path,
        screenshot_path=screenshot_path,
    )


def effective_artifacts(session_dir: Path, *, session_id: str) -> dict[str, Path]:
    """Resolve judge-facing artifacts to an active verified clip or the originals."""

    from bench_builder.recording_media import session_video
    clip = load_active_clip(session_dir, session_id=session_id)
    if clip is None:
        return {
            "recording.webm": session_video(session_dir),
            "input.jsonl": session_dir / "input.jsonl",
            "session_metadata.json": session_dir / "session_metadata.json",
            "recording.png": session_dir / "recording.png",
        }
    return {
        "recording.webm": clip.video_path,
        "input.jsonl": clip.input_path,
        "session_metadata.json": clip.metadata_path,
        "recording.png": clip.screenshot_path,
    }


def create_clip(
    session_dir: Path,
    *,
    session_id: str,
    start_seconds: float,
    end_seconds: float,
) -> RecordingClip:
    """Create a complete derived clip, then atomically make it active."""

    import imageio_ffmpeg

    session_dir = session_dir.resolve()
    raw_video = _direct_file(
        session_dir / "recording.webm",
        parent=session_dir,
        label="recording video",
        max_bytes=_MAX_VIDEO_BYTES,
    )
    raw_input = _direct_file(
        session_dir / "input.jsonl",
        parent=session_dir,
        label="recording input log",
        max_bytes=_MAX_TEXT_BYTES,
    )
    raw_metadata = _direct_file(
        session_dir / "session_metadata.json",
        parent=session_dir,
        label="recording metadata",
        max_bytes=_MAX_TEXT_BYTES,
    )
    source_duration = video_duration_seconds(raw_video)
    try:
        start = round(float(start_seconds), 3)
        end = round(float(end_seconds), 3)
    except (TypeError, ValueError) as exc:
        raise RecordingClipError("recording clip range must be numeric") from exc
    if (
        not math.isfinite(start)
        or not math.isfinite(end)
        or start < 0
        or end > source_duration + 0.05
        or end - start < MIN_CLIP_SECONDS
    ):
        raise RecordingClipError(
            f"recording clip must stay within 0–{source_duration:.1f}s and retain at least {MIN_CLIP_SECONDS:.1f}s"
        )
    end = min(end, source_duration)
    if start <= 0.01 and end >= source_duration - 0.01:
        raise RecordingClipError("recording clip range does not remove any footage")

    source_records = {
        "recording.webm": _artifact_record(raw_video),
        "input.jsonl": _artifact_record(raw_input),
        "session_metadata.json": _artifact_record(raw_metadata),
    }
    attestation_path = session_dir / "reference-browser-attestation.json"
    attestation_digest = (
        _sha256_file(
            _direct_file(
                attestation_path,
                parent=session_dir,
                label="source browser attestation",
                max_bytes=_MAX_TEXT_BYTES,
            )
        )
        if attestation_path.exists()
        else ""
    )
    clip_id = "c-" + hashlib.sha256(
            f"{source_records['recording.webm']['sha256']}:{start:.3f}:{end:.3f}:{uuid.uuid4().hex}".encode(
                "utf-8"
            )
        ).hexdigest()[:12]
    clips_root = session_dir / CLIPS_DIR_NAME
    clips_root.mkdir(parents=True, exist_ok=True)
    if clips_root.is_symlink():
        raise RecordingClipError("recording clips directory cannot be linked")
    staging = clips_root / f".{clip_id}"
    final = clips_root / clip_id
    staging.mkdir(parents=False, exist_ok=False)
    try:
        video_path = staging / "recording.webm"
        duration = end - start
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        _run_ffmpeg(
            (
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-ss",
                f"{start:.3f}",
                "-i",
                str(raw_video),
                "-t",
                f"{duration:.3f}",
                "-map",
                "0:v:0",
                "-c:v",
                "libvpx-vp9",
                "-deadline",
                "good",
                "-cpu-used",
                "4",
                "-crf",
                "30",
                "-b:v",
                "0",
                "-an",
                "-y",
                str(video_path),
            ),
            label="recording video trim",
        )
        if not video_path.is_file() or video_path.stat().st_size <= 0:
            raise RecordingClipError("recording video trim produced no video")
        rendered_duration = video_duration_seconds(video_path)
        if abs(rendered_duration - duration) > 0.35:
            raise RecordingClipError("recording video trim duration drifted unexpectedly")
        input_path = staging / "input.jsonl"
        _clip_input_log(
            raw_input,
            input_path,
            start_seconds=start,
            end_seconds=end,
        )
        metadata_path = staging / "session_metadata.json"
        _clip_metadata(
            raw_metadata,
            metadata_path,
            clip_id=clip_id,
            start_seconds=start,
            end_seconds=end,
        )
        screenshot_path = staging / "recording.png"
        _run_ffmpeg(
            (
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-ss",
                f"{max(0.0, min(duration, rendered_duration) - 0.2):.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-y",
                str(screenshot_path),
            ),
            label="recording clip final-frame extraction",
        )
        if not screenshot_path.is_file() or screenshot_path.stat().st_size <= 0:
            raise RecordingClipError("recording clip final-frame extraction produced no image")
        artifacts = {
            name: _artifact_record(staging / name)
            for name in (
                "recording.webm",
                "input.jsonl",
                "session_metadata.json",
                "recording.png",
            )
        }
        manifest_path = staging / "clip.json"
        _atomic_write_json(
            manifest_path,
            {
                "schema": CLIP_SCHEMA,
                "session_id": session_id,
                "clip_id": clip_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source": {
                    **source_records,
                    "reference_browser_attestation_sha256": attestation_digest,
                    "duration_seconds": round(source_duration, 3),
                },
                "trim": {
                    "start_seconds": start,
                    "end_seconds": end,
                    "duration_seconds": round(duration, 3),
                },
                "artifacts": artifacts,
            },
        )
        staging.replace(final)
        final_manifest = final / "clip.json"
        _atomic_write_json(
            session_dir / ACTIVE_CLIP_NAME,
            {
                "schema": ACTIVE_CLIP_SCHEMA,
                "session_id": session_id,
                "clip_id": clip_id,
                "manifest_sha256": _sha256_file(final_manifest),
                "selected_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    loaded = load_active_clip(session_dir, session_id=session_id)
    if loaded is None:
        raise RecordingClipError("created clip did not become active")
    return loaded


def clear_active_clip(session_dir: Path, *, session_id: str) -> bool:
    """Switch back to the immutable original without deleting derived clip history."""

    session_dir = session_dir.resolve()
    descriptor = _read_json(
        _direct_file(
            session_dir / "program_bench_session.json",
            parent=session_dir,
            label="recording descriptor",
            max_bytes=_MAX_TEXT_BYTES,
        ),
        label="recording descriptor",
    )
    if str(descriptor.get("session_id") or "") != session_id:
        raise RecordingClipError("recording descriptor does not match the selected session")
    pointer = session_dir / ACTIVE_CLIP_NAME
    existed = pointer.exists()
    if pointer.is_symlink():
        raise RecordingClipError("active recording clip pointer cannot be linked")
    pointer.unlink(missing_ok=True)
    return existed
