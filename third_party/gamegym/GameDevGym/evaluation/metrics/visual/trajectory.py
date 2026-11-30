from __future__ import annotations

import math

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import adaptive_mask, load_aligned_arrays, require_visual_roots


def _centroid(mask: np.ndarray) -> tuple[float, float] | None:
    y, x = np.nonzero(mask)
    if len(x) == 0:
        return None
    return float(x.mean()), float(y.mean())


class MotionTrajectoryMetric(EvaluationMetric):
    """Compare the location and amount of motion through time."""

    name = "visual.motion_trajectory"

    def __init__(
        self,
        *,
        max_dimension: int = 320,
        tolerance_seconds: float = 0.11,
        threshold: float = 0.025,
        distance_scale: float = 0.15,
    ):
        self.max_dimension = max_dimension
        self.tolerance_seconds = tolerance_seconds
        self.threshold = threshold
        self.distance_scale = distance_scale

    def evaluate(self, context: EvaluationContext) -> tuple[float, dict]:
        candidate_root, reference_root = require_visual_roots(context)
        candidate, reference, timestamps, alignment_coverage = load_aligned_arrays(
            candidate_root,
            reference_root,
            max_dimension=self.max_dimension,
            tolerance_seconds=self.tolerance_seconds,
        )
        if len(candidate) < 2:
            raise ValueError("Motion trajectory requires at least two aligned frames")

        candidate_motion = np.abs(np.diff(candidate, axis=0)).mean(axis=-1)
        reference_motion = np.abs(np.diff(reference, axis=0)).mean(axis=-1)
        candidate_masks = adaptive_mask(candidate_motion, self.threshold)
        reference_masks = adaptive_mask(reference_motion, self.threshold)
        diagonal = math.hypot(candidate.shape[1], candidate.shape[2])

        position_scores: list[float] = []
        coverage_scores: list[float] = []
        for candidate_mask, reference_mask in zip(candidate_masks, reference_masks):
            candidate_centroid = _centroid(candidate_mask)
            reference_centroid = _centroid(reference_mask)
            if candidate_centroid is None and reference_centroid is None:
                position_scores.append(1.0)
            elif candidate_centroid is None or reference_centroid is None:
                position_scores.append(0.0)
            else:
                distance = math.dist(candidate_centroid, reference_centroid) / diagonal
                position_scores.append(math.exp(-distance / self.distance_scale))

            candidate_area = float(candidate_mask.mean())
            reference_area = float(reference_mask.mean())
            denominator = max(candidate_area, reference_area, 1e-8)
            coverage_scores.append(1.0 - abs(candidate_area - reference_area) / denominator)

        position_similarity = float(np.mean(position_scores))
        coverage_similarity = float(np.mean(coverage_scores))
        score = float(np.clip((0.8 * position_similarity + 0.2 * coverage_similarity) * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "trajectory_position_similarity": position_similarity,
            "motion_coverage_similarity": coverage_similarity,
        }
