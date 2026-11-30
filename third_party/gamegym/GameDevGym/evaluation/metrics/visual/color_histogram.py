from __future__ import annotations

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import load_aligned_arrays, require_visual_roots


def _frame_histogram(frame: np.ndarray, bins: int) -> np.ndarray:
    channels = [
        np.histogram(frame[:, :, channel], bins=bins, range=(0.0, 1.0))[0].astype(np.float32)
        for channel in range(frame.shape[-1])
    ]
    histogram = np.concatenate(channels)
    total = histogram.sum()
    if total <= 0:
        return histogram
    return histogram / total


class ColorHistogramSimilarityMetric(EvaluationMetric):
    """Compare per-frame RGB color distributions independent of pixel location."""

    name = "visual.color_histogram"

    def __init__(
        self,
        *,
        max_dimension: int = 320,
        tolerance_seconds: float = 0.11,
        bins: int = 32,
    ):
        if bins <= 0:
            raise ValueError("bins must be positive")
        self.max_dimension = max_dimension
        self.tolerance_seconds = tolerance_seconds
        self.bins = bins

    def evaluate(self, context: EvaluationContext) -> tuple[float, dict]:
        candidate_root, reference_root = require_visual_roots(context)
        candidate, reference, timestamps, alignment_coverage = load_aligned_arrays(
            candidate_root,
            reference_root,
            max_dimension=self.max_dimension,
            tolerance_seconds=self.tolerance_seconds,
        )
        similarities = []
        for candidate_frame, reference_frame in zip(candidate, reference):
            candidate_histogram = _frame_histogram(candidate_frame, self.bins)
            reference_histogram = _frame_histogram(reference_frame, self.bins)
            similarities.append(float(np.minimum(candidate_histogram, reference_histogram).sum()))

        histogram_similarity = float(np.mean(similarities))
        score = float(np.clip(histogram_similarity * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "histogram_similarity": histogram_similarity,
            "bins": self.bins,
        }
