"""Tokens, cost and time of builds, evaluations and Video Agent jobs.

Each record has one home:

=================  =================================================================
Build round        ``agent/build-metrics.json`` while it runs; every finished round is
                   appended to ``agent/build-metrics-rounds.jsonl`` (totals are computed)
Evaluation         ``timeline`` in its ``request.json``; ``usage`` and ``timing`` in the
                   retained judge ``evidence.json`` (batch summaries hold totals only)
Video Agent job    ``metrics.json`` in the job directory
=================  =================================================================

``python -m bench_builder.metrics backfill`` fills these in for runs made before they existed.
"""

from .build import (
    LIVE_NAME, ROUNDS_NAME, AcpMetricsAdapter, BuildMetrics, finish_round, read_rounds,
    render_markdown, round_totals,
)
from .core import event_log_usage
from .evaluation import EVIDENCE_FIELDS, batch_totals, mark, timing
from .video import write_video_agent_metrics

__all__ = [
    "LIVE_NAME", "ROUNDS_NAME", "AcpMetricsAdapter", "BuildMetrics", "finish_round", "read_rounds",
    "render_markdown", "round_totals", "event_log_usage", "EVIDENCE_FIELDS", "batch_totals", "mark", "timing",
    "write_video_agent_metrics",
]
