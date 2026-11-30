"""Keep agent builds going between rounds without waiting for a person.

Two pieces live here, used by the benchmark pipeline worker:

- Continue Build may override harness options (``independent_review``, ``review_rounds``,
  ``min_goal_turns``, ...). The job's top-level ``harness_options`` stays the single source of
  truth the worker reads; the saved configuration snapshot in ``harness_config`` is kept equal to
  it, so the two can no longer drift apart.
- Opt-in ``auto_continue_rounds``: when a round ends with the goal complete but the independent
  review still unconfirmed after all its review rounds, the worker starts the next round itself,
  up to that many times per build (raise the option on Continue to allow more). The next round
  opens with the last review's findings.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

AUTO_CONTINUE_OPTION = "auto_continue_rounds"


def merged_harness_options(validate: Any, current: Mapping[str, str], overrides: Mapping[str, Any] | None) -> dict[str, str]:
    """``current`` with ``overrides`` applied ("" restores an option's default), validated.

    ``validate`` is the plugin's ``validate_options``. A retained session is bound to its agent,
    so the agent cannot change.
    """
    if not overrides:
        return validate(dict(current))
    if not isinstance(overrides, Mapping):
        raise ValueError("harness option overrides must be an object")
    merged = dict(current)
    for key, value in overrides.items():
        if value is None or str(value).strip() == "":
            merged.pop(str(key), None)
        else:
            merged[str(key)] = str(value)
    normalized = validate(merged)
    if current.get("agent") and normalized.get("agent") != current.get("agent"):
        raise ValueError("the agent of a retained harness session cannot change")
    return normalized


def changed_options(before: Mapping[str, str], after: Mapping[str, str]) -> str:
    """``review_rounds 4 -> 6, auto_continue_rounds (default) -> 2`` for session events."""
    keys = sorted(set(before) | set(after))
    return ", ".join(f"{key} {before.get(key, '(default)')} -> {after.get(key, '(default)')}"
                     for key in keys if before.get(key) != after.get(key))


def _harness_evidence(result: Mapping[str, Any] | None) -> Mapping[str, Any]:
    process = ((result or {}).get("agent") or {}).get("process") or {}
    evidence = process.get("container_evidence") if isinstance(process, Mapping) else None
    return evidence if isinstance(evidence, Mapping) else {}


def auto_continue_reason(job: Mapping[str, Any], result: Mapping[str, Any] | None,
                         default_review_rounds: int) -> str | None:
    """Why the worker should start the next round by itself, or None.

    Only a round whose goal completed while the independent review stayed unconfirmed through
    every review round qualifies; blocked, failed, cancelled, confirmed and stalled rounds wait for a person.
    """
    options = job.get("harness_options") or {}
    limit = str(options.get(AUTO_CONTINUE_OPTION) or "0")
    limit_value = int(limit) if limit.isdigit() else 0
    used = int(job.get("auto_continued_rounds") or 0)
    if limit_value <= used or job.get("workflow_kind") != "agent_build" or job.get("status") != "completed":
        return None
    evidence = _harness_evidence(result)
    reviews = evidence.get("independent_reviews") or []
    last = reviews[-1] if reviews and isinstance(reviews[-1], Mapping) else {}
    rounds = str(options.get("review_rounds") or default_review_rounds)
    # Reviews the Harness ran unasked (no completion claim) do not use up a review round.
    claimed = [item for item in reviews if not (isinstance(item, Mapping) and item.get("scheduled"))]
    if (evidence.get("goal_status") != "complete" or evidence.get("independent_review_status") != "unconfirmed"
            or len(claimed) < (int(rounds) if rounds.isdigit() else default_review_rounds)
            or last.get("stop_reason")):
        return None
    summary = last.get("summary")
    confirmed = (summary or {}).get("confirmed_percent")
    return (f"independent review still unconfirmed after {len(reviews)} review round"
            f"{'s' if len(reviews) != 1 else ''}" + (f" ({confirmed}% confirmed)" if confirmed is not None else "")
            + f"; automatic round {used + 1} of {limit_value}")


FINDINGS_HEADING = "\n\n## Findings of the last independent review\n\n"
FINDINGS_END = "\n_End of the findings of the last independent review._\n"


def without_continuation_findings(prompt: str) -> str:
    """``prompt`` without the block ``continuation_findings`` added.

    The block belongs to the round's first turn only: a later fresh session reads the newest
    review from the candidate instead of an older one pasted into every restart.
    """
    start = prompt.find(FINDINGS_HEADING)
    end = prompt.find(FINDINGS_END, start) if start >= 0 else -1
    return prompt if end < 0 else prompt[:start] + "\n" + prompt[end + len(FINDINGS_END):]


def continuation_findings(prompt: str, *, run_dir: Path, previous_result: Mapping[str, Any] | None) -> str:
    """Open a continued round with the findings of a review that never reached the agent.

    When the last review of the previous build round was not confirmed and no completed turn
    followed it (the round's final review, or a round that was stopped right after one), its
    findings are in ``agent/reviews/round-NNN/FEEDBACK.md`` but were never delivered.
    """
    evidence = _harness_evidence(previous_result)
    reviews = evidence.get("independent_reviews") or []
    number = None
    if evidence.get("independent_review_status") == "unconfirmed" and reviews and isinstance(reviews[-1], Mapping):
        # A turn that completed after the review received its findings already.
        reviewed, completed = reviews[-1].get("goal_turn"), evidence.get("completed_goal_turns")
        if not (isinstance(reviewed, int) and isinstance(completed, int) and completed > reviewed):
            number = (reviews[-1].get("summary") or {}).get("round")
    # A review graded after the agent's last turn (offline, or rerun after an in-build failure) never reached it.
    number = _review_after_last_turn(run_dir) or number
    if not isinstance(number, int):
        return prompt
    feedback = run_dir / "agent" / "reviews" / f"round-{number:03d}" / "FEEDBACK.md"
    try:
        text = feedback.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return prompt
    if not text:
        return prompt
    return (prompt + FINDINGS_HEADING
            + f"Review round {number} of the previous build round did not confirm completion and no turn was "
            "left to send its findings. Start with them; another independent review runs when you next "
            f"declare completion.\n\n{text}\n" + FINDINGS_END)


def _review_after_last_turn(run_dir: Path) -> int | None:
    """The round of an unconfirmed latest review newer than the last turn's snapshot, if any."""
    try:
        review = json.loads((run_dir / "agent" / "reviews" / "latest.json").read_text(encoding="utf-8"))
        lines = (run_dir / "agent" / "snapshots" / "snapshots.jsonl").read_text(encoding="utf-8").splitlines()
        last_turn = json.loads([line for line in lines if line.strip()][-1])["created_at"]
        reviewed = datetime.fromisoformat(str(review["created_at"]))
        turned = datetime.fromisoformat(str(last_turn))
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    if review.get("confirmed") or reviewed <= turned or not isinstance(review.get("round"), int):
        return None
    return int(review["round"])


def bound_result(job: Mapping[str, Any]) -> dict[str, Any] | None:
    """The result.json of the job's current reproduction run, if readable."""
    stage = (job.get("stages") or {}).get("reproduction") or {}
    raw = str((stage.get("private_artifacts") or {}).get("result_path") or "")
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = Path(str((job.get("private") or {}).get("run_root") or "")) / path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
