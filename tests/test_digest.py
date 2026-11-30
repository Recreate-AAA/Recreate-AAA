from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from bench_builder.util import digest


@pytest.mark.parametrize("payload", [b"", b"\x00\xff" * (digest.CHUNK_BYTES + 17)], ids=["empty", "multi-chunk"])
def test_file_digest_and_size_use_the_same_complete_stream(tmp_path, payload):
    source = tmp_path / "asset.bin"
    source.write_bytes(payload)
    expected = hashlib.sha256(payload).hexdigest()
    assert digest.sha256_file_with_size(source) == (expected, len(payload))
    assert digest.sha256_file(source) == expected


@pytest.mark.parametrize("payload", [b"", b"mapped payload" * 1024], ids=["empty", "mapped"])
def test_update_with_file_matches_sha256(tmp_path: Path, payload: bytes) -> None:
    source = tmp_path / "payload.bin"
    source.write_bytes(payload)
    actual = hashlib.sha256()

    digest.update_with_file(actual, source)

    assert actual.hexdigest() == hashlib.sha256(payload).hexdigest()


def test_update_with_file_falls_back_when_mapping_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"fallback payload" * (digest.CHUNK_BYTES // 8)
    source = tmp_path / "payload.bin"
    source.write_bytes(payload)

    def reject_mapping(*_args, **_kwargs):
        raise OSError("mapping unavailable")

    monkeypatch.setattr(digest.mmap, "mmap", reject_mapping)
    actual = hashlib.sha256()

    digest.update_with_file(actual, source)

    assert actual.hexdigest() == hashlib.sha256(payload).hexdigest()
