"""acpx harness plugin using raw ACP NDJSON and portable session archives."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
from uuid import uuid4

from gamedev_bench_harness.activity import AgentActivity

from bench_builder.harness_plugins.base import (
    HarnessCapability,
    HarnessMetricsUpdate,
    HarnessModelChoice,
    HarnessPluginDescriptor,
    HarnessPluginError,
    HarnessProfile,
    HarnessRunRequest,
    HarnessRunResult,
)
from bench_builder.subscription_auth import require_chatgpt_subscription, subscription_environment
from bench_builder.util.process import kill_process_group, process_group_options, run_isolated
from gamedev_bench_harness import (
    GOAL_MAX_TURNS,
    acp_goal_state,
    accepted_turn_continuation_prompt,
    independent_review_prompt,
    native_goal_continuation_prompt,
    session_loop_continuation_prompt,
    session_loop_goal_prompt,
    session_loop_review_prompt,
    session_loop_status,
    session_name,
)


# Written once a provider session exists for this evidence directory.
SESSION_STARTED_MARKER = "acpx-session-started"
# Codex's own command that reactivates a blocked or paused goal and runs one goal turn.
GOAL_RESUME_COMMAND = "/goal resume"
# Builds without network access (option no_network, Codex only). Codex runs every command in a
# sandbox that has no network; a build reached the network through commands it asked to run outside
# that sandbox, which Codex's own reviewer approved. "read-only" is the Codex adapter's name for the
# mode that sends those requests to the ACP client instead, and this policy makes acpx refuse them all.
NO_NETWORK_AGENT_MODE = "read-only"
NO_NETWORK_PERMISSION_POLICY = {"defaultAction": "deny"}
# acpx exits with this code once its session has refused a permission request and approved none.
ACPX_PERMISSION_DENIED_EXIT = 5
PERMISSION_REFUSED_NOTE = (
    "The previous turn was stopped because it asked to run a command outside the sandbox. This build "
    "has no network access and refuses every such request. Continue without it, and do not ask again.\n\n"
)


def _no_network_environment(mcp_servers: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The environment that starts the Codex adapter for a build without network access.

    The adapter merges ``CODEX_CONFIG`` into the session's Codex configuration. Web search is
    removed. The session's MCP servers are configured here, approved in advance, instead of
    through acpx: with every permission request refused, a tool that asked for approval could
    not run, and an approval added beside servers that acpx supplies did not always take effect.
    """
    try:
        config = json.loads(os.environ.get("CODEX_CONFIG") or "{}")
    except ValueError:
        config = {}
    if not isinstance(config, dict):
        config = {}
    config["web_search"] = "disabled"
    servers = config["mcp_servers"] if isinstance(config.get("mcp_servers"), dict) else {}
    for server in mcp_servers:
        name = re.sub(r"\s", "_", str(server.get("name") or ""))  # as the adapter names it
        servers[name] = {
            "command": server["command"], "args": list(server.get("args") or ()),
            "env": {str(item["name"]): str(item["value"]) for item in server.get("env") or ()},
            "default_tools_approval_mode": "approve",
        }
    if servers:
        config["mcp_servers"] = servers
    return {**os.environ, "INITIAL_AGENT_MODE": NO_NETWORK_AGENT_MODE,
            "CODEX_CONFIG": json.dumps(config, separators=(",", ":"))}


def _turn_outcome(stdout: str) -> tuple[str, bool]:
    """How a turn ended (its ACP stop reason, "" when it did not) and whether it asked for permission."""
    stop_reason, asked = "", False
    for line in stdout.splitlines():
        if '"stopReason"' not in line and "session/request_permission" not in line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping):
            continue
        if event.get("method") == "session/request_permission":
            asked = True
        result = event.get("result")
        if isinstance(result, Mapping) and isinstance(result.get("stopReason"), str):
            stop_reason = result["stopReason"]
    return stop_reason, asked


def _sent_a_prompt(events_path: Path) -> bool:
    """Whether an earlier attempt's ACP event stream records a prompt (so real work began)."""

    try:
        with events_path.open("rb") as stream:
            return any(b'"session/prompt"' in line for line in stream)
    except OSError:
        return False


def _read_session_generation(path: Path) -> int:
    """How many times this run's builder session was replaced by a fresh one (usage_policy rollover)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("generation")
    except (OSError, ValueError, AttributeError):
        return 0
    return value if isinstance(value, int) and value >= 0 else 0


def _write_session_generation(path: Path, generation: int, reason: str) -> None:
    path.write_text(json.dumps({"generation": generation, "reason": reason,
                                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}) + "\n",
                    encoding="utf-8")


def _archived_acp_session_id(path: Path) -> str:
    """Return the provider session id carried by an acpx portable archive."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ""
    session = payload.get("session") if isinstance(payload, Mapping) else None
    state = session.get("state") if isinstance(session, Mapping) else None
    return (
        str(state.get("acp_session_id") or "").strip()
        if isinstance(state, Mapping)
        else ""
    )


ACPX_VERSION = "0.13.1"
# Independent completion reviews that may send the agent back before completion is accepted.
DEFAULT_REVIEW_ROUNDS = 2
# A review that fails (replay or reviewers broke) is run once more before the claim stands unreviewed.
REVIEW_ATTEMPTS = 2
# Build rounds the worker may start by itself after an unconfirmed independent review (opt-in;
# 0 switches it off), and how many reviews the rule that stops a stalled build averages
# (bench_builder.independent_review.review_stop_reason; 0 switches it off).
_COUNT_OPTIONS = ("auto_continue_rounds", "review_every_turns", "review_stop_window")
# Turns a builder may work without an independent review before the Harness runs one unasked (0 = only
# when the builder claims completion). A builder that never claims gets no measurement at all otherwise:
# one run worked 39 turns and six hours on its own judgement and ended without a single review.
DEFAULT_REVIEW_EVERY_TURNS = 8
INTERRUPT_NOTE = (
    "The Harness interrupted your turn: {reason}. An independent critic compared the reference and your build "
    "frame by frame without your context; its report follows. It does not use up a completion review. Act on "
    "its priorities in order, and where it says a structure is wrong, rebuild or regenerate that thing instead "
    "of tuning it.\n\n"
)
SCHEDULED_REVIEW_NOTE = (
    "You have not asked for a review in {turns} turns, so the Harness ran one on the build as it stands. "
    "It does not use up a completion review.\n\n"
)
# Sent as the findings when the review of a completion claim failed on every attempt: the claim must
# not stand unreviewed in silence, and a build that breaks its own replay has to hear about it.
REVIEW_ERROR_NOTE = (
    "The independent review could not grade this build. It failed {attempts} times, the last time with:\n\n"
    "    {error}\n\n"
    "No requirement was graded, and this used one completion review. If the build causes the error (it "
    "does not load, has no index.html, or stalls or breaks the replay), fix that and check a full replay "
    "before you claim completion again. Otherwise continue with the largest gaps you know of."
)
# Optional limits for one build round; absent means no limit. ``time_limit_minutes`` is wall-clock
# time from the first turn's start, reviews included. ``token_limit`` is the sum, over the round's
# turns, of the total tokens each turn's ACP prompt result reports (uncached input, cached reads,
# cache writes and output: the build metrics' "total tokens").
_LIMIT_OPTIONS = ("time_limit_minutes", "token_limit")
# A running turn is only stopped for the time limit once the round is this far past it; the same
# margin decides whether a last review still runs.
LIMIT_GRACE_MINUTES = 10
# Goal status of a round its own limit stopped: not the provider's account limit, not a blocked builder.
ROUND_LIMIT_STATUS = "roundLimited"


def _round_clock() -> float:
    return time.monotonic()


# Optional workflow switches (bench_builder.workflow_features); absent means off.
_SWITCH_OPTIONS = ("independent_review", "tripo_assets", "replay_tools", "align_videos", "subscription_only",
                   "render_kit", "tripo_original_characters", "no_network", "search_gpu", "reconstruction")
_BUILTIN_AGENTS = (
    "codex",
    "claude",
    "gemini",
    "cursor",
    "copilot",
    "droid",
    "fast-agent",
    "grok-build",
    "iflow",
    "kilocode",
    "kimi",
    "kiro",
    "mux",
    "openclaw",
    "opencode",
    "pi",
    "pool",
    "qoder",
    "qwen",
    "trae",
    "zeroclaw",
)
_SAFE_AGENT = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_VERSION = re.compile(r"\d+\.\d+\.\d+\Z")
def _version_key(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", name))


def _claude_code_executable(home: Path | None = None) -> str | None:
    """A Claude Code binary for the Claude ACP adapter.

    ``CLAUDE_CODE_EXECUTABLE`` wins when it names an existing file. Otherwise the newest
    Claude desktop-app install is used, then ``claude`` on PATH: a pinned versioned path stops
    existing as soon as the app updates, and the adapter then fails to start any session.
    """
    configured = str(os.environ.get("CLAUDE_CODE_EXECUTABLE") or "").strip()
    if configured and Path(configured).expanduser().is_file():
        return str(Path(configured).expanduser())
    root = (home or Path.home()) / "Library" / "Application Support" / "Claude" / "claude-code"
    installs = sorted(root.glob("*/*/claude.app/Contents/MacOS/claude"),
                      key=lambda path: _version_key(path.parents[4].name)) if root.is_dir() else []
    if installs:
        return str(installs[-1])
    installed = shutil.which("claude")
    return str(Path(installed).resolve()) if installed else None


def _claude_signed_out(cwd: Path) -> str:
    """Why Claude sessions cannot start because Claude Code has no login, or "" when they can.

    Without this check an expired login surfaces only after setup, as an OAuth error buried
    in acpx JSON. An API key or a host-provided token counts as signed in.
    """
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return ""
    executable = _claude_code_executable()
    if not executable:
        return ""
    try:
        completed = run_isolated((executable, "auth", "status"), 30, cwd=cwd, check=False)
        status = json.loads(completed.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""  # unknown: let the session report its own error
    if isinstance(status, Mapping) and status.get("loggedIn") is False:
        return ("Claude Code is not signed in on this machine, so Claude sessions cannot start. "
                "Run `claude auth login` once in a terminal, then start again.")
    return ""


def _resolve_acpx_command() -> tuple[str, ...] | None:
    executable = _claude_code_executable()
    if executable:
        os.environ["CLAUDE_CODE_EXECUTABLE"] = executable
    override = str(os.environ.get("GBB_ACPX_BINARY") or "").strip()
    if override:
        path = Path(override).expanduser().resolve()
        return (str(path),) if path.is_file() else None
    installed = shutil.which("acpx")
    if installed:
        return (str(Path(installed).resolve()),)
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if npx:
        return (str(Path(npx).resolve()), "-y", f"acpx@{ACPX_VERSION}")
    return None


def _run_control(
    argv: Sequence[str], *, cwd: Path, timeout: int, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    # On timeout the whole control process group dies. subprocess.run would kill only acpx
    # and then wait for pipes that an agent adapter it started can hold open indefinitely.
    return run_isolated(argv, timeout, cwd=cwd, env=env, check=False)


class _ControlLog:
    """Control records, appended to ``acpx-control.jsonl`` as they happen.

    The finished file is identical to writing every record once at the end, as before;
    while the build runs, the status API can follow its turns and reviews.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(list(self.records))

    def append(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            # The first record of this run replaces the file, like the old final write did.
            mode = "a" if self.records else "w"
            self.records.append(record)
            try:
                with self.path.open(mode, encoding="utf-8") as stream:
                    stream.write(line)
            except OSError:
                pass  # sync() rewrites the whole file at the next checkpoint

    def sync(self) -> None:
        """Make the file hold exactly the records so far (repairs a failed append)."""
        expected = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in self.records)
        with self._lock:
            try:
                if self.path.read_text(encoding="utf-8") == expected:
                    return
            except (OSError, UnicodeError):
                pass
            self.path.write_text(expected, encoding="utf-8")


class _LiveState:
    """Where the acpx loop is right now (``acpx-state.json``), for live status displays."""

    def __init__(self, path: Path, **fields: Any) -> None:
        self.path = path
        self.fields: dict[str, Any] = {"schema": "gamedevbench.acpx-state.v1", **fields}

    def update(self, **fields: Any) -> None:
        self.fields.update(fields, updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(json.dumps(self.fields, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # status display only; never fail the build for it


def _candidate_snapshots(candidate: Path, directory: Path, state: _LiveState) -> Callable[[int], str | None]:
    """Snapshot the candidate's source at goal-turn boundaries (``agent/snapshots``)."""
    from bench_builder.candidate_snapshots import next_invocation, take_snapshot

    try:
        invocation = next_invocation(directory)
    except (OSError, ValueError):
        invocation = 1

    def snapshot(goal_turn: int) -> str | None:
        label = "start" if goal_turn == 0 else f"turn-{goal_turn:03d}"
        snapshot.tree = None
        try:
            entry = take_snapshot(candidate, directory, goal_turn=goal_turn, label=label, invocation=invocation)
        except Exception as exc:  # snapshots are diagnostics; a failure must not end the build
            message = f"{label} snapshot failed: {type(exc).__name__}: {exc}"[:300]
            print(message, file=sys.stderr, flush=True)
            state.update(snapshot_error=message)
            return None
        state.update(snapshots=entry["seq"], last_snapshot={
            "label": label, "goal_turn": goal_turn, "commit": entry["commit"][:12], "seconds": entry["seconds"],
        })
        snapshot.tree = entry.get("tree")
        return entry["commit"]

    snapshot.tree = None  # source tree of the latest snapshot; equal trees mean an unchanged candidate
    return snapshot


def _write_latest_review(candidate: Path, text: str, *, only_replace: bool = False) -> None:
    """Keep the newest review's findings in the candidate, where a fresh session can read them."""
    from bench_builder.usage_policy import LATEST_REVIEW

    path = candidate / LATEST_REVIEW
    try:
        if path.is_symlink() or path.parent.is_symlink() or (only_replace and not path.is_file()):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.strip() + "\n", encoding="utf-8")
    except OSError:
        pass  # the findings still reach the next turn in its prompt


def _tool_call_count(stdout: str) -> int | None:
    """Tool calls started in one turn's ACP stream; None when it carries no ACP session updates
    (a stream in which tool use cannot be seen says nothing about an idle turn)."""
    seen, count = False, 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping):
            continue
        if event.get("method") == "session/update":
            params = event.get("params")
            update = params.get("update") if isinstance(params, Mapping) else None
        elif event.get("type") == "acp_session_update":
            update = event.get("update")
        else:
            continue
        if isinstance(update, Mapping):
            seen = True
            count += update.get("sessionUpdate") == "tool_call"
    return count if seen else None


def _pump(
    stream: Any,
    sink: list[str],
    output: Any | None = None,
    on_line: Callable[[str], None] | None = None,
) -> None:
    try:
        for line in iter(stream.readline, ""):
            sink.append(line)
            if output is not None:
                output.write(line)
                output.flush()
            if on_line is not None:
                on_line(line)
    finally:
        stream.close()


# ACP config option that carries reasoning effort for agents whose model ids may
# end in an effort suffix such as "claude-opus-5-5[xhigh]".
_EFFORT_CONFIG_IDS = {"codex": "reasoning_effort", "claude": "effort"}
REVIEW_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_GOAL_LIMIT_STATUSES = frozenset({"usageLimited", "budgetLimited", "limited"})


def usage_limit_message(event: Any) -> str | None:
    """The provider's own words when an event says the account is out of usage (e.g. when it resets)."""
    if not isinstance(event, Mapping):
        return None
    error = event.get("error")
    data = error.get("data") if isinstance(error, Mapping) else None
    if isinstance(data, Mapping) and data.get("codexErrorInfo") == "usageLimitExceeded":
        return str(data.get("message") or error.get("message") or "usage limit reached").strip()[:400]
    return None


def _independent_review_status(configured: bool, reviews: list[dict[str, Any]]) -> str:
    if not configured:
        return "not_configured"
    if not reviews:
        return "not_run"
    last = reviews[-1]
    if last.get("error"):
        return "error"
    return "confirmed" if last.get("confirmed") else "unconfirmed"


def _with_reviewer_feedback(prompt: str, evidence_dir: Path, goal_turn: int) -> str:
    """Append and archive reviewer notes left in the run directory between turns.

    A reviewer (human or tool) may write ``<run>/FEEDBACK.md`` while a build is in progress
    or between build rounds; it is delivered with the next turn exactly once.
    """

    feedback = evidence_dir.parent / "FEEDBACK.md"
    if feedback.is_symlink() or not feedback.is_file():
        return prompt
    try:
        text = feedback.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return prompt
    if not text:
        return prompt
    feedback.replace(evidence_dir / f"feedback-turn-{goal_turn:03d}.md")
    return f"{prompt}\n\n## Reviewer feedback\n\n{text}"


def _turn_ended_despite_result_overflow(stdout: str, stderr: str) -> bool:
    """acpx 0.13 embeds the whole session record in its final queue result and rejects
    results over 10 MiB, so long image-heavy sessions fail *after* the agent's turn has
    ended normally. Recognise exactly that case from this turn's own event stream."""

    if "Message buffer exceeded" not in stdout + stderr:
        return False
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        result = event.get("result") if isinstance(event, Mapping) else None
        if isinstance(result, Mapping) and result.get("stopReason") == "end_turn":
            return True
    return False


def _agent_message_text(stdout: str) -> str:
    """Return only agent-authored message text from an acpx JSON stream.

    acpx echoes the outgoing session/prompt request, whose goal instructions name
    both terminal markers, so the raw stream cannot be scanned for them.
    """

    parts: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping):
            continue
        if event.get("type") == "assistant" and isinstance(event.get("text"), str):
            parts.append(event["text"])
            continue
        if event.get("method") == "session/update":
            params = event.get("params")
            update = params.get("update") if isinstance(params, Mapping) else None
        elif event.get("type") == "acp_session_update":
            update = event.get("update")
        else:
            continue
        if not isinstance(update, Mapping) or update.get("sessionUpdate") != "agent_message_chunk":
            continue
        content = update.get("content")
        if isinstance(content, Mapping) and isinstance(content.get("text"), str):
            parts.append(content["text"])
    return "".join(parts)


def _run_prompt_stream(
    argv: Sequence[str],
    *,
    cwd: Path,
    prompt: str,
    events_path: Path,
    timeout: int,
    cancel_requested: Callable[[], bool] | None,
    cancel: Callable[[], None],
    on_event: Callable[[str], None] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, str, str, bool, bool]:
    events_path.parent.mkdir(parents=True, exist_ok=True)
    if events_path.is_symlink():
        raise HarnessPluginError("acpx event path must not be a link")
    # `npm exec` runs acpx as its child and both hold the output pipes, so stopping a turn
    # kills their whole process group. The agent itself runs under acpx's queue owner,
    # which acpx starts detached in a group of its own; on POSIX that kill never reaches it.
    process = subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(os.environ if env is None else env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        **process_group_options(),
    )
    stdout: list[str] = []
    stderr: list[str] = []
    timed_out = False
    cancelled = False
    activity = AgentActivity(timeout)

    def consume(line: str) -> None:
        activity.observe(line)
        if on_event is not None:
            on_event(line)

    with events_path.open("a", encoding="utf-8", newline="") as output:
        stdout_thread = threading.Thread(
            target=_pump,
            args=(process.stdout, stdout, output, consume),
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=_pump, args=(process.stderr, stderr), daemon=True
        )
        stdout_thread.start()
        stderr_thread.start()
        assert process.stdin is not None
        try:
            process.stdin.write(prompt)
            process.stdin.close()
            while process.poll() is None:
                if cancel_requested is not None and cancel_requested():
                    cancelled = True
                    try:
                        cancel()
                    except (OSError, subprocess.SubprocessError):
                        pass
                    kill_process_group(process)
                    break
                if activity.remaining() <= 0:
                    timed_out = True
                    stderr.append(f"No valid agent activity for {timeout} seconds (inactivity timeout).\n")
                    try:
                        cancel()
                    except (OSError, subprocess.SubprocessError):
                        pass
                    kill_process_group(process)
                    break
                time.sleep(0.1)
        except BaseException:
            kill_process_group(process)  # the acpx client no longer shares our process group
            raise
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)
    return (
        130 if cancelled else (124 if timed_out else int(process.returncode or 0)),
        "".join(stdout),
        "".join(stderr),
        timed_out,
        cancelled,
    )


class AcpxHarnessPlugin:
    descriptor = HarnessPluginDescriptor(
        plugin_id="acpx",
        display_name="acpx",
        description="ACP client plugin with raw structured events and portable sessions.",
        agents=_BUILTIN_AGENTS,
        default_agent="codex",
        supports_streaming=True,
        supports_sessions=True,
        supports_cancel=True,
        supports_goal_mode=True,
        default_model=None,
        assurance="diagnostic_acpx_v1",
        formal=False,
        events_name="acpx-events.jsonl",
    )

    def validate_options(self, options: Mapping[str, Any] | None) -> dict[str, str]:
        raw = dict(options or {})
        unexpected = sorted(set(raw) - {"agent", "min_goal_turns", "review_rounds",
                                        "review_min_fidelity", "review_effort", "tripo_quality_profile",
                                        "effort_policy", "context_budget", "reconstruction_view",
                                        *_COUNT_OPTIONS, *_LIMIT_OPTIONS, *_SWITCH_OPTIONS})
        if unexpected:
            raise HarnessPluginError(
                "acpx plugin options are not supported: " + ", ".join(unexpected)
            )
        agent = str(raw.get("agent") or self.descriptor.default_agent).strip().casefold()
        if not _SAFE_AGENT.fullmatch(agent) or agent not in self.descriptor.agents:
            raise HarnessPluginError(
                "acpx agent must be one of: " + ", ".join(self.descriptor.agents)
            )
        normalized = {"agent": agent}
        if "min_goal_turns" in raw:
            # Only emitted when configured, so existing saved configurations keep
            # their option fingerprint.
            value = str(raw["min_goal_turns"]).strip()
            if not value.isdigit() or not 1 <= int(value) <= GOAL_MAX_TURNS:
                raise HarnessPluginError(
                    f"acpx min_goal_turns must be an integer from 1 to {GOAL_MAX_TURNS}"
                )
            normalized["min_goal_turns"] = str(int(value))
        if "review_rounds" in raw:
            # How many independent completion reviews may send the agent back to work.
            value = str(raw["review_rounds"]).strip()
            if not value.isdigit() or not 1 <= int(value) <= GOAL_MAX_TURNS:
                raise HarnessPluginError(
                    f"acpx review_rounds must be an integer from 1 to {GOAL_MAX_TURNS}"
                )
            normalized["review_rounds"] = str(int(value))
        for key in _SWITCH_OPTIONS:
            if key in raw:
                value = str(raw[key]).strip().casefold()
                if value not in {"on", "off"}:
                    raise HarnessPluginError(f"acpx {key} must be on or off")
                normalized[key] = value
        if normalized.get("subscription_only") == "on" and agent != "codex":
            raise HarnessPluginError("acpx subscription_only=on requires agent=codex")
        if str(raw.get("reconstruction_view") or "").strip():
            # How the recording's camera sees the world, where the contract does not say or says it wrong (bench_builder.reconstruction).
            value = str(raw["reconstruction_view"]).strip().casefold()
            if value not in ("first", "third"):
                raise HarnessPluginError("acpx reconstruction_view must be one of: first, third")
            normalized["reconstruction_view"] = value
        if "tripo_quality_profile" in raw:
            from bench_builder.tripo_tools import QUALITY_PROFILES

            value = str(raw["tripo_quality_profile"]).strip().casefold()
            if value not in QUALITY_PROFILES:
                raise HarnessPluginError("acpx tripo_quality_profile must be one of: " + ", ".join(QUALITY_PROFILES))
            if value == "extreme" and normalized.get("tripo_assets") != "on":
                raise HarnessPluginError("acpx tripo_quality_profile=extreme requires tripo_assets=on")
            normalized["tripo_quality_profile"] = value
        if normalized.get("no_network") == "on" and agent != "codex":
            # Only Codex runs its commands in a sandbox this plugin can keep off the network.
            raise HarnessPluginError("acpx no_network needs the codex agent")
        for key in _COUNT_OPTIONS:
            if key in raw:
                value = str(raw[key]).strip()
                if not value.isdigit() or int(value) > GOAL_MAX_TURNS:
                    raise HarnessPluginError(f"acpx {key} must be an integer from 0 to {GOAL_MAX_TURNS}")
                normalized[key] = str(int(value))
        for key in _LIMIT_OPTIONS:
            if key in raw:
                value = str(raw[key]).strip()
                if not (value.isascii() and value.isdigit() and int(value) > 0):
                    raise HarnessPluginError(f"acpx {key} must be a positive whole number")
                normalized[key] = str(int(value))
        if "review_min_fidelity" in raw:
            # The mean reviewer moment score (0-3) a completion review needs, for runs whose
            # replay cannot reproduce the reference camera (see the contract audit).
            try:
                mark = float(str(raw["review_min_fidelity"]).strip())
            except ValueError:
                mark = math.nan
            if not 1 <= mark <= 3:
                raise HarnessPluginError("acpx review_min_fidelity must be a number from 1 to 3")
            normalized["review_min_fidelity"] = f"{mark:g}"
        if "review_effort" in raw:
            # The independent reviewers' effort, apart from the builder's (grading frames needs less).
            value = str(raw["review_effort"]).strip().casefold()
            if value not in REVIEW_EFFORTS:
                raise HarnessPluginError("acpx review_effort must be one of: " + ", ".join(REVIEW_EFFORTS))
            normalized["review_effort"] = value
        if "effort_policy" in raw:
            # dynamic (default): efforts chosen per role from the run's reviews, pins act as ceilings;
            # fixed: pinned efforts exactly (high where none is pinned). See bench_builder.usage_policy.
            from bench_builder.usage_policy import EFFORT_POLICIES

            value = str(raw["effort_policy"]).strip().casefold()
            if value not in EFFORT_POLICIES:
                raise HarnessPluginError("acpx effort_policy must be one of: " + ", ".join(EFFORT_POLICIES))
            normalized["effort_policy"] = value
        if "context_budget" in raw:
            # Context tokens after which the next goal turn or round starts a fresh session.
            from bench_builder.usage_policy import context_budget

            try:
                normalized["context_budget"] = str(context_budget(raw["context_budget"]))
            except ValueError as exc:
                raise HarnessPluginError(f"acpx {exc}") from exc
        return normalized

    def probe(
        self, project_root: Path, options: Mapping[str, str]
    ) -> HarnessCapability:
        normalized = self.validate_options(options)
        if normalized.get("subscription_only") == "on":
            try:
                require_chatgpt_subscription(project_root)
            except HarnessPluginError as exc:
                return HarnessCapability(self.descriptor.plugin_id, False, None, str(exc))
        command = _resolve_acpx_command()
        if command is None:
            return HarnessCapability(
                plugin_id=self.descriptor.plugin_id,
                ready=False,
                version=None,
                reason="acpx is unavailable because neither acpx nor npx is installed.",
            )
        try:
            completed = _run_control((*command, "--version"), cwd=project_root, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            return HarnessCapability(
                plugin_id=self.descriptor.plugin_id,
                ready=False,
                version=None,
                reason=f"acpx capability probe failed: {exc}",
            )
        version = (completed.stdout or completed.stderr or "").strip().splitlines()[-1:]
        version_text = version[0].strip() if version else ""
        ready = completed.returncode == 0 and _VERSION.fullmatch(version_text) is not None
        if ready and version_text != ACPX_VERSION:
            ready = False
            reason = f"acpx {version_text} is installed; GameDevBench pins {ACPX_VERSION}."
        else:
            reason = "acpx is ready." if ready else "acpx version could not be verified."
        if ready and str(options.get("agent") or self.descriptor.default_agent).casefold() == "claude":
            signed_out = _claude_signed_out(project_root)
            if signed_out:
                ready, reason = False, signed_out
        return HarnessCapability(
            plugin_id=self.descriptor.plugin_id,
            ready=ready,
            version=version_text or None,
            reason=reason,
            diagnostics=(
                ()
                if ready
                else tuple(filter(None, ((completed.stderr or "").strip(),)))
            ),
        )

    def models(
        self, project_root: Path, options: Mapping[str, str]
    ) -> tuple[HarnessModelChoice, ...]:
        """Negotiate a fresh catalog with the same adapter used for builds."""
        normalized = self.validate_options(options)
        if normalized.get("subscription_only") == "on":
            require_chatgpt_subscription(project_root)
        run_control = _run_control
        if normalized.get("subscription_only") == "on":
            from functools import partial
            run_control = partial(_run_control, env=subscription_environment(project_root))
        agent = normalized["agent"]
        command = _resolve_acpx_command()
        if command is None:
            raise HarnessPluginError("acpx is unavailable for model discovery")
        discovery_session = f"gbb-models-{uuid4().hex}"
        args = (
            *command,
            "--cwd", str(project_root.resolve()),
            "--format", "json", "--json-strict",
            "--timeout", "45", "--ttl", "5",
            "--deny-all", "--no-fs", "--no-terminal",
            agent, "sessions",
        )
        try:
            for action in (
                ("new", "--name", discovery_session),
                ("show", discovery_session),
            ):
                completed = run_control((*args, *action), cwd=project_root, timeout=60)
                if completed.returncode != 0:
                    raise HarnessPluginError(
                        f"acpx {agent} model discovery failed: "
                        + (completed.stderr or completed.stdout or "unknown error").strip()
                    )
            payload = json.loads(completed.stdout)
            metadata = payload.get("acpx") if isinstance(payload, Mapping) else None
            if not isinstance(metadata, Mapping):
                raise HarnessPluginError("acpx model discovery returned no session metadata")
            choices: dict[str, str] = {}

            def add_choices(items: Any) -> None:
                if not isinstance(items, list):
                    return
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    value = item.get("value")
                    if isinstance(value, str) and value:
                        choices.setdefault(value, str(item.get("name") or value))
                    else:
                        add_choices(item.get("options"))

            for option in metadata.get("config_options") or []:
                if isinstance(option, Mapping) and (
                    option.get("id") == "model" or option.get("category") == "model"
                ):
                    add_choices(option.get("options"))
            for model_id in metadata.get("available_models") or []:
                if isinstance(model_id, str) and model_id:
                    choices.setdefault(model_id, model_id)
            return tuple(
                HarnessModelChoice(model_id, name, {"agent": agent})
                for model_id, name in choices.items()
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise HarnessPluginError(
                f"acpx {agent} model discovery failed: {exc}"
            ) from exc
        finally:
            try:
                run_control(
                    (*args, "close", discovery_session), cwd=project_root, timeout=15
                )
            except (OSError, subprocess.SubprocessError):
                pass

    def profile(
        self, *, runtime_engine: str, model: str, options: Mapping[str, str]
    ) -> HarnessProfile:
        normalized = self.validate_options(options)
        command = _resolve_acpx_command() or ("acpx",)
        model_args = ("--model", model) if model else ()
        return HarnessProfile(
            profile_id=f"acpx-{normalized['agent']}",
            display_name=(
                f"acpx · {normalized['agent']} · {model}"
                if model
                else f"acpx · {normalized['agent']} · configured model"
            ),
            image="lite://harness-plugin/acpx",
            argv=(*command, *model_args, normalized["agent"]),
            runtime_engines=(runtime_engine.strip().casefold(),),
        )

    def run(self, request: HarnessRunRequest) -> HarnessRunResult:
        live = _LiveState(request.evidence_dir / "acpx-state.json")
        try:
            return self._run(request, live)
        except BaseException:
            # A crash must not leave the status display claiming the agent is still working.
            if live.fields.get("phase") not in {None, "finished"}:
                live.update(phase="finished", status="failed")
            raise

    def _run(self, request: HarnessRunRequest, live: _LiveState) -> HarnessRunResult:
        resume_interrupted = request.resume_interrupted
        options = self.validate_options(request.options)
        capability = self.probe(request.candidate, options)
        if not capability.ready:
            raise HarnessPluginError(capability.reason)
        process_options = {}
        run_control = _run_control
        if options.get("subscription_only") == "on":
            from functools import partial
            process_options["env"] = subscription_environment(request.candidate)
            run_control = partial(_run_control, **process_options)
        command = _resolve_acpx_command()
        if command is None:
            raise HarnessPluginError("acpx disappeared after its capability probe")
        try:
            prompt = request.prompt_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise HarnessPluginError("acpx prompt is unreadable") from exc
        request.evidence_dir.mkdir(parents=True, exist_ok=True)
        events_path = request.evidence_dir / self.descriptor.events_name
        archive_path = request.evidence_dir / "acpx-session.json"
        control_path = request.evidence_dir / "acpx-control.jsonl"
        agent = options["agent"]
        native_goal = agent == "codex"
        goal_strategy = "codex_goal" if native_goal else "acp_session_loop"
        stable_session_name = session_name(
            request.conversation_id,
            str(request.candidate.resolve()),
        )
        model_id = request.model
        reasoning_effort = ""
        effort_config_id = _EFFORT_CONFIG_IDS.get(agent)
        if effort_config_id:
            model_match = re.fullmatch(r"([^\[\]]+)\[([a-z]+)\]", model_id)
            if model_match:
                model_id, reasoning_effort = model_match.groups()
        # Token budget (bench_builder.usage_policy): the effort is always set explicitly, since an
        # unset one falls back to the provider default, and a session whose context passed the budget
        # is replaced by a fresh one at the next turn or round instead of being carried forward.
        from bench_builder import usage_policy

        effort_policy = options.get("effort_policy") or "dynamic"
        budget = usage_policy.context_budget(options.get("context_budget"))
        pinned_effort = reasoning_effort
        reviews_dir = request.evidence_dir / "reviews"

        def choose_effort() -> usage_policy.EffortChoice | None:
            if not effort_config_id:
                return None
            return usage_policy.builder_effort(reviews_dir, pinned=pinned_effort, policy=effort_policy)

        effort_choice = choose_effort()
        reasoning_effort = effort_choice.effort if effort_choice else ""
        generation_path = request.evidence_dir / "session-generation.json"
        generation = _read_session_generation(generation_path)
        rollover_reason = ""
        previous_archive = request.previous_session_archive
        if previous_archive is not None or resume_interrupted:
            previous_events = (previous_archive.parent / self.descriptor.events_name
                               if previous_archive is not None else events_path)
            previous_usage = usage_policy.session_usage(previous_events if previous_events.is_file() else events_path)
            if previous_usage.last_used > budget:
                generation += 1
                rollover_reason = (f"the previous round ended with {previous_usage.last_used} context tokens "
                                   f"(budget {budget})")
                previous_archive = None
                resume_interrupted = False
                # Preserve the old evidence before the fresh stream starts. The candidate and
                # progress stay in place; only the provider conversation is replaced.
                if events_path.is_file():
                    events_path.replace(events_path.with_name(f"acpx-events-before-g{generation}.jsonl"))
                prompt = usage_policy.ROLLOVER_NOTE + prompt
        base_session_name = stable_session_name

        def generation_name(number: int) -> str:
            return base_session_name + (f"-g{number}" if number else "")

        stable_session_name = generation_name(generation)
        mcp_suffix = ""
        min_goal_turns = int(options.get("min_goal_turns") or 1)
        review_rounds = int(options.get("review_rounds") or DEFAULT_REVIEW_ROUNDS)
        review_every = int(options["review_every_turns"]) if "review_every_turns" in options \
            else DEFAULT_REVIEW_EVERY_TURNS
        live.fields.update(
            agent=agent, goal_mode=request.goal_mode, min_goal_turns=min_goal_turns,
            review_rounds=review_rounds if request.completion_review is not None else 0,
            independent_reviews=0, started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        live.update(phase="starting", goal_turn=0)
        model_args = ("--model", model_id) if model_id else ()
        from bench_builder.video_agent_tools import builder_video_mcp_servers
        from gamedev_bench_harness.acp import AcpSessionError, normalize_mcp_servers

        video_servers = builder_video_mcp_servers(
            request.public, request.candidate / "verification" / "reference-frames"
        )
        try:
            mcp_servers = normalize_mcp_servers((*video_servers, *request.mcp_servers))
            requested_servers = normalize_mcp_servers(request.mcp_servers)
        except AcpSessionError as exc:
            raise HarnessPluginError("acpx MCP configuration is invalid") from exc
        mcp_state_path = request.evidence_dir / "harness-mcp-session.json"
        mcp_fingerprint = (
            hashlib.sha256(
                json.dumps(requested_servers, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if requested_servers else ""
        )
        if previous_archive is not None or resume_interrupted:
            previous_mcp_state = (
                previous_archive.parent / mcp_state_path.name
                if previous_archive is not None else mcp_state_path
            )
            try:
                saved_mcp_fingerprint = json.loads(
                    previous_mcp_state.read_text(encoding="utf-8")
                )["mcp_sha256"]
            except FileNotFoundError:
                saved_mcp_fingerprint = ""
            except (OSError, ValueError, KeyError, TypeError):
                raise HarnessPluginError("acpx session MCP configuration is unreadable") from None
            if saved_mcp_fingerprint != mcp_fingerprint:
                # The session was opened with other tools (a feature turned on since, a run folder that was moved): it
                # is not resumed with these. As when the context passed its budget, only the provider conversation
                # is replaced; the candidate and the progress stay, or a game built before could never be continued.
                generation += 1
                rollover_reason = "the MCP tools of this build changed since its session was opened"
                previous_archive = None
                resume_interrupted = False
                if events_path.is_file():
                    events_path.replace(events_path.with_name(f"acpx-events-before-g{generation}.jsonl"))
                prompt = usage_policy.ROLLOVER_NOTE.replace("its context passed the token budget", "the tools this build is given have changed") + prompt
                stable_session_name = generation_name(generation)
        if requested_servers:
            mcp_suffix = "-mcp-" + mcp_fingerprint[:16]
            stable_session_name += mcp_suffix
            mcp_state_path.write_text(
                json.dumps({"mcp_sha256": mcp_fingerprint}) + "\n", encoding="utf-8"
            )
        video_config_path = request.evidence_dir / "video-tools-mcp.json"
        mcp_args: tuple[str, ...] = ()
        if mcp_servers:
            video_config_path.write_text(
                json.dumps({"mcpServers": mcp_servers}, indent=2) + "\n",
                encoding="utf-8",
            )
            mcp_args = ("--mcp-config", str(video_config_path.resolve()))
        no_network = options.get("no_network") == "on"
        policy_args: tuple[str, ...] = ()
        env_options: dict[str, Any] = dict(process_options)  # the environment every acpx process of this run starts with
        if no_network:
            policy_path = request.evidence_dir / "acpx-permission-policy.json"
            policy_path.write_text(json.dumps(NO_NETWORK_PERMISSION_POLICY) + "\n", encoding="utf-8")
            # The policy answers permission requests; --approve-all stays for acpx's own file access.
            policy_args = ("--permission-policy", str(policy_path.resolve()))
            env_options = {"env": {**env_options.get("env", {}), **_no_network_environment(mcp_servers)}}
            mcp_args = ()  # Codex starts the MCP servers from its configuration instead
        # acpx --timeout is a wall deadline, not an inactivity deadline. Explicit
        # null also overrides a timeout inherited from the user's global config.
        runtime_config_path = request.candidate / ".acpxrc.json"
        if runtime_config_path.is_symlink():
            raise HarnessPluginError("acpx configuration must not be a link")
        runtime_config = (
            json.loads(runtime_config_path.read_text(encoding="utf-8"))
            if runtime_config_path.exists() else {}
        )
        if not isinstance(runtime_config, dict):
            raise HarnessPluginError("acpx configuration must be an object")
        runtime_config["timeout"] = None
        runtime_config_path.write_text(json.dumps(runtime_config, indent=2) + "\n", encoding="utf-8")
        global_args = (
            *command,
            "--cwd",
            str(request.candidate.resolve()),
            "--approve-all",
            *policy_args,
            "--non-interactive-permissions",
            "fail",
            "--format",
            "json",
            "--json-strict",
            *mcp_args,
            *model_args,
            agent,
        )
        control_records = _ControlLog(control_path)
        if rollover_reason:
            _write_session_generation(generation_path, generation, rollover_reason)
            control_records.append({"action": "session_rollover", "generation": generation,
                                    "reason": rollover_reason, "session": stable_session_name})
        if previous_archive is not None:
            previous = previous_archive.resolve()
            if not previous.is_file() or previous.is_symlink():
                raise HarnessPluginError("previous acpx session archive is unavailable")
            setup_argv = (
                *global_args,
                "sessions",
                "import",
                str(previous),
                "--name",
                stable_session_name,
                "--cwd",
                str(request.candidate.resolve()),
            )
            setup_action = "import"
        elif resume_interrupted:
            # Showing the named session fails if it was lost. Unlike ensure/new,
            # this cannot replace an interrupted conversation with a fresh one.
            setup_argv = (*global_args, "sessions", "show", stable_session_name)
            setup_action = "resume"
        else:
            setup_argv = (*global_args, "sessions", "new", "--name", stable_session_name)
            setup_action = "new"
        try:
            setup = run_control(
                setup_argv,
                cwd=request.candidate, **env_options,
                timeout=max(60, int(request.timeout_seconds)),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HarnessPluginError(f"acpx session setup failed: {exc}") from exc
        control_records.append(
            {
                "action": setup_action,
                "returncode": setup.returncode,
                "stdout": setup.stdout.strip(),
                "stderr": setup.stderr.strip(),
            }
        )
        if resume_interrupted and previous_archive is None:
            # A completed/cancelled turn may have soft-closed the ACPX record.
            # Reopen its exact provider session; never replace it with a new one.
            try:
                local_session = json.loads(setup.stdout)
            except (ValueError, TypeError):
                local_session = {}
            provider_session_id = (
                str(local_session.get("acpSessionId") or "")
                if isinstance(local_session, Mapping) else ""
            )
            if setup.returncode != 0:
                provider_session_id = _archived_acp_session_id(archive_path)
            if provider_session_id and (
                setup.returncode != 0 or local_session.get("closed")
            ):
                setup = run_control(
                    (*global_args, "sessions", "ensure", "--name", stable_session_name,
                     "--resume-session", provider_session_id),
                    cwd=request.candidate, **env_options, timeout=max(60, int(request.timeout_seconds)),
                )
                control_records.append({
                    "action": "resume_existing_provider", "returncode": setup.returncode,
                    "stdout": setup.stdout.strip(), "stderr": setup.stderr.strip(),
                })
        started_marker = request.evidence_dir / SESSION_STARTED_MARKER
        never_started = (resume_interrupted and previous_archive is None
                         and setup.returncode != 0 and not started_marker.exists()
                         and not _archived_acp_session_id(archive_path) and not _sent_a_prompt(events_path))
        if never_started:
            # The interrupted attempt failed before any provider session existed (no marker, no
            # archive id, no prompt ever sent), so there is no conversation to lose: start the
            # one that never began. A session lost after it was created still fails below.
            setup = run_control((*global_args, "sessions", "new", "--name", stable_session_name),
                                cwd=request.candidate, **env_options, timeout=max(60, int(request.timeout_seconds)))
            control_records.append({
                "action": "new_after_failed_start", "returncode": setup.returncode,
                "stdout": setup.stdout.strip(), "stderr": setup.stderr.strip(),
            })
        session_resumed = (previous_archive is not None or resume_interrupted) and not never_started
        setup_output = f"{setup.stdout}\n{setup.stderr}"
        if (
            setup.returncode != 0
            and setup_action == "import"
            and "session-provider-exists" in setup_output
        ):
            # The provider still owns the exact ACP session from the archive.
            # Attach the new candidate workspace to that session instead of
            # silently resetting the Agent's history and active Goal.
            provider_session_id = _archived_acp_session_id(previous)
            if not provider_session_id:
                raise HarnessPluginError(
                    "acpx provider session already exists but its id is missing from the archive"
                )
            setup_argv = (
                *global_args,
                "sessions",
                "ensure",
                "--name",
                stable_session_name,
                "--resume-session",
                provider_session_id,
            )
            try:
                setup = run_control(
                    setup_argv,
                    cwd=request.candidate, **env_options,
                    timeout=max(60, int(request.timeout_seconds)),
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise HarnessPluginError(f"acpx session setup failed: {exc}") from exc
            control_records.append(
                {
                    "action": "resume_existing_provider",
                    "returncode": setup.returncode,
                    "stdout": setup.stdout.strip(),
                    "stderr": setup.stderr.strip(),
                }
            )
        if setup.returncode != 0:
            control_records.sync()
            raise HarnessPluginError(
                "acpx session setup failed: " + (setup.stderr or setup.stdout or "unknown error").strip()
            )
        started_marker.touch()

        if reasoning_effort:
            effort_exception: Exception | None = None
            try:
                effort = run_control(
                    (*global_args, "set", effort_config_id, reasoning_effort, "-s", stable_session_name),
                    cwd=request.candidate, **env_options,
                    timeout=max(60, int(request.timeout_seconds)),
                )
                effort_record = {
                    "action": "set_reasoning_effort",
                    **(effort_choice.as_record() if effort_choice else {"effort": reasoning_effort}),
                    "returncode": effort.returncode,
                    "stdout": effort.stdout.strip(),
                    "stderr": effort.stderr.strip(),
                }
            except (OSError, subprocess.SubprocessError) as exc:
                effort_exception = exc
                effort_record = {
                    "action": "set_reasoning_effort",
                    "returncode": 1,
                    "stdout": "",
                    "stderr": str(exc),
                }
            control_records.append(effort_record)
            if effort_record["returncode"] != 0:
                try:
                    closed = run_control(
                        (*global_args, "sessions", "close", stable_session_name),
                        cwd=request.candidate, **env_options,
                        timeout=30,
                    )
                    control_records.append(
                        {
                            "action": "close",
                            "returncode": closed.returncode,
                            "stdout": closed.stdout.strip(),
                            "stderr": closed.stderr.strip(),
                        }
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    control_records.append(
                        {"action": "close", "returncode": 1, "stdout": "", "stderr": str(exc)}
                    )
            control_records.sync()
            if effort_record["returncode"] != 0:
                raise HarnessPluginError(
                    "acpx reasoning effort setup failed: "
                    + str(effort_record["stderr"] or effort_record["stdout"] or "unknown error")
                ) from effort_exception

        cancel_argv = (*global_args, "cancel", "-s", stable_session_name)

        def cancel() -> None:
            try:
                completed = run_control(
                    cancel_argv,
                    cwd=request.candidate, **env_options,
                    timeout=15,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                control_records.append(
                    {
                        "action": "cancel",
                        "returncode": 1,
                        "stdout": "",
                        "stderr": str(exc),
                    }
                )
                return
            control_records.append(
                {
                    "action": "cancel",
                    "returncode": completed.returncode,
                    "stdout": completed.stdout.strip(),
                    "stderr": completed.stderr.strip(),
                }
            )

        prompt_argv = (*global_args, "prompt", "-s", stable_session_name, "--file", "-")
        from bench_builder.build_autopilot import without_continuation_findings

        # A fresh session started later in this round reads the newest review from the candidate
        # (usage_policy.LATEST_REVIEW), not the previous round's findings pasted into the task.
        task_prompt = without_continuation_findings(request.prompt_path.read_text(encoding="utf-8"))

        def set_effort(choice: usage_policy.EffortChoice) -> bool:
            """Change the live session's effort between turns; a failure keeps the previous one."""
            try:
                completed = run_control(
                    (*global_args, "set", effort_config_id, choice.effort, "-s", stable_session_name),
                    cwd=request.candidate, **env_options, timeout=max(60, int(request.timeout_seconds)),
                )
                returncode, stdout, stderr = completed.returncode, completed.stdout.strip(), completed.stderr.strip()
            except (OSError, subprocess.SubprocessError) as exc:
                returncode, stdout, stderr = 1, "", str(exc)
            control_records.append({"action": "set_reasoning_effort", **choice.as_record(),
                                    "returncode": returncode, "stdout": stdout, "stderr": stderr})
            return returncode == 0

        def start_fresh_session(reason: str) -> str:
            """Replace the live session (its context passed the budget) with a new one.

            Returns "" once the fresh session is ready, else why it is not. Each control call is
            tried twice; the caller then ends the round through the usual close and export.
            """
            nonlocal stable_session_name, prompt_argv, cancel_argv, generation, reasoning_effort, live_usage
            try:
                closed = run_control((*global_args, "sessions", "close", stable_session_name),
                                     cwd=request.candidate, **env_options, timeout=30)
                control_records.append({"action": "close", "returncode": closed.returncode,
                                        "stdout": closed.stdout.strip(), "stderr": closed.stderr.strip()})
            except (OSError, subprocess.SubprocessError) as exc:
                control_records.append({"action": "close", "returncode": 1, "stdout": "", "stderr": str(exc)})
            fresh_name = generation_name(generation + 1) + mcp_suffix
            for _attempt in range(2):
                try:
                    created = run_control((*global_args, "sessions", "new", "--name", fresh_name),
                                          cwd=request.candidate, **env_options,
                                          timeout=max(60, int(request.timeout_seconds)))
                    returncode, stdout, stderr = created.returncode, created.stdout.strip(), created.stderr.strip()
                except (OSError, subprocess.SubprocessError) as exc:
                    returncode, stdout, stderr = 1, "", str(exc)
                control_records.append({"action": "session_rollover", "generation": generation + 1, "reason": reason,
                                        "session": fresh_name, "returncode": returncode,
                                        "stdout": stdout, "stderr": stderr})
                if returncode == 0:
                    break
            else:
                return "acpx could not start a fresh session: " + (stderr or stdout or "unknown error")
            # The name is taken only now, so a failed start leaves the generation where it was.
            generation += 1
            stable_session_name = fresh_name
            _write_session_generation(generation_path, generation, reason)
            prompt_argv = (*global_args, "prompt", "-s", stable_session_name, "--file", "-")
            cancel_argv = (*global_args, "cancel", "-s", stable_session_name)
            live_usage = usage_policy.SessionUsage()
            choice = choose_effort()
            if choice is not None:
                if not (set_effort(choice) or set_effort(choice)):
                    return "fresh session reasoning effort setup failed; no task was sent"
                reasoning_effort = choice.effort
            live.update(session_generation=generation, effort=reasoning_effort)
            return ""

        metrics_adapter = None
        if request.metrics is not None:
            from bench_builder.metrics import AcpMetricsAdapter

            request.metrics.publish(HarnessMetricsUpdate(status="running", rounds=1))
            metrics_adapter = AcpMetricsAdapter(request.metrics)
        if not resume_interrupted:
            events_path.unlink(missing_ok=True)
        started_at = time.time()
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        prompt_accepted = False
        goal_status: str | None = None
        goal_objective = ""
        goal_control_method = ""
        goal_turn_count = 0
        independent_reviews: list[dict[str, Any]] = []
        live_usage = usage_policy.SessionUsage()
        limit_message: str | None = None
        # Round limits (see _LIMIT_OPTIONS); 0 means none.
        time_limit = int(options.get("time_limit_minutes") or 0)
        token_limit = int(options.get("token_limit") or 0)
        round_started: float | None = None
        round_tokens = 0
        limit_reached: dict[str, Any] | None = None
        tripo_exhausted = ""
        from bench_builder.metrics.core import acp_usage

        def consume_event(line: str) -> None:
            nonlocal prompt_accepted, goal_status, goal_objective, goal_control_method, limit_message, round_tokens
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                event = None
            live_usage.consume(event)
            finished = event.get("result") if token_limit and isinstance(event, Mapping) else None
            if isinstance(finished, Mapping) and finished.get("stopReason") and isinstance(finished.get("usage"), Mapping):
                used = acp_usage(finished["usage"])
                round_tokens += used["total_tokens"] if used["total_tokens"] is not None else sum(
                    used[field] or 0 for field in ("input_tokens", "cached_input_tokens", "cache_write_tokens",
                                                   "output_tokens"))
            limit_message = usage_limit_message(event) or limit_message
            if isinstance(event, Mapping) and (
                event.get("method") == "session/update"
                or event.get("type") in {"session/update", "acp_session_update"}
            ):
                prompt_accepted = True
            if isinstance(event, Mapping):
                goal = acp_goal_state(event)
                if goal is not None:
                    candidate_status = str(goal.get("status") or "")
                    if candidate_status in {"active", "paused", "complete", "blocked"} | _GOAL_LIMIT_STATUSES:
                        goal_status = candidate_status
                    goal_objective = str(goal.get("objective") or goal_objective)
                    goal_control_method = str(
                        goal.get("controlMethod") or goal_control_method
                    )
            if metrics_adapter is not None:
                metrics_adapter.consume_event(event)

        if resume_interrupted and events_path.is_file():
            with events_path.open(encoding="utf-8") as retained_events:
                for line in retained_events:
                    consume_event(line)
            # A usage limit an earlier round ran into says nothing about this one, and its tokens are not
            # this round's.
            limit_message, round_tokens = None, 0

        def cancel_wanted() -> bool:
            return bool(request.cancel_requested and request.cancel_requested())

        def minutes_used() -> float:
            return 0.0 if round_started is None else (_round_clock() - round_started) / 60

        def round_limit() -> dict[str, Any] | None:
            """The round limit that has been reached, if any."""
            if time_limit and minutes_used() >= time_limit:
                return {"kind": "time", "limit": time_limit, "used": round(minutes_used(), 1)}
            if token_limit and round_tokens >= token_limit:
                return {"kind": "tokens", "limit": token_limit, "used": round_tokens}
            return None

        def overdue() -> bool:
            return bool(time_limit) and minutes_used() > time_limit + LIMIT_GRACE_MINUTES

        def budget_note() -> str:
            return usage_policy.round_budget_note(time_limit, time_limit - minutes_used(),
                                                  token_limit, token_limit - round_tokens)

        # A turn can run for many hours; a review only ran between turns. The builder's own replays are
        # watched while it works, and a scene that has stopped improving ends the turn for a critique.
        reviewed_at = time.time()
        stall = {"reason": "", "checked": 0.0}

        def stalled() -> bool:
            from bench_builder.independent_review import CandidateReviewHook
            from bench_builder.replay_compare_tools import scene_history, scene_stall

            now = time.time()
            if stall["reason"]:
                return True
            if now - stall["checked"] < 30 or not isinstance(request.completion_review, CandidateReviewHook):
                return False
            stall["checked"] = now
            stall["reason"] = scene_stall(scene_history(request.candidate, reviewed_at), reviewed_at, now) or ""
            return bool(stall["reason"])

        def end_at_limit(hit: dict[str, Any]) -> None:
            """End the round at its limit: the work is kept and the next round continues it."""
            nonlocal limit_reached, goal_status, returncode
            limit_reached = hit
            control_records.append({"action": "limit_reached", "goal_turn": goal_turn_count, **hit})
            stderr_parts.append(f"\nThe round reached its {hit['kind']} limit ({hit['used']} of {hit['limit']}); "
                                "stopped with the work kept.")
            goal_status, returncode = ROUND_LIMIT_STATUS, 2

        from bench_builder.tripo_tools import credits_exhausted

        tripo_bound = any(server.get("name") == "tripo3d" for server in request.mcp_servers)

        def tripo_refusal() -> str:
            """Tripo's last refusal once its tools ran out of credits in this round (tripo_tools._create)."""
            return credits_exhausted(request.evidence_dir.parent) if tripo_bound else ""

        def end_without_tripo(message: str) -> None:
            """End the round as failed: a builder without the assets it asked for would only spend turns
            on stand-ins. The work is kept; continue the build once the Tripo account is topped up."""
            nonlocal tripo_exhausted, returncode
            tripo_exhausted = message
            control_records.append({"action": "tripo_credits_exhausted", "goal_turn": goal_turn_count,
                                    "message": message})
            stderr_parts.append(f"\nTripo ran out of credits ({message}); stopped with the work kept.")
            returncode = 2

        snapshot = _candidate_snapshots(request.candidate, request.evidence_dir / "snapshots", live)
        snapshot(0)
        previous_tree = reviewed_tree = snapshot.tree
        try:
            returncode = 1
            timed_out = False
            cancelled = False
            retry_count = max(0, int(request.retry_count))
            review_pending = False
            permission_refused = False
            independent_feedback: str | None = None
            last_review_turn = 0
            completed_goal_turns = 0
            idle_turns = 0
            blocked_reason = ""
            # Explicit continuation resumes the retained goal through the provider's command.
            # Limited rounds cannot qualify for automatic continuation in build_autopilot.
            # The provider still enforces any active account or budget limit.
            resume_goal = native_goal and request.goal_mode and goal_status in ({"blocked", "paused"} | _GOAL_LIMIT_STATUSES)
            if resume_goal:
                control_records.append({"action": "goal_resume", "previous_goal_status": goal_status})
            first_task_turn = 2 if resume_goal else 1
            for goal_turn_number in range(1, GOAL_MAX_TURNS + 1):
                if message := tripo_refusal():
                    # Out of credits before this turn (asset pre-generation runs before the first): not sent.
                    end_without_tripo(message)
                    break
                if goal_turn_number > 1 and options.get("subscription_only") == "on":
                    require_chatgpt_subscription(request.candidate)
                goal_turn_count = goal_turn_number
                if round_started is None:
                    round_started = _round_clock()
                live.update(phase="agent_turn", goal_turn=goal_turn_number,
                            turn_started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                if request.metrics is not None:
                    request.metrics.publish(
                        HarnessMetricsUpdate(status="running", rounds=goal_turn_count)
                    )
                rolled_over = False
                if goal_turn_number > first_task_turn and live_usage.last_used > budget:
                    failure = start_fresh_session(f"context reached {live_usage.last_used} tokens (budget {budget}) "
                                                  f"before goal turn {goal_turn_number}")
                    if failure:
                        # No task was sent: end the round with its sessions closed and exported as usual.
                        goal_turn_count, returncode = goal_turn_number - 1, 1
                        stderr_parts.append("\n" + failure)
                        break
                    rolled_over = True
                elif goal_turn_number > first_task_turn:
                    # Reviews finished in this round may move the builder's effort up or down.
                    choice = choose_effort()
                    if choice is not None and choice.effort != reasoning_effort and set_effort(choice):
                        reasoning_effort = choice.effort
                live.update(effort=reasoning_effort, session_generation=generation,
                            context_tokens=live_usage.last_used)
                if rolled_over:
                    # The fresh session has none of the earlier turns: send the full task again.
                    turn_prompt = usage_policy.ROLLOVER_NOTE + budget_note() + (
                        task_prompt if native_goal or not request.goal_mode else session_loop_goal_prompt(task_prompt)
                    )
                    if independent_feedback is not None:
                        (request.evidence_dir / f"independent-review-turn-{goal_turn_number:03d}.md").write_text(
                            independent_feedback.strip() + "\n", encoding="utf-8"
                        )
                        turn_prompt += "\n\n" + independent_review_prompt(independent_feedback)
                        independent_feedback = None
                    elif review_pending:
                        turn_prompt += "\n\n" + session_loop_review_prompt(goal_turn_number, min_goal_turns)
                elif goal_turn_number < first_task_turn:
                    turn_prompt = GOAL_RESUME_COMMAND
                elif goal_turn_number == first_task_turn:
                    turn_prompt = (
                        prompt if native_goal or not request.goal_mode else session_loop_goal_prompt(prompt)
                    ) + ("\n\n" + budget_note().strip() if time_limit or token_limit else "")
                elif review_pending:
                    turn_prompt = session_loop_review_prompt(goal_turn_number, min_goal_turns)
                elif independent_feedback is not None:
                    (request.evidence_dir / f"independent-review-turn-{goal_turn_number:03d}.md").write_text(
                        independent_feedback.strip() + "\n", encoding="utf-8"
                    )
                    turn_prompt = independent_review_prompt(independent_feedback)
                    independent_feedback = None
                else:
                    turn_prompt = (
                        native_goal_continuation_prompt()
                        if native_goal
                        else session_loop_continuation_prompt()
                    )
                if permission_refused:
                    # A refused permission request (no_network) ended the previous turn. Placed before the
                    # reviewer feedback so a non-goal continuation keeps it; a fresh session keeps its task.
                    if not request.goal_mode and not rolled_over:
                        turn_prompt = accepted_turn_continuation_prompt()
                    turn_prompt = PERMISSION_REFUSED_NOTE + turn_prompt
                    permission_refused = False
                # Keep slash commands exact: appended notes would become a new goal objective.
                # Deliver pending feedback on the first task turn after the resume command.
                if goal_turn_number >= first_task_turn:
                    turn_prompt = _with_reviewer_feedback(turn_prompt, request.evidence_dir, goal_turn_number)
                # Only this turn's own events say whether its prompt arrived: an earlier turn, a closed
                # session or a replayed log must not turn a retry into a bare "continue".
                prompt_accepted = False
                turn_output_start = len(stdout_parts)
                for retry_number in range(retry_count + 1):
                    limit_message = None
                    current_prompt = (
                        accepted_turn_continuation_prompt()
                        if retry_number > 0 and prompt_accepted
                        else turn_prompt
                    )
                    returncode, stdout, stderr, timed_out, cancelled = _run_prompt_stream(
                        prompt_argv,
                        cwd=request.candidate, **env_options,
                        prompt=current_prompt,
                        events_path=events_path,
                        timeout=request.timeout_seconds,
                        # A turn far past the round's time limit, whose Tripo tools ran out of credits, or
                        # whose scene has stalled, is ended the way a cancel ends it.
                        cancel_requested=lambda: cancel_wanted() or overdue() or bool(tripo_refusal()) or stalled(),
                        cancel=cancel,
                        on_event=consume_event,
                    )
                    if returncode != 0 and not (timed_out or cancelled) and _turn_ended_despite_result_overflow(stdout, stderr):
                        control_records.append(
                            {"action": "result_overflow_recovered", "goal_turn": goal_turn_number,
                             "returncode": returncode}
                        )
                        returncode = 0
                    if no_network and not (timed_out or cancelled):
                        stop_reason, asked_permission = _turn_outcome(stdout)
                        if returncode == ACPX_PERMISSION_DENIED_EXIT and stop_reason:
                            returncode = 0  # the turn ended; the code only reports an earlier refusal
                        if returncode == 0 and stop_reason == "cancelled" and asked_permission:
                            permission_refused = True
                            control_records.append(
                                {"action": "permission_refused", "goal_turn": goal_turn_number}
                            )
                    stdout_parts.append(stdout)
                    stderr_parts.append(stderr)
                    if returncode != 0 and limit_message:
                        # Asking again cannot help until the account's usage resets.
                        goal_status = "usageLimited"
                        control_records.append({"action": "usage_limit", "goal_turn": goal_turn_number,
                                                "message": limit_message})
                        stderr_parts.append(f"\nThe builder's account is out of usage: {limit_message}")
                        break
                    if returncode == 0 or timed_out or cancelled or retry_number >= retry_count:
                        break
                    control_records.append(
                        {
                            "action": "retry",
                            "goal_turn": goal_turn_number,
                            "retry_number": retry_number + 1,
                            "prompt_accepted": prompt_accepted,
                            "returncode": returncode,
                        }
                    )
                snapshot_commit = snapshot(goal_turn_number)
                if request.goal_mode and not native_goal and returncode == 0:
                    goal_status = session_loop_status(_agent_message_text(stdout))
                elif request.goal_mode and native_goal and returncode == 0:
                    # Some adapters omit native goal metadata. A reported limit can stop
                    # work conservatively; prose can never certify native completion.
                    message = _agent_message_text(stdout)
                    if session_loop_status(message) == "blocked":
                        limited = re.search(r"\b(usageLimited|budgetLimited)\b", message)
                        if limited:
                            goal_status = limited.group(1)
                # Equal source trees mean the turn changed nothing; without both snapshots only the
                # tool calls can tell.
                unchanged = not (snapshot.tree and previous_tree) or snapshot.tree == previous_tree
                previous_tree = snapshot.tree or previous_tree
                if (message := tripo_refusal()) and not cancel_wanted():
                    # Stopped for it or not, a turn that ran Tripo out of credits ends the round:
                    # no review or further turn runs.
                    cancelled = timed_out = False
                    end_without_tripo(message)
                    break
                interrupted = ""
                if cancelled and stall["reason"] and not cancel_wanted() and not overdue():
                    # Nobody cancelled: the Harness stopped the turn for a scene critique, and the round goes on.
                    interrupted, cancelled, returncode, goal_status = stall["reason"], False, 0, None
                    control_records.append({"action": "turn_interrupted", "goal_turn": goal_turn_number,
                                            "reason": interrupted})
                if cancelled and time_limit and not cancel_wanted():
                    # Nobody cancelled: the turn ran more than the grace past the round's time limit.
                    cancelled = False
                    end_at_limit(round_limit())
                    break
                if returncode == 0 and permission_refused and not request.goal_mode and not cancelled:
                    continue  # the refusal ended the only turn early: let the agent finish without it
                if returncode != 0 or cancelled or timed_out or not request.goal_mode:
                    break
                completed_goal_turns = goal_turn_number
                control_records.append(
                    {
                        "action": "goal_turn",
                        "goal_turn": goal_turn_number,
                        "goal_status": goal_status or "missing",
                    }
                )
                if goal_status in _GOAL_LIMIT_STATUSES:
                    returncode = 2
                    stderr_parts.append(f"\nNative goal reported {goal_status}; stopped without automatic retries or review.")
                    break
                # A turn that called no tool and changed nothing did no work. A blocked claim made that
                # way, or two such turns in a row without a completion claim, ends the round at once: a review would grade the same
                # build again and another turn would repeat the same reply.
                turn_output = "".join(stdout_parts[turn_output_start:])
                idle_turns = (idle_turns + 1 if unchanged and _tool_call_count(turn_output) == 0 and not interrupted
                              else 0)
                if idle_turns and goal_status != "complete" and (goal_status == "blocked" or idle_turns >= 2):
                    blocked_reason = (_agent_message_text(turn_output).strip()[:400]
                                      or "the agent made no tool calls and changed nothing")
                    control_records.append({"action": "no_progress_stop", "goal_turn": goal_turn_number,
                                            "goal_status": goal_status or "missing", "idle_turns": idle_turns})
                    stderr_parts.append("\nThe agent made no tool calls and left the candidate unchanged; "
                                        "stopped without a review.")
                    goal_status, returncode = "blocked", 2
                    break
                # A reached round limit: no further turn runs, whatever this one reported.
                hit = round_limit()
                review_pending = (
                    goal_status == "complete" and goal_turn_number < min_goal_turns and not hit
                )
                if review_pending:
                    control_records.append(
                        {
                            "action": "review_round",
                            "goal_turn": goal_turn_number + 1,
                            "min_goal_turns": min_goal_turns,
                        }
                    )
                    goal_status = None
                    continue
                claimed_reviews = sum(1 for item in independent_reviews if not item.get("scheduled"))
                # No claim for a while: review anyway, so the builder works from measurements.
                scheduled = (
                    goal_status not in {"complete", "blocked"}
                    and review_every > 0
                    and request.completion_review is not None
                    and goal_turn_number - last_review_turn >= review_every
                    and goal_turn_number < GOAL_MAX_TURNS
                )
                claim = goal_status in {"complete", "blocked"} and request.completion_review is not None
                # With the review rounds used up, a completion claim still gets one review, so the
                # round's last score covers its last fixes. The round then ends: those findings go to
                # the next round (build_autopilot.continuation_findings), not to another turn.
                final_review = claim and goal_status == "complete" and claimed_reviews >= review_rounds
                review_due = scheduled or (claim and claimed_reviews < review_rounds) or final_review
                if interrupted:
                    review_due, scheduled, final_review = True, True, False
                if hit:
                    # At a limit only one review still starts: the round's last, of changes no review has
                    # seen, so the round ends with a score for its final state (not once the time limit is
                    # exceeded by more than the grace).
                    unseen = (snapshot.tree != reviewed_tree if snapshot.tree and reviewed_tree
                              else goal_turn_number > last_review_turn)
                    review_due = final_review = (request.completion_review is not None and unseen
                                                 and not overdue())
                    scheduled = review_due and not claim
                confirmed = False
                if review_due:
                    if cancel_wanted():
                        cancelled, returncode = True, 130
                        break
                    # A blocked claim gets the same review: confirmed means the goal is complete.
                    record: dict[str, Any] = {
                        "action": "independent_review",
                        "goal_turn": goal_turn_number,
                        "review_round": len(independent_reviews) + 1,
                        **({"claim": "blocked"} if goal_status == "blocked" else {}),
                        **({"scheduled": True} if scheduled else {}),
                        **({"final": True} if final_review else {}),
                        **({"interrupted": interrupted} if interrupted else {}),
                    }
                    live.update(phase="independent_review", review_round=record["review_round"])
                    from bench_builder.independent_review import CandidateReviewHook

                    hook = request.completion_review
                    outcome = None
                    for attempt in range(1, REVIEW_ATTEMPTS + 1):
                        try:
                            if isinstance(hook, CandidateReviewHook) and hook.candidate == request.candidate.resolve():
                                # An interrupted turn gets the scene critique alone: minutes, not a full review.
                                outcome = hook.for_snapshot(goal_turn_number, snapshot_commit,
                                                            *((True,) if interrupted else ()))
                            else:
                                outcome = hook(goal_turn_number)
                        except Exception as exc:  # a broken reviewer must not discard the agent's work
                            record.update(confirmed=None, error=f"{type(exc).__name__}: {exc}"[:500], attempts=attempt)
                            continue
                        record.pop("error", None)
                        record.update(confirmed=bool(outcome.confirmed), summary=dict(outcome.summary), attempts=attempt)
                        break
                    # A review that found the score stalled (independent_review.review_stop_reason) ends the
                    # review loop: its findings start no further turn and no automatic round follows.
                    review_stop = str(getattr(outcome, "stop_reason", "") or "") if outcome is not None else ""
                    if review_stop:
                        record["stop_reason"] = review_stop
                    independent_reviews.append(record)
                    control_records.append(record)
                    live.update(independent_reviews=len(independent_reviews))
                    reviewed_at, stall["reason"] = time.time(), ""   # the watch starts over after any review
                    again = (scheduled and len(independent_reviews) > 1 and independent_reviews[-2].get("scheduled")
                             and independent_reviews[-2].get("confirmed") is None)
                    if outcome is not None or not scheduled or again:
                        # A scheduled review that failed is due again after the next turn, once: a reviewer
                        # that fails twice running waits for the usual interval.
                        last_review_turn = goal_turn_number
                    if outcome is not None:
                        reviewed_tree = snapshot.tree or reviewed_tree
                    hit = hit or round_limit()  # the review's own time counts
                    findings = ""
                    if outcome is None and goal_status == "complete":
                        # The claim does not stand unreviewed in silence: the builder hears why.
                        findings = REVIEW_ERROR_NOTE.format(attempts=record["attempts"], error=record["error"])
                    elif outcome is not None and not outcome.confirmed:
                        findings = outcome.feedback.strip()
                    if findings:
                        _write_latest_review(
                            request.candidate, f"# Latest independent review (goal turn {goal_turn_number})\n\n"
                            + findings.replace(usage_policy.DETAILS_MARK, ""))
                        findings = usage_policy.findings_for_prompt(findings)
                    elif outcome is not None and outcome.confirmed:
                        _write_latest_review(
                            request.candidate, f"The latest independent review (goal turn {goal_turn_number}) "
                            "confirmed completion; no findings are open.", only_replace=True)
                    if cancel_wanted() and not (outcome is not None and outcome.confirmed):
                        cancelled, returncode = True, 130
                        break
                    if review_stop and not hit and goal_status not in {"complete", "blocked"}:
                        # A scheduled review (no claim, no limit reached) found the score stalled: leave the round
                        # for a person. At a limit the round still ends as limit_reached below.
                        blocked_reason = review_stop
                        stderr_parts.append(f"\nIndependent reviews stopped: {review_stop}.")
                        goal_status, returncode = "blocked", 2
                        break
                    if (findings and not review_stop and not final_review and not hit
                            and goal_turn_number < GOAL_MAX_TURNS):
                        independent_feedback = (
                            INTERRUPT_NOTE.format(reason=interrupted) if interrupted
                            else SCHEDULED_REVIEW_NOTE.format(turns=review_every) if scheduled else ""
                        ) + findings
                        goal_status = None
                        continue
                    if outcome is not None and outcome.confirmed:
                        goal_status, confirmed = "complete", True
                if hit and goal_status != "blocked" and not (
                    goal_status == "complete" and (confirmed or request.completion_review is None)
                ):
                    end_at_limit(hit)
                    break
                if goal_status == "complete":
                    break
                if goal_status == "blocked":
                    returncode = 2
                    break
            else:
                returncode = 1
                stderr_parts.append("\nacpx Goal mode exceeded its automatic turn limit.")
            stdout = "".join(stdout_parts)
            stderr = "".join(stderr_parts)
        except (OSError, subprocess.SubprocessError) as exc:
            try:
                closed = run_control(
                    (*global_args, "sessions", "close", stable_session_name),
                    cwd=request.candidate, **env_options,
                    timeout=30,
                )
                control_records.append(
                    {
                        "action": "close",
                        "returncode": closed.returncode,
                        "stdout": closed.stdout.strip(),
                        "stderr": closed.stderr.strip(),
                    }
                )
            except (OSError, subprocess.SubprocessError) as close_exc:
                control_records.append(
                    {
                        "action": "close",
                        "returncode": 1,
                        "stdout": "",
                        "stderr": str(close_exc),
                    }
                )
            control_records.sync()
            raise HarnessPluginError(f"acpx prompt failed: {exc}") from exc
        finished_at = time.time()
        live.update(phase="finishing")

        export_argv = (
            *global_args,
            "sessions",
            "export",
            stable_session_name,
            "--output",
            str(archive_path),
        )
        close_argv = (*global_args, "sessions", "close", stable_session_name)
        # ACPX keeps the portable session locked while its queue owner is active.
        # Close first so export can read a stable archive instead of failing with
        # the session-locked usage error.
        for action, argv in (("close", close_argv), ("export", export_argv)):
            try:
                completed = run_control(argv, cwd=request.candidate, **env_options, timeout=30)
            except (OSError, subprocess.SubprocessError) as exc:
                control_records.append(
                    {"action": action, "returncode": 1, "stdout": "", "stderr": str(exc)}
                )
                continue
            control_records.append(
                {
                    "action": action,
                    "returncode": completed.returncode,
                    "stdout": completed.stdout.strip(),
                    "stderr": completed.stderr.strip(),
                }
            )
        control_records.sync()
        export_record = next(
            (item for item in control_records if item.get("action") == "export"),
            None,
        )
        if (
            not isinstance(export_record, Mapping)
            or export_record.get("returncode") != 0
            or not archive_path.is_file()
            or archive_path.is_symlink()
        ):
            stderr += "\nacpx session export failed; continuation state was not retained."
        artifacts = {"harness_control": control_path.name}
        if mcp_servers:
            artifacts["harness_video_tools"] = video_config_path.name
        if requested_servers:
            artifacts["harness_mcp_session"] = mcp_state_path.name
        if archive_path.is_file() and not archive_path.is_symlink():
            artifacts["harness_session"] = archive_path.name
        final_status = (
            "cancelled"
            if cancelled
            else "timed_out"
            if timed_out
            else "limit_reached"
            if limit_reached
            else "blocked"
            if request.goal_mode and goal_status in {"blocked"} | _GOAL_LIMIT_STATUSES
            else "complete"
            if returncode == 0
            and (not request.goal_mode or goal_status == "complete")
            else "failed"
        )
        live.update(phase="finished", status=final_status)
        if request.metrics is not None:
            request.metrics.publish(
                HarnessMetricsUpdate(status=final_status, rounds=goal_turn_count)
            )
        evidence = {
            "schema": "program-bench.harness-plugin-attestation.v1",
            "status": "diagnostic",
            "plugin_id": self.descriptor.plugin_id,
            "plugin_version": capability.version,
            "agent": agent,
            "assurance": self.descriptor.assurance,
            "formal": False,
            "event_stream": "raw_acp_ndjson",
            "session_archive_retained": archive_path.is_file()
            and not archive_path.is_symlink(),
            "session_resumed": session_resumed,
            "session_generation": generation,
            "reasoning_effort": reasoning_effort,
            "effort_policy": effort_policy,
            "context_budget": budget,
            "last_context_tokens": live_usage.last_used,
            "continuation_seeded_from_candidate": (
                request.previous_session_archive is not None and not session_resumed
            ),
            "conversation_id": request.conversation_id,
            "turn_index": request.turn_index,
            "retry_count": len(
                [item for item in control_records if item.get("action") == "retry"]
            ),
            "goal_mode": request.goal_mode,
            "goal_satisfied": goal_status == "complete" if request.goal_mode else None,
            "goal_status": goal_status if request.goal_mode else None,
            **({"limit_message": limit_message} if limit_message else {}),
            **({"blocked_reason": blocked_reason} if blocked_reason else {}),
            **({"limit_reached": limit_reached} if limit_reached else {}),
            **({"tripo_credits_exhausted": tripo_exhausted} if tripo_exhausted else {}),
            "goal_objective": goal_objective if request.goal_mode else "",
            "goal_control_method": goal_control_method if request.goal_mode else "",
            "goal_turn_count": goal_turn_count,
            # Turns that ran to their end; a review at a later-or-equal turn was never delivered.
            "completed_goal_turns": completed_goal_turns,
            "goal_strategy": goal_strategy if request.goal_mode else "single_turn",
            "independent_reviews": independent_reviews,
            "independent_review_status": _independent_review_status(
                request.completion_review is not None, independent_reviews
            ),
            "cancelled": cancelled,
            "argv_sha256": hashlib.sha256(
                json.dumps(list(prompt_argv), separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "started_at_unix": round(started_at, 6),
            "finished_at_unix": round(finished_at, 6),
        }
        return HarnessRunResult(
            command=tuple(prompt_argv),
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            duration_seconds=max(0.0, finished_at - started_at),
            timed_out=timed_out,
            evidence=evidence,
            events_name=self.descriptor.events_name,
            artifacts=artifacts,
            status=final_status,
        )


PLUGIN = AcpxHarnessPlugin()


__all__ = ["ACPX_VERSION", "AcpxHarnessPlugin", "PLUGIN"]
