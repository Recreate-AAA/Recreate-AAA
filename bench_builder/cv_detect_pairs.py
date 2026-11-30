"""YOLOE detections of contract classes on review frames (reference and build halves alike).

Run in the CV environment; the application itself does not import torch.
Input: a JSON object ``{"frames": [{"frame_path"}], "classes": [{"type_id", "prompt",
"exemplar"?: {"frame_path", "bbox_xyxy"}}]}``. A class with an exemplar is prompted visually (its box
in its source frame, in that image's pixels: the ``cv_inventory`` convention); a class without one is
prompted by its text, which needs the MobileCLIP text encoder beside the weights. This script never
downloads or installs it: classes it cannot prompt are listed in ``unprompted``.

Output: one JSON object with ``frames[].detections`` = ``{"type_id", "box", "confidence"}``, boxes
normalised 0..1 from the top-left of that frame. The model is loaded once and every frame is run with
the same options. Detections are proposals, not verified identities.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import importlib.util
import json
from pathlib import Path
import time

_TEXT_WEIGHTS = {"mobileclip:blt": "mobileclip_blt.ts", "mobileclip2:b": "mobileclip2_b.ts"}


def _text_encoder_ready(model) -> bool:
    """True when text prompts would work offline (ultralytics would otherwise pip-install and download)."""
    from ultralytics.utils import WEIGHTS_DIR

    weight = _TEXT_WEIGHTS.get(getattr(model.model, "text_model", "mobileclip:blt"))
    return bool(weight and importlib.util.find_spec("clip")
                and (Path(weight).is_file() or (WEIGHTS_DIR / weight).is_file()))


def run(args):
    import cv2
    import numpy as np
    import torch
    import ultralytics
    from ultralytics import YOLOE
    from ultralytics.models.yolo.yoloe import YOLOEVPSegPredictor

    request = json.loads(args.source.read_text(encoding="utf-8"))
    started = time.perf_counter()
    model = YOLOE(str(args.model))
    if args.device == "auto":
        args.device = "0" if torch.cuda.is_available() else "cpu"
    options = dict(device=args.device, imgsz=args.imgsz, conf=args.conf,
                   max_det=300, agnostic_nms=False, verbose=False)
    visual, text, unprompted = defaultdict(list), [], []
    for item in request["classes"]:
        if item.get("exemplar"):
            visual[item["exemplar"]["frame_path"]].append(item)
        elif item.get("prompt"):
            text.append(item)
        else:
            unprompted.append(item["type_id"])
    embeddings, names = [], []
    if text and _text_encoder_ready(model):
        embeddings.append(model.get_text_pe([item["prompt"] for item in text]))
        names.extend(item["type_id"] for item in text)
    else:
        unprompted.extend(item["type_id"] for item in text)
    for frame_path, group in visual.items():
        model.predict(frame_path, refer_image=frame_path,
                      visual_prompts={"bboxes": np.array([item["exemplar"]["bbox_xyxy"] for item in group]),
                                      "cls": np.arange(len(group))},
                      predictor=YOLOEVPSegPredictor, **options)
        embeddings.append(model.model.pe.detach().clone())
        names.extend(item["type_id"] for item in group)
    report = {"model": Path(args.model).name, "ultralytics": ultralytics.__version__, "torch": torch.__version__,
              "device": str(args.device), "conf": args.conf, "imgsz": args.imgsz,
              "prompts": {"text": len(names) - sum(map(len, visual.values())), "visual": sum(map(len, visual.values()))},
              "prompted": names, "unprompted": unprompted, "frames": []}
    if names:
        model.set_classes(names, torch.cat(embeddings, dim=1))
        report["setup_seconds"] = round(time.perf_counter() - started, 3)
        before = time.perf_counter()
        for item in request["frames"]:
            frame = cv2.imread(item["frame_path"])
            if frame is None:
                raise ValueError(f"Could not read frame: {item['frame_path']}")
            height, width = frame.shape[:2]
            result = model.predict(frame, **options)[0]
            detections = [{"type_id": names[int(label)], "confidence": round(confidence, 4),
                           "box": [round(x0 / width, 4), round(y0 / height, 4), round(x1 / width, 4), round(y1 / height, 4)]}
                          for x0, y0, x1, y1, confidence, label in result.boxes.data.cpu().tolist()]
            report["frames"].append({"frame_path": item["frame_path"], "image_size": [width, height],
                                     "detections": detections})
        report["inference_seconds"] = round(time.perf_counter() - before, 3)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "frames"}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="JSON object {frames, classes}")
    parser.add_argument("--output", type=Path, required=True, help="detections JSON to write")
    parser.add_argument("--model", type=Path, default=Path("yoloe-26s-seg.pt"))
    parser.add_argument("--device", default="auto", help="auto (cuda > cpu), a cuda index, or cpu")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--conf", type=float, default=.1)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
