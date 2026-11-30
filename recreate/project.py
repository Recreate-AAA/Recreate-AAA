"""One recreation's folder, ``work/NAME/``, and what is recorded about it in ``project.json``.

    session/    the recording the judge replays: recording.mp4, input.jsonl (empty when the video came without
                one), session_metadata.json, and frame_timestamps.jsonl or nitrogen/gamepad.jsonl when given
    package/    the footage analysis tools' package (input/, overview/, samples/, analysis/)
    brief.md    what the game is, written by the agent after looking at the footage
    build/      scripts.direct_build's output: every candidate, REPORT.md, scores.json and build/ (the kept one)
    delivery/   what is handed over: game/, REPORT.md, sheets/, play scripts
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def folder(name: str) -> Path:
    if not _NAME.fullmatch(name):
        raise SystemExit(f"a name is letters, digits, dot, dash or underscore (got {name!r})")
    return WORK / name


def load(name: str) -> dict[str, Any]:
    path = folder(name) / "project.json"
    if not path.is_file():
        raise SystemExit(f"no recreation named {name}: run `python -m recreate prepare SOURCE --name {name}` first")
    return json.loads(path.read_text(encoding="utf-8"))


def save(name: str, data: dict[str, Any]) -> None:
    path = folder(name) / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def run_folder(name: str) -> Path:
    """A run folder as the judge reads it (public-inputs/recordings/<session>), made from the session."""
    import shutil

    base = folder(name)
    run = base / "judge-run"
    target = run / "public-inputs" / "recordings" / "session"
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(base / "session", target)
    return run


def has_inputs(session: Path) -> bool:
    """Whether the recording came with what the player pressed (keys or a gamepad), not only pictures."""
    trace = session / "input.jsonl"
    keys = trace.is_file() and '"key_press"' in trace.read_text(encoding="utf-8").replace(" ", "")
    return keys or (session / "nitrogen" / "gamepad.jsonl").is_file()


def emit(value: Any) -> None:
    print(json.dumps(value, indent=1, ensure_ascii=False))
