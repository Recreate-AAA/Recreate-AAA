from __future__ import annotations

import argparse
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
from typing import Any

# Harnesses launch this absolute file outside the repository; sibling modules such
# as video_agent_inventory import bench_builder.* and need the repository root.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class VideoAgentToolError(RuntimeError):
    """Raised when a bound Video Agent tool request is invalid."""


class VideoAgentToolService:
    """Read normalized videos and write samples within one bound package."""

    def __init__(self, input_dir: Path, overview_dir: Path, samples_dir: Path) -> None:
        roots = (Path(input_dir), Path(overview_dir), Path(samples_dir))
        if any(root.is_symlink() for root in roots):
            raise VideoAgentToolError("video package roots must not be symlinks")
        self.input_dir = roots[0].resolve()
        self.overview_dir = roots[1].resolve()
        self.samples_dir = roots[2].resolve()
        if not self.input_dir.is_dir():
            raise VideoAgentToolError("the bound video input directory is missing")
        self.samples_dir.mkdir(parents=True, exist_ok=True)
        common = os.path.commonpath(
            (str(self.input_dir), str(self.overview_dir), str(self.samples_dir))
        )
        self.package_dir = Path(common)
        self._media_info: dict[str, dict[str, Any]] = {}
        self._videos = self._load_videos()

    def _load_videos(self) -> dict[str, tuple[Path, float]]:
        videos: dict[str, tuple[Path, float]] = {}
        manifest_durations = self._manifest_durations()
        candidates = sorted(
            (
                path
                for path in self.input_dir.iterdir()
                if path.name.endswith(".mp4")
            ),
            key=lambda path: path.name,
        )
        for path in candidates:
            if path.is_symlink():
                raise VideoAgentToolError("normalized videos must not be symlinks")
            resolved = path.resolve()
            if not resolved.is_file() or resolved.parent != self.input_dir:
                raise VideoAgentToolError("normalized videos must be top-level regular files")
            import imageio_ffmpeg

            reader = imageio_ffmpeg.read_frames(str(resolved))
            try:
                info = next(reader)
            except (OSError, RuntimeError, ValueError, StopIteration) as exc:
                raise VideoAgentToolError(f"video metadata could not be inspected: {path.name}") from exc
            finally:
                reader.close()
            self._media_info[path.stem] = info
            duration = manifest_durations.get(path.stem) or info.get("duration")
            if duration is None:
                try:
                    _frames, seconds = imageio_ffmpeg.count_frames_and_secs(str(resolved))
                    duration = float(seconds)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise VideoAgentToolError(
                        f"video duration could not be inspected: {path.name}"
                    ) from exc
            if not math.isfinite(duration) or duration <= 0:
                raise VideoAgentToolError("video duration must be finite and positive")
            video_id = path.stem
            if video_id in videos:
                raise VideoAgentToolError("normalized video IDs must be unique")
            videos[video_id] = (resolved, duration)
        if not videos:
            raise VideoAgentToolError("the bound input directory contains no MP4 videos")
        return videos

    def _manifest_durations(self) -> dict[str, float]:
        """Read preparation-time durations without rescanning an entire long MP4."""

        manifest_path = self.input_dir.parent / "input-manifest.json"
        if manifest_path.is_symlink():
            raise VideoAgentToolError("the bound video manifest must not be a symlink")
        if not manifest_path.is_file():
            return {}
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        items = payload.get("input_videos") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return {}
        durations: dict[str, float] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            video_id = item.get("id")
            relative_path = item.get("path")
            try:
                duration = float(item.get("duration_seconds"))
            except (TypeError, ValueError):
                continue
            if (
                isinstance(video_id, str)
                and relative_path == f"input/{video_id}.mp4"
                and math.isfinite(duration)
                and duration > 0
            ):
                durations[video_id] = duration
        return durations

    def _agent_path(self, path: Path) -> str:
        resolved = path.resolve()
        try:
            relative = resolved.relative_to(self.package_dir)
        except ValueError as exc:
            raise VideoAgentToolError("video evidence path escaped the bound package") from exc
        return relative.as_posix()

    def _video_record(self, video_id: str) -> dict[str, object]:
        path, duration = self._videos[video_id]
        overview_root = self.overview_dir / video_id
        overview_frames: list[str] = []
        if overview_root.exists():
            if overview_root.is_symlink() or not overview_root.is_dir():
                raise VideoAgentToolError("overview directory must be a regular directory")
            for frame in sorted(overview_root.glob("*.png")):
                if frame.is_symlink() or not frame.is_file():
                    raise VideoAgentToolError("overview frames must not be symlinks")
                try:
                    frame.resolve().relative_to(self.overview_dir)
                except ValueError as exc:
                    raise VideoAgentToolError(
                        "overview frame escaped the bound directory"
                    ) from exc
                overview_frames.append(self._agent_path(frame))
        return {
            "id": video_id,
            "path": self._agent_path(path),
            "duration_seconds": round(duration, 6),
            "source_image_size": list(self._media_info[video_id]["source_size"]),
            "fps": self._media_info[video_id].get("fps"),
            "overview_frames": overview_frames,
        }

    def get_video_metadata(self, video: str | None = None) -> dict[str, object]:
        """Return metadata for all bound videos or one server-owned video ID."""

        if video is None:
            return {
                "package_directory": str(self.package_dir),
                "videos": [self._video_record(video_id) for video_id in self._videos]
            }
        if video not in self._videos:
            raise VideoAgentToolError(f"unknown video ID: {video}")
        return {
            "package_directory": str(self.package_dir),
            "video": self._video_record(video),
        }

    def _next_request_dir(self, video_id: str) -> tuple[str, Path]:
        video_root = self.samples_dir / video_id
        if video_root.exists() and (video_root.is_symlink() or not video_root.is_dir()):
            raise VideoAgentToolError("sample video directory must be a regular directory")
        video_root.mkdir(parents=True, exist_ok=True)
        for number in range(1, 1_000_000):
            request_id = f"request-{number:04d}"
            request_dir = video_root / request_id
            try:
                request_dir.mkdir()
            except FileExistsError:
                if request_dir.is_symlink() or not request_dir.is_dir():
                    raise VideoAgentToolError(
                        "sample request directory must be a regular directory"
                    )
                continue
            return request_id, request_dir
        raise VideoAgentToolError("sample request namespace is exhausted")

    def sample_frames(
        self,
        video: str,
        start_seconds: float,
        end_seconds: float,
        count: int = 8,
        crop_box: list[float] | None = None,
        width: int | None = None,
        height: int | None = None,
        allow_upscale: bool = False,
    ) -> dict[str, object]:
        """Sample frames, optionally crop then resize while preserving aspect ratio.

        crop_box is normalized [left, top, right, bottom] in the original video.
        Omit width/height for native pixels. Set one dimension (e.g. height=720),
        or both as a bounding box; output fits inside it without padding/stretching.
        Upscaling is disabled unless allow_upscale=true and never restores detail.
        Returned source bounds and image sizes map output pixels to the source.
        """

        if video not in self._videos:
            raise VideoAgentToolError(f"unknown video ID: {video}")
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 24:
            raise VideoAgentToolError("sample count must be an integer from 1 through 24")
        for name, value in (("width", width), ("height", height)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 8192
            ):
                raise VideoAgentToolError(f"{name} must be an integer from 1 through 8192")
        if not isinstance(allow_upscale, bool):
            raise VideoAgentToolError("allow_upscale must be a boolean")
        try:
            start = float(start_seconds)
            end = float(end_seconds)
        except (TypeError, ValueError) as exc:
            raise VideoAgentToolError("sample range must be numeric") from exc
        _path, duration = self._videos[video]
        if (
            not math.isfinite(start)
            or not math.isfinite(end)
            or start < 0
            or end <= start
            or end > duration + 0.001
        ):
            raise VideoAgentToolError(
                f"sample range must stay within 0–{duration:.3f} seconds"
            )
        end = min(end, duration)
        if crop_box is not None:
            if (len(crop_box) != 4 or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in crop_box) or
                not (0 <= crop_box[0] < crop_box[2] <= 1 and
                     0 <= crop_box[1] < crop_box[3] <= 1)):
                raise VideoAgentToolError("crop_box must be normalized [left, top, right, bottom]")
        interval = (end - start) / count
        timestamps = tuple(start + (index + 0.5) * interval for index in range(count))
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        source = self._videos[video][0]
        source_width, source_height = self._media_info[video]["source_size"]
        source_bounds = [0, 0, source_width, source_height]
        filter_steps: list[str] = []
        if crop_box is not None:
            x0, y0, x1, y1 = crop_box
            source_bounds = [
                math.floor(source_width * x0), math.floor(source_height * y0),
                math.ceil(source_width * x1), math.ceil(source_height * y1),
            ]
        left, top, right, bottom = source_bounds
        native_width, native_height = right - left, bottom - top
        if crop_box is not None:
            filter_steps.append(f"crop={native_width}:{native_height}:{left}:{top}:exact=1")
        scales = []
        if width is not None:
            scales.append(width / native_width)
        if height is not None:
            scales.append(height / native_height)
        scale = min(scales) if scales else 1.0
        if not allow_upscale:
            scale = min(scale, 1.0)
        output_width = max(1, round(native_width * scale))
        output_height = max(1, round(native_height * scale))
        if max(output_width, output_height) > 8192:
            raise VideoAgentToolError("requested output exceeds 8192 pixels on one side")
        if (output_width, output_height) != (native_width, native_height):
            filter_steps.append(f"scale={output_width}:{output_height}:flags=lanczos")
        filters = ("-vf", ",".join([*filter_steps, "showinfo"]))
        request_id, request_dir = self._next_request_dir(video)
        frames: list[dict[str, object]] = []
        for index, timestamp in enumerate(timestamps):
            millis = round(timestamp * 1000)
            target = request_dir / f"frame-{index:04d}-t{millis:010d}ms.png"
            completed = subprocess.run(
                (
                    ffmpeg,
                    "-nostdin",
                    "-v",
                    "info",
                    "-copyts",
                    "-ss",
                    f"{timestamp:.6f}",
                    "-i",
                    str(source),
                    "-frames:v",
                    "1",
                    "-fps_mode",
                    "passthrough",
                    *filters,
                    "-map_metadata",
                    "-1",
                    "-y",
                    str(target),
                ),
                capture_output=True,
                timeout=120,
                check=False,
            )
            if completed.returncode != 0 or not target.is_file():
                raise VideoAgentToolError("FFmpeg could not extract a video frame")
            stderr = completed.stderr.decode("utf-8", errors="replace")
            actual = re.search(r"\bn:\s*0\s+pts:\s*\S+\s+pts_time:([\d.eE+-]+)", stderr)
            if actual is None:
                raise VideoAgentToolError("FFmpeg did not report the extracted frame timestamp")
            actual_timestamp = float(actual.group(1))
            from PIL import Image

            with Image.open(target) as extracted:
                image_size = list(extracted.size)
            frames.append(
                {
                    "index": index,
                    "timestamp_seconds": round(actual_timestamp, 6),
                    "requested_timestamp_seconds": round(timestamp, 6),
                    "path": self._agent_path(target),
                    "image_size": image_size,
                    "crop_box": crop_box,
                    "source_image_size": [source_width, source_height],
                    "source_bbox_xyxy": source_bounds,
                    "native_image_size": [native_width, native_height],
                    "scale_xy": [image_size[0] / native_width, image_size[1] / native_height],
                    "upscaled": image_size[0] > native_width or image_size[1] > native_height,
                }
            )
        requested = [round(timestamp, 6) for timestamp in timestamps]
        result = {
            "video": video,
            "request_id": request_id,
            "package_directory": str(self.package_dir),
            "start_seconds": round(start, 6),
            "end_seconds": round(end, 6),
            "requested_resolution": {"width": width, "height": height, "allow_upscale": allow_upscale},
            "requested_timestamps": requested,
            "actual_timestamps": [frame["timestamp_seconds"] for frame in frames],
            "frames": frames,
        }
        (request_dir / "frames.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result

    def _sample_instant(self, video: str, timestamp: float, height: int | None) -> dict[str, Any]:
        """One frame at ``timestamp`` through sample_frames (its midpoint is the timestamp)."""
        _path, duration = self._videos[video]
        half = 0.0005
        centre = min(max(float(timestamp), half), duration - half)
        result = self.sample_frames(video, centre - half, centre + half, count=1, height=height)
        return result["frames"][0]

    def _run_depth(self, items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
        """Relative depth for sampled frames in the CV environment; never raises for a missing runtime."""
        import tempfile
        import time

        if __package__:
            from . import video_agent_inventory as inventory
        else:
            import video_agent_inventory as inventory
        python, _model = inventory.cv_runtime()
        if not python.is_file():
            return None, {"status": "unavailable",
                          "reason": f"CV runtime missing ({python}); no depth was estimated. Set GBB_CV_PYTHON "
                                    "or build runs/cv-runtime. Geometry results above are unaffected."}
        environment = dict(os.environ)
        environment.setdefault("HF_HUB_OFFLINE", "1")  # use the cached model; never stall on the network
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="video-agent-depth-") as temporary:
            work = Path(temporary)
            (work / "frames.json").write_text(json.dumps(items), encoding="utf-8")
            command = [str(python), str(Path(__file__).with_name("cv_spatial.py")), str(work / "frames.json"),
                       "--output", str(work / "output"), "--device", os.environ.get("GBB_CV_DEVICE", "auto")]
            if os.environ.get("GBB_DEPTH_MODEL"):
                command += ["--model", os.environ["GBB_DEPTH_MODEL"]]
            try:
                completed = subprocess.run(
                    command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
                    env=environment, check=False,
                    **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
            except subprocess.TimeoutExpired:
                return None, {"status": "failed", "reason": "depth worker timed out after 240 s"}
            if completed.returncode:
                return None, {"status": "failed", "reason": f"depth worker failed: {completed.stderr[-1500:]}"}
            records = [json.loads(line) for line in
                       (work / "output/depth.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            performance = json.loads((work / "output/performance.json").read_text(encoding="utf-8"))
        performance["tool_wall_seconds"] = round(time.perf_counter() - started, 3)
        if len(records) != len(items):
            return None, {"status": "failed", "reason": "depth worker did not return every frame"}
        return records, {"status": "ok", "performance": performance}

    def measure_view(
        self,
        video: str,
        timestamps: list[float],
        boxes: list[dict[str, Any]] | None = None,
        height: int | None = None,
        depth: bool = True,
    ) -> dict[str, object]:
        """Measure camera geometry at 1–8 timestamps: grid image, horizon, roll, FOV, relative depth.

        Per timestamp: a frame (same as sample_frames; height optional, native if omitted),
        `grid_path` (frame with a labelled 0..1 grid every 0.1 to read normalised coordinates),
        and `view` from vanishing points of straight edges: horizon_y (normalised, 0 = top;
        null if no horizontal VP), roll_deg (three.js sense: + = camera rolled counter-clockwise,
        horizon falls to the right), hfov_deg (only when two orthogonal VPs are measurable, else
        null), pitch_deg (when both known), vanishing_points, confidence, notes. Null = no evidence;
        do not invent it. Optional boxes [{id, bbox_xyxy}] in THIS call's frame pixels (apply to
        every timestamp; with height set, use that resized frame's pixels) get relative depth:
        `depth.frames[].boxes[].median_nearness` (0 = farthest, 1 = nearest in that frame; not
        metric, not comparable between frames), a 6x4 grid of median nearness and a depth PNG
        (near = bright). Depth needs the CV runtime; if missing, depth.status says so.
        Single-frame VP readings are noisy on real footage: measure 3–5 timestamps per shot,
        keep values that agree, and check horizon_y against the grid image yourself.

        To fill shot_list[].camera.rig: horizon_y and hfov_deg directly (or judge hfov from
        known sizes). vfov = 2*atan(tan(hfov/2) * H/W). pitch_deg = atan((horizon_y - 0.5) *
        2*tan(vfov/2)) (negative looks down). distance_m ≈ real_height_m / (2*tan(vfov/2) *
        box_height_fraction) for an upright object of known height (car ≈ 1.45 m, person ≈ 1.7 m).
        height_m ≈ distance_m * sin(-pitch) over flat ground, or from where the subject's ground
        contact sits below the horizon: height_m ≈ distance_m * tan(angle below horizon).
        """

        from PIL import Image

        from bench_builder import spatial_measure

        if video not in self._videos:
            raise VideoAgentToolError(f"unknown video ID: {video}")
        if (not isinstance(timestamps, list) or not 1 <= len(timestamps) <= 8 or any(
                isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in timestamps)):
            raise VideoAgentToolError("timestamps must be a list of 1–8 numbers (seconds)")
        _path, duration = self._videos[video]
        if any(not 0 <= t <= duration for t in timestamps):
            raise VideoAgentToolError(f"timestamps must stay within 0–{duration:.3f} seconds")
        boxes = boxes or []
        for box in boxes:
            bounds = box.get("bbox_xyxy") if isinstance(box, dict) else None
            if (not isinstance(bounds, list) or len(bounds) != 4 or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in bounds)
                    or not (bounds[0] < bounds[2] and bounds[1] < bounds[3])):
                raise VideoAgentToolError("boxes must be [{id, bbox_xyxy: [x0, y0, x1, y1]}] in frame pixels")
        results: list[dict[str, Any]] = []
        depth_items: list[dict[str, Any]] = []
        for timestamp in timestamps:
            frame = self._sample_instant(video, float(timestamp), height)
            frame_path = self.package_dir / frame["path"]
            with Image.open(frame_path) as opened:
                image = opened.convert("RGB")
            view = spatial_measure.estimate_view(image)
            grid_path = frame_path.with_name(f"{frame_path.stem}-grid.png")
            spatial_measure.grid_overlay(image).save(grid_path)
            width, frame_height = image.size
            frame_boxes = [{"id": box.get("id"), "bbox_xyxy": box["bbox_xyxy"],
                            "box_normalised": [round(box["bbox_xyxy"][0] / width, 4),
                                               round(box["bbox_xyxy"][1] / frame_height, 4),
                                               round(box["bbox_xyxy"][2] / width, 4),
                                               round(box["bbox_xyxy"][3] / frame_height, 4)]}
                           for box in boxes]
            results.append({"timestamp_seconds": frame["timestamp_seconds"], "path": frame["path"],
                            "image_size": frame["image_size"], "grid_path": self._agent_path(grid_path),
                            "boxes": frame_boxes, "view": view})
            depth_items.append({"frame_path": str(frame_path), "boxes": boxes,
                                "depth_path": str(frame_path.with_name(f"{frame_path.stem}-depth.png"))})
        if not depth:
            depth_result: dict[str, Any] = {"status": "skipped", "reason": "depth=false"}
        else:
            records, depth_result = self._run_depth(depth_items)
            if records is not None:
                depth_result["frames"] = [
                    {**{key: value for key, value in record.items() if key not in ("frame_path", "depth_path")},
                     "path": result["path"], "depth_path": self._agent_path(Path(record["depth_path"]))}
                    for result, record in zip(results, records)]
        return {"video": video, "package_directory": str(self.package_dir), "frames": results,
                "depth": depth_result}

    def measure_room(
        self,
        video: str,
        timestamps: list[float],
        hfov_deg: float,
        eye_height_m: float = 1.7,
        horizon_y: float | None = None,
        masks: list[list[float]] | None = None,
    ) -> dict[str, object]:
        """Measure the room around the camera at 1–8 timestamps, in metres: a scan like a 2D lidar.

        For walk-through footage (first or third person, vehicles too). From the floor in view, the
        camera height and the field of view it works out real distances and returns per timestamp
        `scan`: `forward` (m to the wall or obstacle straight ahead), `left` / `right` (sideways
        clearance to the walls; their sum is a corridor's width), `ceiling` (room height, when a
        ceiling is in view), `longest` (the longest sightline and its azimuth, + = right),
        `ranges` (m to the first obstacle in 9 directions across the view, `azimuths_deg`;
        `open: true` = nothing stands there as far as the floor is visible), `pitch_deg`
        (negative looks down), `confidence`, and `plan_path`: a top-down picture of what this
        frame shows (camera at the bottom, floor grey, walls white, range rings labelled in m).
        `status: no_floor` = no floor visible (a wall or a face fills the view): pick another
        moment. Needs the CV runtime.

        hfov_deg: the game's horizontal field of view (settings, wiki, or measure_view).
        eye_height_m: camera height above the floor (first person ≈ 1.6–1.75; third person: the
        camera's, usually 1.8–2.5). Every length scales with it. horizon_y (0–1 from the top) only
        if you know it better than the tool; masks: [[x0, y0, x1, y1]] normalised regions to leave
        out (minimap, weapon, HUD panels).

        Use it to fill a `rooms` place and `player_camera`: read 3–5 timestamps per room or
        corridor and keep the values that agree; a room's length = `forward` at one end + what you
        walked; check the scale on something of known size (a door is 2.0–2.1 m, a storey ≈ 3 m):
        if `ceiling` reads 6 m in an ordinary flat, hfov_deg or eye_height_m is wrong. Copy the
        readings you relied on into the place's `views`. Single frames are noisy in dark scenes:
        low confidence readings are hints, not measurements.
        """
        import numpy as np
        from PIL import Image

        from bench_builder import space_scan

        if video not in self._videos:
            raise VideoAgentToolError(f"unknown video ID: {video}")
        if (not isinstance(timestamps, list) or not 1 <= len(timestamps) <= 8 or any(
                isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in timestamps)):
            raise VideoAgentToolError("timestamps must be a list of 1–8 numbers (seconds)")
        _path, duration = self._videos[video]
        if any(not 0 <= t <= duration for t in timestamps):
            raise VideoAgentToolError(f"timestamps must stay within 0–{duration:.3f} seconds")
        for name, value, low, high in (("hfov_deg", hfov_deg, 20, 150), ("eye_height_m", eye_height_m, 0.2, 30)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise VideoAgentToolError(f"{name} must be a number in {low}..{high}")
        if horizon_y is not None and (isinstance(horizon_y, bool) or not isinstance(horizon_y, (int, float))
                                      or not -1 <= horizon_y <= 2):
            raise VideoAgentToolError("horizon_y is the horizon's height in the frame, 0 (top) to 1 (bottom)")
        masks = masks or []
        if any(not isinstance(m, list) or len(m) != 4 or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1 for v in m)
                or not (m[0] < m[2] and m[1] < m[3]) for m in masks):
            raise VideoAgentToolError("masks must be [[x0, y0, x1, y1]] normalised to 0–1")
        frames, items = [], []
        for timestamp in timestamps:
            frame = self._sample_instant(video, float(timestamp), 360)
            frame_path = self.package_dir / frame["path"]
            frames.append((frame, frame_path))
            items.append({"frame_path": str(frame_path), "boxes": [],
                          "depth_path": str(frame_path.with_name(f"{frame_path.stem}-depth.png")),
                          "raw_path": str(frame_path.with_name(f"{frame_path.stem}-raw.npy"))})
        records, depth_result = self._run_depth(items)
        if records is None:
            return {"video": video, "package_directory": str(self.package_dir), **depth_result, "frames": []}
        results = []
        for (frame, frame_path), item in zip(frames, items):
            raw_path = Path(item["raw_path"])
            raw = np.load(raw_path).astype(float)
            raw_path.unlink(missing_ok=True)
            with Image.open(frame_path) as opened:
                valid = space_scan.resize_mask(space_scan.masked_out(opened, masks), raw.shape)
            scan = space_scan.scan(raw, hfov_deg=float(hfov_deg), height_m=float(eye_height_m),
                                   horizon_y=horizon_y, valid=valid)
            entry = {"timestamp_seconds": frame["timestamp_seconds"], "path": frame["path"],
                     "depth_path": self._agent_path(Path(item["depth_path"])), "scan": scan,
                     "summary": space_scan.describe(scan)}
            plan = space_scan.top_down(raw, scan, height_m=float(eye_height_m), horizon_y=horizon_y, valid=valid)
            if plan is not None:
                plan_path = frame_path.with_name(f"{frame_path.stem}-plan.png")
                plan.save(plan_path)
                entry["plan_path"] = self._agent_path(plan_path)
            results.append(entry)
        return {"video": video, "package_directory": str(self.package_dir), "status": "ok",
                "hfov_deg": hfov_deg, "eye_height_m": eye_height_m, "frames": results}

    SPACE_TRACK_NAME = "space_track.json"

    def _space_track_cache(self, video: str, interval: float = 1.0):
        """Raw depth of the whole video, one frame per ``interval`` seconds, computed once and kept in
        ``samples/space-track/<video>.npz`` (times, 160 px inverse depth, validity mask). None without
        the CV runtime."""
        import tempfile

        import imageio_ffmpeg
        import numpy as np
        from PIL import Image

        from bench_builder import space_scan

        cache = self.samples_dir / "space-track" / f"{video}.npz"
        if cache.is_file():
            with np.load(cache) as saved:
                return saved["times"], saved["raws"], saved["valid"]
        source, duration = self._videos[video]
        with tempfile.TemporaryDirectory(prefix="space-track-") as temporary:
            work = Path(temporary)
            completed = subprocess.run(
                (imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-i", str(source),
                 "-vf", f"fps={1 / interval:.6f},scale=640:360", "-q:v", "3", str(work / "f-%05d.jpg")),
                capture_output=True, timeout=600, check=False)
            frames = sorted(work.glob("f-*.jpg"))
            if completed.returncode != 0 or not frames:
                raise VideoAgentToolError("FFmpeg could not decode the video for the space track")
            items = [{"frame_path": str(path), "boxes": [], "depth_path": str(path.with_suffix(".depth.png")),
                      "raw_path": str(path.with_suffix(".npy"))} for path in frames]
            records, _result = self._run_depth(items)
            if records is None:
                return None
            raws = np.stack([np.load(item["raw_path"]) for item in items]).astype(np.float16)
            valid = []
            for path, raw in zip(frames, raws):
                with Image.open(path) as opened:
                    valid.append(space_scan.resize_mask(space_scan.masked_out(opened), raw.shape))
        # The fps filter emits frame k at the middle of its interval.
        times = np.minimum((np.arange(len(frames)) + 0.5) * interval, duration)
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(cache, times=times, raws=raws, valid=np.stack(valid))
        return times, raws, np.stack(valid)

    def space_track(self, video: str, hfov_deg: float, eye_height_m: float,
                    masks: list[list[float]] | None = None, lens: Any = None) -> list[dict[str, Any]] | None:
        """One room scan per second of the whole video (see ``scan_walkthrough``); None without the CV
        runtime. The depth pass runs once per video; rescanning for another lens or height is instant.
        ``lens(t)`` gives a per-moment (hfov, camera height), as a trailer's shots each have their own;
        None from it skips the moment."""
        import numpy as np

        from bench_builder import space_scan

        cached = self._space_track_cache(video)
        if cached is None:
            return None
        times, raws, valid = cached
        rows = []
        for t, raw, ok in zip(times, raws, valid):
            if masks:
                ok = ok.copy()
                height, width = ok.shape
                for x0, y0, x1, y1 in masks:
                    ok[int(y0 * height):int(math.ceil(y1 * height)), int(x0 * width):int(math.ceil(x1 * width))] = False
            view = lens(float(t)) if lens else (hfov_deg, eye_height_m)
            if view is None:
                continue
            scan = space_scan.scan(np.asarray(raw, float), hfov_deg=float(view[0]), height_m=float(view[1]), valid=ok)
            row: dict[str, Any] = {"t": round(float(t), 2), "status": scan["status"]}
            if lens:
                row.update(hfov_deg=view[0], camera_height_m=view[1])
            if scan["status"] == "ok":
                row.update(forward_m=scan["forward"], left_m=scan["left"], right_m=scan["right"],
                           ceiling_m=scan["ceiling"], longest_m=(scan["longest"] or {}).get("range"),
                           longest_azimuth_deg=(scan["longest"] or {}).get("azimuth_deg"),
                           pitch_deg=scan["pitch_deg"], horizon_y=scan["horizon_y"], confidence=scan["confidence"])
            rows.append(row)
        return rows

    def scan_walkthrough(
        self,
        video: str,
        hfov_deg: float,
        eye_height_m: float = 1.7,
        start_seconds: float = 0.0,
        end_seconds: float | None = None,
        masks: list[list[float]] | None = None,
    ) -> dict[str, object]:
        """Measure the space the camera moves through, once a second, for the whole video or a span.

        The dense version of measure_room, and the first thing to call for any 3D source (first
        person, third person, vehicle; trailers too, per shot with that shot's lens and camera
        height). Each row: `t`, `forward_m` (to the wall or obstacle straight ahead), `left_m` /
        `right_m` (sideways clearance: their sum is a corridor's or a street's width), `ceiling_m`
        (when a ceiling is in view), `longest_m` at `longest_azimuth_deg` (+ = right), `pitch_deg`
        and `horizon_y` (where the horizon sits in the frame, 0 = top: copy these into a shot's
        `camera.rig`), and `confidence` (medium = floor and ceiling both found; low = floor only, as
        outdoors).
        `status: no_floor` rows had no floor in view. Lengths are metres for the given
        eye_height_m and scale with it.

        Read it as a story of the walk: clearances that hold steady are one corridor or room; a
        jump in `forward_m` is a turn into a new sightline or a door opening; `ceiling_m` changing
        is a new room. `segments` is that story already told: one line per stretch of steady
        width (`kind` corridor / room / open / no_floor, `width_m`, `ceiling_m`, `sightline_m`),
        usually a dozen or two for a whole video: draft the rooms from it and use the rows to
        settle details. The whole-video track is saved as `analysis/space_track.json` (for the
        hfov_deg and eye_height_m of the call without a span) and get_inventory_status checks
        every `rooms` place against it: a plan whose wall stands where the frames keep seeing open
        floor is reported with the times. Use measure_room when you want the picture of one frame.
        """
        if video not in self._videos:
            raise VideoAgentToolError(f"unknown video ID: {video}")
        _path, duration = self._videos[video]
        for name, value, low, high in (("hfov_deg", hfov_deg, 20, 150), ("eye_height_m", eye_height_m, 0.2, 30)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise VideoAgentToolError(f"{name} must be a number in {low}..{high}")
        end = duration if end_seconds is None else float(end_seconds)
        if not 0 <= float(start_seconds) < end <= duration + 1e-6:
            raise VideoAgentToolError(f"the span must lie within 0–{duration:.3f} seconds")
        masks = masks or []
        if any(not isinstance(m, list) or len(m) != 4 or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1 for v in m)
                or not (m[0] < m[2] and m[1] < m[3]) for m in masks):
            raise VideoAgentToolError("masks must be [[x0, y0, x1, y1]] normalised to 0–1")
        rows = self.space_track(video, hfov_deg, eye_height_m, masks)
        if rows is None:
            return {"video": video, "status": "unavailable",
                    "reason": "the CV runtime is missing, so no depth was estimated (see measure_view's depth status)"}
        whole = float(start_seconds) == 0 and end_seconds is None
        if whole and getattr(self, "analysis_dir", None):
            self.write_space_track(self.analysis_dir, video, hfov_deg, eye_height_m, rows)
        selected = [row for row in rows if float(start_seconds) <= row["t"] <= end]
        measured = [row for row in selected if row["status"] == "ok"]
        from bench_builder.space_scan import segment_track

        return {"video": video, "status": "ok", "hfov_deg": hfov_deg, "eye_height_m": eye_height_m,
                # Read these first: the stretches where the space stays the same, with their sizes.
                "segments": segment_track(selected),
                "rows": selected, "measured": len(measured),
                "medium_confidence": sum(row["confidence"] == "medium" for row in measured),
                **({"saved": f"analysis/{self.SPACE_TRACK_NAME}"} if whole and getattr(self, "analysis_dir", None) else {})}

    @classmethod
    def write_space_track(cls, analysis_dir: Path, video: str, hfov_deg: float, eye_height_m: float,
                          rows: list[dict[str, Any]]) -> Path:
        path = Path(analysis_dir) / cls.SPACE_TRACK_NAME
        from bench_builder.space_scan import segment_track

        path.write_text(json.dumps({"schema": "gamedevbench.space-track.v1", "video": video,
                                    "hfov_deg": hfov_deg, "eye_height_m": eye_height_m, "interval_seconds": 1.0,
                                    "segments": segment_track(rows), "rows": rows},
                                   separators=(",", ":")) + "\n", encoding="utf-8")
        return path

    def _gray_span(self, video: str, start: float, end: float, fps: float,
                   width: int) -> tuple[list[Any], list[float]]:
        import imageio_ffmpeg
        import numpy as np

        source = self._videos[video][0]
        source_width, source_height = self._media_info[video]["source_size"]
        height = max(2, round(width * source_height / source_width / 2) * 2)
        completed = subprocess.run(
            (imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "info", "-copyts", "-ss", f"{start:.6f}",
             "-t", f"{end - start:.6f}", "-i", str(source),
             "-vf", f"fps={fps},scale={width}:{height},format=gray,showinfo",
             "-f", "rawvideo", "-pix_fmt", "gray", "-"),
            capture_output=True, timeout=180, check=False)
        if completed.returncode != 0:
            raise VideoAgentToolError("FFmpeg could not decode the requested span")
        size = width * height
        count = len(completed.stdout) // size
        frames = [np.frombuffer(completed.stdout[i * size:(i + 1) * size], np.uint8).reshape(height, width)
                  for i in range(count)]
        stderr = completed.stderr.decode("utf-8", errors="replace")
        times = [float(value) for value in re.findall(r"\bn:\s*\d+\s+pts:\s*\S+\s+pts_time:([\d.eE+-]+)", stderr)]
        if len(times) != count:
            times = [start + index / fps for index in range(count)]
        # The fps filter stamps the first frame on its grid, which can fall just before the span.
        return frames, [max(start, time) for time in times]

    def measure_camera_motion(
        self,
        video: str,
        start_seconds: float,
        end_seconds: float,
        hfov_deg: float | None = None,
    ) -> dict[str, object]:
        """Camera yaw/pitch rotation rates (deg/s) over one shot span (≤ 30 s), sampled at 6 fps.

        Phase correlation of the central image between consecutive samples gives the image
        shift, converted to angles with the horizontal FOV: hfov_deg if given, else the median
        of measure_view's agreeing confident estimates on ≤5 span frames, else 60 (see hfov_source/notes; rates
        scale roughly with the FOV used). Positive yaw = turning right, positive pitch = tilting
        up. summary has median/mean rates, total turn (deg) and the count of confident pairs;
        samples marks low-confidence pairs (cuts, blur, flat images). Use one span per shot (a
        cut breaks it). Translation (dolly/tracking with fixed aim) also shifts the image, most
        for near objects, so a tracking shot can read as a small yaw: check the frames. Put
        steady turns into rig keyframes as azimuth/pitch changes (rate × duration).
        """

        from PIL import Image

        from bench_builder import spatial_measure

        if video not in self._videos:
            raise VideoAgentToolError(f"unknown video ID: {video}")
        try:
            start, end = float(start_seconds), float(end_seconds)
        except (TypeError, ValueError) as exc:
            raise VideoAgentToolError("span must be numeric") from exc
        _path, duration = self._videos[video]
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration + 0.001):
            raise VideoAgentToolError(f"span must stay within 0–{duration:.3f} seconds")
        end = min(end, duration)
        if not 0.4 <= end - start <= 30:
            raise VideoAgentToolError("span must last 0.4–30 seconds; measure one shot at a time")
        if hfov_deg is not None and (isinstance(hfov_deg, bool) or not isinstance(hfov_deg, (int, float))
                                     or not 10 <= hfov_deg <= 150):
            raise VideoAgentToolError("hfov_deg must be a number from 10 through 150 or null")
        notes: list[str] = []
        if hfov_deg is not None:
            hfov, source = float(hfov_deg), "caller"
        else:
            # Up to five evenly spaced frames; only medium/high-confidence FOV readings count.
            probes, probe_times = self._gray_span(video, start, end, min(6.0, 5 / (end - start)), 640)
            readings = []
            for probe, probe_time in zip(probes[:5], probe_times[:5]):
                view = spatial_measure.estimate_view(Image.fromarray(probe))
                if view["hfov_deg"] is not None and view["confidence"] != "low":
                    readings.append((view["hfov_deg"], probe_time))
            values = sorted(value for value, _time in readings)
            # One reading can be a chance pair of VPs; use the FOV only when two readings agree.
            agreeing = [v for v in values if sum(abs(v - other) <= 10 for other in values) >= 2]
            if agreeing:
                hfov = agreeing[len(agreeing) // 2]
                source = (f"estimate_view: median of {len(agreeing)} agreeing reading(s) from frames at "
                          + ", ".join(f"{t:.2f}" for _value, t in readings) + " s")
            else:
                hfov, source = 60.0, "default"
                notes.append("no two frames gave agreeing FOV readings"
                             + (f" (readings {', '.join(f'{v:.0f}' for v in values)} deg)" if values else "")
                             + "; assumed hfov 60. Rates scale roughly with FOV: pass hfov_deg when you know it.")
        frames, times = self._gray_span(video, start, end, 6, 384)
        if len(frames) < 2:
            raise VideoAgentToolError("the span decoded to fewer than two frames")
        rates = spatial_measure.camera_rates(frames, times, hfov)
        summary = rates["summary"]
        if summary["confident_pairs"] < max(2, summary["pairs"] // 2):
            notes.append("most frame pairs correlate weakly (cut, blur, darkness or a flat image): "
                         "treat rates as unreliable")
        samples = [[s["t0"], s["yaw_deg_per_s"], s["pitch_deg_per_s"], s["confident"]] for s in rates["samples"]]
        return {"video": video, "start_seconds": round(start, 3), "end_seconds": round(end, 3),
                "sample_fps": 6, "hfov_deg": round(hfov, 1), "hfov_source": source,
                "summary": summary, "samples_columns": ["t", "yaw_deg_per_s", "pitch_deg_per_s", "confident"],
                "samples": samples, "notes": notes}


def builder_video_mcp_servers(public: Path, samples: Path) -> list[dict[str, Any]]:
    """Bind the shared sampler to the Builder's materialized reference clip."""

    if not (public / "source_clip.mp4").is_file():
        return []
    return [{
        "name": "video_reference",
        "command": sys.executable,
        "args": [
            str(Path(__file__).resolve()),
            "--input-dir", str(public.resolve()),
            "--overview-dir", str(public.resolve()),
            "--samples-dir", str(samples.resolve()),
        ],
        "env": [],
    }]


def create_video_agent_mcp_server(service: VideoAgentToolService, analysis_dir: Path | None = None) -> Any:
    """Register sampling tools, plus the formal VA source-inventory workflow.

    Builder bindings omit analysis_dir and retain the two source sampling tools.
    """

    from mcp.server import MCPServer

    from bench_builder.mcp_annotations import LOCAL_WRITE, READ_ONLY
    server = MCPServer("video-agent")
    server.tool(name="get_video_metadata", annotations=LOCAL_WRITE)(service.get_video_metadata)
    server.tool(name="sample_frames", annotations=LOCAL_WRITE)(service.sample_frames)
    if analysis_dir is not None:
        # This entry point also runs directly by file path in an isolated session.
        if __package__:
            from .video_agent_inventory import VideoInventoryService
        else:
            from video_agent_inventory import VideoInventoryService
        inventory = VideoInventoryService(service, analysis_dir)
        server.tool(name="get_inventory_status", annotations=READ_ONLY)(inventory.get_inventory_status)
        server.tool(name="inspect_checkpoint", annotations=READ_ONLY)(inventory.inspect_checkpoint)
        server.tool(name="detect_objects", annotations=LOCAL_WRITE)(inventory.detect_objects)
        server.tool(name="measure_view", annotations=LOCAL_WRITE)(service.measure_view)
        server.tool(name="measure_camera_motion", annotations=READ_ONLY)(service.measure_camera_motion)
        server.tool(name="measure_room", annotations=LOCAL_WRITE)(service.measure_room)
        service.analysis_dir = Path(analysis_dir)
        server.tool(name="scan_walkthrough", annotations=LOCAL_WRITE)(service.scan_walkthrough)
        from bench_builder.asset_manifest import asset_manifest_pinned

        if asset_manifest_pinned(service.package_dir):  # workflow feature tripo_assets
            server.tool(name="draft_asset_manifest", annotations=LOCAL_WRITE)(inventory.draft_asset_manifest)
        if __package__:
            from .wiki_research import register_wiki_tools
        else:
            from wiki_research import register_wiki_tools
        register_wiki_tools(server, service.package_dir)
    return server


def main(argv: list[str] | None = None) -> None:
    # Harnesses launch this file directly from the analysis workspace. Inventory
    # tools also import bench_builder modules, so expose the repository root.
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser(description="Run the bound Video Agent MCP tools")
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--overview-dir", type=Path, required=True)
    parser.add_argument("--samples-dir", type=Path, required=True)
    parser.add_argument("--analysis-dir", type=Path)
    args = parser.parse_args(argv)
    service = VideoAgentToolService(args.input_dir, args.overview_dir, args.samples_dir)
    create_video_agent_mcp_server(service, args.analysis_dir).run(transport="stdio")


if __name__ == "__main__":
    main()
