"""Resolve external session videos and prepare browser-compatible playback."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading

_LOCK = threading.Lock()
VIDEO_SUFFIXES = {".webm", ".mp4", ".mkv", ".mov"}


def session_video(session: Path) -> Path:
    metadata_path = session / "session_metadata.json"
    metadata = json.loads(metadata_path.read_text()) if metadata_path.is_file() else {}
    filename = (metadata.get("video") or {}).get("filename")
    candidates = [session / filename] if isinstance(filename, str) else []
    candidates += [session / f"recording{suffix}" for suffix in (".webm", ".mp4", ".mkv", ".mov")]
    for path in candidates:
        if ((path.parent == session or path.parent.resolve() == session.resolve()) and not path.is_symlink()
                and path.suffix.lower() in VIDEO_SUFFIXES and path.is_file()):
            return path
    raise ValueError("Session has no supported recording video (WebM, MP4, MKV or MOV)")


def browser_video(source: Path) -> Path:
    if source.suffix.lower() in {".webm", ".mp4"}:
        return source
    from bench_builder.program_bench import RUN_ROOT
    stat = source.stat()
    key = hashlib.sha256(f"{source.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()
    cache = RUN_ROOT / "recording-media"
    target = cache / f"{key}.mp4"
    with _LOCK:
        if target.is_file():
            return target
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".preparing-", dir=cache) as temporary:
            output = Path(temporary) / "video.mp4"
            command = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source),
                       "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-movflags", "+faststart", str(output)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise ValueError(f"Could not prepare browser playback: {result.stderr[-1000:]}")
            output.replace(target)
    return target


def media_type(path: Path) -> str:
    return "video/webm" if path.suffix.lower() == ".webm" else "video/mp4"
