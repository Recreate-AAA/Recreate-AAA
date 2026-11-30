"""Standalone public contracts for pluggable Agent harness integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol


class HarnessPluginError(RuntimeError):
    """A safe, actionable harness plugin failure."""


@dataclass(frozen=True)
class HarnessMetricsUpdate:
    """One cumulative, harness-neutral metrics snapshot."""

    status: str | None = None
    model: str | None = None
    model_parameters: Mapping[str, str] | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    rounds: int | None = None
    tool_uses: int | None = None
    image_inspections: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    session_id: str | None = None


class HarnessMetricsSink(Protocol):
    """Core-owned sink that plugins may enrich from native event streams."""

    def publish(self, update: HarnessMetricsUpdate) -> None: ...


@dataclass(frozen=True)
class HarnessPluginDescriptor:
    """Static, frontend-safe metadata owned by one harness plugin."""

    plugin_id: str
    display_name: str
    description: str
    agents: tuple[str, ...]
    default_agent: str
    supports_streaming: bool
    supports_sessions: bool
    supports_cancel: bool
    supports_goal_mode: bool
    default_model: str | None
    assurance: str
    formal: bool
    events_name: str


@dataclass(frozen=True)
class HarnessCapability:
    """One plugin's current host capability without executable paths or secrets."""

    plugin_id: str
    ready: bool
    version: str | None
    reason: str
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "ready": self.ready,
            "version": self.version,
            "reason": self.reason,
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class HarnessProfile:
    """Plugin-owned launch identity adapted into the retained Agent profile."""

    profile_id: str
    display_name: str
    image: str
    argv: tuple[str, ...]
    runtime_engines: tuple[str, ...]


@dataclass(frozen=True)
class HarnessModelChoice:
    """One account-scoped model exposed by an optional plugin catalog."""

    model_id: str
    display_name: str
    options: Mapping[str, str] = field(default_factory=dict)


class HarnessModelProvider(Protocol):
    """Optional capability implemented only by plugins with model discovery."""

    def models(
        self, project_root: Path, options: Mapping[str, str]
    ) -> tuple[HarnessModelChoice, ...]: ...


@dataclass(frozen=True)
class CompletionReview:
    """Outcome of an independent check made when the agent reports the goal complete or blocked.

    ``confirmed`` accepts the build as complete. Otherwise ``feedback`` is delivered with the
    next turn so the agent can fix what the reviewer found. A ``stop_reason`` ends the review
    loop instead: no further turn is started and the feedback stays with the review.
    """

    confirmed: bool
    feedback: str = ""
    summary: Mapping[str, Any] = field(default_factory=dict)
    stop_reason: str = ""


@dataclass(frozen=True)
class HarnessRunRequest:
    """GameDevBench-owned inputs exposed to one selected harness plugin."""

    candidate: Path
    public: Path
    prompt_path: Path
    model: str
    timeout_seconds: int
    hidden_roots: tuple[Path, ...]
    evidence_dir: Path
    toolchain_sha256: str
    tools_sha256: str
    node_version: str
    chromium_revision: str
    goal_mode: bool
    options: Mapping[str, str]
    conversation_id: str = ""
    turn_index: int = 1
    resume_interrupted: bool = False
    retry_count: int = 3
    previous_session_archive: Path | None = None
    cancel_requested: Callable[[], bool] | None = field(default=None, repr=False)
    metrics: HarnessMetricsSink | None = field(default=None, repr=False)
    godot_version: str | None = None
    mcp_servers: tuple[Mapping[str, Any], ...] = field(default=(), repr=False)
    # Called with the goal turn number when the agent reports the goal complete or blocked;
    # plugins that support it continue the goal until a review confirms the result.
    completion_review: Callable[[int], CompletionReview] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class HarnessRunResult:
    """Normalized process result returned by every harness plugin."""

    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool
    evidence: Mapping[str, Any]
    events_name: str
    artifacts: Mapping[str, str] = field(default_factory=dict)
    status: str = ""


class HarnessPlugin(Protocol):
    """Stable extension point implemented by built-in and third-party plugins."""

    descriptor: HarnessPluginDescriptor

    def validate_options(self, options: Mapping[str, Any] | None) -> dict[str, str]: ...

    def probe(
        self, project_root: Path, options: Mapping[str, str]
    ) -> HarnessCapability: ...

    def profile(
        self, *, runtime_engine: str, model: str, options: Mapping[str, str]
    ) -> HarnessProfile: ...

    def run(self, request: HarnessRunRequest) -> HarnessRunResult: ...


__all__ = [
    "CompletionReview",
    "HarnessCapability",
    "HarnessMetricsSink",
    "HarnessMetricsUpdate",
    "HarnessModelChoice",
    "HarnessModelProvider",
    "HarnessPlugin",
    "HarnessPluginDescriptor",
    "HarnessPluginError",
    "HarnessProfile",
    "HarnessRunRequest",
    "HarnessRunResult",
]
