"""Narrow host-side Chromium renderer for a macOS Seatbelt Agent workspace.

Codex remains inside Seatbelt. It submits bounded requests through workspace
files; this host-owned worker serves only a validated candidate subtree and
blocks browser traffic outside the worker's ephemeral loopback origin.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.parse import unquote, urlsplit

from bench_builder.gl_backend import gl_backend_args
from bench_builder.util.process import run_isolated, tail


BROKER_SCHEMA = "program-bench.chromium-broker.v1"
# Wall-clock budget per screenshot (browser start, the 30 s navigation cap and the capture),
# on top of the request's own wait. The child browser's whole process group dies after it.
RENDER_LIMIT_SECONDS = 45
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_BROWSER_ARGS = (
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--metrics-recording-only",
    "--no-first-run",
    "--host-resolver-rules=MAP * 0.0.0.0, EXCLUDE 127.0.0.1",
    "--enable-webgl",
    "--ignore-gpu-blocklist",
)
REQUEST_SCHEMA = "program-bench.chromium-request.v1"
BROKER_RELATIVE = Path(".runtime/chromium-broker")
OUTPUT_RELATIVE = Path("candidate_screenshots")
_OUTPUT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.png\Z")
_PROJECT_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
_KEY = re.compile(r"[A-Za-z0-9 _+\-]{1,40}\Z|Arrow(?:Up|Down|Left|Right)\Z")
_MAX_REQUESTS = 64
_MAX_REQUEST_BYTES = 32 * 1024
_REQUEST_NAME = re.compile(r"[a-f0-9]{32}\.json\Z")


class ChromiumBrokerError(RuntimeError):
    """Raised when the governed host renderer cannot start or is misused."""


def _is_link(path: Path) -> bool:
    metadata = path.lstat()
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attributes = getattr(metadata, "st_file_attributes", 0)
    return stat.S_ISLNK(metadata.st_mode) or bool(reparse and attributes & reparse)


def _safe_project(candidate: Path, raw: Any) -> Path:
    value = Path(str(raw or "."))
    if value.is_absolute() or any(
        part in {"", ".", ".."} or not _PROJECT_PART.fullmatch(part)
        for part in value.parts
        if part != "."
    ):
        raise ChromiumBrokerError("project must be a simple relative directory")
    project = candidate.joinpath(*(() if str(value) == "." else value.parts))
    resolved = project.resolve(strict=True)
    if not resolved.is_relative_to(candidate) or _is_link(project):
        raise ChromiumBrokerError("project escapes the candidate workspace")
    if not resolved.is_dir() or not (resolved / "index.html").is_file():
        raise ChromiumBrokerError("project must contain index.html")
    return resolved


def _bounded_request(candidate: Path, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("schema") != REQUEST_SCHEMA:
        raise ChromiumBrokerError("request schema is invalid")
    output = str(value.get("output") or "")
    if not _OUTPUT_NAME.fullmatch(output):
        raise ChromiumBrokerError("output must be a simple PNG filename")
    try:
        width = int(value.get("width"))
        height = int(value.get("height"))
        wait_ms = int(value.get("wait_ms"))
    except (TypeError, ValueError) as exc:
        raise ChromiumBrokerError("viewport or wait is invalid") from exc
    if not 160 <= width <= 3840 or not 120 <= height <= 2160:
        raise ChromiumBrokerError("viewport is outside the supported range")
    if not 0 <= wait_ms <= 30_000:
        raise ChromiumBrokerError("wait is outside the supported range")
    clicks = value.get("clicks") or []
    keys = value.get("keys") or []
    if (
        not isinstance(clicks, list)
        or len(clicks) > 16
        or any(
            not isinstance(click, list)
            or len(click) != 2
            or any(isinstance(item, bool) or not isinstance(item, int) for item in click)
            or not 0 <= click[0] < width
            or not 0 <= click[1] < height
            for click in clicks
        )
    ):
        raise ChromiumBrokerError("click actions are invalid")
    if (
        not isinstance(keys, list)
        or len(keys) > 32
        or any(not isinstance(key, str) or not _KEY.fullmatch(key) for key in keys)
    ):
        raise ChromiumBrokerError("key actions are invalid")
    return {
        "project": _safe_project(candidate, value.get("project")),
        "output": output,
        "width": width,
        "height": height,
        "wait_ms": wait_ms,
        "clicks": clicks,
        "keys": keys,
    }


@contextmanager
def _serve_project(project: Path) -> Iterator[str]:
    """Serve regular files without ever following a workspace symlink.

    The Agent can keep background processes alive while a request is handled,
    so validating the tree once is insufficient. Each URL component is opened
    relative to an already-open project directory with ``O_NOFOLLOW``.
    """

    root_fd = os.open(project, os.O_RDONLY | os.O_DIRECTORY)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _open_file(self) -> tuple[Any, int, str]:
            raw_path = unquote(urlsplit(self.path).path)
            if "\x00" in raw_path or "\\" in raw_path or len(raw_path) > 1024:
                raise FileNotFoundError
            parts = [part for part in raw_path.split("/") if part]
            if any(part in {".", ".."} for part in parts):
                raise FileNotFoundError
            if not parts or raw_path.endswith("/"):
                parts.append("index.html")
            current_fd = os.dup(root_fd)
            try:
                for part in parts[:-1]:
                    next_fd = os.open(
                        part,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                        dir_fd=current_fd,
                    )
                    os.close(current_fd)
                    current_fd = next_fd
                file_fd = os.open(
                    parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=current_fd
                )
            finally:
                os.close(current_fd)
            metadata = os.fstat(file_fd)
            if not stat.S_ISREG(metadata.st_mode):
                os.close(file_fd)
                raise FileNotFoundError
            mime = mimetypes.guess_type(parts[-1])[0] or "application/octet-stream"
            return os.fdopen(file_fd, "rb"), metadata.st_size, mime

        def _send(self, *, body: bool) -> None:
            try:
                source, size, mime = self._open_file()
            except (FileNotFoundError, NotADirectoryError, OSError):
                self.send_error(404)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.end_headers()
                if body:
                    shutil.copyfileobj(source, self.wfile, length=1024 * 1024)
            finally:
                source.close()

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
            self._send(body=True)

        def do_HEAD(self) -> None:  # noqa: N802 - stdlib handler contract
            self._send(body=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        os.close(root_fd)


class ChromiumScreenshotBroker:
    """Service sequential screenshot requests, each in its own bounded host Chromium process.

    A page that stalls its renderer (an endless loop on load, say) used to wedge the one
    shared browser, and with it every later screenshot of the build. Now only that request
    fails, with a message the Agent can act on, and the next request starts a fresh browser.
    """

    def __init__(self, candidate: Path, executable: Path) -> None:
        self.candidate = Path(candidate).resolve(strict=True)
        self.executable = Path(executable).resolve(strict=True)
        if not self.executable.is_file():
            raise ChromiumBrokerError("pinned Chromium executable is unavailable")
        self.root = self.candidate / BROKER_RELATIVE
        self.requests = self.root / "requests"
        self.responses = self.root / "responses"
        self.outputs = self.candidate / OUTPUT_RELATIVE
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None
        self._request_count = 0
        self._success_count = 0
        self._request_fd: int | None = None
        self._response_fd: int | None = None
        self._output_fd: int | None = None

    def start(self, *, timeout_seconds: float = 20.0) -> None:
        self._ready_limit = max(5.0, timeout_seconds - 2)
        if self.root.exists():
            raise ChromiumBrokerError("candidate conflicts with Chromium broker workspace")
        self.requests.mkdir(parents=True)
        self.responses.mkdir()
        self.outputs.mkdir(exist_ok=True)
        if _is_link(self.outputs):
            raise ChromiumBrokerError("candidate screenshot directory must not be a link")
        self._request_fd = os.open(self.requests, os.O_RDONLY | os.O_DIRECTORY)
        self._response_fd = os.open(self.responses, os.O_RDONLY | os.O_DIRECTORY)
        self._output_fd = os.open(self.outputs, os.O_RDONLY | os.O_DIRECTORY)
        client = Path(__file__).with_name("harness_scripts") / "chromium_client.py"
        target = self.root / "gbb-screenshot"
        shutil.copy2(client, target)
        target.chmod(0o700)
        self._thread = threading.Thread(
            target=self._run, name="gbb-chromium-broker", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout_seconds):
            self._stop.set()
            self._thread.join(timeout=2)
            self.cleanup()
            raise ChromiumBrokerError("host Chromium broker did not become ready")
        if self._failure is not None:
            failure = self._failure
            self.cleanup()
            raise ChromiumBrokerError(f"host Chromium failed readiness: {failure}") from failure

    def _run(self) -> None:
        try:
            try:
                ready = self._isolated("--ready", {}, getattr(self, "_ready_limit", 18.0))
            except subprocess.TimeoutExpired:
                raise ChromiumBrokerError("host Chromium did not start in time") from None
            except subprocess.CalledProcessError as exc:
                raise ChromiumBrokerError(f"host Chromium failed to start: {tail(exc.stderr)}") from None
            if not ready:
                raise ChromiumBrokerError("Chromium readiness screenshot was empty")
            (self.root / "ready").write_text(BROKER_SCHEMA + "\n", encoding="utf-8")
            self._ready.set()
            while not self._stop.wait(0.05):
                self._poll(None)
        except BaseException as exc:  # propagated through start()/summary, never to Agent
            self._failure = exc
            self._ready.set()

    def _isolated(self, mode: str, job: Mapping[str, Any], limit: float) -> bytes:
        """Run one browser task in its own process group under a wall-clock limit."""
        with tempfile.TemporaryDirectory(prefix="gbb-chromium-") as temporary:
            job_path = Path(temporary) / "job.json"
            screenshot = Path(temporary) / "screenshot.png"
            job_path.write_text(json.dumps({**job, "executable": str(self.executable),
                                            "screenshot": str(screenshot)}), encoding="utf-8")
            run_isolated([sys.executable, "-m", "bench_builder.chromium_broker", mode, str(job_path)],
                         limit, cwd=_PROJECT_ROOT)
            return screenshot.read_bytes() if screenshot.is_file() else b""

    def _poll(self, browser: Any) -> None:
        if self._request_fd is None:
            raise ChromiumBrokerError("Chromium request directory is unavailable")
        for request_name in sorted(os.listdir(self._request_fd)):
            if not _REQUEST_NAME.fullmatch(request_name):
                continue
            if self._request_count >= _MAX_REQUESTS:
                self._respond(request_name, error="Chromium screenshot request limit reached")
                continue
            self._request_count += 1
            try:
                request_fd = os.open(
                    request_name,
                    os.O_RDONLY | os.O_NOFOLLOW,
                    dir_fd=self._request_fd,
                )
                metadata = os.fstat(request_fd)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_REQUEST_BYTES:
                    os.close(request_fd)
                    raise ChromiumBrokerError("request file is unsafe or too large")
                with os.fdopen(request_fd, "r", encoding="utf-8") as source:
                    value = json.load(source)
                try:  # a consumed request tells a waiting client that rendering has started
                    os.unlink(request_name, dir_fd=self._request_fd)
                except FileNotFoundError:
                    pass
                request = _bounded_request(self.candidate, value)
                screenshot = self._render(browser, request)
                self._write_output(request_name.removesuffix(".json"), request["output"], screenshot)
                self._success_count += 1
                self._respond(
                    request_name,
                    path=(OUTPUT_RELATIVE / request["output"]).as_posix(),
                    size_bytes=len(screenshot),
                )
            except (OSError, ValueError, ChromiumBrokerError, json.JSONDecodeError) as exc:
                self._respond(request_name, error=str(exc)[:500])

    def _render(self, _browser: Any, request: Mapping[str, Any]) -> bytes:
        limit = RENDER_LIMIT_SECONDS + request["wait_ms"] / 1000
        job = {key: request[key] for key in ("width", "height", "wait_ms", "clicks", "keys")}
        try:
            screenshot = self._isolated("--render", {**job, "project": str(request["project"])}, limit)
        except subprocess.TimeoutExpired:
            raise ChromiumBrokerError(
                f"screenshot did not finish within {limit:g} s and its browser was stopped. The page probably "
                "blocks its main thread (an endless loop or a very long frame) while loading or after the "
                "clicks and keys; fix the stall or request fewer actions, then retry") from None
        except subprocess.CalledProcessError as exc:
            raise ChromiumBrokerError(f"screenshot failed: {tail(exc.stderr) or f'exit {exc.returncode}'}") from None
        if not screenshot:
            raise ChromiumBrokerError("screenshot failed: the browser returned no image")
        return screenshot

    @staticmethod
    def _atomic_dir_write(directory_fd: int, temporary: str, target: str, data: bytes) -> None:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        try:
            with os.fdopen(descriptor, "wb", closefd=False) as destination:
                destination.write(data)
                destination.flush()
            os.replace(
                temporary,
                target,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
        finally:
            os.close(descriptor)
            try:
                os.unlink(temporary, dir_fd=directory_fd)
            except FileNotFoundError:
                pass

    def _write_output(self, request_id: str, output: str, screenshot: bytes) -> None:
        if self._output_fd is None:
            raise ChromiumBrokerError("candidate screenshot directory is unavailable")
        self._atomic_dir_write(
            self._output_fd,
            f".{request_id}.tmp",
            output,
            screenshot,
        )

    def _respond(self, request_name: str, **value: Any) -> None:
        if self._request_fd is None or self._response_fd is None:
            raise ChromiumBrokerError("Chromium broker directories are unavailable")
        request_id = request_name.removesuffix(".json")
        response = {
            "schema": BROKER_SCHEMA,
            "status": "failed" if "error" in value else "complete",
            **value,
        }
        self._atomic_dir_write(
            self._response_fd,
            f".{request_id}.tmp",
            f"{request_id}.json",
            (json.dumps(response, sort_keys=True) + "\n").encode("utf-8"),
        )
        try:
            os.unlink(request_name, dir_fd=self._request_fd)
        except FileNotFoundError:
            pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            # Let an in-flight screenshot reach its own wall-clock limit (at most 30 s of wait).
            self._thread.join(timeout=RENDER_LIMIT_SECONDS + 35)
            if self._thread.is_alive() and self._failure is None:
                self._failure = ChromiumBrokerError("host Chromium broker did not stop")

    def summary(self) -> dict[str, Any]:
        return {
            "schema": BROKER_SCHEMA,
            "status": "verified" if self._failure is None else "failed",
            "backend": "host-playwright-loopback",
            "network": "exact-loopback-origin-only",
            "request_count": self._request_count,
            "successful_screenshots": self._success_count,
        }

    def cleanup(self) -> None:
        for name in ("_request_fd", "_response_fd", "_output_fd"):
            descriptor = getattr(self, name)
            if descriptor is not None:
                os.close(descriptor)
                setattr(self, name, None)
        if self.root.is_dir() and not self.root.is_symlink():
            shutil.rmtree(self.root, ignore_errors=True)


def _render_page(browser: Any, request: Mapping[str, Any]) -> bytes:
    from bench_builder.webgame_playwright import (
        _install_context_diagnostics,
        _install_network_guard,
        _new_isolated_context,
    )

    diagnostics: list[dict[str, Any]] = []
    with _serve_project(Path(request["project"])) as url:
        context = _new_isolated_context(
            browser,
            viewport={"width": request["width"], "height": request["height"]},
        )
        try:
            _install_context_diagnostics(context, diagnostics)
            _install_network_guard(context, origin=url, diagnostics=diagnostics)
            page = context.new_page()
            page.goto(url, wait_until="networkidle", timeout=30_000)
            for x, y in request["clicks"]:
                page.mouse.click(x, y)
            for key in request["keys"]:
                page.keyboard.press(key)
            if request["wait_ms"]:
                page.wait_for_timeout(request["wait_ms"])
            return bytes(page.screenshot(full_page=False, timeout=30_000))
        finally:
            context.close()


def _child(job: Mapping[str, Any], *, ready: bool) -> None:
    """Body of one bounded browser process started by the broker."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=str(job["executable"]), headless=True, timeout=15_000, args=[*_BROWSER_ARGS, *gl_backend_args()],
        )
        try:
            if ready:
                context = browser.new_context(viewport={"width": 320, "height": 180})
                page = context.new_page()
                page.set_content("<body>gbb</body>")
                screenshot = page.screenshot()
                context.close()
            else:
                screenshot = _render_page(browser, job)
        finally:
            browser.close()
    Path(job["screenshot"]).write_bytes(screenshot)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in {"--render", "--ready"}:
        print("usage: python -m bench_builder.chromium_broker --render|--ready <job.json>", file=sys.stderr)
        return 2
    try:
        _child(json.loads(Path(argv[1]).read_text(encoding="utf-8")), ready=argv[0] == "--ready")
    except Exception as exc:  # the broker relays the last stderr line to the Agent
        print(f"{type(exc).__name__}: {str(exc)[:500]}", file=sys.stderr)
        return 1
    return 0


__all__ = [
    "BROKER_RELATIVE",
    "BROKER_SCHEMA",
    "ChromiumBrokerError",
    "ChromiumScreenshotBroker",
]


if __name__ == "__main__":
    raise SystemExit(main())
