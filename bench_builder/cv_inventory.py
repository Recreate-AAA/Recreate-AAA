"""Optional YOLOE visual-exemplar inventory with measured, streaming inference.

Run in the CV environment; the application itself does not import torch.
Outputs are detector proposals, not verified identities or fidelity scores.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics
import time


def run(args):
    import cv2
    import numpy as np
    import torch
    import ultralytics
    from ultralytics import YOLOE
    from ultralytics.models.yolo.yoloe import YOLOEVPSegPredictor

    args.output.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    model = YOLOE(str(args.model))
    if args.device == "auto":
        args.device = "0" if torch.cuda.is_available() else "cpu"
    cuda = str(args.device) != "cpu" and torch.cuda.is_available()
    options = dict(device=args.device, imgsz=args.imgsz, conf=args.conf,
                   max_det=300, agnostic_nms=False, verbose=False)
    exemplars = json.loads(args.exemplars.read_text(encoding="utf-8"))
    groups = defaultdict(list)
    seen = set()
    for exemplar in exemplars:
        # One exemplar per type is the reproducible initial baseline.
        if exemplar["type_id"] not in seen:
            groups[exemplar["frame_path"]].append(exemplar)
            seen.add(exemplar["type_id"])
    embeddings, names = [], []
    for frame_path, group in groups.items():
        reference = (args.reference_root / frame_path).resolve()
        model.predict(str(reference), refer_image=str(reference),
                      visual_prompts={"bboxes": np.array([x["bbox_xyxy"] for x in group]),
                                      "cls": np.arange(len(group))},
                      predictor=YOLOEVPSegPredictor, **options)
        embeddings.append(model.model.pe.detach().clone())
        names.extend(x["type_id"] for x in group)
    model.set_classes(names, torch.cat(embeddings, dim=1))
    if not args.compact:
        model.save_prompt_embeddings(args.output / "visual-prompts.npz")
    setup_seconds = time.perf_counter() - started

    def frames():
        if args.source.suffix.lower() == ".json":
            # The formal Video Agent supplies real source timestamps, never a
            # fabricated folder FPS timebase for independently sampled images.
            for i, item in enumerate(json.loads(args.source.read_text(encoding="utf-8"))):
                path = Path(item["frame_path"])
                frame = cv2.imread(str(path))
                if frame is None:
                    raise ValueError(f"Could not read source frame: {path}")
                yield i, item["timestamp_seconds"], frame, str(path.resolve())
        elif args.source.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            yield 0, 0, cv2.imread(str(args.source)), str(args.source.resolve())
        elif args.source.is_dir():
            for i, path in enumerate(sorted(args.source.glob("*.png"))):
                yield i, i / args.fps, cv2.imread(str(path)), str(path.resolve())
        else:
            capture = cv2.VideoCapture(str(args.source))
            source_fps = capture.get(cv2.CAP_PROP_FPS)
            stride = max(1, round(source_fps / args.fps))
            index = 0
            try:
                while capture.grab():
                    if index % stride == 0:
                        ok, frame = capture.retrieve()
                        if ok:
                            yield index, index / source_fps, frame, str(args.source.resolve())
                    index += 1
            finally:
                capture.release()

    timings, detections = [], 0
    start = time.perf_counter()
    with (args.output / "detections.jsonl").open("w", encoding="utf-8") as output:
        for ordinal, (frame_index, timestamp, frame, source) in enumerate(frames()):
            if args.limit and ordinal >= args.limit:
                break
            if ordinal == 0:
                for _ in range(3):
                    model.predict(frame, **options)
                if cuda:
                    torch.cuda.synchronize()
                    torch.cuda.reset_peak_memory_stats()
                start = time.perf_counter()
            if cuda:
                torch.cuda.synchronize()
            before = time.perf_counter()
            result = model.predict(frame, **options)[0]
            if cuda:
                torch.cuda.synchronize()
            elapsed = time.perf_counter() - before
            timings.append(elapsed)
            boxes = []
            for index, box in enumerate(result.boxes.data.cpu().tolist()):
                x0, y0, x1, y1, confidence, label = box
                boxes.append({"observation_id": f"frame-{frame_index}.detection-{index}",
                              "type_id": names[int(label)], "bbox_xyxy": [x0, y0, x1, y1],
                              "confidence": confidence, "identity_status": "proposal"})
            detections += len(boxes)
            output.write(json.dumps({"frame_index": frame_index, "timestamp_seconds": timestamp,
                                     "source": source, "image_size": [frame.shape[1], frame.shape[0]],
                                     "seconds": elapsed, "objects": boxes}) + "\n")
            if ordinal < 3 or ordinal % 200 == 0:
                if not args.compact:
                    cv2.imwrite(str(args.output / f"preview-{ordinal:04d}.jpg"), result.plot())
                output.flush()
                print(json.dumps({"frames": ordinal + 1, "detections": detections}), flush=True)
    wall = time.perf_counter() - start
    report = {"model": str(args.model), "ultralytics": ultralytics.__version__,
              "torch": torch.__version__, "device": torch.cuda.get_device_name(0) if cuda else "cpu",
              "source": str(args.source.resolve()), "options": options, "type_ids": names,
              "timebase": ("source_sample_manifest" if args.source.suffix.lower() == ".json" else
                           "nominal_index_over_requested_fps" if args.source.is_dir() else "source_frame_index_over_fps"),
              "parameter_dtype": str(next(model.model.parameters()).dtype),
              "frames": len(timings), "detections": detections, "setup_seconds": setup_seconds,
              "inference_seconds": sum(timings), "stream_wall_seconds": wall,
              "median_frame_ms": statistics.median(timings) * 1000 if timings else None,
              "p95_frame_ms": sorted(timings)[min(len(timings)-1, int(.95*len(timings)))] * 1000 if timings else None,
              "peak_allocated_mib": torch.cuda.max_memory_allocated() / 2**20 if cuda else None,
              "peak_reserved_mib": torch.cuda.max_memory_reserved() / 2**20 if cuda else None,
              "note": "Detection proposals only; no accuracy or feature pass inferred from confidence."}
    (args.output / "performance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--exemplars", type=Path, required=True)
    parser.add_argument("--reference-root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=Path("yoloe-26s-seg.pt"))
    parser.add_argument("--device", default="0")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--conf", type=float, default=.1)
    parser.add_argument("--fps", type=float, default=2)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--compact", action="store_true", help="Omit preview and embedding copies for the VA workflow")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
