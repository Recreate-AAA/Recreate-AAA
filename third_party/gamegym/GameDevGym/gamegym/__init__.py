"""Public Python interface for GameGym recording and evaluation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from evaluation import (
    EvaluationContext,
    EvaluationMetric,
    EvaluationReport,
    MetricResult,
    MetricSpec,
    WeightedEvaluator,
    build_evaluator,
    evaluate,
    evaluate_visual_sequences,
)
from .agents import AgentBackend
from .browser import BrowserRunOptions, load_browser_session
from .config import DEFAULT_CONFIG, GameGymConfig
from .evaluation_schema import (
    EvaluationSchema,
    load_evaluation_schema,
    validate_judge_output,
)
from .evals import judge_video
from .recording import (
    RecordingOptions,
    ReplayRecordingOptions,
    record_project,
    record_url,
    replay_record_project,
    replay_record_url,
)
from .web_export import export_project_web


def eval_and_rate_game_with_gt_video_sessionless(
    path: str,
    gt_path: str,
    clean: bool = False,
    context_paths: Sequence[str | Path] = (),
    threshold: bool = True,
    model: str | None = None,
    thinking_depth: str | None = None,
    output_dir: str | Path | None = None,
    schema: str | Path | None = None,
    *,
    config: GameGymConfig = DEFAULT_CONFIG,
    agent_backend: AgentBackend | None = None,
) -> Path:
    return judge_video(
        path,
        gt_path,
        clean,
        context_paths,
        threshold,
        model,
        thinking_depth,
        output_dir,
        schema,
        config=config,
        agent_backend=agent_backend,
    )


def run_judge(
    path: str,
    gt_path: str,
    clean: bool = False,
    context_paths: Sequence[str | Path] = (),
    threshold: bool = True,
    model: str | None = None,
    thinking_depth: str | None = None,
    output_dir: str | Path | None = None,
    schema: str | Path | None = None,
    *,
    config: GameGymConfig = DEFAULT_CONFIG,
    agent_backend: AgentBackend | None = None,
) -> dict[str, Any]:
    """Run the video judge and return the validated ``result.json`` wrapper."""
    evaluation_dir = eval_and_rate_game_with_gt_video_sessionless(
        path,
        gt_path,
        clean,
        context_paths,
        threshold,
        model,
        thinking_depth,
        output_dir,
        schema,
        config=config,
        agent_backend=agent_backend,
    )
    result = json.loads((evaluation_dir / "result.json").read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise RuntimeError("Judge result.json must contain a JSON object")
    return result


__all__ = [
    "AgentBackend",
    "BrowserRunOptions",
    "load_browser_session",
    "DEFAULT_CONFIG",
    "EvaluationContext",
    "EvaluationMetric",
    "EvaluationReport",
    "EvaluationSchema",
    "GameGymConfig",
    "MetricResult",
    "MetricSpec",
    "RecordingOptions",
    "ReplayRecordingOptions",
    "WeightedEvaluator",
    "build_evaluator",
    "eval_and_rate_game_with_gt_video_sessionless",
    "evaluate",
    "evaluate_visual_sequences",
    "export_project_web",
    "load_evaluation_schema",
    "record_project",
    "record_url",
    "replay_record_project",
    "replay_record_url",
    "run_judge",
    "validate_judge_output",
]
