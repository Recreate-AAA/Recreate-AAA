import json
import subprocess
import sys
from urllib.request import urlopen
from types import SimpleNamespace

import pytest

from bench_builder import runtime_adapter
from bench_builder import webgame_playwright
from bench_builder.runtime_adapter import runtime_adapter_for_source


class _FakeRoute:
    def __init__(self, url):
        self.request = SimpleNamespace(url=url)
        self.continued = False
        self.aborted_with = None

    def continue_(self):
        self.continued = True

    def abort(self, error_code=None):
        self.aborted_with = error_code


class _FakeContext:
    def __init__(self):
        self.routes = []
        self.websocket_routes = []
        self.listeners = {}

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    def route_web_socket(self, pattern, handler):
        self.websocket_routes.append((pattern, handler))

    def on(self, name, handler):
        self.listeners[name] = handler


class _FakeBrowser:
    def __init__(self):
        self.context_kwargs = None

    def new_context(self, **kwargs):
        self.context_kwargs = kwargs
        return _FakeContext()


class _FakePage:
    def __init__(self):
        self.listeners = {}

    def on(self, name, handler):
        self.listeners[name] = handler


class _FakeWebSocketRoute:
    def __init__(self, url):
        self.url = url
        self.connected = False
        self.closed = None

    def connect_to_server(self):
        self.connected = True

    def close(self, **kwargs):
        self.closed = kwargs


def test_playwright_static_server_uses_direct_webgame_import_map(tmp_path):
    original = b"<!doctype html><html><head></head><body></body></html>"
    (tmp_path / "index.html").write_bytes(original)
    module = tmp_path / "node_modules" / "three" / "build" / "three.module.js"
    module.parent.mkdir(parents=True)
    module.write_text("export const Scene = class {};", encoding="utf-8")

    with webgame_playwright._serve(tmp_path) as url:
        with urlopen(url, timeout=5) as response:
            served = response.read().decode("utf-8")

    assert '"three":"/node_modules/three/build/three.module.js"' in served
    assert (tmp_path / "index.html").read_bytes() == original




def test_webgame_adapter_uses_project_owned_playwright_cli(tmp_path):
    adapter = runtime_adapter_for_source("threejs")
    assert adapter is not None

    operation = adapter.start_recording(
        project=tmp_path,
        artifacts=tmp_path / "artifacts",
    )

    assert operation.argv[:4] == (
        sys.executable,
        "-m",
        "bench_builder.webgame_playwright",
        "record",
    )
    assert "browser" not in operation.argv
    assert "--trajectory" in operation.argv
    assert "--video" in operation.argv
    assert "--judge-trajectory" in operation.argv
    assert "--metadata" in operation.argv
    assert "--diagnostics" in operation.argv
    assert str(
        (tmp_path / "artifacts" / "recording.diagnostics.json").resolve()
    ) in operation.argv
    assert str((tmp_path / "artifacts" / "recording.webm").resolve()) in operation.argv
    assert operation.required_tools == ("python-playwright", "chromium")


def test_playwright_context_blocks_service_workers():
    from bench_builder.webgame_playwright import _new_isolated_context

    browser = _FakeBrowser()
    context = _new_isolated_context(browser, viewport={"width": 1280, "height": 720})

    assert isinstance(context, _FakeContext)
    assert browser.context_kwargs == {
        "service_workers": "block",
        "viewport": {"width": 1280, "height": 720},
    }


def test_playwright_network_guard_allows_only_exact_loopback_origin():
    from bench_builder.webgame_playwright import _install_network_guard

    context = _FakeContext()
    diagnostics = []
    _install_network_guard(
        context,
        origin="http://127.0.0.1:43127",
        diagnostics=diagnostics,
    )

    assert context.routes[0][0] == "**/*"
    route_handler = context.routes[0][1]
    cases = {
        "http://127.0.0.1:43127/index.html": True,
        "http://127.0.0.1:43127/assets/game.js": True,
        "data:text/plain,ok": True,
        "blob:http://127.0.0.1:43127/8f1aa81a": True,
        "about:blank": True,
        "https://example.com/game.js": False,
        "http://localhost:43127/game.js": False,
        "http://127.0.0.1:43128/game.js": False,
        "file:///C:/secret.txt": False,
        "file://server/share/secret.txt": False,
        "blob:https://example.com/8f1aa81a": False,
    }

    for url, allowed in cases.items():
        route = _FakeRoute(url)
        route_handler(route)
        assert route.continued is allowed, url
        assert (route.aborted_with == "blockedbyclient") is (not allowed), url

    blocked = [item for item in diagnostics if item["kind"] == "request_blocked"]
    assert len(blocked) == sum(not allowed for allowed in cases.values())
    assert {item["url"] for item in blocked} >= {
        "https://example.com/game.js",
        "http://127.0.0.1:43128/game.js",
        "file:///C:/secret.txt",
    }

    assert context.websocket_routes[0][0] == "**/*"
    websocket_handler = context.websocket_routes[0][1]
    websocket_cases = {
        "ws://127.0.0.1:43127/state": True,
        "wss://127.0.0.1:43127/state": False,
        "ws://localhost:43127/state": False,
        "ws://127.0.0.1:43128/state": False,
        "wss://example.com/state": False,
    }
    for url, allowed in websocket_cases.items():
        route = _FakeWebSocketRoute(url)
        websocket_handler(route)
        assert route.connected is allowed, url
        assert (route.closed == {"code": 1008, "reason": "outside_loopback_origin"}) is (
            not allowed
        ), url

    websocket_blocked = [
        item for item in diagnostics if item["kind"] == "websocket_blocked"
    ]
    assert len(websocket_blocked) == sum(
        not allowed for allowed in websocket_cases.values()
    )


def test_signal_waits_support_play_stop_and_replay_start(tmp_path):
    from bench_builder.webgame_playwright import _wait_for_signal, parse_args

    signal = tmp_path / "signal.json"
    signal.write_text('{"requested":true}\n', encoding="utf-8")
    _wait_for_signal(signal, 1, action="play stop")

    with pytest.raises(TimeoutError, match="replay start"):
        _wait_for_signal(tmp_path / "missing.json", 0, action="replay start")

    play = parse_args(
        [
            "launch",
            "--project",
            str(tmp_path),
            "--stop-signal",
            str(tmp_path / "stop.json"),
            "--headed",
            "--display",
            ":99",
            "--kiosk",
        ]
    )
    replay = parse_args(
        [
            "replay",
            "--project",
            str(tmp_path),
            "--trajectory",
            str(tmp_path / "track.jsonl"),
            "--trace",
            str(tmp_path / "trace.zip"),
            "--screenshot",
            str(tmp_path / "frame.png"),
            "--start-signal",
            str(tmp_path / "start.json"),
            "--headed",
            "--display",
            ":99",
            "--kiosk",
        ]
    )

    assert play.stop_signal == tmp_path / "stop.json"
    assert replay.start_signal == tmp_path / "start.json"
    assert not play.headless and not replay.headless
    assert play.display == replay.display == ":99"
    assert play.kiosk and replay.kiosk


def test_headed_kiosk_launch_is_bound_to_requested_x_display(monkeypatch):
    from bench_builder import webgame_playwright

    calls = []

    class Chromium:
        def launch(self, **kwargs):
            calls.append(kwargs)
            return object()

    playwright = SimpleNamespace(chromium=Chromium())
    monkeypatch.setattr(webgame_playwright.os, "environ", {"PATH": "/usr/bin"})

    webgame_playwright._launch_chromium(
        playwright,
        headless=False,
        display=":99",
        kiosk=True,
    )

    assert calls == [
        {
            "headless": False,
            "env": {"PATH": "/usr/bin", "DISPLAY": ":99"},
            "args": [
                "--kiosk",
                "--window-position=0,0",
                "--window-size=1280,720",
            ],
        }
    ]

    calls.clear()
    webgame_playwright._launch_chromium(
        playwright,
        headless=False,
        display=None,
        kiosk=False,
    )
    assert calls == [{"headless": False}]

    with pytest.raises(ValueError, match="headless Chromium"):
        webgame_playwright._launch_chromium(
            playwright,
            headless=True,
            display=":99",
            kiosk=False,
        )




def test_playwright_classifies_only_guard_blocked_third_party_resource_noise():
    from bench_builder.webgame_playwright import _install_page_diagnostics

    diagnostics = [
        {
            "kind": "request_blocked",
            "url": "https://www.google-analytics.com/analytics.js",
            "reason": "outside_loopback_origin",
        }
    ]
    page = _FakePage()
    _install_page_diagnostics(page, diagnostics)

    page.listeners["console"](
        SimpleNamespace(
            type="error",
            text="Failed to load resource: net::ERR_BLOCKED_BY_CLIENT.Inspector",
            location={"url": "https://www.google-analytics.com/analytics.js"},
        )
    )
    page.listeners["console"](
        SimpleNamespace(
            type="error",
            text="game state exploded",
            location={"url": "http://127.0.0.1:43127/game.js"},
        )
    )

    assert [item["kind"] for item in diagnostics] == [
        "request_blocked",
        "network_guard_console",
        "console_error",
    ]
    assert diagnostics[1]["reason"] == "blocked_third_party_resource"




def test_replay_cli_accepts_complete_retained_session_outputs(tmp_path):
    from bench_builder.webgame_playwright import parse_args

    parsed = parse_args(
        [
            "replay",
            "--project",
            str(tmp_path / "project"),
            "--trajectory",
            str(tmp_path / "track.jsonl"),
            "--trace",
            str(tmp_path / "recording.trace.zip"),
            "--screenshot",
            str(tmp_path / "recording.png"),
            "--video",
            str(tmp_path / "recording.webm"),
            "--judge-trajectory",
            str(tmp_path / "input.jsonl"),
            "--metadata",
            str(tmp_path / "session_metadata.json"),
        ]
    )

    assert parsed.video == tmp_path / "recording.webm"
    assert parsed.judge_trajectory == tmp_path / "input.jsonl"
    assert parsed.metadata == tmp_path / "session_metadata.json"


def test_replay_cli_can_label_a_retained_reference_session(tmp_path):
    from bench_builder.webgame_playwright import parse_args

    parsed = parse_args(
        [
            "replay",
            "--project",
            str(tmp_path / "project"),
            "--trajectory",
            str(tmp_path / "track.jsonl"),
            "--trace",
            str(tmp_path / "recording.trace.zip"),
            "--screenshot",
            str(tmp_path / "recording.png"),
            "--video",
            str(tmp_path / "recording.webm"),
            "--judge-trajectory",
            str(tmp_path / "input.jsonl"),
            "--metadata",
            str(tmp_path / "session_metadata.json"),
            "--source-kind",
            "program-bench-reference",
        ]
    )

    assert parsed.source_kind == "program-bench-reference"


def test_webgame_preflight_checks_installed_browser_without_starting_playwright(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text(
        '<script type="module" src="main.js"></script>', encoding="utf-8"
    )
    calls = []

    def installed_browser(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=(
                "Playwright version: 1.62.0\n"
                "  Browsers:\n"
                "    C:\\cache\\ms-playwright\\chromium-1234\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(runtime_adapter.importlib.metadata, "version", lambda _name: "1.62.0")
    monkeypatch.setattr(runtime_adapter.subprocess, "run", installed_browser)

    adapter = runtime_adapter_for_source("threejs")
    assert adapter is not None
    preflight = adapter.preflight(project=project, artifacts=tmp_path / "artifacts")

    assert preflight.ready
    assert calls[0][0] == (sys.executable, "-m", "playwright", "install", "--list")
    assert calls[0][1]["timeout"] == 30


def test_frontend_playwright_install_uses_fixed_argv_and_rechecks_browser(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[-1] == "chromium":
            return subprocess.CompletedProcess(argv, 0, stdout="installed", stderr="")
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=(
                "Playwright version: 1.62.0\n"
                "  Browsers:\n"
                "    C:\\cache\\ms-playwright\\chromium-1234\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(runtime_adapter.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(runtime_adapter.importlib.metadata, "version", lambda _name: "1.62.0")
    monkeypatch.setattr(runtime_adapter.subprocess, "run", fake_run)

    report = runtime_adapter.install_playwright_chromium(timeout_seconds=120)

    assert report.ready
    assert calls[0][0] == (sys.executable, "-m", "playwright", "install", "chromium")
    assert calls[0][1] == {
        "capture_output": True,
        "text": True,
        "timeout": 120,
        "check": False,
    }
    assert calls[1][0] == (sys.executable, "-m", "playwright", "install", "--list")


def test_frontend_playwright_install_fails_closed_on_timeout(monkeypatch):
    monkeypatch.setattr(runtime_adapter.importlib.util, "find_spec", lambda _name: object())

    def time_out(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(["playwright"], 60)

    monkeypatch.setattr(runtime_adapter.subprocess, "run", time_out)

    report = runtime_adapter.install_playwright_chromium(timeout_seconds=60)

    assert not report.ready
    assert report.status == "failed"
    assert report.missing_tools == ("chromium",)
    assert "timed out" in report.message


def test_frontend_playwright_install_requires_verified_chromium(monkeypatch):
    calls = 0

    def fake_run(argv, **_kwargs):
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(argv, 0, stdout="installed", stderr="")

    monkeypatch.setattr(runtime_adapter.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(runtime_adapter.importlib.metadata, "version", lambda _name: "1.62.0")
    monkeypatch.setattr(runtime_adapter.subprocess, "run", fake_run)

    report = runtime_adapter.install_playwright_chromium()

    assert calls == 2
    assert not report.ready
    assert report.missing_tools == ("chromium",)
    assert "verification did not pass" in report.message


def test_webgame_stop_operation_matches_the_playwright_cli_contract(tmp_path):
    from bench_builder.webgame_playwright import parse_args

    adapter = runtime_adapter_for_source("threejs")
    assert adapter is not None
    operation = adapter.stop_recording(
        project=tmp_path / "project",
        artifacts=tmp_path / "artifacts",
    )

    assert "--project" not in operation.argv
    parsed = parse_args(operation.argv[3:])
    assert parsed.command == "stop"
    assert parsed.stop_signal == (tmp_path / "artifacts" / "stop-recording.json").resolve()


def test_webgame_preflight_blocks_unbuilt_bundler_source(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text(
        '<main id="root"></main><script type="module" src="src/main.tsx"></script>',
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_adapter.importlib.metadata, "version", lambda _name: "1.62.0")
    monkeypatch.setattr(
        runtime_adapter.subprocess,
        "run",
        lambda argv, **_kwargs: subprocess.CompletedProcess(
            argv,
            0,
            stdout="Playwright version: 1.62.0\n  Browsers:\n    /cache/chromium-1234\n",
            stderr="",
        ),
    )

    adapter = runtime_adapter_for_source("threejs")
    assert adapter is not None
    preflight = adapter.preflight(project=project, artifacts=tmp_path / "artifacts")

    assert not preflight.ready
    assert "browser-ready-webgame" in preflight.missing_tools
    assert "isolated environment" in preflight.diagnostics[0]


def test_webgame_operation_prefers_existing_static_dist(tmp_path):
    project = tmp_path / "project"
    dist = project / "dist"
    dist.mkdir(parents=True)
    (project / "index.html").write_text(
        '<script type="module" src="src/main.tsx"></script>', encoding="utf-8"
    )
    (dist / "index.html").write_text(
        '<script type="module" src="assets/main.js"></script>', encoding="utf-8"
    )

    adapter = runtime_adapter_for_source("threejs")
    assert adapter is not None
    operation = adapter.start_recording(project=project, artifacts=tmp_path / "artifacts")
    project_arg = operation.argv[operation.argv.index("--project") + 1]

    assert project_arg == str(dist.resolve())


def test_playwright_trajectory_jsonl_is_deterministic_and_replayable(tmp_path):
    from bench_builder.webgame_playwright import _load_trajectory, write_trajectory

    trajectory = tmp_path / "track.jsonl"
    events = [
        {"type": "keyboard", "action": "down", "key": "ArrowRight", "timestamp_ms": 12.34567},
        {"type": "keyboard", "action": "up", "key": "ArrowRight", "timestamp_ms": 28.0},
    ]

    write_trajectory(trajectory, url="http://127.0.0.1:4321/index.html", events=events)

    lines = trajectory.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {
        "schema_version": 1,
        "type": "metadata",
        "url": "http://127.0.0.1:4321/index.html",
    }
    assert json.loads(lines[1])["timestamp_ms"] == 12.346
    assert _load_trajectory(trajectory)[0] == [
        {"action": "down", "key": "ArrowRight", "timestamp_ms": 12.346, "type": "keyboard"},
        {"action": "up", "key": "ArrowRight", "timestamp_ms": 28.0, "type": "keyboard"},
    ]


def test_playwright_trajectory_persists_recording_stop_timestamp(tmp_path):
    from bench_builder.webgame_playwright import _load_trajectory, write_trajectory

    trajectory = tmp_path / "track.jsonl"
    write_trajectory(
        trajectory,
        url="http://127.0.0.1:4321/index.html",
        events=[
            {"type": "keyboard", "action": "down", "key": "w", "timestamp_ms": 250.0},
            {"type": "keyboard", "action": "up", "key": "w", "timestamp_ms": 2750.0},
        ],
        stop_timestamp_ms=4500.0,
    )

    metadata = json.loads(trajectory.read_text(encoding="utf-8").splitlines()[0])
    assert metadata["stop_timestamp_ms"] == 4500.0
    _events, stop_timestamp_ms = _load_trajectory(trajectory)
    assert stop_timestamp_ms == 4500.0


def test_playwright_trajectory_persists_a_bounded_math_random_seed(tmp_path):
    from bench_builder.webgame_playwright import read_trajectory_determinism, write_trajectory

    trajectory = tmp_path / "track.jsonl"
    write_trajectory(
        trajectory,
        url="http://127.0.0.1:4321/index.html",
        events=[],
        stop_timestamp_ms=3_000.0,
        random_seed=12345,
        policy_version="webgame-auto-v1",
    )

    assert read_trajectory_determinism(trajectory) == {
        "math_random_seed": 12345,
        "policy_version": "webgame-auto-v1",
    }
















def test_playwright_writes_gamegym_judge_trajectory(tmp_path):
    from bench_builder.webgame_playwright import write_gamegym_trajectory

    trajectory = tmp_path / "input.jsonl"
    write_gamegym_trajectory(
        trajectory,
        events=[
            {"type": "keyboard", "action": "down", "key": "w", "timestamp_ms": 10.0},
            {"type": "pointer", "action": "move", "x": 20, "y": 30, "timestamp_ms": 12.5},
        ],
    )

    events = [json.loads(line) for line in trajectory.read_text(encoding="utf-8").splitlines()]
    assert events[0] == {
        "code": "w",
        "event": "key_press",
        "key": "w",
        "repeat": False,
        "seq": 0,
        "time_ns": 10_000_000,
    }
    assert events[1]["event"] == "mouse_move"
    assert events[1]["canvas_x"] == 20.0
    assert events[1]["time_ns"] == 12_500_000
