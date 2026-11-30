from __future__ import annotations

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import load_aligned_arrays, require_visual_roots


def _channel_ssim(first: np.ndarray, second: np.ndarray) -> float:
    first_mean = float(first.mean())
    second_mean = float(second.mean())
    first_variance = float(((first - first_mean) ** 2).mean())
    second_variance = float(((second - second_mean) ** 2).mean())
    covariance = float(((first - first_mean) * (second - second_mean)).mean())

    c1 = 0.01**2
    c2 = 0.03**2
    numerator = (2.0 * first_mean * second_mean + c1) * (2.0 * covariance + c2)
    denominator = (first_mean**2 + second_mean**2 + c1) * (first_variance + second_variance + c2)
    if denominator == 0:
        return 1.0
    return float(np.clip(numerator / denominator, -1.0, 1.0))


class StructuralSimilarityMetric(EvaluationMetric):
    """Compare global per-channel structural similarity for aligned frames."""

    name = "visual.ssim"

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

        frame_scores = []
        for candidate_frame, reference_frame in zip(candidate, reference):
            channel_scores = [
                _channel_ssim(candidate_frame[:, :, channel], reference_frame[:, :, channel])
                for channel in range(candidate_frame.shape[-1])
            ]
            # SSIM can be [-1, 1]; normalize to the metric framework's [0, 1].
            frame_scores.append((float(np.mean(channel_scores)) + 1.0) / 2.0)

        ssim_similarity = float(np.mean(frame_scores))
        score = float(np.clip(ssim_similarity * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "ssim_similarity": ssim_similarity,
        }
