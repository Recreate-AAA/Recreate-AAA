"""Runtime-agnostic, composable evaluation framework for GameGym."""

from .api import build_evaluator, evaluate, evaluate_visual_sequences
from .core import EvaluationMetric, WeightedEvaluator
from .models import EvaluationContext, EvaluationReport, MetricResult, MetricSpec

__all__ = [
    "EvaluationContext",
    "EvaluationMetric",
    "EvaluationReport",
    "MetricResult",
    "MetricSpec",
    "WeightedEvaluator",
    "build_evaluator",
    "evaluate",
    "evaluate_visual_sequences",
]
