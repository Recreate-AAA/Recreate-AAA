from __future__ import annotations

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import gradient_magnitude, load_aligned_arrays, require_visual_roots


class FullFrameSimilarityMetric(EvaluationMetric):
    """Whole-frame pixel/edge baseline; intentionally sensitive to backgrounds."""

    name = "visual.full_frame"

    def __init__(self, *, max_dimension: int = 320, tolerance_seconds: float = 0.11):
        self.max_dimension = max_dimension
        self.tolerance_seconds = tolerance_seconds

    def evaluate(self, context: EvaluationContext) -> tuple[float, dict]:
        candidate_root, reference_root = require_visual_roots(context)
        candidate, reference, timestamps, alignment_coverage = load_aligned_arrays(
            candidate_root,
            reference_root,
            max_dimension=self.max_dimension,
            tolerance_seconds=self.tolerance_seconds,
        )
        pixel_similarity = 1.0 - np.abs(candidate - reference).mean()
        candidate_edges = gradient_magnitude(candidate)
        reference_edges = gradient_magnitude(reference)
        edge_similarity = 1.0 - np.abs(candidate_edges - reference_edges).mean()
        score = float(np.clip((0.7 * pixel_similarity + 0.3 * edge_similarity) * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "pixel_similarity": float(pixel_similarity),
            "edge_similarity": float(edge_similarity),
        }
