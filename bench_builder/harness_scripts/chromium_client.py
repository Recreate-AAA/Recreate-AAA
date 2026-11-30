#!/usr/bin/python3
"""Workspace client for the macOS Lite host Chromium broker."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.png\Z")


def _click(value: str) -> list[int]:
    try:
        x, y = (int(item) for item in value.split(",", 1))
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("click must be X,Y") from exc
    if not 0 <= x <= 8192 or not 0 <= y <= 8192:
        raise argparse.ArgumentTypeError("click coordinates are out of range")
    return [x, y]


def main() -> int:
    parser = argparse.ArgumentParser(prog="gbb-screenshot")
    parser.add_argument("output", help="PNG filename; written under candidate_screenshots/")
    parser.add_argument("--project", default=".", help="relative browser-ready project directory")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--wait-ms", type=int, default=750)
    parser.add_argument("--click", action="append", type=_click, default=[])
    parser.add_argument("--key", action="append", default=[])
    parser.add_argument("--timeout-seconds", type=int, default=None,
                        help="default: 60 plus the wait; the broker stops one screenshot after 45 s plus the wait")
    args = parser.parse_args()
    if not _NAME.fullmatch(args.output):
        parser.error("output must be a simple .png filename")
    if not 160 <= args.width <= 3840 or not 120 <= args.height <= 2160:
        parser.error("viewport is outside the supported range")
    if not 0 <= args.wait_ms <= 30_000:
        parser.error("wait-ms is outside the supported range")
    if args.timeout_seconds is None:
        args.timeout_seconds = 60 + (args.wait_ms + 999) // 1000
    if not 1 <= args.timeout_seconds <= 120:
        parser.error("timeout-seconds is outside the supported range")

    root = Path(__file__).resolve().parent
    requests = root / "requests"
    responses = root / "responses"
    if not (root / "ready").is_file():
        print("Chromium screenshot broker is not ready", file=sys.stderr)
        return 2
    request_id = uuid.uuid4().hex
    request_path = requests / f"{request_id}.json"
    temporary = requests / f".{request_id}.{os.getpid()}.tmp"
    response_path = responses / f"{request_id}.json"
    payload = {
        "schema": "program-bench.chromium-request.v1",
        "project": args.project,
        "output": args.output,
        "width": args.width,
        "height": args.height,
        "wait_ms": args.wait_ms,
        "clicks": args.click,
        "keys": args.key,
    }
    temporary.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, request_path)
    deadline = time.monotonic() + args.timeout_seconds
    while time.monotonic() < deadline:
        if response_path.is_file() and not response_path.is_symlink():
            try:
                response = json.loads(response_path.read_text(encoding="utf-8"))
            finally:
                response_path.unlink(missing_ok=True)
            if response.get("status") == "complete":
                print(str(response.get("path") or f"candidate_screenshots/{args.output}"))
                return 0
            print(str(response.get("error") or "Chromium screenshot failed"), file=sys.stderr)
            return 2
        time.sleep(0.1)
    started = not request_path.exists()
    request_path.unlink(missing_ok=True)
    if started:
        print(f"timed out after {args.timeout_seconds} s while the broker was still rendering this screenshot; "
              "retry with a larger --timeout-seconds, or check whether the page stalls while loading",
              file=sys.stderr)
    else:
        print(f"timed out after {args.timeout_seconds} s before the broker started this screenshot; it renders "
              "one at a time, so earlier requests were still running. Retry when they finish", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
