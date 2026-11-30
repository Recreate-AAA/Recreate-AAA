"""Video Agent job metrics: one ``metrics.json`` in the job directory.

ACP harness jobs (acpx, native ACP) write their live usage there while they run; when the worker
ends, the file is rewritten as the job's record. Codex Goals jobs keep their own CODEX_HOME, whose
rollouts (the main thread and any sub-agents) hold cumulative token counts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .core import TOKEN_FIELDS, codex_rollout_usage, read_json, seconds_between, sum_usage, write_json

METRICS_NAME = "metrics.json"
_TERMINAL_JOB = {"completed", "failed", "timed_out", "cancelled", "blocked"}


def video_agent_metrics(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    job = read_json(run_dir / "job.json")
    sessions = run_dir / "codex-home" / "sessions"
    rollouts = [found for found in (codex_rollout_usage(path) for path in sorted(sessions.rglob("rollout-*.jsonl*")))
                if found] if sessions.is_dir() else []
    previous = read_json(run_dir / METRICS_NAME)  # the live ACP record, or an earlier final record
    if rollouts:
        usage, source, cost = sum_usage(rollouts, TOKEN_FIELDS), "codex_rollouts", None
    elif any(previous.get(field) is not None for field in TOKEN_FIELDS):
        usage, source, cost = {field: previous.get(field) for field in TOKEN_FIELDS}, "acp", previous.get("cost_usd")
    else:
        usage, source, cost = {field: None for field in TOKEN_FIELDS}, None, None
    try:
        with (run_dir / "events.jsonl").open(encoding="utf-8", errors="replace") as stream:
            turns = sum('"video_agent.budget"' in line for line in stream)
    except OSError:
        turns = 0
    status = job.get("status")
    finished = job.get("updated_at") if status in _TERMINAL_JOB else None
    return {
        "job_id": job.get("job_id") or run_dir.name, "status": status, "model": job.get("model") or None,
        "plugin_id": (job.get("harness_config") or {}).get("plugin_id") or "codex_goals",
        "started_at": job.get("started_at"), "finished_at": finished,
        "wall_seconds": seconds_between(job.get("started_at"), finished), "turns": turns,
        "attempts": job.get("attempt"), **usage, "cost_usd": cost, "tokens_source": source,
        "threads": len(rollouts) or None,
    }


def write_video_agent_metrics(run_dir: Path) -> dict[str, Any]:
    metrics = video_agent_metrics(run_dir)
    write_json(Path(run_dir) / METRICS_NAME, metrics)
    return metrics
