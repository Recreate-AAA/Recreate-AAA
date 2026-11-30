from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EvaluationContext:
    """Inputs shared by independently replaceable metric modules."""

    candidate_frames: Path | None = None
    reference_frames: Path | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetricSpec:
    name: str
    weight: float = 1.0
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetricResult:
    name: str
    score: float
    weight: float
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def weighted_score(self) -> float:
        return self.score * self.weight

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "score": self.score,
            "weight": self.weight,
            "weighted_score": self.weighted_score,
            "details": self.details,
        }


@dataclass(frozen=True)
class EvaluationReport:
    score: float
    results: tuple[MetricResult, ...]

    @property
    def score_5(self) -> float:
        """Map the normalized score to the existing GameGym 1-5 scale."""

        return 1.0 + 4.0 * self.score

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "score_5": self.score_5,
            "metrics": {result.name: result.to_dict() for result in self.results},
        }
