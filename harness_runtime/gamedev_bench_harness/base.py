"""Harness-neutral conversation identity and retry helpers."""

from __future__ import annotations

import hashlib
from typing import Any, Mapping


GOAL_MAX_TURNS = 100
GOAL_COMPLETE_MARKER = "GAMEDEV_BENCH_GOAL_COMPLETE"
GOAL_BLOCKED_MARKER = "GAMEDEV_BENCH_GOAL_BLOCKED"


def session_name(conversation_id: str, fallback_identity: str) -> str:
    """Return one stable, command-safe name for a build conversation."""

    identity = conversation_id.strip() or fallback_identity
    return "gbb-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def accepted_turn_continuation_prompt() -> str:
    """Continue an accepted turn without replaying its original instruction."""

    return (
        "Continue the current task in this same session from the work and tool state "
        "already present. Do not restart or repeat completed work."
    )


def session_loop_goal_prompt(original_prompt: str) -> str:
    """Adapt the original task's goal contract for a session without goal tools."""

    return "\n".join(
        (
            original_prompt,
            "",
            "## Harness session-loop contract",
            "",
            "This Agent does not expose Codex create_goal/get_goal/update_goal tools. "
            "Use the current Harness session as the persistent goal loop instead. Ignore "
            "any earlier instruction that requires those unavailable tools.",
            "Continue the requested task, following its original scope and success criteria. "
            f"End your response with exactly `{GOAL_COMPLETE_MARKER}` only when all required "
            "deliverables are complete and the task's required checks have passed. "
            "If useful work remains, do not emit that marker; "
            "the Harness will send another turn in this same session. If progress is truly "
            "impossible without external input, end with "
            f"`{GOAL_BLOCKED_MARKER}: <concrete reason>`.",
        )
    )


def native_goal_continuation_prompt() -> str:
    """Continue a Codex-shaped goal that is persisted by the selected harness."""

    return (
        "Continue the active task goal in this same session. Call get_goal "
        "first and reuse the existing goal. If the first turn failed to create it, create "
        "the single goal for the original task now. Follow the original task's scope, "
        "instructions, and success criteria using the retained workspace and evidence. "
        "Keep working until all required deliverables are complete and the task's required "
        "checks have passed. Then update the goal to complete using the exact schema "
        "exposed by this harness."
    )


def session_loop_continuation_prompt() -> str:
    """Continue a semantic goal through one harness-native session or run."""

    return (
        "Continue the same task goal using the existing session and workspace. Follow the "
        "original task's scope and success criteria, inspect what is still incomplete, "
        "and complete the next useful work. Do not repeat completed work. End with "
        f"exactly `{GOAL_COMPLETE_MARKER}` only after all required deliverables are complete "
        "and the task's required checks have passed. "
        f"If genuinely blocked, end with `{GOAL_BLOCKED_MARKER}: <concrete reason>`; otherwise "
        "leave both terminal markers out so the Harness continues the loop."
    )


def session_loop_review_prompt(review_turn: int, required_turns: int) -> str:
    """Send a mandatory review round after an early completion declaration."""

    return (
        f"Mandatory review round: this is turn {review_turn} of at least {required_turns} that the "
        "Harness requires before it accepts completion. Your previous turn declared the task "
        "complete; treat it as unfinished and audit it like an independent reviewer. "
        "Re-read the original task, its supplied documents and references, then compare your "
        "build with the reference evidence at several points from start to end: camera, layout, "
        "models, HUD, lighting and timing. If an input trace is supplied, replay it from the "
        "start against your build and compare captured frames with the reference at the same "
        "timestamps, and confirm every control's on-screen effect (direction, timing, UI). List "
        "the largest remaining fidelity gaps ranked by visible impact, fix the most important "
        "ones, verify the fixes with fresh evidence and update any progress ledger. End with "
        f"exactly `{GOAL_COMPLETE_MARKER}` only after that verification. If genuinely blocked, "
        f"end with `{GOAL_BLOCKED_MARKER}: <concrete reason>`."
    )


def independent_review_prompt(feedback: str) -> str:
    """Continue after an independent reviewer did not confirm a reported completion or block."""

    return (
        "Independent review: the Harness replayed your build with the public input trace and a "
        "separate reviewer, who saw neither your notes nor your self-assessment, compared it with "
        "the reference frame by frame. The reviewer did not confirm completion, so the goal is "
        "still active. Work through all of the findings below in this turn, not only the first few. "
        "List them as a checklist, fix them in order of visible impact, and verify each fix against "
        "the reference with fresh replay evidence. Reviews are few and each one is costly, so "
        "declare completion again only when every item is fixed or recorded as not feasible. "
        f"End with exactly `{GOAL_COMPLETE_MARKER}` only after that verification. If genuinely blocked, "
        f"end with `{GOAL_BLOCKED_MARKER}: <concrete reason>`.\n\n"
        f"## Independent review findings\n\n{feedback.strip()}"
    )


def session_loop_status(text: str) -> str | None:
    """Read the explicit terminal declaration from agent-authored output."""

    if GOAL_BLOCKED_MARKER in text:
        return "blocked"
    if GOAL_COMPLETE_MARKER in text:
        return "complete"
    return None


def acp_goal_state(event: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Extract a native Codex goal from raw or normalized ACP updates."""

    if event.get("type") == "goal.terminal":
        status = str(event.get("goal_status") or "")
        return {"status": status} if status in {"complete", "blocked"} else None
    if event.get("method") == "session/update":
        params = event.get("params")
        if not isinstance(params, Mapping):
            return None
        update = params.get("update")
    elif event.get("type") == "acp_session_update":
        update = event.get("update")
    else:
        return None
    if not isinstance(update, Mapping):
        return None
    metadata = update.get("_meta")
    if not isinstance(metadata, Mapping):
        return None
    goal = metadata.get("goal")
    return goal if isinstance(goal, Mapping) else None


__all__ = [
    "GOAL_BLOCKED_MARKER",
    "GOAL_COMPLETE_MARKER",
    "GOAL_MAX_TURNS",
    "acp_goal_state",
    "accepted_turn_continuation_prompt",
    "native_goal_continuation_prompt",
    "session_loop_continuation_prompt",
    "independent_review_prompt",
    "session_loop_review_prompt",
    "session_loop_goal_prompt",
    "session_loop_status",
    "session_name",
]
