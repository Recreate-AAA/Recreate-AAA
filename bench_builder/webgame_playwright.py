"""Builder browser hosting, inspection and legacy input-plan compatibility.

Recording and replay are delegated to the installed GameGym package.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, Iterator, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from bench_builder.webgame_static_runtime import direct_webgame_index


TRAJECTORY_SCHEMA_VERSION = 1
DIAGNOSTICS_SCHEMA = "gamedevbench.browser.diagnostics.v1"
_MAX_DIAGNOSTICS = 500
_MAX_RANDOM_SEED = 2**32 - 1


def _json_line(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _new_isolated_context(browser: Any, **kwargs: Any) -> Any:
    """Create a context that cannot reuse a game-installed service worker."""

    kwargs["service_workers"] = "block"
    return browser.new_context(**kwargs)


def _diagnostic_url(raw_url: str) -> str:
    """Keep useful request identity without persisting credentials or queries."""

    try:
        parsed = urlsplit(raw_url)
        if parsed.scheme == "data":
            return "data:<redacted>"
        hostname = parsed.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        port = f":{parsed.port}" if parsed.port is not None else ""
        netloc = f"{hostname}{port}"
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except (TypeError, ValueError):
        return "<malformed-url>"


def _append_diagnostic(diagnostics: list[dict[str, Any]], **entry: Any) -> None:
    if len(diagnostics) < _MAX_DIAGNOSTICS:
        diagnostics.append({key: value for key, value in entry.items() if value not in (None, "")})


def _origin_parts(origin: str) -> tuple[str, str, int]:
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or parsed.hostname != "127.0.0.1":
        raise ValueError("Playwright network guard requires a 127.0.0.1 HTTP origin")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Playwright network guard origin has an invalid port") from exc
    if port is None:
        raise ValueError("Playwright network guard origin requires an explicit port")
    return parsed.scheme, parsed.hostname, port


def _request_is_allowed(raw_url: str, *, origin: str) -> bool:
    try:
        origin_scheme, origin_host, origin_port = _origin_parts(origin)
        if raw_url in {"about:blank", "about:srcdoc"}:
            return True
        if raw_url.startswith("data:"):
            return True
        if raw_url.startswith("blob:"):
            return _request_is_allowed(raw_url.removeprefix("blob:"), origin=origin)
        parsed = urlsplit(raw_url)
        if parsed.scheme not in {"http", "https"}:
            return False
        port = parsed.port
        return (
            parsed.scheme == origin_scheme
            and parsed.hostname == origin_host
            and port == origin_port
            and parsed.username is None
            and parsed.password is None
        )
    except (TypeError, ValueError):
        return False


def _websocket_is_allowed(raw_url: str, *, origin: str) -> bool:
    try:
        origin_scheme, origin_host, origin_port = _origin_parts(origin)
        parsed = urlsplit(raw_url)
        return (
            parsed.scheme == ("ws" if origin_scheme == "http" else "wss")
            and parsed.hostname == origin_host
            and parsed.port == origin_port
            and parsed.username is None
            and parsed.password is None
        )
    except (TypeError, ValueError):
        return False


def _install_network_guard(
    context: Any,
    *,
    origin: str,
    diagnostics: list[dict[str, Any]],
) -> None:
    """Abort every browser request outside the exact ephemeral loopback origin."""

    _origin_parts(origin)

    def guard(route: Any) -> None:
        request_url = str(route.request.url)
        if _request_is_allowed(request_url, origin=origin):
            route.continue_()
            return
        _append_diagnostic(
            diagnostics,
            kind="request_blocked",
            url=_diagnostic_url(request_url),
            reason="outside_loopback_origin",
        )
        route.abort("blockedbyclient")

    context.route("**/*", guard)

    def websocket_guard(websocket: Any) -> None:
        websocket_url = str(websocket.url)
        if _websocket_is_allowed(websocket_url, origin=origin):
            websocket.connect_to_server()
            return
        _append_diagnostic(
            diagnostics,
            kind="websocket_blocked",
            url=_diagnostic_url(websocket_url),
            reason="outside_loopback_origin",
        )
        websocket.close(code=1008, reason="outside_loopback_origin")

    context.route_web_socket("**/*", websocket_guard)


def _install_page_diagnostics(page: Any, diagnostics: list[dict[str, Any]]) -> None:
    if getattr(page, "_gamedevbench_diagnostics_installed", False):
        return
    setattr(page, "_gamedevbench_diagnostics_installed", True)

    def on_console(message: Any) -> None:
        if str(message.type).lower() != "error":
            return
        location = message.location if isinstance(message.location, Mapping) else {}
        location_url = _diagnostic_url(str(location.get("url") or "")) if location.get("url") else ""
        guard_blocked_resource = bool(
            location_url
            and "ERR_BLOCKED_BY_CLIENT" in str(message.text)
            and any(
                item.get("kind") == "request_blocked"
                and item.get("reason") == "outside_loopback_origin"
                and item.get("url") == location_url
                for item in diagnostics
            )
        )
        _append_diagnostic(
            diagnostics,
            kind="network_guard_console" if guard_blocked_resource else "console_error",
            message=str(message.text),
            url=location_url or None,
            reason="blocked_third_party_resource" if guard_blocked_resource else None,
            line=location.get("lineNumber"),
            column=location.get("columnNumber"),
        )

    def on_page_error(error: Any) -> None:
        _append_diagnostic(diagnostics, kind="page_error", message=str(error))

    page.on("console", on_console)
    page.on("pageerror", on_page_error)


def _install_context_diagnostics(context: Any, diagnostics: list[dict[str, Any]]) -> None:
    def on_request_failed(request: Any) -> None:
        failure = request.failure
        _append_diagnostic(
            diagnostics,
            kind="request_failed",
            url=_diagnostic_url(str(request.url)),
            failure=str(failure or "unknown"),
        )

    context.on("requestfailed", on_request_failed)
    context.on("page", lambda page: _install_page_diagnostics(page, diagnostics))


def _write_diagnostics(
    path: Path,
    *,
    status: str,
    mode: str,
    url: str,
    diagnostics: Sequence[Mapping[str, Any]],
) -> None:
    payload = {
        "schema": DIAGNOSTICS_SCHEMA,
        "status": status,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "source": {"url": url},
        "count": len(diagnostics),
        "truncated": len(diagnostics) >= _MAX_DIAGNOSTICS,
        "entries": [dict(item) for item in diagnostics],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _normalise_event(event: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(event, Mapping):
        raise ValueError("trajectory events must be JSON objects")
    event_type = str(event.get("type") or "").strip()
    action = str(event.get("action") or "").strip()
    timestamp = event.get("timestamp_ms")
    if event_type not in {"keyboard", "pointer"} or action not in {"down", "up", "move"}:
        raise ValueError("trajectory event has an unsupported type or action")
    if (
        isinstance(timestamp, bool)
        or not isinstance(timestamp, (int, float))
        or not math.isfinite(float(timestamp))
        or timestamp < 0
    ):
        raise ValueError("trajectory event timestamp_ms must be non-negative")
    normalised: dict[str, Any] = {
        "type": event_type,
        "action": action,
        "timestamp_ms": round(float(timestamp), 3),
    }
    if event_type == "keyboard":
        key = str(event.get("key") or "")
        if not key:
            raise ValueError("keyboard events require a key")
        normalised["key"] = key
    else:
        for key in ("x", "y"):
            value = event.get(key)
            if not isinstance(value, (int, float)):
                raise ValueError(f"pointer events require {key}")
            normalised[key] = round(float(value), 3)
        if action != "move":
            button = event.get("button", 0)
            if not isinstance(button, int) or button < 0:
                raise ValueError("pointer button must be a non-negative integer")
            normalised["button"] = button
    return normalised


def write_trajectory(
    path: Path,
    *,
    url: str,
    events: Sequence[Mapping[str, Any]],
    stop_timestamp_ms: float | None = None,
    random_seed: int | None = None,
    policy_version: str | None = None,
) -> None:
    """Write stable JSONL: metadata first, then captured browser input events."""

    if not url.startswith("http://127.0.0.1:"):
        raise ValueError("WebGame trajectory URLs must use the local Playwright server")
    normalised = [_normalise_event(event) for event in events]
    metadata: dict[str, Any] = {
        "schema_version": TRAJECTORY_SCHEMA_VERSION,
        "type": "metadata",
        "url": url,
    }
    if stop_timestamp_ms is not None:
        if (
            isinstance(stop_timestamp_ms, bool)
            or not isinstance(stop_timestamp_ms, (int, float))
            or not math.isfinite(float(stop_timestamp_ms))
            or stop_timestamp_ms < 0
        ):
            raise ValueError("trajectory stop_timestamp_ms must be non-negative")
        stop_timestamp_ms = round(float(stop_timestamp_ms), 3)
        if normalised and stop_timestamp_ms < max(
            float(event["timestamp_ms"]) for event in normalised
        ):
            raise ValueError("trajectory stop_timestamp_ms cannot precede an event")
        metadata["stop_timestamp_ms"] = stop_timestamp_ms
    if random_seed is not None:
        if isinstance(random_seed, bool) or not isinstance(random_seed, int):
            raise ValueError("trajectory random seed must be an integer")
        if not 0 <= random_seed <= _MAX_RANDOM_SEED:
            raise ValueError("trajectory random seed must fit an unsigned 32-bit integer")
        version = str(policy_version or "").strip()
        if not version or len(version) > 64:
            raise ValueError("seeded trajectories require a bounded policy version")
        metadata["math_random_seed"] = random_seed
        metadata["policy_version"] = version
    elif policy_version is not None:
        raise ValueError("trajectory policy version requires a random seed")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [_json_line(metadata)]
    lines.extend(_json_line(event) for event in normalised)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_gamegym_trajectory(
    path: Path, *, events: Sequence[Mapping[str, Any]]
) -> None:
    """Write the browser-session input contract consumed by GameGym rate-vid."""

    converted: list[dict[str, Any]] = []
    for sequence, raw_event in enumerate(events):
        event = _normalise_event(raw_event)
        payload: dict[str, Any] = {
            "time_ns": round(float(event["timestamp_ms"]) * 1_000_000),
            "seq": sequence,
        }
        if event["type"] == "keyboard":
            payload.update(
                {
                    "event": "key_press" if event["action"] == "down" else "key_release",
                    "key": event["key"],
                    "code": event["key"],
                    "repeat": False,
                }
            )
        else:
            payload.update(
                {
                    "event": {
                        "move": "mouse_move",
                        "down": "mouse_press",
                        "up": "mouse_release",
                    }[event["action"]],
                    "canvas_x": event["x"],
                    "canvas_y": event["y"],
                    "client_x": event["x"],
                    "client_y": event["y"],
                }
            )
            if event["action"] != "move":
                payload["button"] = event["button"]
        converted.append(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(_json_line(event) + "\n" for event in converted),
        encoding="utf-8",
    )


def _load_trajectory(path: Path) -> tuple[list[dict[str, Any]], float | None]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError("trajectory is empty")
    metadata = json.loads(lines[0])
    if (
        not isinstance(metadata, Mapping)
        or set(metadata)
        - {
            "schema_version",
            "type",
            "url",
            "stop_timestamp_ms",
            "math_random_seed",
            "policy_version",
        }
        or metadata.get("schema_version") != TRAJECTORY_SCHEMA_VERSION
        or metadata.get("type") != "metadata"
        or not isinstance(metadata.get("url"), str)
    ):
        raise ValueError("trajectory metadata is invalid")
    events = [_normalise_event(json.loads(line)) for line in lines[1:]]
    stop_timestamp_ms = metadata.get("stop_timestamp_ms")
    if stop_timestamp_ms is not None:
        if (
            isinstance(stop_timestamp_ms, bool)
            or not isinstance(stop_timestamp_ms, (int, float))
            or not math.isfinite(float(stop_timestamp_ms))
            or stop_timestamp_ms < 0
        ):
            raise ValueError("trajectory stop_timestamp_ms must be non-negative")
        stop_timestamp_ms = round(float(stop_timestamp_ms), 3)
        if events and stop_timestamp_ms < max(float(event["timestamp_ms"]) for event in events):
            raise ValueError("trajectory stop_timestamp_ms cannot precede an event")
    _determinism_from_metadata(metadata)
    return events, stop_timestamp_ms


def _determinism_from_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    seed = metadata.get("math_random_seed")
    version = metadata.get("policy_version")
    if seed is None and version is None:
        return {}
    if (
        isinstance(seed, bool)
        or not isinstance(seed, int)
        or not 0 <= seed <= _MAX_RANDOM_SEED
    ):
        raise ValueError("trajectory random seed must fit an unsigned 32-bit integer")
    if not isinstance(version, str) or not version.strip() or len(version.strip()) > 64:
        raise ValueError("seeded trajectories require a bounded policy version")
    return {"math_random_seed": seed, "policy_version": version.strip()}


def read_trajectory_determinism(path: Path) -> dict[str, Any]:
    """Read and validate the deterministic browser policy bound to a trajectory."""

    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError("trajectory is empty")
    metadata = json.loads(lines[0])
    if not isinstance(metadata, Mapping):
        raise ValueError("trajectory metadata is invalid")
    return _determinism_from_metadata(metadata)


def _install_deterministic_random(context: Any, seed: int | None) -> None:
    if seed is None:
        return
    context.add_init_script(
        script=(
            "(() => { let state = "
            + str(seed)
            + " >>> 0; Math.random = () => { state += 0x6D2B79F5; "
            "let value = state; value = Math.imul(value ^ (value >>> 15), value | 1); "
            "value ^= value + Math.imul(value ^ (value >>> 7), value | 61); "
            "return ((value ^ (value >>> 14)) >>> 0) / 4294967296; }; })();"
        )
    )


def _project(path: Path) -> Path:
    project = path.resolve()
    if not project.is_dir() or not (project / "index.html").is_file():
        raise ValueError("WebGame project must contain index.html")
    return project


@contextmanager
def _serve(project: Path) -> Iterator[str]:
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(project), **kwargs)

        def _serve_index(self, *, head_only: bool = False) -> None:
            payload = direct_webgame_index(project)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if not head_only:
                self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
            if urlsplit(self.path).path in {"/", "/index.html"}:
                self._serve_index()
                return
            super().do_GET()

        def do_HEAD(self) -> None:  # noqa: N802 - stdlib handler contract
            if urlsplit(self.path).path in {"/", "/index.html"}:
                self._serve_index(head_only=True)
                return
            super().do_HEAD()

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _wait_for_signal(signal: Path, timeout_seconds: int, *, action: str) -> None:
    deadline = time.monotonic() + timeout_seconds
    while not signal.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    if not signal.exists():
        raise TimeoutError(f"timed out before the frontend requested {action}")


def _display_value(display: str | None) -> str | None:
    if display is None:
        return None
    if not re.fullmatch(r":[0-9]{1,4}", display):
        raise ValueError("Playwright X display must use :N format")
    return display


def _launch_chromium(
    playwright: Any,
    *,
    headless: bool,
    display: str | None,
    kiosk: bool,
) -> Any:
    """Launch Chromium with the fixed headed-display/kiosk contract."""

    display = _display_value(display)
    if headless and (display is not None or kiosk):
        raise ValueError("headless Chromium cannot use an X display or kiosk mode")
    kwargs: dict[str, Any] = {"headless": headless}
    if display is not None:
        kwargs["env"] = {**os.environ, "DISPLAY": display}
    if kiosk:
        kwargs["args"] = [
            "--kiosk",
            "--window-position=0,0",
            "--window-size=1280,720",
        ]
    return playwright.chromium.launch(**kwargs)


def _inspect_page(page: Any) -> dict[str, Any]:
    """Return bounded rendered-DOM facts; never return HTML or script source."""

    value = page.evaluate(
        r"""() => {
          const visible = (element) => {
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden'
              && style.display !== 'none' && Number(style.opacity || 1) > 0;
          };
          const center = (element) => {
            const rect = element.getBoundingClientRect();
            return {
              x: Math.round((rect.left + rect.width / 2) * 1000) / 1000,
              y: Math.round((rect.top + rect.height / 2) * 1000) / 1000,
            };
          };
          const selector = (element) => {
            if (element.id) {
              return `#${CSS.escape(element.id)}`;
            }
            const parts = [];
            let current = element;
            while (current && current.nodeType === Node.ELEMENT_NODE && current !== document.documentElement) {
              const tag = current.tagName.toLocaleLowerCase();
              const siblings = current.parentElement
                ? Array.from(current.parentElement.children).filter(
                    (candidate) => candidate.tagName === current.tagName
                  )
                : [];
              const suffix = siblings.length > 1
                ? `:nth-of-type(${siblings.indexOf(current) + 1})`
                : '';
              parts.unshift(`${tag}${suffix}`);
              current = current.parentElement;
            }
            return parts.join(' > ').slice(0, 300);
          };
          const canvases = Array.from(document.querySelectorAll('canvas')).filter(visible);
          const startLabels = new Set([
            'play', 'start', 'begin', 'new game', 'play game', 'start game',
            '开始', '开始游戏', '进入游戏'
          ]);
          const controls = Array.from(document.querySelectorAll(
            'button, [role="button"], input[type="button"], input[type="submit"], a'
          )).filter(visible);
          let semanticStart = null;
          for (const element of controls) {
            const raw = element.innerText || element.value || element.getAttribute('aria-label') || '';
            const text = raw.replace(/\s+/g, ' ').trim().slice(0, 80);
            if (startLabels.has(text.toLocaleLowerCase())) {
              semanticStart = {text, center: center(element), selector: selector(element)};
              break;
            }
          }
          const visibleText = (document.body?.innerText || '')
            .split(/\n+/)
            .map((line) => line.replace(/\s+/g, ' ').trim())
            .filter((line) => line.length >= 2 && line.length <= 120)
            .slice(0, 12);
          return {
            title: String(document.title || '').trim().slice(0, 120),
            visible_text: visibleText,
            canvas: {
              count: canvases.length,
              center: canvases.length ? center(canvases[0]) : null,
            },
            semantic_start: semanticStart,
          };
        }"""
    )
    if not isinstance(value, Mapping):
        raise ValueError("rendered DOM inspection returned an invalid value")
    return {
        "schema": "program-bench.webgame-dom-inspection.v1",
        "title": str(value.get("title") or "")[:120],
        "visible_text": [
            str(item)[:120]
            for item in value.get("visible_text", [])
            if isinstance(item, str)
        ][:12],
        "canvas": dict(value.get("canvas") or {}),
        "semantic_start": (
            dict(value["semantic_start"])
            if isinstance(value.get("semantic_start"), Mapping)
            else None
        ),
    }


def _inspect(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    project = _project(args.project)
    with _serve(project) as url, sync_playwright() as playwright:
        browser = _launch_chromium(playwright, headless=True, display=None, kiosk=False)
        context = _new_isolated_context(browser, viewport={"width": 1280, "height": 720})
        diagnostics: list[dict[str, Any]] = []
        _install_context_diagnostics(context, diagnostics)
        _install_network_guard(context, origin=url, diagnostics=diagnostics)
        _install_deterministic_random(context, args.random_seed)
        page = context.new_page()
        _install_page_diagnostics(page, diagnostics)
        completed = False
        try:
            page.goto(url, wait_until="networkidle", timeout=args.timeout_seconds * 1000)
            page.wait_for_timeout(500)
            payload = _inspect_page(page)
            payload["source"] = {"url": url}
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            completed = True
            return 0
        finally:
            context.close()
            browser.close()
            if args.diagnostics is not None:
                _write_diagnostics(
                    args.diagnostics,
                    status="complete" if completed else "failed",
                    mode="inspect",
                    url=url,
                    diagnostics=diagnostics,
                )


def _record(args: argparse.Namespace) -> int:
    from bench_builder.evaluation.sessions import run_browser
    run_browser(args, recording=True, godot=any(args.project.glob("*.pck")))
    return 0


def _replay(args: argparse.Namespace) -> int:
    from bench_builder.evaluation.sessions import run_browser
    run_browser(args, recording=False, godot=any(args.project.glob("*.pck")))
    return 0


def _stop(args: argparse.Namespace) -> int:
    args.stop_signal.parent.mkdir(parents=True, exist_ok=True)
    args.stop_signal.write_text(json.dumps({"requested": True}, sort_keys=True) + "\n", encoding="utf-8")
    return 0


def _launch(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    project = _project(args.project)
    if args.stop_signal is not None and not args.signal_precleared:
        args.stop_signal.unlink(missing_ok=True)
    with _serve(project) as url, sync_playwright() as playwright:
        browser = _launch_chromium(
            playwright,
            headless=args.headless,
            display=args.display,
            kiosk=args.kiosk,
        )
        context = _new_isolated_context(browser)
        diagnostics: list[dict[str, Any]] = []
        _install_context_diagnostics(context, diagnostics)
        _install_network_guard(context, origin=url, diagnostics=diagnostics)
        page = context.new_page()
        _install_page_diagnostics(page, diagnostics)
        completed = False
        try:
            page.goto(url, wait_until="networkidle", timeout=args.timeout_seconds * 1000)
            if args.stop_signal is not None:
                _wait_for_signal(
                    args.stop_signal,
                    args.timeout_seconds,
                    action="play stop",
                )
            else:
                page.wait_for_timeout(args.timeout_seconds * 1000)
            completed = True
            return 0
        finally:
            context.close()
            browser.close()
            if args.diagnostics is not None:
                _write_diagnostics(
                    args.diagnostics,
                    status="complete" if completed else "failed",
                    mode="launch",
                    url=url,
                    diagnostics=diagnostics,
                )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m bench_builder.webgame_playwright")
    subparsers = parser.add_subparsers(dest="command", required=True)
    launch = subparsers.add_parser("launch")
    launch.add_argument("--project", type=Path, required=True)
    launch.add_argument("--timeout-seconds", type=int, default=300)
    launch_head = launch.add_mutually_exclusive_group()
    launch_head.add_argument("--headless", action="store_true")
    launch_head.add_argument("--headed", dest="headless", action="store_false")
    launch.set_defaults(headless=False)
    launch.add_argument("--display")
    launch.add_argument("--kiosk", action="store_true")
    launch.add_argument("--signal-precleared", action="store_true", help=argparse.SUPPRESS)
    launch.add_argument("--stop-signal", type=Path)
    launch.add_argument("--diagnostics", type=Path)
    inspect = subparsers.add_parser("inspect")
    inspect.add_argument("--project", type=Path, required=True)
    inspect.add_argument("--output", type=Path, required=True)
    inspect.add_argument("--diagnostics", type=Path)
    inspect.add_argument("--timeout-seconds", type=int, default=60)
    inspect.add_argument("--random-seed", type=int)
    for name in ("record", "replay"):
        command = subparsers.add_parser(name)
        command.add_argument("--project", type=Path, required=True)
        command.add_argument("--trajectory", type=Path, required=True)
        command.add_argument("--trace", type=Path, required=True)
        command.add_argument("--screenshot", type=Path, required=True)
        command.add_argument("--timeout-seconds", type=int, default=900)
        headed = command.add_mutually_exclusive_group()
        headed.add_argument("--headless", action="store_true")
        headed.add_argument("--headed", dest="headless", action="store_false")
        command.set_defaults(headless=False)
        command.add_argument("--display")
        command.add_argument("--kiosk", action="store_true")
        command.add_argument(
            "--signal-precleared", action="store_true", help=argparse.SUPPRESS
        )
        command.add_argument("--diagnostics", type=Path)
        if name == "record":
            command.add_argument("--stop-signal", type=Path, required=True)
            command.add_argument("--video", type=Path, required=True)
            command.add_argument("--judge-trajectory", type=Path, required=True)
            command.add_argument("--metadata", type=Path, required=True)
        else:
            command.add_argument("--start-signal", type=Path)
            command.add_argument("--video", type=Path)
            command.add_argument("--judge-trajectory", type=Path)
            command.add_argument("--metadata", type=Path)
            command.add_argument(
                "--source-kind",
                choices=(
                    "program-bench-isolated-candidate",
                    "program-bench-reference",
                ),
                default="program-bench-isolated-candidate",
            )
    stop = subparsers.add_parser("stop")
    stop.add_argument("--stop-signal", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "launch":
            return _launch(args)
        if args.command == "inspect":
            return _inspect(args)
        if args.command == "record":
            return _record(args)
        if args.command == "stop":
            return _stop(args)
        return _replay(args)
    except (OSError, TimeoutError, ValueError) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
