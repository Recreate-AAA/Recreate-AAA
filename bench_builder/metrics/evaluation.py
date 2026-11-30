"""Evaluation request metrics.

The request's ``request.json`` keeps a ``timeline`` (when it entered each status). The retained
judge ``evidence.json`` keeps ``usage`` (the judge's tokens and cost) and ``timing`` derived from the
timeline. Batch summaries add up the evidence; nothing else stores a copy.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .core import USAGE_FIELDS, now, seconds_between, sum_usage

TERMINAL = frozenset({"completed", "invalid_output", "recorded", "failed", "cancelled", "interrupted"})
EVIDENCE_FIELDS = ("usage", "timing")  # in evidence.json only, not in the result.json summaries
TIMING_FIELDS = ("queued_seconds", "replay_seconds", "judge_seconds", "total_seconds")


def mark(payload: dict[str, Any], status: str) -> None:
    """Record the first time a request entered ``status``."""
    payload.setdefault("timeline", {}).setdefault(status, now())


def timing(payload: Mapping[str, Any], finished_at: str | None = None) -> dict[str, Any]:
    """Queue, replay, judge and total seconds from a request's timeline."""
    line = payload.get("timeline") or {}
    started, replaying, judging = line.get("starting"), line.get("replaying"), line.get("judging")
    end = finished_at or next((line[name] for name in TERMINAL if name in line), None)
    return {
        "queued_seconds": seconds_between(payload.get("created_at"), started),
        "replay_seconds": seconds_between(replaying, judging or line.get("recorded") or (end if replaying else None)),
        "judge_seconds": seconds_between(judging, end),
        "total_seconds": seconds_between(started or payload.get("created_at"), end),
    }


def batch_totals(evidence: Iterable[Mapping[str, Any]], wall_seconds: float) -> dict[str, Any]:
    """Judge usage and phase durations summed over a batch's evidence; wall time covers the whole batch."""
    evidence = list(evidence)
    return {
        "wall_seconds": round(wall_seconds, 1), "evaluations": len(evidence),
        **sum_usage((item.get("usage") or {} for item in evidence), USAGE_FIELDS),
        **sum_usage((item.get("timing") or {} for item in evidence), ("replay_seconds", "judge_seconds")),
    }
