"""Cross-process limit on concurrent heavy jobs (headless replays and review packets).

Builder replays (``replay_compare``), independent-review packets and evaluation replays run in
different processes: the build worker, per-build MCP servers and the web server's workers.
When they overlapped they slowed each other down (capture gaps, late inputs). Each heavy job
now holds one of ``limit`` slots, an exclusive lock on ``<lock dir>/<name>/slot-N.lock``.

The operating system releases the lock of a process that dies, so a crashed holder never
wedges the queue; its leftover holder record is removed or replaced. Waiters hold a locked
ticket in ``queue/`` and are served in arrival order; tickets left by dead waiters are
reclaimed the same way. Waiters report that they are queued, and behind whom.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from typing import Any, BinaryIO, Callable, Iterator

LIMIT_ENV = "GBB_HEAVY_JOB_LIMIT"
LOCK_DIR_ENV = "GBB_HEAVY_JOB_LOCK_DIR"
DEFAULT_LIMIT = 1
REPLAY_SLOTS = "headless-replay"
POLL_SECONDS = 0.5
REPORT_EVERY_SECONDS = 30.0
# A ticket is created before it is locked; never treat a younger one as abandoned.
_TICKET_GRACE_SECONDS = 5.0
_DEFAULT_LOCK_DIR = Path(__file__).resolve().parents[1] / "runs" / ".locks"
_held = threading.local()


class HeavyJobQueueTimeout(TimeoutError):
    """No slot became free within the caller's waiting limit."""


@dataclass
class HeavyJobSlot:
    name: str
    index: int
    label: str
    waited_seconds: float = 0.0
    queued_behind: list[str] = field(default_factory=list)


def lock_dir() -> Path:
    return Path(os.environ.get(LOCK_DIR_ENV) or _DEFAULT_LOCK_DIR).expanduser()


def configured_limit() -> int:
    raw = str(os.environ.get(LIMIT_ENV) or "").strip()
    if not raw:
        return DEFAULT_LIMIT
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    print(f"Ignoring {LIMIT_ENV}={raw!r}: expected a positive integer; using {DEFAULT_LIMIT}.",
          file=sys.stderr, flush=True)
    return DEFAULT_LIMIT


def _try_lock(stream: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(stream: BinaryIO) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _open_lock_file(path: Path) -> BinaryIO:
    stream = path.open("a+b")
    if os.name == "nt" and stream.tell() == 0:
        stream.write(b"\0")  # msvcrt locks a byte range; give it one byte to lock
        stream.flush()
    return stream


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        return True  # os.kill(pid, 0) would terminate the process on Windows
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_record(path: Path) -> dict[str, Any] | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _describe(record: dict[str, Any] | None) -> str:
    if not record:
        return "an unidentified job"
    description = f"pid {record.get('pid')} {record.get('label') or 'heavy job'}"
    started = record.get("started_unix")
    if isinstance(started, (int, float)):
        description += f" (running {max(0, int(time.time() - started))} s)"
    return description


def _running(directory: Path) -> list[dict[str, Any]]:
    """Holder records of live processes, read without touching the locks (for waiters)."""
    records = (_read_record(path) for path in sorted(directory.glob("slot-*.json")))
    return [record for record in records if record and _pid_alive(record.get("pid"))]


def holders(name: str = REPLAY_SLOTS, *, root: Path | None = None) -> list[dict[str, Any]]:
    """Records of the jobs holding a slot now.

    A slot whose lock is free belongs to nobody: its leftover record (a holder that died
    without cleaning up) is reclaimed while the lock is briefly held, so it cannot erase
    the record of a job that acquires the slot at the same moment.
    """
    directory = (root or lock_dir()) / name
    result = []
    for lock_path in sorted(directory.glob("slot-*.lock")):
        record_path = lock_path.with_suffix(".json")
        with _open_lock_file(lock_path) as stream:
            if _try_lock(stream):
                record_path.unlink(missing_ok=True)
                _unlock(stream)
                continue
        result.append(_read_record(record_path) or {"slot": lock_path.stem, "label": "unidentified job"})
    return result


def _live_tickets(queue: Path, own: str) -> list[str]:
    """Waiting tickets in arrival order; tickets whose owner died are deleted."""
    names = []
    for path in sorted(queue.glob("*.ticket")):
        if path.name != own:
            try:
                fresh = time.time() - path.stat().st_mtime < _TICKET_GRACE_SECONDS
            except FileNotFoundError:
                continue
            if not fresh:
                try:
                    with path.open("rb") as stream:
                        dead = _try_lock(stream)  # the owner no longer holds it: it died
                        if dead:
                            _unlock(stream)
                    if dead:
                        # Closed first: Windows refuses to delete a file that is still open.
                        path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
        names.append(path.name)
    return names


def _waiting_message(name: str, limit: int, position: int, record_holders: list[dict[str, Any]]) -> str:
    running = "; ".join(_describe(record) for record in record_holders) or "a job that is finishing"
    ahead = f"{position} job{'s' if position != 1 else ''} ahead in the queue; " if position else ""
    return (f"Queued for a {name} slot ({limit} allowed at a time, set {LIMIT_ENV} to change): "
            f"{ahead}running: {running}.")


def _default_report(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


@contextmanager
def heavy_job(
    label: str,
    *,
    name: str = REPLAY_SLOTS,
    limit: int | None = None,
    root: Path | None = None,
    on_wait: Callable[[str], None] | None = None,
    max_wait_seconds: float | None = None,
    poll_seconds: float = POLL_SECONDS,
    report_every_seconds: float = REPORT_EVERY_SECONDS,
    only_when_configured: bool = False,
) -> Iterator[HeavyJobSlot]:
    """Hold one of ``limit`` cross-process slots for the duration of the block.

    Nested use in the same thread reuses the slot already held, so a review packet that
    runs a replay does not wait for itself. ``on_wait`` receives a human-readable status
    when the job starts waiting and every ``report_every_seconds`` after that.
    ``only_when_configured`` callers (evaluation replays, which ran unlimited before the
    limiter existed) take a slot only when ``GBB_HEAVY_JOB_LIMIT`` is set.
    """
    report = on_wait or _default_report
    root = (root or lock_dir()).expanduser()
    key = (str(root.resolve()), name)
    held: dict[tuple[str, str], HeavyJobSlot] = getattr(_held, "slots", None) or {}
    _held.slots = held
    if key in held:
        yield held[key]
        return
    if only_when_configured and not str(os.environ.get(LIMIT_ENV) or "").strip():
        yield HeavyJobSlot(name, -1, label)
        return
    limit = limit or configured_limit()
    directory = root / name
    queue = directory / "queue"
    try:
        queue.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        report(f"Heavy-job limiter unavailable ({exc}); running {label} without a slot.")
        yield HeavyJobSlot(name, -1, label)
        return
    started = time.monotonic()
    ticket_name = f"{time.time_ns():020d}-{os.getpid()}-{secrets.token_hex(4)}.ticket"
    ticket_path = queue / ticket_name
    try:
        ticket = ticket_path.open("x+b")
    except OSError as exc:
        report(f"Heavy-job limiter unavailable ({exc}); running {label} without a slot.")
        yield HeavyJobSlot(name, -1, label)
        return
    slot_stream: BinaryIO | None = None
    slot = HeavyJobSlot(name, -1, label)
    try:
        _try_lock(ticket)
        ticket.write(json.dumps({"pid": os.getpid(), "label": label}).encode("utf-8"))
        ticket.flush()
        next_report = 0.0
        while slot_stream is None:
            tickets = _live_tickets(queue, ticket_name)
            position = tickets.index(ticket_name) if ticket_name in tickets else 0
            if position < limit:
                for index in range(limit):
                    stream = _open_lock_file(directory / f"slot-{index}.lock")
                    if _try_lock(stream):
                        slot_stream, slot.index = stream, index
                        break
                    stream.close()
            if slot_stream is not None:
                break
            waited = time.monotonic() - started
            current = _running(directory)
            for record in current:
                description = f"pid {record.get('pid')} {record.get('label') or 'heavy job'}"
                if description not in slot.queued_behind:
                    slot.queued_behind.append(description)
            if max_wait_seconds is not None and waited >= max_wait_seconds:
                raise HeavyJobQueueTimeout(
                    f"No {name} slot became free within {int(max_wait_seconds)} s. "
                    + _waiting_message(name, limit, position, current))
            if waited >= next_report:
                report(_waiting_message(name, limit, position, current))
                next_report = waited + report_every_seconds
            time.sleep(poll_seconds)
    finally:
        _unlock(ticket)
        ticket.close()
        ticket_path.unlink(missing_ok=True)
    slot.waited_seconds = round(time.monotonic() - started, 1)
    record_path = directory / f"slot-{slot.index}.json"
    record = {
        "pid": os.getpid(), "label": label, "name": name, "slot": slot.index,
        "started_unix": round(time.time(), 3),
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "waited_seconds": slot.waited_seconds,
    }
    try:
        temporary = directory / f".slot-{slot.index}.{os.getpid()}.tmp"
        temporary.write_text(json.dumps(record) + "\n", encoding="utf-8")
        os.replace(temporary, record_path)
    except OSError:
        pass  # the record only explains the queue; the lock is what limits concurrency
    held[key] = slot
    try:
        yield slot
    finally:
        held.pop(key, None)
        # Remove the record while still holding the lock, so it never erases the next holder's.
        if (_read_record(record_path) or {}).get("pid") == os.getpid():
            record_path.unlink(missing_ok=True)
        _unlock(slot_stream)
        slot_stream.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show who holds or waits for heavy-job slots.")
    parser.add_argument("--name", default=REPLAY_SLOTS)
    args = parser.parse_args(argv)
    directory = lock_dir() / args.name
    queue = directory / "queue"
    waiting = _live_tickets(queue, "") if queue.is_dir() else []
    print(json.dumps({"lock_dir": str(directory), "limit": configured_limit(),
                      "holders": holders(args.name), "waiting": len(waiting)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
