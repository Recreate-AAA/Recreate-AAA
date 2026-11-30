"""Persistent Codex Goals runner for Video Agent analysis packages.

The runner deliberately owns only process, command, and event semantics.  The
durable job service in :mod:`bench_builder.video_agent` supplies callbacks that
project each event and the first Codex thread ID to disk.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence
import uuid


_THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")
_DISABLED_DISCOVERY = (
    "features.multi_agent=true",
    "features.multi_agent_v2=false",
    "features.apps=false",
    "features.plugins=false",
    "features.memories=false",
    "features.in_app_browser=false",
    "features.browser_use=false",
    "features.browser_use_full_cdp_access=false",
    "features.browser_use_external=false",
    "features.computer_use=false",
    "features.image_generation=false",
    "features.remote_plugin=false",
    "features.plugin_sharing=false",
    "features.skill_mcp_dependency_install=false",
    "features.skill_search=false",
    # Invoke the snapshotted skill explicitly without injecting unrelated user catalogs.
    "skills.include_instructions=false",
    "skills.bundled.enabled=false",
    "orchestrator.skills.enabled=false",
    "include_collaboration_mode_instructions=true",
    "include_apps_instructions=false",
    "plugins={}",
)


class VideoAgentRunnerError(RuntimeError):
    """Raised when a Video Agent Codex command cannot be constructed safely."""


@dataclass(frozen=True)
class VideoAgentRunnerConfig:
    """Immutable inputs shared by initial and resumed Video Agent turns."""

    analysis_dir: Path
    input_dir: Path
    overview_dir: Path
    samples_dir: Path
    codex_home: Path
    auth_path: Path | None = None
    model: str = ""
    timeout_seconds: int = 3_600
    codex_binary: str = "codex"
    mcp_command: tuple[str, ...] = (
        sys.executable,
        str(Path(__file__).resolve().with_name("video_agent_tools.py")),
    )
    max_turns: int = 100
    started_at: str | None = None
    wiki_enabled: bool = False


@dataclass(frozen=True)
class VideoAgentRunnerResult:
    """Infrastructure and semantic outcome of one automatic goal loop."""

    status: str
    goal_status: str | None
    thread_id: str | None
    turn_count: int
    returncode: int
    timed_out: bool
    message: str


_EventCallback = Callable[[Mapping[str, Any]], None]
_ThreadCallback = Callable[[str], None]
_TerminalCallback = Callable[[str], None]
_Cancelled = Callable[[], bool]
_TurnExecutor = Callable[..., tuple[subprocess.CompletedProcess[str], bool]]


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_array(values: Sequence[str]) -> str:
    return "[" + ",".join(_toml_string(value) for value in values) + "]"


def _resolved_config(config: VideoAgentRunnerConfig) -> VideoAgentRunnerConfig:
    directories = (
        Path(config.analysis_dir).resolve(),
        Path(config.input_dir).resolve(),
        Path(config.overview_dir).resolve(),
        Path(config.samples_dir).resolve(),
    )
    if any(not path.is_dir() or path.is_symlink() for path in directories):
        raise VideoAgentRunnerError("Video Agent package directories must be regular directories")
    package_dir = directories[0].parent
    if any(path.parent != package_dir for path in directories[1:]):
        raise VideoAgentRunnerError("Video Agent directories must share one package root")
    codex_home = Path(config.codex_home)
    if codex_home.is_symlink():
        raise VideoAgentRunnerError("Video Agent Codex home must not be a symlink")
    if not 1 <= config.timeout_seconds <= 86_400:
        raise VideoAgentRunnerError("timeout_seconds must be between 1 and 86400")
    if not 1 <= config.max_turns <= 10_000:
        raise VideoAgentRunnerError("max_turns must be between 1 and 10000")
    if not config.codex_binary or not config.mcp_command:
        raise VideoAgentRunnerError("Codex binary and MCP command are required")
    auth_path = Path(config.auth_path).resolve() if config.auth_path is not None else None
    if auth_path is not None and (auth_path.is_symlink() or not auth_path.is_file()):
        raise VideoAgentRunnerError("Video Agent Codex auth must be a regular file")
    return VideoAgentRunnerConfig(
        analysis_dir=directories[0],
        input_dir=directories[1],
        overview_dir=directories[2],
        samples_dir=directories[3],
        codex_home=codex_home.resolve(),
        auth_path=auth_path,
        model=config.model,
        timeout_seconds=config.timeout_seconds,
        codex_binary=config.codex_binary,
        mcp_command=tuple(config.mcp_command),
        max_turns=config.max_turns,
        started_at=config.started_at,
        wiki_enabled=config.wiki_enabled,
    )


def _mcp_args(config: VideoAgentRunnerConfig) -> tuple[str, ...]:
    return (
        *config.mcp_command[1:],
        "--input-dir",
        str(config.input_dir),
        "--overview-dir",
        str(config.overview_dir),
        "--samples-dir",
        str(config.samples_dir),
        "--analysis-dir",
        str(config.analysis_dir),
    )


def _configuration_overrides(config: VideoAgentRunnerConfig) -> tuple[str, ...]:
    values = (
        "mcp_servers={}",
        *_DISABLED_DISCOVERY,
        f"mcp_servers.video_agent.command={_toml_string(config.mcp_command[0])}",
        f"mcp_servers.video_agent.args={_toml_array(_mcp_args(config))}",
        "mcp_servers.video_agent.enabled=true",
        "mcp_servers.video_agent.startup_timeout_sec=120",
        "mcp_servers.video_agent.tool_timeout_sec=180",
    )
    flattened: list[str] = []
    for value in values:
        flattened.extend(("-c", value))
    return tuple(flattened)


def build_video_agent_codex_argv(
    config: VideoAgentRunnerConfig,
    *,
    thread_id: str | None = None,
) -> tuple[str, ...]:
    """Build an initial or exact-resume Codex command for one isolated job."""

    config = _resolved_config(config)
    if thread_id is not None and not _THREAD_ID.fullmatch(thread_id):
        raise VideoAgentRunnerError("persisted Codex thread ID is invalid")
    prefix = (
        config.codex_binary,
        "--enable",
        "goals",
        "--sandbox",
        "danger-full-access",
        "-a",
        "never",
        *_configuration_overrides(config),
        "exec",
    )
    common = (
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--json",
        *(("-m", config.model) if config.model else ()),
    )
    if thread_id is not None:
        return (*prefix, "resume", *common, thread_id, "-")
    return (*prefix, *common, "-C", str(config.analysis_dir), "-")


def _write_isolated_config(config: VideoAgentRunnerConfig) -> None:
    config.codex_home.mkdir(parents=True, exist_ok=True)
    target = config.codex_home / "config.toml"
    if target.is_symlink():
        raise VideoAgentRunnerError("Video Agent Codex config must not be a symlink")
    content = (
        "# Job-owned Video Agent configuration. Loaded explicitly through CLI overrides.\n"
        "# tools = get_video_metadata, sample_frames, get_inventory_status, inspect_checkpoint, detect_objects\n"
        "[mcp_servers.video_agent]\n"
        f"command = {_toml_string(config.mcp_command[0])}\n"
        f"args = {_toml_array(_mcp_args(config))}\n"
        "enabled = true\n"
        "startup_timeout_sec = 120\n"
        "tool_timeout_sec = 180\n"
    )
    temporary = target.parent / f".config-{uuid.uuid4().hex[:8]}.tmp"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _seed_host_auth(config: VideoAgentRunnerConfig) -> None:
    """Copy the existing local Codex login into the ignored job-owned home."""

    target = config.codex_home / "auth.json"
    if target.is_symlink():
        raise VideoAgentRunnerError("Video Agent Codex auth must not be a symlink")
    if target.is_file():
        return
    source = config.auth_path
    if source is None or source == target.resolve():
        return
    temporary = target.parent / f".auth-{uuid.uuid4().hex[:8]}.tmp"
    try:
        shutil.copy2(source, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _persisted_goal_status(codex_home: Path, thread_id: str) -> str | None:
    """Read the authoritative goal state written by Codex's goal tool."""

    database = codex_home / "goals_1.sqlite"
    if database.is_symlink() or not database.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "SELECT status FROM thread_goals WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    if row and row[0] in {"complete", "blocked", "budget_limited"}:
        return str(row[0])
    return None


def _resume_prompt(*, wiki_enabled: bool = False) -> str:
    source_scope = (
        "Continue bound video analysis and enabled Wiki research through search_wiki, "
        "read_wiki_page, read_wiki_image and get_wiki_status, preserving wiki/config.json and the "
        "snapshotted skill's source rules. "
        if wiki_enabled else "Continue analyzing only the bound video evidence. "
    )
    return (
        "Resume the active Video Agent goal in this exact persisted session. "
        "First call get_goal to recover the current objective and progress. "
        + source_scope + "The `video_agent` MCP server exposes "
        "`get_video_metadata`, `sample_frames`, `get_inventory_status`, `inspect_checkpoint` "
        "and `detect_objects` as direct tool calls. Resume pending source-inventory work "
        "using get_inventory_status; invoke those MCP tools, "
        "not shell commands or MCP resources, and do not try Get-Command, where.exe, or the "
        "resource-list APIs. Revise the Markdown and compact JSON "
        "documents incrementally, and call update_goal(complete) only when your own "
        "analysis objective is complete. Do not create a replacement goal."
    )


def _goal_completed_before_deadline(config: VideoAgentRunnerConfig, thread_id: str | None,
                                    deadline_epoch: float) -> bool:
    """A native goal can commit before its final CLI response finishes streaming."""
    if thread_id is None:
        return False
    database = config.codex_home / "goals_1.sqlite"
    if database.is_symlink() or not database.is_file():
        return False
    try:
        connection = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "SELECT status, updated_at_ms FROM thread_goals WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
        finally:
            connection.close()
        return bool(row and row[0] == "complete" and float(row[1]) <= deadline_epoch * 1000)
    except (sqlite3.Error, TypeError, ValueError):
        return False


def _stop_process(process: subprocess.Popen[str]) -> None:
    if os.name == "nt" and process.poll() is None:
        # This exact owned CLI process may have native subagents and MCP children.
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        if process.poll() is not None:
            return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _execute_turn(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    input_text: str,
    timeout_seconds: int,
    on_stdout_line: Callable[[str], None],
    cancellation_requested: _Cancelled,
    on_stderr_line: Callable[[str], None] | None = None,
) -> tuple[subprocess.CompletedProcess[str], bool]:
    """Stream one Codex turn while retaining bounded cancellation and timeout."""

    process = subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )
    messages: queue.Queue[tuple[str, str | None]] = queue.Queue()

    def drain(name: str, stream: Any) -> None:
        if stream is not None:
            for line in iter(stream.readline, ""):
                messages.put((name, line))
            stream.close()
        messages.put((name, None))

    stdout_thread = threading.Thread(
        target=drain, args=("stdout", process.stdout), daemon=True
    )
    stderr_thread = threading.Thread(
        target=drain, args=("stderr", process.stderr), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()
    if process.stdin is not None:
        try:
            process.stdin.write(input_text)
            process.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    deadline = time.monotonic() + timeout_seconds
    finished_streams: set[str] = set()
    stdout: list[str] = []
    stderr: list[str] = []
    timed_out = False
    stopped = False
    while len(finished_streams) < 2 or process.poll() is None:
        if cancellation_requested() and not stopped:
            _stop_process(process)
            stopped = True
        if time.monotonic() >= deadline and not stopped:
            timed_out = True
            _stop_process(process)
            stopped = True
        try:
            name, line = messages.get(timeout=0.1)
        except queue.Empty:
            continue
        if line is None:
            finished_streams.add(name)
        elif name == "stdout":
            stdout.append(line)
            on_stdout_line(line)
        else:
            stderr.append(line)
            if on_stderr_line is not None:
                on_stderr_line(line)
    stdout_thread.join(timeout=5)
    stderr_thread.join(timeout=5)
    return (
        subprocess.CompletedProcess(
            list(argv),
            int(process.returncode or 0),
            stdout="".join(stdout),
            stderr="".join(stderr),
        ),
        timed_out,
    )


def run_video_agent_goal_loop(
    config: VideoAgentRunnerConfig,
    prompt: str,
    *,
    thread_id: str | None = None,
    event_callback: _EventCallback | None = None,
    terminal_log_callback: _TerminalCallback | None = None,
    thread_bound_callback: _ThreadCallback | None = None,
    cancellation_requested: _Cancelled | None = None,
    turn_executor: _TurnExecutor = _execute_turn,
    completion_check: Callable[[], list[str]] | None = None,
) -> VideoAgentRunnerResult:
    """Run automatic turns until Codex emits a terminal Goal event or infrastructure stops."""

    config = _resolved_config(config)
    if not isinstance(prompt, str) or not prompt.strip():
        raise VideoAgentRunnerError("Video Agent prompt must be non-empty")
    if thread_id is not None and not _THREAD_ID.fullmatch(thread_id):
        raise VideoAgentRunnerError("persisted Codex thread ID is invalid")
    event_callback = event_callback or (lambda _event: None)
    terminal_log_callback = terminal_log_callback or (lambda _line: None)
    thread_bound_callback = thread_bound_callback or (lambda _thread_id: None)
    cancellation_requested = cancellation_requested or (lambda: False)
    _write_isolated_config(config)
    _seed_host_auth(config)

    env = os.environ.copy()
    env["CODEX_HOME"] = str(config.codex_home)
    active_thread = thread_id
    goal_status: str | None = None
    message = ""
    returncode = 0
    timed_out = False
    inventory_feedback = ""
    elapsed = max(0.0, (datetime.now(timezone.utc) - datetime.fromisoformat(config.started_at)).total_seconds()) if config.started_at else 0.0
    deadline = time.monotonic() + config.timeout_seconds - elapsed
    deadline_epoch = datetime.now(timezone.utc).timestamp() + config.timeout_seconds - elapsed

    for turn_count in range(1, config.max_turns + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return VideoAgentRunnerResult(
                "timed_out", None, active_thread, turn_count - 1, 124, True,
                "Video Agent exceeded its total job wall-clock budget")
        if cancellation_requested():
            return VideoAgentRunnerResult(
                "cancelled", None, active_thread, turn_count - 1, 130, False, "cancelled"
            )
        # A completed goal may need another turn to repair its inventory. Never
        # reuse that earlier terminal state when the correction turn changes the
        # persisted native goal without emitting a recognized terminal event.
        goal_status = None
        message = ""
        argv = build_video_agent_codex_argv(config, thread_id=active_thread)
        input_text = prompt if active_thread is None else (inventory_feedback or _resume_prompt(wiki_enabled=config.wiki_enabled))
        input_text += f"\nRemaining job wall-clock budget: {remaining:.0f} seconds."
        event_callback({"type": "video_agent.budget", "remaining_seconds": round(remaining, 1),
                        "total_seconds": config.timeout_seconds, "turn": turn_count})

        def on_stdout_line(line: str) -> None:
            nonlocal active_thread, goal_status, message
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                terminal_log_callback(line)
                return
            if not isinstance(event, Mapping):
                terminal_log_callback(line)
                return
            event_callback(event)
            if event.get("type") == "thread.started":
                candidate = str(event.get("thread_id") or "")
                if not _THREAD_ID.fullmatch(candidate):
                    raise VideoAgentRunnerError("Codex returned an invalid thread ID")
                if active_thread is not None and candidate != active_thread:
                    raise VideoAgentRunnerError("Codex resumed a different thread")
                if active_thread is None:
                    active_thread = candidate
                    thread_bound_callback(candidate)
            if event.get("type") == "goal.terminal":
                candidate_status = str(event.get("goal_status") or "")
                if candidate_status in {"complete", "blocked"}:
                    goal_status = candidate_status
                    message = str(event.get("message") or "")

        stderr_streamed = False

        def on_stderr_line(line: str) -> None:
            nonlocal stderr_streamed
            stderr_streamed = True
            terminal_log_callback(line)

        try:
            completed, timed_out = turn_executor(
                argv,
                cwd=config.analysis_dir,
                env=env,
                input_text=input_text,
                timeout_seconds=remaining,
                on_stdout_line=on_stdout_line,
                on_stderr_line=on_stderr_line,
                cancellation_requested=cancellation_requested,
            )
            returncode = int(completed.returncode)
            if completed.stderr and not stderr_streamed:
                terminal_log_callback(completed.stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            message = str(exc)
            terminal_log_callback(message)
            return VideoAgentRunnerResult(
                "failed", None, active_thread, turn_count, 1, False, message
            )
        if cancellation_requested():
            return VideoAgentRunnerResult(
                "cancelled", None, active_thread, turn_count, returncode or 130, False, "cancelled"
            )
        if timed_out:
            # Do not replace an already committed semantic success with a transport
            # timeout. Structural readiness alone can never promote an active goal.
            if (_goal_completed_before_deadline(config, active_thread, deadline_epoch)
                    and not (completion_check() if completion_check is not None else [])):
                message = "Native goal completed before deadline; final CLI response was interrupted"
                event_callback({"type": "goal.terminal", "thread_id": active_thread,
                                "goal_status": "complete", "message": message,
                                "source": "persisted_goal_state_before_deadline"})
                return VideoAgentRunnerResult(
                    "completed", "complete", active_thread, turn_count, 0, True, message)
            return VideoAgentRunnerResult(
                "timed_out", None, active_thread, turn_count, returncode or 124, True, "timed out"
            )
        if returncode != 0:
            return VideoAgentRunnerResult(
                "failed", None, active_thread, turn_count, returncode, False, message
            )
        if goal_status is None and active_thread is not None:
            persisted_status = _persisted_goal_status(config.codex_home, active_thread)
            if persisted_status == "budget_limited":
                return VideoAgentRunnerResult(
                    "failed", None, active_thread, turn_count, 75, False,
                    "Video Agent goal exhausted its token budget; retained analysis is incomplete",
                )
            if persisted_status is not None:
                goal_status = persisted_status
                message = f"Video Agent goal {persisted_status}"
                event_callback(
                    {
                        "type": "goal.terminal",
                        "thread_id": active_thread,
                        "goal_status": persisted_status,
                        "message": message,
                        "source": "persisted_goal_state",
                    }
                )
        if goal_status == "blocked":
            return VideoAgentRunnerResult(
                "blocked", "blocked", active_thread, turn_count, 2, False, message
            )
        if goal_status == "complete":
            pending = completion_check() if completion_check is not None else []
            if pending and active_thread is not None:
                message = f"Source inventory has {len(pending)} unfinished items"
                event_callback({"type": "video_agent.inventory_pending", "message": message,
                                "pending_count": len(pending), "pending": pending[:30]})
                inventory_feedback = (
                    "Continue the authorized source-video analysis in this exact session. "
                    "The native goal was marked complete, but its required inventory work is unfinished. "
                    "Do not create a replacement goal. Finish the remaining work and update the same "
                    "three handoff documents. Follow the job's skill and use get_inventory_status "
                    "to check references and atomic requirements. Choose tools as needed, including "
                    "detect_objects when detection will help. No Builder or Judge is involved. "
                    "Do not remove inventory checkpoints or invent reviews to hide missing work. "
                    "Explicit unknowns require real evidence limitations. Pending items:\n- "
                    + "\n- ".join(pending[:30])
                )
                continue
            return VideoAgentRunnerResult(
                "completed", "complete", active_thread, turn_count, 0, False, message
            )
        if active_thread is None:
            message = "Codex did not return a resumable thread ID"
            terminal_log_callback(message)
            return VideoAgentRunnerResult(
                "failed", None, None, turn_count, 1, False, message
            )

    message = "Video Agent exceeded its automatic turn limit"
    terminal_log_callback(message)
    return VideoAgentRunnerResult(
        "failed", None, active_thread, config.max_turns, 1, False, message
    )


__all__ = [
    "VideoAgentRunnerConfig",
    "VideoAgentRunnerError",
    "VideoAgentRunnerResult",
    "build_video_agent_codex_argv",
    "run_video_agent_goal_loop",
]
