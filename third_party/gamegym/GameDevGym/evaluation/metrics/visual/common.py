from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

_TIMESTAMP_PATTERN = re.compile(r"_t(?P<time>\d+(?:\.\d+)?)")
_BUCKET_PATTERN = re.compile(r"bucket_(?P<index>\d+)")


@dataclass(frozen=True)
class FrameFile:
    path: Path
    timestamp: float


def _frame_timestamp(path: Path, fallback: int) -> float:
    time_match = _TIMESTAMP_PATTERN.search(path.stem)
    if time_match is None:
        return float(fallback)
    timestamp = float(time_match.group("time"))
    for parent in path.parents:
        bucket_match = _BUCKET_PATTERN.fullmatch(parent.name)
        if bucket_match is not None:
            bucket_index = int(bucket_match.group("index"))
            # Recorder filenames use absolute session time. Support third-party
            # bucket exporters that restart timestamps at zero as well.
            if bucket_index > 0 and timestamp < 60.0:
                return bucket_index * 60.0 + timestamp
            return timestamp
    return timestamp


def discover_frames(root: Path) -> list[FrameFile]:
    if not root.is_dir():
        raise FileNotFoundError(f"Frame directory does not exist: {root}")
    paths = sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )
    if not paths:
        raise ValueError(f"No image frames found under {root}")
    frames = [FrameFile(path=path, timestamp=_frame_timestamp(path, index)) for index, path in enumerate(paths)]
    return sorted(frames, key=lambda frame: (frame.timestamp, str(frame.path)))


def align_frames(
    candidate: list[FrameFile],
    reference: list[FrameFile],
    *,
    tolerance_seconds: float = 0.11,
) -> list[tuple[FrameFile, FrameFile]]:
    pairs: list[tuple[FrameFile, FrameFile]] = []
    candidate_index = 0
    for reference_frame in reference:
        while (
            candidate_index + 1 < len(candidate)
            and abs(candidate[candidate_index + 1].timestamp - reference_frame.timestamp)
            <= abs(candidate[candidate_index].timestamp - reference_frame.timestamp)
        ):
            candidate_index += 1
        candidate_frame = candidate[candidate_index]
        if abs(candidate_frame.timestamp - reference_frame.timestamp) <= tolerance_seconds:
            pairs.append((candidate_frame, reference_frame))

    if not pairs and len(candidate) == len(reference):
        pairs = list(zip(candidate, reference))
    if not pairs:
        raise ValueError("No aligned frame pairs were found")
    return pairs


def _read_image(path: Path, size: tuple[int, int]) -> np.ndarray:
    with Image.open(path) as image:
        image = image.convert("RGB")
        if image.size != size:
            image = image.resize(size, Image.Resampling.BILINEAR)
        return np.asarray(image, dtype=np.float32) / 255.0


def load_aligned_arrays(
    candidate_root: Path,
    reference_root: Path,
    *,
    max_dimension: int = 320,
    tolerance_seconds: float = 0.11,
) -> tuple[np.ndarray, np.ndarray, list[float], float]:
    candidate_frames = discover_frames(candidate_root)
    reference_frames = discover_frames(reference_root)
    pairs = align_frames(candidate_frames, reference_frames, tolerance_seconds=tolerance_seconds)

    with Image.open(pairs[0][1].path) as first_reference:
        width, height = first_reference.size
    scale = min(1.0, max_dimension / max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))

    candidate_arrays = np.stack([_read_image(pair[0].path, size) for pair in pairs])
    reference_arrays = np.stack([_read_image(pair[1].path, size) for pair in pairs])
    timestamps = [pair[1].timestamp for pair in pairs]
    alignment_coverage = len(pairs) / max(len(candidate_frames), len(reference_frames))
    return candidate_arrays, reference_arrays, timestamps, alignment_coverage


def require_visual_roots(context) -> tuple[Path, Path]:
    if context.candidate_frames is None or context.reference_frames is None:
        raise ValueError("This metric requires candidate_frames and reference_frames")
    return Path(context.candidate_frames), Path(context.reference_frames)


def gradient_magnitude(frames: np.ndarray) -> np.ndarray:
    gray = frames.mean(axis=-1)
    dx = np.diff(gray, axis=2, append=gray[:, :, -1:])
    dy = np.diff(gray, axis=1, append=gray[:, -1:, :])
    return np.sqrt(dx * dx + dy * dy)


def adaptive_mask(energy: np.ndarray, minimum_threshold: float) -> np.ndarray:
    axes = tuple(range(1, energy.ndim))
    median = np.median(energy, axis=axes, keepdims=True)
    mad = np.median(np.abs(energy - median), axis=axes, keepdims=True)
    threshold = np.maximum(minimum_threshold, median + 3.0 * mad)
    return energy > threshold


def dice_score(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    axes = tuple(range(1, first.ndim))
    intersection = np.logical_and(first, second).sum(axis=axes)
    total = first.sum(axis=axes) + second.sum(axis=axes)
    return np.where(total == 0, 1.0, 2.0 * intersection / np.maximum(total, 1))
