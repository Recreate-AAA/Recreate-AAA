from __future__ import annotations

from functools import lru_cache

import numpy as np
from PIL import Image

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import load_aligned_arrays, require_visual_roots


@lru_cache(maxsize=8)
def _dct_basis(size: int) -> np.ndarray:
    basis = np.empty((size, size), dtype=np.float32)
    factor = np.pi / (2.0 * size)
    scale0 = np.sqrt(1.0 / size)
    scale = np.sqrt(2.0 / size)
    samples = np.arange(size, dtype=np.float32)
    for index in range(size):
        coefficient_scale = scale0 if index == 0 else scale
        basis[index, :] = coefficient_scale * np.cos((2.0 * samples + 1.0) * index * factor)
    return basis


def _resize_grayscale(frame: np.ndarray, size: int) -> np.ndarray:
    image = Image.fromarray(np.clip(frame * 255.0, 0, 255).astype(np.uint8), mode="RGB")
    image = image.convert("L").resize((size, size), Image.Resampling.LANCZOS)
    return np.asarray(image, dtype=np.float32)


def _perceptual_hash(frame: np.ndarray, *, hash_size: int, high_frequency_factor: int) -> np.ndarray:
    size = hash_size * high_frequency_factor
    gray = _resize_grayscale(frame, size)
    basis = _dct_basis(size)
    coefficients = basis @ gray @ basis.T
    low_frequency = coefficients[:hash_size, :hash_size].copy()
    values = low_frequency.flatten()
    median = np.median(values[1:]) if values.size > 1 else np.median(values)
    return values > median


class PerceptualHashSimilarityMetric(EvaluationMetric):
    """Compare image perceptual hashes to detect broad visual similarity."""

    name = "visual.phash"

    def __init__(
        self,
        *,
        max_dimension: int = 320,
        tolerance_seconds: float = 0.11,
        hash_size: int = 8,
        high_frequency_factor: int = 4,
    ):
        if hash_size <= 1:
            raise ValueError("hash_size must be greater than one")
        if high_frequency_factor <= 0:
            raise ValueError("high_frequency_factor must be positive")
        self.max_dimension = max_dimension
        self.tolerance_seconds = tolerance_seconds
        self.hash_size = hash_size
        self.high_frequency_factor = high_frequency_factor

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
            candidate_hash = _perceptual_hash(
                candidate_frame,
                hash_size=self.hash_size,
                high_frequency_factor=self.high_frequency_factor,
            )
            reference_hash = _perceptual_hash(
                reference_frame,
                hash_size=self.hash_size,
                high_frequency_factor=self.high_frequency_factor,
            )
            hamming_distance = np.count_nonzero(candidate_hash != reference_hash)
            similarities.append(1.0 - hamming_distance / candidate_hash.size)

        phash_similarity = float(np.mean(similarities))
        score = float(np.clip(phash_similarity * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "alignment_coverage": alignment_coverage,
            "phash_similarity": phash_similarity,
            "hash_size": self.hash_size,
        }
