from __future__ import annotations

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import adaptive_mask, dice_score, load_aligned_arrays, require_visual_roots


class MotionSimilarityMetric(EvaluationMetric):
    """Compare frame-to-frame changes, focusing on where gameplay objects move."""

    name = "visual.motion"

    def __init__(
        self,
        *,
        max_dimension: int = 320,
        tolerance_seconds: float = 0.11,
        threshold: float = 0.025,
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
        if len(candidate) < 2:
            raise ValueError("Motion similarity requires at least two aligned frames")

        candidate_motion = np.abs(np.diff(candidate, axis=0)).mean(axis=-1)
        reference_motion = np.abs(np.diff(reference, axis=0)).mean(axis=-1)
        candidate_mask = adaptive_mask(candidate_motion, self.threshold)
        reference_mask = adaptive_mask(reference_motion, self.threshold)
        mask_similarity = float(dice_score(candidate_mask, reference_mask).mean())

        union = np.logical_or(candidate_mask, reference_mask)
        magnitude_scores: list[float] = []
        for index, union_mask in enumerate(union):
            if not union_mask.any():
                magnitude_scores.append(1.0)
                continue
            difference = np.abs(candidate_motion[index] - reference_motion[index])
            magnitude_scores.append(float(1.0 - np.clip(difference[union_mask].mean(), 0.0, 1.0)))
        magnitude_similarity = float(np.mean(magnitude_scores))
        score = float(np.clip((0.8 * mask_similarity + 0.2 * magnitude_similarity) * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "motion_mask_similarity": mask_similarity,
            "motion_magnitude_similarity": magnitude_similarity,
            "candidate_motion_fraction": float(candidate_mask.mean()),
            "reference_motion_fraction": float(reference_mask.mean()),
        }
