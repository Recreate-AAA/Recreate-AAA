from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .api import DEFAULT_VISUAL_METRICS, evaluate_visual_sequences


def _write_sequence(root: Path, *, mode: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    positions = [(8 + index * 9, 24) for index in range(7)]
    if mode == "wrong_path":
        positions = [(x, 8) for x, _ in reversed(positions)]

    for index, (x, y) in enumerate(positions):
        background = 45 if mode == "background_shift" else 15
        frame = np.full((64, 96, 3), background, dtype=np.uint8)
        if mode != "missing_object":
            frame[y : y + 8, x : x + 8] = (230, 80, 30)
        Image.fromarray(frame).save(root / f"shot_{index:04d}_t{index * 0.2:07.3f}.png")


def run_benchmark() -> dict:
    with tempfile.TemporaryDirectory(prefix="gamegym-visual-benchmark-") as temporary:
        root = Path(temporary)
        reference = root / "reference"
        _write_sequence(reference, mode="reference")
        results = {}
        for case in ("reference", "background_shift", "missing_object", "wrong_path"):
            candidate = root / case
            if case != "reference":
                _write_sequence(candidate, mode=case)
            else:
                candidate = reference
            report = evaluate_visual_sequences(candidate, reference, specs=DEFAULT_VISUAL_METRICS)
            results[case] = report.to_dict()
        return results


def main() -> None:
    print(json.dumps(run_benchmark(), indent=2))


if __name__ == "__main__":
    main()
