"""Bounded text readers with the same line boundaries as ``str.splitlines``."""

from collections.abc import Iterator
from pathlib import Path


_LINE_ENDINGS = ("\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")


def iter_text_lines(path: Path, *, chunk_chars: int = 64 * 1024) -> Iterator[str]:
    """Yield ``path.read_text(encoding='utf-8').splitlines()`` incrementally.

    TextIO handles UTF-8 and universal CR/CRLF newlines across read boundaries.
    A long logical line is assembled once; completed lines are never retained.
    """
    if chunk_chars <= 0:
        raise ValueError("chunk_chars must be positive")
    fragments: list[str] = []
    with path.open("r", encoding="utf-8") as source:
        for chunk in iter(lambda: source.read(chunk_chars), ""):
            lines = chunk.splitlines()
            tail = lines.pop() if not chunk.endswith(_LINE_ENDINGS) else None
            if lines and fragments:
                fragments.append(lines[0])
                lines[0] = "".join(fragments)
                fragments.clear()
            yield from lines
            if tail is not None:
                fragments.append(tail)
    if fragments:
        yield "".join(fragments)
