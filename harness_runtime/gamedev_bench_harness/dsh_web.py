"""Owned dsh web service and its persistent-session RPC client.

The arena drives DeepSeek Harness authoring rounds through the same HTTP
surface the dsh Web UI uses: one long-lived ``dsh web`` process owns every
session, so a lane keeps one conversation across rounds (context accumulation,
agent-side compaction, preset-scoped tool catalogs) exactly as in the UI.

The service is arena-owned: it runs on a dedicated port with a dedicated
``DSH_HOME`` so arena sessions never share a process with an interactive
``dsh web``. Session ids are deterministic per lane, and sessions live in the
service's home directory, so both arena and service restarts resume the same
conversation.
"""

import asyncio
import contextlib
import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path

import httpx

from gamedev_bench_harness.command import resolve_harness_command

log = logging.getLogger(__name__)

READINESS_TIMEOUT_SECONDS = 120.0
POLL_INTERVAL_SECONDS = 1.0
RPC_TIMEOUT_SECONDS = 60.0


class DshWebError(RuntimeError):
    """One dsh web service or RPC failure with a stable arena-facing code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class _TurnResult:
    __slots__ = ("text", "reason")

    def __init__(self, text: str, reason: str):
        self.text = text
        self.reason = reason


class DshWebClient:
    """Typed RPC client for one running dsh web service."""

    def __init__(self, base_url: str, cookie: str, http: httpx.AsyncClient | None = None):
        self._base_url = base_url
        self._cookie = cookie
        # Requests use per-call clients: this object is shared across event
        # loops (adapter refresh on the main loop, attempts on the runner
        # loop) and a pooled AsyncClient is bound to the loop that made it,
        # which raises "Event is bound to a different event loop".
        self._http = http

    async def rpc(self, namespace: str, method: str, args: dict) -> dict:
        endpoint = f"{namespace}/{method}"
        body = {
            "type": "client-request",
            "rpcId": str(uuid.uuid4()),
            "method": endpoint,
            "payload": {"args": args},
        }
        try:
            async with httpx.AsyncClient() as http:
                response = await http.post(
                    f"{self._base_url}/api/{endpoint}",
                    json=body,
                    headers={"cookie": self._cookie},
                    timeout=RPC_TIMEOUT_SECONDS,
                )
        except httpx.HTTPError as error:
            raise DshWebError("service_unreachable", f"{endpoint}: {error}") from error
        if response.status_code == 401:
            raise DshWebError("service_unauthorized", f"{endpoint}: cookie rejected")
        if response.status_code == 404:
            raise DshWebError("method_unavailable", f"{endpoint}: {response.text[:200]}")
        try:
            envelope = response.json()
        except ValueError as error:
            raise DshWebError("service_protocol", f"{endpoint}: non-JSON response") from error
        result = envelope.get("result", {}) if isinstance(envelope, dict) else {}
        if not result.get("ok"):
            failure = result.get("error", {})
            raise DshWebError(
                str(failure.get("code", "rpc_failed")),
                f"{endpoint}: {failure.get('message', response.text[:200])}",
            )
        return result.get("value") or {}

    async def list_presets(self) -> list[str]:
        value = await self.rpc("agentPresets", "list", {})
        return [preset.get("id") for preset in value.get("presets", []) if isinstance(preset, dict)]

    async def model_catalog(self) -> dict:
        return await self.rpc("session", "modelCatalog", {})

    async def ensure_session(self, session_id: str, cwd: str, preset: str) -> str:
        try:
            value = await self.rpc("session", "create", {
                "request": {"sessionId": session_id, "cwd": cwd, "agentPreset": preset},
            })
        except DshWebError as error:
            if error.code == "agent-preset-not-found":
                available = await self._available_presets()
                raise DshWebError(
                    "dsh_preset_unavailable",
                    f"preset {preset!r} not found on the dsh service (available: {available})",
                ) from error
            raise
        resolved = value.get("agentPreset")
        if resolved is not None and resolved != preset:
            raise DshWebError(
                "dsh_preset_mismatch",
                f"dsh service resolved preset {resolved!r} instead of requested {preset!r}",
            )
        return str(value.get("sessionId", session_id))

    async def _available_presets(self) -> list[str]:
        with contextlib.suppress(DshWebError):
            return await self.list_presets()
        return []

    async def select_model(self, session_id: str, provider: str, model: str) -> None:
        await self.rpc("session", "selectModel", {
            "request": {"sessionId": session_id, "provider": provider, "model": model},
        })

    async def prompt(self, session_id: str, text: str, request_id: str) -> None:
        await self.rpc("session", "prompt", {
            "request": {
                "sessionId": session_id,
                "requestId": request_id,
                "mode": "queue",
                "content": [{"type": "text", "text": text}],
            },
        })

    async def cancel(self, session_id: str) -> None:
        with contextlib.suppress(DshWebError):
            await self.rpc("session", "cancel", {"request": {"sessionId": session_id}})

    async def session_row(self, session_id: str) -> dict | None:
        value = await self.rpc("session", "list", {"_request": {}})
        for row in value.get("items", []):
            if row.get("sessionId") == session_id:
                return row
        return None

    async def wait_turn(
        self,
        session_id: str,
        *,
        inactivity_seconds: float,
        retry_count: int = 3,
        quiet_seconds: float = 2.0,
        hard_cap_seconds: float = 4 * 3600,
        on_activity=None,
    ) -> int:
        """Wait until the session settles; return its final event seq.

        ``inactivity_seconds`` mirrors the owned-process heartbeat: the watch
        dog only fires after that long without any durable event progress.
        ``hard_cap_seconds`` bounds the total wait regardless of progress — a
        server-side turn that stays "running" while writing nothing would
        otherwise stall the lane forever. Transient service hiccups are
        retried a few times before giving up so the outer reconnect path can
        take over.
        """
        started = time.monotonic()
        last_seq = -1
        last_progress = started
        transient_failures = 0
        while True:
            try:
                row = await self.session_row(session_id)
            except DshWebError as error:
                if transient_failures < retry_count and error.code in {
                    "service_unreachable", "service_not_running", "service_unauthorized",
                }:
                    transient_failures += 1
                    await asyncio.sleep(2.0 * transient_failures)
                    continue
                raise
            if row is None:
                raise DshWebError("session_lost", f"session {session_id} disappeared from the dsh service")
            seq = int(row.get("projections", {}).get("asOfSeq", -1))
            now = time.monotonic()
            if seq != last_seq:
                if on_activity is not None and seq > last_seq:
                    on_activity(seq)
                last_seq, last_progress = seq, now
            idle = not row.get("running")
            if idle and seq > 0 and now - last_progress >= quiet_seconds:
                return seq
            if now - last_progress > inactivity_seconds:
                raise DshWebError(
                    "wall_timeout",
                    f"session {session_id} showed no event progress for {inactivity_seconds:.0f}s",
                )
            if now - started > hard_cap_seconds:
                raise DshWebError(
                    "turn_hard_cap",
                    f"session {session_id} still running after {hard_cap_seconds:.0f}s hard cap",
                )
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    async def read_turn(self, session_id: str, through_seq: int, max_messages: int = 12) -> _TurnResult:
        value = await self.rpc("session", "page", {
            "request": {
                "address": {"kind": "session", "sessionId": session_id},
                "throughSeq": through_seq,
                "maxMessages": max_messages,
            },
        })
        text, reason = "", "completed"
        for record in value.get("records", []):
            if record.get("type") != "event":
                continue
            event = record.get("event", {})
            event_type = event.get("type")
            if event_type == "assistant/message":
                content = event.get("data", {}).get("message", {}).get("content", [])
                joined = "".join(
                    block.get("text", "")
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "text"
                )
                if joined:
                    text = joined
            elif event_type == "turn/end":
                kind = event.get("data", {}).get("reason", {}).get("kind")
                if kind:
                    reason = str(kind)
        return _TurnResult(text, reason)

    async def read_trace(
        self,
        session_id: str,
        through_seq: int,
        since_seq: int,
        max_messages: int = 3000,
        text_cap: int = 800,
    ) -> list[dict]:
        """Pull one attempt's tool-call trace: events in ``(since_seq, through_seq]``.

        The records are the same message-aligned page the Web UI reads; each
        entry keeps the durable seq so rounds reconstruct exactly.
        """
        value = await self.rpc("session", "page", {
            "request": {
                "address": {"kind": "session", "sessionId": session_id},
                "throughSeq": through_seq,
                "maxMessages": max_messages,
            },
        })
        trace: list[dict] = []

        def clip(text: object) -> str:
            value = str(text or "")
            return value if len(value) <= text_cap else value[:text_cap] + "…"

        for record in value.get("records", []):
            if record.get("type") != "event":
                continue
            event = record.get("event", {})
            seq = int(event.get("seq", -1))
            if seq <= since_seq or seq > through_seq:
                continue
            event_type = event.get("type")
            data = event.get("data", {}) if isinstance(event.get("data"), dict) else {}
            if event_type == "tool/call":
                trace.append({
                    "seq": seq,
                    "event": "tool_call",
                    "turn": data.get("turn"),
                    "step": data.get("step"),
                    "name": data.get("name"),
                    "arguments": data.get("arguments"),
                })
            elif event_type == "tool/result":
                parts = []
                for block in data.get("message", {}).get("content", []):
                    if isinstance(block, dict) and block.get("type") == "tool-result":
                        for piece in block.get("content", []):
                            if isinstance(piece, dict) and piece.get("type") == "text":
                                parts.append(piece.get("text", ""))
                trace.append({
                    "seq": seq,
                    "event": "tool_result",
                    "turn": data.get("turn"),
                    "step": data.get("step"),
                    "call_id": data.get("message", {}).get("source", {}).get("callId"),
                    "result": clip("\n".join(parts)),
                })
            elif event_type == "turn/end":
                trace.append({
                    "seq": seq,
                    "event": "turn_end",
                    "reason": data.get("reason", {}).get("kind"),
                })
            elif event_type == "goal/change":
                trace.append({
                    "seq": seq,
                    "event": "goal_change",
                    "goal": data.get("goal", data),
                })
        trace.sort(key=lambda entry: entry["seq"])
        if value.get("hasMore"):
            trace.append({"event": "trace_truncated", "note": "older records beyond one page were not pulled"})
        return trace


class DshWebServiceManager:
    """Own one dsh web process and its persistent on-disk sessions."""

    def __init__(self, *, home: Path, base_port: int, cwd: Path) -> None:
        self.home = home.expanduser().resolve()
        self.base_port = int(base_port)
        self.cwd = cwd.resolve()
        self._lock = asyncio.Lock()
        self._client: DshWebClient | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task | None = None
        self._stderr_file = None

    def _state_path(self) -> Path:
        return self.home / ".arena-web-state.json"

    async def client(self, *, binary: str = "dsh", spawn: bool = True) -> DshWebClient:
        async with self._lock:
            if self._client is not None and await self._probe(self._client):
                return self._client
            adopted = await self._adopt_recorded_service()
            if adopted is not None:
                self._client = adopted
                return adopted
            if not spawn:
                raise DshWebError(
                    "service_not_running",
                    "the owned dsh web service is not running (adoption only, spawn disabled)",
                )
            self._client = await self._spawn_service(binary)
            return self._client

    async def shutdown(self) -> None:
        async with self._lock:
            client, self._client = self._client, None
            process, self._process = self._process, None
            task, self._stdout_task = self._stdout_task, None
            handle, self._stderr_file = self._stderr_file, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=10)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()

    async def _probe(self, client: DshWebClient) -> bool:
        with contextlib.suppress(DshWebError):
            await client.rpc("agentPresets", "list", {})
            return True
        return False

    async def _adopt_recorded_service(self) -> DshWebClient | None:
        state_path = self._state_path()
        if not state_path.is_file():
            return None
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            port, cookie = int(state["port"]), str(state["cookie"])
        except (OSError, ValueError, KeyError):
            return None
        client = DshWebClient(f"http://127.0.0.1:{port}", cookie, httpx.AsyncClient())
        if await self._probe(client):
            return client
        await client._http.aclose()
        return None

    async def _spawn_service(self, binary: str) -> DshWebClient:
        home = self.home
        home.mkdir(parents=True, exist_ok=True)
        env = {
            name: os.environ[name]
            for name in (
                "PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR",
                "DEEPSEEK_API_KEY", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
                "http_proxy", "https_proxy", "no_proxy",
                "NODE_EXTRA_CA_CERTS", "NODE_USE_ENV_PROXY", "SSL_CERT_FILE",
            )
            if name in os.environ
        }
        env["DSH_HOME"] = str(home)
        resolved, command_argv = resolve_harness_command(
            binary, ("web",), env
        )
        if shutil.which(resolved, path=env.get("PATH")) is None and not Path(resolved).is_file():
            raise DshWebError("dsh_binary_missing", f"dsh binary {binary!r} not found on PATH")
        last_error = ""
        for attempt in range(8):
            port = self.base_port + attempt
            stderr_path = home / "web-stderr.log"
            handle = open(stderr_path, "ab")
            process = await asyncio.create_subprocess_exec(
                resolved, *command_argv, "--port", str(port), "--no-open",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=handle,
                env=env,
                cwd=str(self.cwd),
            )
            token = await self._await_token(process, port)
            if token is None:
                last_error = f"dsh web on port {port} never became ready"
                await self._reap(process, handle)
                continue
            client = await self._authenticate(process, handle, port, token)
            if client is None:
                last_error = f"token exchange failed against port {port}"
                await self._reap(process, handle)
                continue
            self._record_state(port, client._cookie)
            return client
        raise DshWebError("service_spawn_failed", f"could not start the owned dsh web service: {last_error}")

    async def _await_token(self, process: asyncio.subprocess.Process, port: int) -> str | None:
        assert process.stdout is not None
        deadline = time.monotonic() + READINESS_TIMEOUT_SECONDS
        prefix = f"dsh web: http://127.0.0.1:{port}/?token="
        self._stderr_file = None
        while time.monotonic() < deadline:
            if process.returncode is not None:
                return None
            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout=max(0.1, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                continue
            text = line.decode("utf-8", errors="replace").strip()
            if text.startswith(prefix):
                token = text[len(prefix):]
                if token:
                    return token
        return None

    async def _authenticate(
        self,
        process: asyncio.subprocess.Process,
        stderr_handle,
        port: int,
        token: str,
    ) -> DshWebClient | None:
        base_url = f"http://127.0.0.1:{port}"
        http = httpx.AsyncClient()
        try:
            response = await http.get(f"{base_url}/", params={"token": token}, follow_redirects=False)
        except httpx.HTTPError:
            await http.aclose()
            return None
        cookie = response.headers.get("set-cookie", "").split(";", 1)[0]
        if response.status_code not in (200, 303) or "=" not in cookie:
            await http.aclose()
            return None
        # Keep draining stdout so the child never blocks on a full pipe.
        assert process.stdout is not None
        self._process = process
        self._stderr_file = stderr_handle
        self._stdout_task = asyncio.create_task(self._drain_stdout(process.stdout))
        return DshWebClient(base_url, cookie, http)

    async def _drain_stdout(self, stream: asyncio.StreamReader) -> None:
        with contextlib.suppress(asyncio.CancelledError, ValueError):
            while True:
                line = await stream.readline()
                if not line:
                    return

    async def _reap(self, process: asyncio.subprocess.Process, stderr_handle) -> None:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=5)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
        with contextlib.suppress(OSError):
            stderr_handle.close()

    def _record_state(self, port: int, cookie: str) -> None:
        state_path = self._state_path()
        temporary = self.home / f".arena-web-state-{os.getpid()}.tmp"
        temporary.write_text(json.dumps({"port": port, "cookie": cookie}), encoding="utf-8")
        os.replace(temporary, state_path)


def lane_session_id(lane_id: str) -> str:
    """Deterministic dsh session id: rounds and restarts resume one conversation."""
    return f"session-arena-{lane_id}"


__all__ = [
    "DshWebClient",
    "DshWebError",
    "DshWebServiceManager",
    "lane_session_id",
]
