"""Response-only compatibility for offline Direct WebGame modules."""

from __future__ import annotations

import json
from pathlib import Path
import re


_IMPORT_MAP_TAG = re.compile(r"<script\b[^>]*\btype\s*=\s*['\"]importmap['\"]", re.I)
_HEAD_END = re.compile(r"</head\s*>", re.I)


def direct_webgame_index(root: Path) -> bytes:
    """Return index.html with Harness dependency mappings, without editing disk."""

    index = root / "index.html"
    original = index.read_bytes()
    if not (root / "node_modules" / "three" / "build" / "three.module.js").is_file():
        return original
    try:
        html = original.decode("utf-8")
    except UnicodeDecodeError:
        return original
    if _IMPORT_MAP_TAG.search(html):
        return original
    imports = {
        "three": "/node_modules/three/build/three.module.js",
        "three/addons/": "/node_modules/three/examples/jsm/",
    }
    tag = (
        '<script type="importmap">'
        + json.dumps({"imports": imports}, sort_keys=True, separators=(",", ":"))
        + "</script>"
    )
    match = _HEAD_END.search(html)
    if match is None:
        html = tag + html
    else:
        html = html[: match.start()] + tag + html[match.start() :]
    return html.encode("utf-8")
