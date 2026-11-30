"""What the page asks the agent to do, kept in work/.inbox/ until the agent has done it.

    python -m recreate wait [--timeout SECONDS]    wait until the page sends something; print it and take it
    python -m recreate inbox                       what is waiting or in hand, without taking anything
    python -m recreate done ID [--failed REASON]   say that a request is finished (or why it could not be)

There is no other agent. A button on the page (send the analysis or the build to your agent, continue a build, ask
the agent to stop) writes one request here; the agent of the conversation that opened the page takes it with `wait`
and does that step itself, as the recording-to-game skill describes, then says `done` and waits for the next one.
The page shows a request as queued until it is taken, and running until it is done.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from recreate.project import WORK, emit

INBOX = WORK / ".inbox"
KINDS = ("analyze", "build", "continue", "stop")
CHECK = "Between steps, `uv run python -m recreate inbox` shows whether the page has asked you to stop."
WHAT = {
    "analyze": "Analyze the footage of {name}: run `{command}`, then write the contract as work/{name}/ANALYZE.md "
               "says, until `uv run python -m recreate handoff {name}` reports the handoff. " + CHECK,
    "build": "Build {name}: run `{command}`, then build the game as work/{name}/BUILD.md says, until "
             "`uv run python -m recreate status {name}` reports the build complete. " + CHECK,
    "continue": "Continue {job} of {name}: read work/{name}/BUILD.md and where the build stands "
                "(`uv run python -m recreate status {name}`), then work on what is still open until it reports the "
                "build complete. " + CHECK,
    "stop": "Stop working on {job} of {name}: leave the work as it stands, so a later request can go on from it, and "
            "run `uv run python -m recreate done ID --failed stopped` for the request you were working on.",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def requests() -> list[dict[str, Any]]:
    """Every request, oldest first."""
    if not INBOX.is_dir():
        return []
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(INBOX.glob("*.json"))]


def send(kind: str, task_id: str, *, name: str, job_id: str = "", command: str = "",
         options: dict[str, Any] | None = None) -> dict[str, Any]:
    """A request from the page for the recreation ``work/NAME`` (task ``task_id``): ``command`` is what the agent runs
    first, ``options`` what was chosen on the page. A second request of the same kind for the same thing while one
    waits replaces nothing: the one already waiting is returned."""
    if kind not in KINDS:
        raise ValueError(f"unknown request {kind!r}")
    for request in requests():
        if request["kind"] == kind and request["task_id"] == task_id and request.get("job_id", "") == job_id \
                and request["status"] in ("queued", "taken"):
            return request
    INBOX.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    request = {"id": f"{stamp}-{kind}", "kind": kind, "name": name, "task_id": task_id, "job_id": job_id,
               "command": command, "options": options or {}, "status": "queued", "created_at": _now(), "taken_at": None, "finished_at": None, "message": ""}
    _write(INBOX / f"{request['id']}.json", request)
    return request


def latest(kind: str, task_id: str, job_id: str = "") -> dict[str, Any] | None:
    """The newest request of this kind for this task (and job), whatever its state."""
    found = [r for r in requests() if r["kind"] == kind and r["task_id"] == task_id and r.get("job_id", "") == job_id]
    return found[-1] if found else None


def instruction(request: dict[str, Any]) -> str:
    job = request.get("job_id") or ""
    label = "the analysis" if job == "analysis" else f"build {job}" if job else "the build"
    text = WHAT[request["kind"]].format(name=request["name"], job=label, command=request.get("command") or "")
    return text + f" When it is finished, run `uv run python -m recreate done {request['id']}` (with --failed REASON if it could not be done)."


def withdraw(request_id: str) -> dict[str, Any] | None:
    """Take back a request the agent has not taken yet; returns it, or None when it was taken already."""
    path = INBOX / f"{request_id}.json"
    request = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    if request is None or request["status"] != "queued":
        return None
    request.update(status="withdrawn", finished_at=_now(), message="withdrawn on the page before your agent took it")
    _write(path, request)
    return request


def _take(request: dict[str, Any]) -> dict[str, Any]:
    request = {**request, "status": "taken", "taken_at": _now()}
    _write(INBOX / f"{request['id']}.json", request)
    return request


def wait(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate wait", description="wait for the page's next request")
    parser.add_argument("--timeout", type=float, default=0, help="give up after this many seconds (default: wait on)")
    args = parser.parse_args(argv)
    deadline = time.monotonic() + args.timeout if args.timeout else None
    while True:
        queued = [r for r in requests() if r["status"] == "queued"]
        stops = [r for r in queued if r["kind"] == "stop"]                 # a stop goes before anything else
        if stops or queued:
            request = _take((stops or queued)[0])
            emit({**request, "instruction": instruction(request)})
            return 0
        if deadline is not None and time.monotonic() > deadline:
            emit({"status": "nothing", "message": "the page has sent nothing"})
            return 0
        time.sleep(1)


def inbox(argv: list[str]) -> int:
    emit([{**r, "instruction": instruction(r)} for r in requests() if r["status"] in ("queued", "taken")])
    return 0


def done(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate done", description="finish a request from the page")
    parser.add_argument("id")
    parser.add_argument("--failed", default="", help="why it could not be done")
    args = parser.parse_args(argv)
    path = INBOX / f"{args.id}.json"
    if not path.is_file():
        raise SystemExit(f"no request {args.id}: `python -m recreate inbox` lists them")
    request = json.loads(path.read_text(encoding="utf-8"))
    request.update(status="failed" if args.failed else "done", finished_at=_now(), message=args.failed)
    _write(path, request)
    emit(request)
    return 0
