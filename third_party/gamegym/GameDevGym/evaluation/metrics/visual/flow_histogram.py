from __future__ import annotations

import math

import numpy as np

from evaluation.core import EvaluationMetric
from evaluation.models import EvaluationContext

from .common import load_aligned_arrays, require_visual_roots


def _grayscale(frame: np.ndarray) -> np.ndarray:
    return frame.mean(axis=-1)


def _overlap_slices(height: int, width: int, dx: int, dy: int):
    if dx >= 0:
        first_x = slice(0, width - dx)
        second_x = slice(dx, width)
    else:
        first_x = slice(-dx, width)
        second_x = slice(0, width + dx)

    if dy >= 0:
        first_y = slice(0, height - dy)
        second_y = slice(dy, height)
    else:
        first_y = slice(-dy, height)
        second_y = slice(0, height + dy)

    if first_x.stop <= first_x.start or first_y.stop <= first_y.start:
        return None
    return first_y, first_x, second_y, second_x


def _best_block_shift(first: np.ndarray, second: np.ndarray, search_radius: int) -> tuple[int, int]:
    height, width = first.shape
    best_error = float("inf")
    best_shift = (0, 0)
    for dy in range(-search_radius, search_radius + 1):
        for dx in range(-search_radius, search_radius + 1):
            slices = _overlap_slices(height, width, dx, dy)
            if slices is None:
                continue
            first_y, first_x, second_y, second_x = slices
            difference = first[first_y, first_x] - second[second_y, second_x]
            error = float(np.mean(difference * difference))
            if error < best_error:
                best_error = error
                best_shift = (dx, dy)
    return best_shift


def _flow_histogram(
    first: np.ndarray,
    second: np.ndarray,
    *,
    grid: tuple[int, int],
    direction_bins: int,
    search_radius: int,
    motion_threshold: float,
    magnitude_clip: float,
) -> tuple[np.ndarray, float]:
    rows, columns = grid
    histogram = np.zeros(rows * columns * direction_bins, dtype=np.float32)
    total_motion = 0.0
    cell_index = 0

    height, width = first.shape
    for row in range(rows):
        y0 = round(row * height / rows)
        y1 = round((row + 1) * height / rows)
        for column in range(columns):
            x0 = round(column * width / columns)
            x1 = round((column + 1) * width / columns)
            first_cell = first[y0:y1, x0:x1]
            second_cell = second[y0:y1, x0:x1]
            dx, dy = _best_block_shift(first_cell, second_cell, search_radius)
            magnitude = math.hypot(dx, dy)
            if magnitude >= motion_threshold:
                angle = (math.atan2(dy, dx) + 2.0 * math.pi) % (2.0 * math.pi)
                bin_index = min(direction_bins - 1, int(angle / (2.0 * math.pi) * direction_bins))
                weight = min(magnitude, magnitude_clip) / magnitude_clip
                histogram[cell_index * direction_bins + bin_index] = weight
                total_motion += weight
            cell_index += 1

    histogram_sum = float(histogram.sum())
    if histogram_sum > 0:
        histogram /= histogram_sum
    return histogram, total_motion / max(rows * columns, 1)


def _histogram_similarity(
    candidate: np.ndarray,
    reference: np.ndarray,
    candidate_motion: float,
    reference_motion: float,
) -> float:
    if candidate.sum() == 0 and reference.sum() == 0:
        shape_similarity = 1.0
    else:
        shape_similarity = float(np.minimum(candidate, reference).sum())
    denominator = max(candidate_motion, reference_motion, 1e-8)
    motion_similarity = 1.0 - abs(candidate_motion - reference_motion) / denominator
    return float(np.clip(0.8 * shape_similarity + 0.2 * motion_similarity, 0.0, 1.0))


class FlowHistogramSimilarityMetric(EvaluationMetric):
    """Compare simple block-motion direction histograms over aligned frame transitions."""

    name = "visual.flow_histogram"

    def __init__(
        self,
        *,
        max_dimension: int = 320,
        tolerance_seconds: float = 0.11,
        grid: tuple[int, int] = (3, 4),
        direction_bins: int = 8,
        search_radius: int = 4,
        motion_threshold: float = 0.5,
        magnitude_clip: float = 6.0,
    ):
        if grid[0] <= 0 or grid[1] <= 0:
            raise ValueError("grid dimensions must be positive")
        if direction_bins <= 0:
            raise ValueError("direction_bins must be positive")
        if search_radius < 0:
            raise ValueError("search_radius must be non-negative")
        if motion_threshold < 0:
            raise ValueError("motion_threshold must be non-negative")
        if magnitude_clip <= 0:
            raise ValueError("magnitude_clip must be positive")
        self.max_dimension = max_dimension
        self.tolerance_seconds = tolerance_seconds
        self.grid = grid
        self.direction_bins = direction_bins
        self.search_radius = search_radius
        self.motion_threshold = motion_threshold
        self.magnitude_clip = magnitude_clip

    def evaluate(self, context: EvaluationContext) -> tuple[float, dict]:
        candidate_root, reference_root = require_visual_roots(context)
        candidate, reference, timestamps, alignment_coverage = load_aligned_arrays(
            candidate_root,
            reference_root,
            max_dimension=self.max_dimension,
            tolerance_seconds=self.tolerance_seconds,
        )
        if len(candidate) < 2:
            raise ValueError("Flow histogram requires at least two aligned frames")

        candidate_gray = _grayscale(candidate)
        reference_gray = _grayscale(reference)
        similarities = []
        for index in range(len(candidate_gray) - 1):
            candidate_histogram, candidate_motion = _flow_histogram(
                candidate_gray[index],
                candidate_gray[index + 1],
                grid=self.grid,
                direction_bins=self.direction_bins,
                search_radius=self.search_radius,
                motion_threshold=self.motion_threshold,
                magnitude_clip=self.magnitude_clip,
            )
            reference_histogram, reference_motion = _flow_histogram(
                reference_gray[index],
                reference_gray[index + 1],
                grid=self.grid,
                direction_bins=self.direction_bins,
                search_radius=self.search_radius,
                motion_threshold=self.motion_threshold,
                magnitude_clip=self.magnitude_clip,
            )
            similarities.append(
                _histogram_similarity(
                    candidate_histogram,
                    reference_histogram,
                    candidate_motion,
                    reference_motion,
                )
            )

        flow_histogram_similarity = float(np.mean(similarities))
        score = float(np.clip(flow_histogram_similarity * alignment_coverage, 0.0, 1.0))
        return score, {
            "frame_pairs": len(timestamps),
            "flow_frame_pairs": len(similarities),
            "alignment_coverage": alignment_coverage,
            "flow_histogram_similarity": flow_histogram_similarity,
            "descriptor": {
                "mode": "block_motion_histogram",
                "grid": list(self.grid),
                "direction_bins": self.direction_bins,
                "search_radius": self.search_radius,
                "motion_threshold": self.motion_threshold,
                "magnitude_clip": self.magnitude_clip,
            },
        }
