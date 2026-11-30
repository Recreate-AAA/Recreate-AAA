"""Run the source-video contract through a saved local ACP harness configuration."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from bench_builder.harness_plugins import HarnessRunRequest, get_harness_plugin
from bench_builder.harness_plugins.models import is_harness_model_id
from bench_builder.video_agent_goal_runner import (
    VideoAgentRunnerConfig,
    VideoAgentRunnerError,
    VideoAgentRunnerResult,
    _mcp_args,
    _resolved_config,
)


VIDEO_AGENT_HARNESS_IDS = frozenset({"codex_goals", "acpx"})
_ARCHIVES = {"acpx": "acpx-session.json"}


def normalize_video_harness_config(
    value: Mapping[str, Any] | None, *, model: str = "", timeout_seconds: int = 3600,
) -> dict[str, Any]:
    """Validate and detach the immutable execution snapshot from mutable settings."""
    config = dict(value) if value is not None else {
        "id": "", "name": "Codex Goals", "plugin_id": "codex_goals",
        "model": model or None, "options": {}, "goal_mode": True,
        "timeout_seconds": timeout_seconds,
    }
    plugin_id = config.get("plugin_id", "codex_goals")
    if plugin_id not in VIDEO_AGENT_HARNESS_IDS:
        raise VideoAgentRunnerError(
            f"{plugin_id} does not support Video Agent's local video package and MCP tools; "
            "choose Codex Goals or acpx"
        )
    selected_model = config.get("model")
    if selected_model is not None and (
        not isinstance(selected_model, str)
        or (selected_model != "" and not is_harness_model_id(selected_model))
    ):
        raise VideoAgentRunnerError("Video Agent model is invalid")
    timeout = config.get("timeout_seconds", timeout_seconds)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
        raise VideoAgentRunnerError("Video Agent timeout is invalid")
    goal_mode = config.get("goal_mode", True)
    if not isinstance(goal_mode, bool):
        raise VideoAgentRunnerError("Video Agent Goal mode is invalid")
    raw_options = config.get("options", {})
    if not isinstance(raw_options, Mapping):
        raise VideoAgentRunnerError("Video Agent harness options are invalid")
    if plugin_id == "codex_goals":
        if raw_options or not goal_mode:
            raise VideoAgentRunnerError("Codex Goals requires Goal mode and has no agent options")
        options = {}
    else:
        plugin = get_harness_plugin(plugin_id)
        options = plugin.validate_options(raw_options)
        if goal_mode and not plugin.descriptor.supports_goal_mode:
            raise VideoAgentRunnerError(f"{plugin_id} does not support Goal mode")
    return {
        "id": str(config.get("id") or ""),
        "name": str(config.get("name") or plugin_id),
        "plugin_id": plugin_id,
        "model": selected_model or None,
        "options": dict(options),
        "goal_mode": goal_mode,
        "timeout_seconds": timeout,
    }


def video_harness_uses_native_goals(config: Mapping[str, Any]) -> bool:
    return bool(config.get("goal_mode", True)) and (
        config["plugin_id"] == "codex_goals"
        or config.get("options", {}).get("agent") == "codex"
    )


def _write_state(path: Path, payload: Mapping[str, Any]) -> None:
    # Kept separate from the job projection so an interrupted turn keeps its exact index.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _session_generation(path: Path) -> int:
    """How many times the plugin replaced this job's provider conversation with a fresh one."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("generation")
    except (OSError, ValueError, AttributeError):
        return 0
    return value if isinstance(value, int) and value >= 0 else 0


def _archive_thread_id(archive: Path) -> str | None:
    if not archive.is_file() or archive.is_symlink():
        return None
    from bench_builder.harness_plugins.acpx import _archived_acp_session_id

    try:
        return _archived_acp_session_id(archive) or None
    except (OSError, ValueError, AttributeError):
        return None


class _ActivityAdapter:
    """Keep the existing public activity shape across Codex and ACP transports."""

    def __init__(self, plugin_id: str):
        self.plugin_id = plugin_id
        self.prefix = uuid.uuid4().hex
        self.message_index = 0
        self.message_kind = ""
        self.message_text = ""
        self.tools: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _text(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return "\n".join(filter(None, (_ActivityAdapter._text(part) for part in value)))
        if isinstance(value, Mapping):
            if value.get("type") in {"image", "audio", "resource_link"}:
                return ""
            return str(value.get("text") or "") or _ActivityAdapter._text(value.get("content"))
        return ""

    def translate(self, event: Mapping[str, Any]) -> dict[str, Any]:
        if str(event.get("type", "")).startswith("item."):
            return dict(event)
        update = event
        if event.get("type") == "acp_session_update":
            update = event.get("update", {})
        elif event.get("method") == "session/update":
            params = event.get("params", {})
            update = params.get("update", params) if isinstance(params, Mapping) else {}
        if not isinstance(update, Mapping):
            update = {}
        kind = update.get("sessionUpdate") or update.get("type")
        base = {"plugin_id": self.plugin_id, "native_event": dict(event)}
        if kind in {"agent_message_chunk", "agent_thought_chunk", "agent_message", "reasoning"}:
            message_kind = "reasoning" if kind in {"agent_thought_chunk", "reasoning"} else "agent_message"
            if self.message_kind != message_kind:
                self.message_index += 1
                self.message_text = ""
                self.message_kind = message_kind
            self.message_text += self._text(update.get("content") or update.get("text"))
            return {**base, "type": "item.updated", "item": {
                "id": f"{self.prefix}-message-{self.message_index}",
                "type": message_kind, "text": self.message_text,
            }}
        self.message_kind = ""
        if kind in {"tool_call", "tool_call_update"}:
            tool_id = str(update.get("toolCallId") or update.get("tool_call_id") or update.get("id") or len(self.tools))
            previous = self.tools.setdefault(tool_id, {})
            previous.update({key: value for key, value in update.items() if value is not None})
            status = str(previous.get("status") or "running")
            output = self._text(previous.get("content")) or self._text(previous.get("rawOutput"))
            inputs = previous.get("rawInput", previous.get("arguments", {}))
            if previous.get("kind") == "execute":
                command = inputs.get("command") if isinstance(inputs, Mapping) else inputs
                item = {"type": "command_execution", "command": command or previous.get("title", "Execute"),
                        "aggregated_output": output}
            else:
                item = {"type": "mcp_tool_call", "tool": previous.get("title") or previous.get("name") or "Agent tool",
                        "arguments": inputs, "result": {"content": [{"type": "text", "text": output}]}}
            return {**base, "type": "item.completed" if status in {"completed", "failed"} else "item.updated",
                    "item": {**item, "id": f"{self.prefix}-tool-{tool_id}", "status": status}}
        if event.get("type") == "acp_turn_complete":
            return {**base, "type": "turn.completed"}
        return {"type": "video_agent.harness_event", "plugin_id": self.plugin_id, "event": dict(event)}


def _run_with_live_events(
    plugin, request: HarnessRunRequest,
    event_callback: Callable[[Mapping[str, Any]], None],
    terminal_log_callback: Callable[[str], None],
    raw_line_callback: Callable[[str], None] | None = None,
):
    """Project the plugin-owned event stream while its synchronous run is active."""
    path = request.evidence_dir / plugin.descriptor.events_name
    if path.is_symlink():
        raise VideoAgentRunnerError("Video Agent harness events must not be a symlink")
    path.unlink(missing_ok=True)
    done = threading.Event()
    errors: list[Exception] = []
    offset = 0
    pending = b""
    emitted = 0
    activity = _ActivityAdapter(plugin.descriptor.plugin_id)

    def emit(line: str) -> None:
        nonlocal emitted
        emitted += 1
        if raw_line_callback is not None:
            raw_line_callback(line)
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            terminal_log_callback(line)
            return
        if isinstance(event, Mapping):
            event_callback(activity.translate(event))
        else:
            terminal_log_callback(line)

    def drain() -> None:
        nonlocal offset, pending
        try:
            with path.open("rb") as stream:
                if path.stat().st_size < offset:
                    offset = 0
                    pending = b""
                stream.seek(offset)
                data = stream.read()
                offset = stream.tell()
        except FileNotFoundError:
            return
        lines = (pending + data).split(b"\n")
        pending = lines.pop()
        for line in lines:
            if line.strip():
                emit(line.decode("utf-8", errors="replace"))

    def tail() -> None:
        try:
            while not done.wait(0.1):
                drain()
            drain()
            if pending.strip():
                emit(pending.decode("utf-8", errors="replace"))
        except Exception as exc:
            errors.append(exc)

    reader = threading.Thread(target=tail, name="video-agent-harness-events", daemon=True)
    reader.start()
    try:
        result = plugin.run(request)
    finally:
        done.set()
        reader.join()
    if errors:
        raise errors[0]
    if not emitted:
        for line in result.stdout.splitlines():
            emit(line)
    return result


def run_video_agent_harness(
    config: VideoAgentRunnerConfig,
    prompt: str,
    *,
    harness_config: Mapping[str, Any],
    run_dir: Path,
    job_id: str,
    thread_id: str | None = None,
    event_callback: Callable[[Mapping[str, Any]], None] | None = None,
    terminal_log_callback: Callable[[str], None] | None = None,
    thread_bound_callback: Callable[[str], None] | None = None,
    cancellation_requested: Callable[[], bool] | None = None,
    completion_check: Callable[[], list[str]] | None = None,
) -> VideoAgentRunnerResult:
    """Reuse plugin sessions, with one job deadline and verified handoff completion."""
    config = _resolved_config(config)
    selected = normalize_video_harness_config(harness_config)
    plugin_id = selected["plugin_id"]
    if plugin_id not in _ARCHIVES:
        raise VideoAgentRunnerError("Codex Goals must use its native Video Agent runner")
    plugin = get_harness_plugin(plugin_id)
    event_callback = event_callback or (lambda _event: None)
    terminal_log_callback = terminal_log_callback or (lambda _line: None)
    thread_bound_callback = thread_bound_callback or (lambda _thread: None)
    cancellation_requested = cancellation_requested or (lambda: False)
    evidence_dir = run_dir / "harness"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    state_path = evidence_dir / "video-agent-session.json"
    archive = evidence_dir / _ARCHIVES[plugin_id]
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    turn_index = int(state.get("turn_index", 1))
    elapsed = (
        max(0.0, (datetime.now(timezone.utc) - datetime.fromisoformat(config.started_at)).total_seconds())
        if config.started_at else 0.0
    )
    deadline = time.monotonic() + config.timeout_seconds - elapsed
    active_thread = thread_id
    # The acpx plugin replaces the provider conversation when its context passes the budget (a planned
    # rollover, counted in session-generation.json). The thread id then changes; that is not another job's
    # session, so the thread is re-bound instead of failing a long analysis.
    generation_path = evidence_dir / "session-generation.json"
    bound_generation = int(state.get("bound_generation") or 0)
    feedback = str(state.get("feedback") or "")
    servers = ({
        "name": "video_agent", "command": config.mcp_command[0],
        "args": list(_mcp_args(config)), "env": [],
    },)

    def stopped() -> bool:
        return cancellation_requested() or time.monotonic() >= deadline

    # Tokens and cost of every turn of this job (the per-turn event file is replaced each turn), live in
    # the job's metrics.json until the worker writes the final record there.
    from bench_builder.metrics import AcpMetricsAdapter, BuildMetrics

    metrics = AcpMetricsAdapter(BuildMetrics(
        run_dir / "metrics.json", plugin_id=plugin_id,
        agent=str(selected["options"].get("agent") or getattr(plugin.descriptor, "default_agent", "") or ""),
        model=selected["model"] or "",
    ))

    for _ in range(config.max_turns):
        remaining = deadline - time.monotonic()
        if cancellation_requested():
            return VideoAgentRunnerResult("cancelled", None, active_thread, turn_index - 1, 130, False, "cancelled")
        if remaining <= 0:
            return VideoAgentRunnerResult("timed_out", None, active_thread, turn_index - 1, 124, True,
                                          "Video Agent exceeded its total job wall-clock budget")
        event_callback({"type": "video_agent.budget", "remaining_seconds": round(remaining, 1),
                        "total_seconds": config.timeout_seconds, "turn": turn_index})
        prompt_path = evidence_dir / "prompt.md"
        resume_note = (
            "\nResume the existing Video Agent session and recover progress from the "
            "retained handoff documents. Continue the same objective and any existing "
            "native goal; do not create a replacement goal or repeat completed inspection.\n"
            if state.get("started") or archive.is_file() else ""
        )
        prompt_path.write_text(
            prompt + resume_note + ("\n" + feedback if feedback else "")
            + f"\nRemaining job wall-clock budget: {remaining:.0f} seconds.\n",
            encoding="utf-8",
        )
        _write_state(state_path, {"started": True, "turn_index": turn_index, "feedback": feedback,
                                  "bound_generation": bound_generation})
        request = HarnessRunRequest(
            candidate=config.analysis_dir,
            public=config.input_dir,
            prompt_path=prompt_path,
            model=selected["model"] or "",
            timeout_seconds=max(1, math.ceil(remaining)),
            hidden_roots=(), evidence_dir=evidence_dir,
            toolchain_sha256="", tools_sha256="", node_version="", chromium_revision="",
            goal_mode=selected["goal_mode"], options=selected["options"],
            conversation_id=f"video-agent:{job_id}", turn_index=turn_index,
            resume_interrupted=bool(state.get("started")) or turn_index > 1,
            retry_count=0,
            previous_session_archive=archive if archive.is_file() else None,
            cancel_requested=stopped,
            mcp_servers=servers,
        )
        result = _run_with_live_events(plugin, request, event_callback, terminal_log_callback,
                                       raw_line_callback=metrics.consume_line)
        if result.stderr:
            terminal_log_callback(result.stderr)
        candidate_thread = _archive_thread_id(archive)
        if candidate_thread:
            generation = _session_generation(generation_path)
            if active_thread is not None and active_thread != candidate_thread:
                if generation <= bound_generation:
                    raise VideoAgentRunnerError("Harness resumed a different Video Agent session")
                terminal_log_callback("Video Agent conversation was replaced by a fresh one after reaching its "
                                      "context budget; the analysis on disk continues.\n")
                active_thread = None
            if active_thread is None:
                active_thread = candidate_thread
                thread_bound_callback(candidate_thread)
            bound_generation = generation
        if cancellation_requested():
            return VideoAgentRunnerResult("cancelled", None, active_thread, turn_index, 130, False, "cancelled")
        if result.timed_out or time.monotonic() >= deadline:
            return VideoAgentRunnerResult("timed_out", None, active_thread, turn_index, 124, True,
                                          "Video Agent exceeded its total job wall-clock budget")
        goal_status = result.evidence.get("goal_status")
        if goal_status == "blocked" or result.status == "blocked":
            return VideoAgentRunnerResult("blocked", "blocked", active_thread, turn_index, 2, False,
                                          result.stderr or "Video Agent goal blocked")
        completed = result.returncode == 0 and (
            not selected["goal_mode"] or goal_status == "complete"
        )
        if not completed:
            return VideoAgentRunnerResult("failed", None, active_thread, turn_index, result.returncode or 1,
                                          False, result.stderr or "Video Agent harness did not complete its objective")
        pending = completion_check() if completion_check else []
        if not pending:
            event_callback({"type": "goal.terminal", "goal_status": "complete",
                            "source": "harness_completion", "plugin_id": plugin_id})
            return VideoAgentRunnerResult("completed", "complete", active_thread, turn_index, 0, False,
                                          "Video Agent analysis complete")
        event_callback({"type": "video_agent.inventory_pending", "pending_count": len(pending),
                        "pending": pending[:30], "message": "Video Agent handoff has unfinished inventory work"})
        if not archive.is_file() or archive.is_symlink():
            return VideoAgentRunnerResult("failed", None, active_thread, turn_index, 1, False,
                                          "Video Agent handoff is incomplete and the harness retained no session archive")
        feedback = (
            "Continue this exact session and finish the source-video handoff. Do not create "
            "a replacement native goal. Completion was premature: get_inventory_status found "
            "unfinished work. Repair the same handoff documents using real source evidence; "
            "do not invent reviews or remove inventory records to hide gaps. Pending items:\n- "
            + "\n- ".join(pending[:30])
        )
        turn_index += 1
        state = {"started": True, "turn_index": turn_index, "feedback": feedback}
        _write_state(state_path, state)
    return VideoAgentRunnerResult("failed", None, active_thread, turn_index - 1, 1, False,
                                  "Video Agent exceeded its automatic turn limit")
