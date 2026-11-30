from __future__ import annotations

from pathlib import Path

from .core import WeightedEvaluator
from .metrics.visual import (
    ColorHistogramSimilarityMetric,
    FlowHistogramSimilarityMetric,
    ForegroundSimilarityMetric,
    FullFrameSimilarityMetric,
    MotionSimilarityMetric,
    MotionTrajectoryMetric,
    PerceptualHashSimilarityMetric,
    StructuralSimilarityMetric,
)
from .models import EvaluationContext, EvaluationReport, MetricSpec
from .registry import MetricRegistry


def _default_registry() -> MetricRegistry:
    registry = MetricRegistry()
    registry.register("visual.full_frame", FullFrameSimilarityMetric)
    registry.register("visual.foreground", ForegroundSimilarityMetric)
    registry.register("visual.motion", MotionSimilarityMetric)
    registry.register("visual.motion_trajectory", MotionTrajectoryMetric)
    registry.register("visual.color_histogram", ColorHistogramSimilarityMetric)
    registry.register("visual.flow_histogram", FlowHistogramSimilarityMetric)
    registry.register("visual.phash", PerceptualHashSimilarityMetric)
    registry.register("visual.ssim", StructuralSimilarityMetric)
    return registry


DEFAULT_VISUAL_METRICS = (
    MetricSpec("visual.full_frame", 0.10),
    MetricSpec("visual.foreground", 0.30),
    MetricSpec("visual.motion", 0.35),
    MetricSpec("visual.motion_trajectory", 0.25),
)

ALL_VISUAL_METRICS = (
    MetricSpec("visual.full_frame", 1.0),
    MetricSpec("visual.foreground", 1.0),
    MetricSpec("visual.motion", 1.0),
    MetricSpec("visual.motion_trajectory", 1.0),
    MetricSpec("visual.color_histogram", 1.0),
    MetricSpec("visual.flow_histogram", 1.0),
    MetricSpec("visual.phash", 1.0),
    MetricSpec("visual.ssim", 1.0),
)


def build_evaluator(
    specs: list[MetricSpec] | tuple[MetricSpec, ...],
    *,
    registry: MetricRegistry | None = None,
) -> WeightedEvaluator:
    registry = registry or _default_registry()
    return WeightedEvaluator(
        [(registry.create(spec.name, **spec.options), spec.weight) for spec in specs]
    )


def evaluate(context: EvaluationContext, specs: list[MetricSpec] | tuple[MetricSpec, ...]) -> EvaluationReport:
    return build_evaluator(specs).evaluate(context)


def evaluate_visual_sequences(
    candidate_frames: str | Path,
    reference_frames: str | Path,
    *,
    specs: list[MetricSpec] | tuple[MetricSpec, ...] = DEFAULT_VISUAL_METRICS,
) -> EvaluationReport:
    context = EvaluationContext(
        candidate_frames=Path(candidate_frames),
        reference_frames=Path(reference_frames),
    )
    return evaluate(context, specs)
