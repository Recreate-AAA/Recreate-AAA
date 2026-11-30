"""Shared storage and integrity checks for Wiki research artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
from typing import Any
import uuid


def assert_no_links(path: Path) -> None:
    absolute = path.absolute()
    for component in (*reversed(absolute.parents), absolute):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Wiki package paths must not contain symlinks or junctions: {component}")


def read_json(path: Path, default: Any = None) -> Any:
    assert_no_links(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def save_json(path: Path, value: Any) -> None:
    assert_no_links(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def package_file(root: Path, relative: str) -> Path:
    """Resolve an existing regular file without traversing links or leaving root."""
    path = Path(relative)
    if not relative or path.is_absolute() or ".." in path.parts or "\\" in relative or ":" in relative:
        raise ValueError("Wiki artifact must use a relative path inside its package")
    target = root / path
    assert_no_links(target)
    if not target.resolve().is_relative_to(root.resolve()) or not target.is_file():
        raise ValueError("Wiki artifact is missing or outside its package")
    return target


def snapshot_bytes(root: Path, record: dict, *, directory: str) -> bytes:
    """Read a tool-saved file, checking its location and recorded digest."""
    relative = record.get("path", "")
    path = package_file(root, relative)
    if not Path(relative).is_relative_to(Path(directory)):
        raise ValueError(f"Wiki snapshot must be inside {directory}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != record.get("sha256"):
        raise ValueError("Wiki snapshot no longer matches its digest")
    return raw


def read_snapshot(root: Path, record: dict, *, directory: str = "wiki/pages") -> str:
    return snapshot_bytes(root, record, directory=directory).decode("utf-8")
