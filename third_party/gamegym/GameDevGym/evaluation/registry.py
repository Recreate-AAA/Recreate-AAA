from __future__ import annotations

from collections.abc import Callable

from .core import EvaluationMetric

MetricFactory = Callable[..., EvaluationMetric]


class MetricRegistry:
    def __init__(self):
        self._factories: dict[str, MetricFactory] = {}

    def register(self, name: str, factory: MetricFactory) -> None:
        if name in self._factories:
            raise ValueError(f"Metric {name!r} is already registered")
        self._factories[name] = factory

    def create(self, metric_type: str, **options) -> EvaluationMetric:
        try:
            factory = self._factories[metric_type]
        except KeyError as error:
            available = ", ".join(sorted(self._factories))
            raise ValueError(f"Unknown metric {metric_type!r}. Available: {available}") from error
        return factory(**options)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._factories))
