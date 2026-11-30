"""The cross-process heavy-job limiter shared by replays, review packets and evaluations."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

from bench_builder import heavy_jobs
from bench_builder.heavy_jobs import HeavyJobQueueTimeout, heavy_job, holders

REPO = Path(__file__).resolve().parents[1]
_HOLDER = """
import os, sys, time
from pathlib import Path
from bench_builder.heavy_jobs import heavy_job
release = Path(sys.argv[1])
with heavy_job(sys.argv[2]):
    Path(sys.argv[3]).write_text(str(os.getpid()))
    while not release.exists():
        time.sleep(0.05)
"""


class _Holder:
    """The holding interpreter. On Windows a venv's python.exe is a launcher, so the pid that
    holds the slot is the one the holder reports, not ``Popen.pid``."""

    def __init__(self, process: subprocess.Popen, pid: int):
        self.process, self.pid = process, pid

    def wait(self, timeout: float) -> int:
        return self.process.wait(timeout=timeout)


def _hold_in_another_process(tmp_path: Path, label: str) -> tuple[_Holder, Path]:
    name = "".join(c if c.isalnum() else "-" for c in label)
    release, ready = tmp_path / f"release-{name}", tmp_path / f"ready-{name}"
    process = subprocess.Popen([sys.executable, "-c", _HOLDER, str(release), label, str(ready)], cwd=REPO,
                               env={**os.environ, "PYTHONPATH": str(REPO)})
    deadline = time.monotonic() + 30
    while not ready.exists():
        assert process.poll() is None, "holder process exited early"
        assert time.monotonic() < deadline, "holder never acquired its slot"
        time.sleep(0.05)
    while not ready.read_text():
        time.sleep(0.01)
    return _Holder(process, int(ready.read_text())), release


def test_one_slot_serializes_jobs_across_processes_and_waiters_say_who_they_wait_for(tmp_path):
    holder, release = _hold_in_another_process(tmp_path, "replay_compare demo/run-1")
    try:
        reports: list[str] = []
        started = time.monotonic()
        with pytest.raises(HeavyJobQueueTimeout) as timeout:
            with heavy_job("evaluation replay demo/run-1", on_wait=reports.append, max_wait_seconds=1):
                pytest.fail("acquired a slot that another process holds")
        assert time.monotonic() - started < 10
        assert reports and reports[0].startswith("Queued for a headless-replay slot (1 allowed at a time")
        assert f"pid {holder.pid} replay_compare demo/run-1" in reports[0]
        assert heavy_jobs.LIMIT_ENV in reports[0]
        assert f"pid {holder.pid} replay_compare demo/run-1" in str(timeout.value)
        assert [record["label"] for record in holders()] == ["replay_compare demo/run-1"]

        release.touch()
        with heavy_job("evaluation replay demo/run-1", on_wait=reports.append, max_wait_seconds=30) as slot:
            assert slot.index == 0
            assert slot.queued_behind == [f"pid {holder.pid} replay_compare demo/run-1"]
            assert [record["pid"] for record in holders()] == [os.getpid()]
        assert holders() == []
    finally:
        release.touch()
        holder.wait(timeout=30)


def test_a_slot_held_by_a_killed_process_is_reclaimed_at_once(tmp_path):
    holder, _release = _hold_in_another_process(tmp_path, "independent review packet demo/run-2")
    os.kill(holder.pid, getattr(signal, "SIGKILL", signal.SIGTERM))  # SIGTERM terminates on Windows
    holder.wait(timeout=30)
    record_path = heavy_jobs.lock_dir() / heavy_jobs.REPLAY_SLOTS / "slot-0.json"
    assert json.loads(record_path.read_text())["pid"] == holder.pid  # the dead holder's leftover record

    assert holders() == []  # the free lock proves the record stale; it is removed
    assert not record_path.exists()
    started = time.monotonic()
    with heavy_job("replay_compare demo/run-2", max_wait_seconds=2):
        assert time.monotonic() - started < 2
        assert json.loads(record_path.read_text())["pid"] == os.getpid()


def test_a_dead_waiters_ticket_does_not_hold_up_the_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(heavy_jobs, "_TICKET_GRACE_SECONDS", 0.0)
    queue = heavy_jobs.lock_dir() / heavy_jobs.REPLAY_SLOTS / "queue"
    queue.mkdir(parents=True)
    # A waiter that died while queued leaves an older, unlocked ticket behind.
    (queue / f"{1:020d}-999999-deadbeef.ticket").write_text('{"pid": 999999}')
    with heavy_job("replay_compare demo/run-3", max_wait_seconds=2):
        assert list(queue.glob("*.ticket")) == []


def test_waiters_are_served_in_arrival_order(tmp_path):
    order: list[str] = []
    entered = threading.Event()
    release = threading.Event()

    def hold():
        with heavy_job("holder"):
            entered.set()
            release.wait(10)

    def wait(label: str):
        with heavy_job(label, poll_seconds=0.02, on_wait=lambda _message: None):
            order.append(label)

    threads = [threading.Thread(target=hold)]
    threads[0].start()
    assert entered.wait(10)
    for label in ("first", "second", "third"):
        thread = threading.Thread(target=wait, args=(label,))
        thread.start()
        threads.append(thread)
        time.sleep(0.2)  # tickets are ordered by arrival time
    release.set()
    for thread in threads:
        thread.join(10)
    assert order == ["first", "second", "third"]


def test_the_limit_is_configurable_and_nested_use_reuses_the_slot(tmp_path, monkeypatch):
    monkeypatch.setenv(heavy_jobs.LIMIT_ENV, "2")
    holder, release = _hold_in_another_process(tmp_path, "replay_compare demo/run-4")
    try:
        with heavy_job("independent review packet demo/run-4", max_wait_seconds=2) as outer:
            assert outer.index == 1
            with heavy_job("replay_compare demo/run-4", max_wait_seconds=0.5) as inner:
                assert inner is outer  # the packet's own replay must not queue behind the packet
            assert sorted(record["label"] for record in holders()) == [
                "independent review packet demo/run-4", "replay_compare demo/run-4"]
    finally:
        release.touch()
        holder.wait(timeout=30)

    monkeypatch.setenv(heavy_jobs.LIMIT_ENV, "lots")
    assert heavy_jobs.configured_limit() == heavy_jobs.DEFAULT_LIMIT


def test_status_cli_lists_holders(tmp_path, capsys):
    with heavy_job("replay_compare demo/run-5"):
        assert heavy_jobs.main([]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["limit"] == 1 and status["waiting"] == 0
    assert [record["label"] for record in status["holders"]] == ["replay_compare demo/run-5"]
