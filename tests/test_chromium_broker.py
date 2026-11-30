from __future__ import annotations

import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from bench_builder.chromium_broker import (
    BROKER_SCHEMA,
    ChromiumBrokerError,
    ChromiumScreenshotBroker,
    _bounded_request,
    _serve_project,
)


def _request(**updates):
    value = {
        "schema": "program-bench.chromium-request.v1",
        "project": ".",
        "output": "current.png",
        "width": 1280,
        "height": 720,
        "wait_ms": 100,
        "clicks": [[640, 360]],
        "keys": ["ArrowLeft"],
    }
    value.update(updates)
    return value


def test_request_allows_internal_npm_links(tmp_path: Path):
    if os.name == "nt":
        pytest.skip("POSIX symlink behavior")
    candidate = tmp_path / "candidate"
    (candidate / "node_modules" / "pkg").mkdir(parents=True)
    (candidate / "node_modules" / "pkg" / "cli.js").write_text("", encoding="utf-8")
    (candidate / "node_modules" / ".bin").mkdir()
    link = candidate / "node_modules" / ".bin" / "pkg"
    link.symlink_to("../pkg/cli.js")
    (candidate / "index.html").write_text("<canvas></canvas>", encoding="utf-8")

    assert _bounded_request(candidate.resolve(), _request())["project"] == candidate.resolve()


def test_request_rejects_host_paths_and_unbounded_actions(tmp_path: Path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "index.html").write_text("ok", encoding="utf-8")

    with pytest.raises(ChromiumBrokerError, match="relative directory"):
        _bounded_request(candidate.resolve(), _request(project=str(tmp_path)))
    with pytest.raises(ChromiumBrokerError, match="simple PNG"):
        _bounded_request(candidate.resolve(), _request(output="../escape.png"))
    with pytest.raises(ChromiumBrokerError, match="key actions"):
        _bounded_request(candidate.resolve(), _request(keys=["x"] * 33))


def test_static_server_never_follows_workspace_links(tmp_path: Path):
    if os.name == "nt":
        pytest.skip("openat no-follow server is POSIX-specific")
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text("safe", encoding="utf-8")
    private = tmp_path / "private.txt"
    private.write_text("secret", encoding="utf-8")
    (project / "escape.txt").symlink_to(private)

    with _serve_project(project) as url:
        assert urllib.request.urlopen(url, timeout=2).read() == b"safe"
        with pytest.raises(urllib.error.HTTPError) as rejected:
            urllib.request.urlopen(url.replace("index.html", "escape.txt"), timeout=2)
        assert rejected.value.code == 404


def test_workspace_client_round_trips_through_broker(tmp_path: Path, monkeypatch):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "index.html").write_text("<canvas></canvas>", encoding="utf-8")
    executable = candidate / ".runtime" / "toolchain" / "chromium"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"browser")

    def fake_worker(self):
        (self.root / "ready").write_text(BROKER_SCHEMA + "\n", encoding="utf-8")
        self._ready.set()
        while not self._stop.wait(0.01):
            self._poll(object())

    monkeypatch.setattr(ChromiumScreenshotBroker, "_run", fake_worker)
    monkeypatch.setattr(
        ChromiumScreenshotBroker,
        "_render",
        lambda _self, _browser, _request: b"fake-png",
    )
    broker = ChromiumScreenshotBroker(candidate, executable)
    broker.start()
    try:
        completed = subprocess.run(
            (
                sys.executable,
                str(broker.root / "gbb-screenshot"),
                "current.png",
                "--click",
                "10,20",
                "--key",
                "ArrowRight",
            ),
            cwd=candidate,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    finally:
        broker.stop()

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "candidate_screenshots/current.png"
    assert (candidate / "candidate_screenshots" / "current.png").read_bytes() == b"fake-png"
    assert broker.summary() == {
        "schema": BROKER_SCHEMA,
        "status": "verified",
        "backend": "host-playwright-loopback",
        "network": "exact-loopback-origin-only",
        "request_count": 1,
        "successful_screenshots": 1,
    }
    broker.cleanup()
    assert not broker.root.exists()
