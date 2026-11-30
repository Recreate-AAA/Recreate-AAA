"""Relative monocular depth for Video Agent frames (Depth Anything V2 Small).

Run in the CV environment; the application itself does not import torch.
Input: a JSON list of ``{"frame_path", "boxes": [{"id", "bbox_xyxy"}], "depth_path"?, "raw_path"?}``
(boxes in that image's pixels). ``raw_path`` also saves the model's raw inverse depth at 160 px wide as
float16 ``.npy`` (an affine function of 1/distance; ``space_scan`` turns it into distances). Per frame it writes a depth PNG (8-bit, near = bright; ``depth_path`` or
``<output>/<ordinal>-<stem>-depth.png``) and
one ``depth.jsonl`` line of statistics. Values are RELATIVE nearness in this frame only
(0 = farthest, 1 = nearest, robustly normalised between the 2nd and 98th percentiles). They are
neither metric nor linear in distance, and are not comparable between frames.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

DEFAULT_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"
GRID_COLUMNS, GRID_ROWS = 6, 4


def _device(requested: str) -> str:
    import torch

    if requested != "auto":
        return requested
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _statistics(nearness, raw, boxes, size):
    import numpy as np

    width, height = size
    rounded = lambda value: round(float(value), 4)  # noqa: E731
    stats_boxes = []
    for box in boxes:
        x0, y0, x1, y1 = (float(v) for v in box["bbox_xyxy"])
        ix0, iy0 = max(0, int(np.floor(x0))), max(0, int(np.floor(y0)))
        ix1, iy1 = min(width, int(np.ceil(x1))), min(height, int(np.ceil(y1)))
        if ix1 <= ix0 or iy1 <= iy0:
            stats_boxes.append({"id": box.get("id"), "bbox_xyxy": box["bbox_xyxy"], "error": "box is outside the image"})
            continue
        region = nearness[iy0:iy1, ix0:ix1]
        # The central half of the box is mostly the object, not the background around it.
        cy0, cy1 = iy0 + (iy1 - iy0) // 4, iy1 - (iy1 - iy0) // 4
        cx0, cx1 = ix0 + (ix1 - ix0) // 4, ix1 - (ix1 - ix0) // 4
        core = nearness[cy0:max(cy1, cy0 + 1), cx0:max(cx1, cx0 + 1)]
        stats_boxes.append({"id": box.get("id"), "bbox_xyxy": box["bbox_xyxy"],
                            "median_nearness": rounded(np.median(region)),
                            "core_median_nearness": rounded(np.median(core)),
                            "p10_nearness": rounded(np.percentile(region, 10)),
                            "p90_nearness": rounded(np.percentile(region, 90))})
    grid = []
    for row in range(GRID_ROWS):
        y0, y1 = row * height // GRID_ROWS, (row + 1) * height // GRID_ROWS
        grid.append([rounded(np.median(nearness[y0:y1, column * width // GRID_COLUMNS:
                                                (column + 1) * width // GRID_COLUMNS]))
                     for column in range(GRID_COLUMNS)])
    # Raw model output is affine-invariant inverse depth: only its ordering and rough spread mean anything.
    percentiles = {f"p{p}": rounded(np.percentile(raw, p)) for p in (2, 10, 50, 90, 98)}
    return {"boxes": stats_boxes, "grid_rows_top_to_bottom": grid,
            "raw_inverse_depth_percentiles": percentiles,
            "raw_spread_p10_p90": rounded(percentiles["p90"] - percentiles["p10"]),
            "nearness_percentiles": {f"p{p}": rounded(np.percentile(nearness, p)) for p in (10, 50, 90)}}


def run(args):
    import numpy as np
    import torch
    import transformers
    from PIL import Image
    from transformers import pipeline

    args.output.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    device = _device(args.device)
    estimator = pipeline("depth-estimation", model=args.model, device=device)
    load_seconds = time.perf_counter() - started
    items = json.loads(args.source.read_text(encoding="utf-8"))
    timings = []
    with (args.output / "depth.jsonl").open("w", encoding="utf-8") as output:
        for ordinal, item in enumerate(items):
            path = Path(item["frame_path"])
            with Image.open(path) as opened:
                image = opened.convert("RGB")
            before = time.perf_counter()
            result = estimator(image)
            predicted = result["predicted_depth"]
            if predicted.dim() == 3:
                predicted = predicted[0]
            if tuple(predicted.shape) != (image.height, image.width):
                predicted = torch.nn.functional.interpolate(
                    predicted[None, None].float(), size=(image.height, image.width),
                    mode="bicubic", align_corners=False)[0, 0]
            raw = predicted.detach().float().cpu().numpy()
            elapsed = time.perf_counter() - before
            timings.append(elapsed)
            # Depth Anything predicts relative inverse depth: larger = nearer.
            low, high = np.percentile(raw, 2), np.percentile(raw, 98)
            nearness = np.clip((raw - low) / max(high - low, 1e-6), 0, 1)
            depth_path = Path(item.get("depth_path") or args.output / f"{ordinal:04d}-{path.stem}-depth.png")
            Image.fromarray((nearness * 255).round().astype(np.uint8)).save(depth_path)
            if item.get("raw_path"):
                small = torch.nn.functional.interpolate(
                    predicted[None, None].float(), size=(round(160 * image.height / image.width), 160),
                    mode="area")[0, 0].detach().cpu().numpy()
                np.save(item["raw_path"], small.astype(np.float16))
            record = {"frame_path": str(path), "image_size": [image.width, image.height],
                      "depth_path": str(depth_path), "seconds": round(elapsed, 4),
                      **_statistics(nearness, raw, item.get("boxes") or [], (image.width, image.height))}
            output.write(json.dumps(record) + "\n")
    report = {"model": args.model, "device": device, "torch": torch.__version__,
              "transformers": transformers.__version__, "frames": len(timings),
              "load_seconds": round(load_seconds, 3), "inference_seconds": round(sum(timings), 3),
              "first_frame_seconds": round(timings[0], 3) if timings else None,
              "note": "Relative nearness only (1 = nearest in the frame); not metric depth."}
    (args.output / "performance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="JSON list of {frame_path, boxes}")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--device", default="auto", help="auto (cuda > mps > cpu), cuda, mps or cpu")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
