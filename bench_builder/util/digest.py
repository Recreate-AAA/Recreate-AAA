"""SHA-256 helpers shared by every module that binds evidence to a digest.

The byte layout produced here is part of the retained attestation contract, so
these functions must stay behaviour-compatible with the artifacts already on
disk: canonical JSON is compact and key-sorted, and tree digests separate each
relative path from its content with a NUL byte.
"""

from __future__ import annotations

import hashlib
import json
import mmap
from pathlib import Path
from typing import Any, Iterable


CHUNK_BYTES = 1024 * 1024


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_file_with_size(path)[0]


def sha256_file_with_size(path: Path) -> tuple[str, int]:
    """Hash and count the same byte stream, without loading the whole file."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_BYTES), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def canonical_json_bytes(value: Any) -> bytes:
    """Encode a payload in the compact, key-sorted form used for every digest."""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def json_digest(value: Any) -> str:
    return sha256_bytes(canonical_json_bytes(value))


def update_with_file(digest: "hashlib._Hash", path: Path) -> None:
    """Stream a file into an existing digest without buffering it whole."""

    with path.open("rb") as source:
        source.seek(0, 2)
        size = source.tell()
        source.seek(0)
        if size:
            try:
                view = mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ)
            except (OSError, ValueError):
                pass
            else:
                with view:
                    digest.update(view)
                return
        for chunk in iter(lambda: source.read(CHUNK_BYTES), b""):
            digest.update(chunk)


def named_bytes_digest(entries: Iterable[tuple[str, Path]]) -> str:
    """Digest ``<name>\\0<bytes>\\0`` for each entry, in the order supplied.

    Callers own the walk and any per-file safety checks so that each subsystem
    keeps its own validation rules while sharing the digest layout.
    """

    digest = hashlib.sha256()
    for name, path in entries:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        update_with_file(digest, path)
        digest.update(b"\0")
    return digest.hexdigest()
