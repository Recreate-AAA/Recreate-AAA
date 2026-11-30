from __future__ import annotations

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import adaptive_mask, dice_score, load_aligned_arrays, require_visual_roots


class ForegroundSimilarityMetric(EvaluationMetric):
    """Compare temporal-median foregrounds without letting static backgrounds dominate."""

    name = "visual.foreground"

    def __init__(
        self,
        *,
        max_dimension: int = 320,
        tolerance_seconds: float = 0.11,
        threshold: float = 0.04,
    ):
        self.max_dimension = max_dimension
        self.tolerance_seconds = tolerance_seconds
        self.threshold = threshold

    def evaluate(self, context: EvaluationContext) -> tuple[float, dict]:
        candidate_root, reference_root = require_visual_roots(context)
        candidate, reference, timestamps, alignment_coverage = load_aligned_arrays(
            candidate_root,
            reference_root,
            max_dimension=self.max_dimension,
            tolerance_seconds=self.tolerance_seconds,
        )
        candidate_background = np.median(candidate, axis=0)
        reference_background = np.median(reference, axis=0)
        candidate_energy = np.abs(candidate - candidate_background).mean(axis=-1)
        reference_energy = np.abs(reference - reference_background).mean(axis=-1)
        candidate_mask = adaptive_mask(candidate_energy, self.threshold)
        reference_mask = adaptive_mask(reference_energy, self.threshold)

        shape_scores = dice_score(candidate_mask, reference_mask)
        union = np.logical_or(candidate_mask, reference_mask)
        appearance_scores: list[float] = []
        for index, union_mask in enumerate(union):
            if not union_mask.any():
                appearance_scores.append(1.0)
                continue
            difference = np.abs(candidate[index] - reference[index]).mean(axis=-1)
            appearance_scores.append(float(1.0 - difference[union_mask].mean()))

        shape_similarity = float(shape_scores.mean())
        appearance_similarity = float(np.mean(appearance_scores))
        score = float(np.clip((0.75 * shape_similarity + 0.25 * appearance_similarity) * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "foreground_shape_similarity": shape_similarity,
            "foreground_appearance_similarity": appearance_similarity,
            "candidate_foreground_fraction": float(candidate_mask.mean()),
            "reference_foreground_fraction": float(reference_mask.mean()),
        }
