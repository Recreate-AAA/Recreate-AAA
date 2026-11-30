from __future__ import annotations

from abc import ABC, abstractmethod

from .models import EvaluationContext, EvaluationReport, MetricResult


class EvaluationMetric(ABC):
    """One self-contained metric. Scores must be normalized to [0, 1]."""

    name: str

    @abstractmethod
    def evaluate(self, context: EvaluationContext) -> tuple[float, dict]:
        raise NotImplementedError


class WeightedEvaluator:
    """Single entry point that combines any set of metric modules."""

    def __init__(self, metrics: list[tuple[EvaluationMetric, float]]):
        if not metrics:
            raise ValueError("At least one metric is required")
        if any(weight < 0 for _, weight in metrics):
            raise ValueError("Metric weights must be non-negative")
        if sum(weight for _, weight in metrics) <= 0:
            raise ValueError("At least one metric weight must be positive")
        self.metrics = tuple(metrics)

    def evaluate(self, context: EvaluationContext) -> EvaluationReport:
        results: list[MetricResult] = []
        for metric, weight in self.metrics:
            score, details = metric.evaluate(context)
            if not 0.0 <= score <= 1.0:
                raise ValueError(f"Metric {metric.name!r} returned {score}; expected [0, 1]")
            results.append(
                MetricResult(
                    name=metric.name,
                    score=float(score),
                    weight=float(weight),
                    details=details,
                )
            )

        total_weight = sum(result.weight for result in results)
        combined = sum(result.weighted_score for result in results) / total_weight
        return EvaluationReport(score=combined, results=tuple(results))
