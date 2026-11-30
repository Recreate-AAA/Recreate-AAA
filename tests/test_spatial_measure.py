from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess

import numpy as np
import pytest
from PIL import Image, ImageDraw

from bench_builder import spatial_measure as sm


# Synthetic scenes ---------------------------------------------------------------------------

def _project(points, *, hfov, pitch, yaw, roll, size, camera_height=1.6):
    """Pinhole projection, three.js frame: +Y up, the camera looks down -Z, positive yaw turns right."""
    width, height = size
    focal = (width / 2) / math.tan(math.radians(hfov) / 2)
    relative = np.asarray(points, float) - np.array([0, camera_height, 0])
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))
    turned = relative @ np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]).T
    camera = turned @ np.array([[1, 0, 0], [0, cp, sp], [0, -sp, cp]]).T
    x, y, z = camera[:, 0], camera[:, 1], -camera[:, 2]
    u, v = focal * x / z, focal * y / z
    # Camera roll (counter-clockwise from behind) turns the image content clockwise.
    cr, sr = math.cos(math.radians(-roll)), math.sin(math.radians(-roll))
    u, v = cr * u - sr * v, sr * u + cr * v
    return np.stack([width / 2 + u, height / 2 - v], 1), z


def _scene(*, hfov=60.0, pitch=-8.0, yaw=-30.0, roll=0.0, size=(960, 540)):
    """A floor grid and four box frames: VPs along X, Z and vertical. Returns image and true horizon_y."""
    image = Image.new("RGB", size, (150, 170, 190))
    draw = ImageDraw.Draw(image)
    segments = []
    for i in range(-10, 11):
        segments.append(((i * 4, 0, -2), (i * 4, 0, -120)))
        segments.append(((-40, 0, -54 - i * 5), (40, 0, -54 - i * 5)))
    for bx, bz in ((-12, -30), (10, -25), (-6, -60), (14, -50)):
        for dx in (0, 4):
            for dz in (0, -4):
                segments.append(((bx + dx, 0, bz + dz), (bx + dx, 8, bz + dz)))
        for y in (0, 4, 8):
            segments += [((bx, y, bz), (bx + 4, y, bz)), ((bx, y, bz - 4), (bx + 4, y, bz - 4)),
                         ((bx, y, bz), (bx, y, bz - 4)), ((bx + 4, y, bz), (bx + 4, y, bz - 4))]
    options = dict(hfov=hfov, pitch=pitch, yaw=yaw, roll=roll, size=size)
    for a, b in segments:
        a, b = np.array(a, float), np.array(b, float)
        _points, depth = _project([a, b], **options)
        if (depth < 0.5).all():
            continue
        if (depth < 0.5).any():  # clip at a near plane
            t = (0.5 - depth[0]) / (depth[1] - depth[0])
            cut = a + t * (b - a)
            a, b = (cut, b) if depth[0] < 0.5 else (a, cut)
        points, _depth = _project([a, b], **options)
        draw.line([tuple(points[0]), tuple(points[1])], fill=(20, 20, 20), width=2)
    vfov = sm.vfov_from_hfov(hfov, *size)
    horizon = 0.5 + math.tan(math.radians(pitch)) / (2 * math.tan(math.radians(vfov) / 2))
    return image, horizon


def _road(size=(800, 450), vanishing=(0.56, 0.42)):
    """Ground-level road: lane lines converge to one known VP; sky above a level horizon."""
    width, height = size
    vx, vy = vanishing[0] * width, vanishing[1] * height
    image = Image.new("RGB", size, (170, 190, 210))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, vy, width, height), fill=(70, 70, 75))
    for bottom in (-0.6, -0.1, 0.3, 0.7, 1.1, 1.6):
        start = (bottom * width, height)
        # Draw from the bottom edge to 15% short of the VP so lines do not merge into a blob.
        end = (start[0] + 0.85 * (vx - start[0]), start[1] + 0.85 * (vy - start[1]))
        draw.line([start, end], fill=(235, 235, 235), width=3)
    return image


# Grid --------------------------------------------------------------------------------------

def test_grid_overlay_keeps_size_and_draws_labels():
    image = Image.new("RGB", (640, 360), (40, 40, 40))
    grid = sm.grid_overlay(image)
    assert grid.size == image.size and grid.mode == "RGB"
    array = np.asarray(grid).astype(int)
    # The centre lines (0.5) are drawn in the major colour, the 0.1 lines in white.
    assert array[100, 320, 0] > 150 and array[100, 320, 2] < 150
    assert array[200, 64].min() > 60
    assert (array != 40).any(axis=2).mean() < 0.25


# Segments and vanishing points ---------------------------------------------------------------

def test_line_segments_find_long_straight_edges():
    image = Image.new("L", (400, 300), 30)
    draw = ImageDraw.Draw(image)
    draw.line([(20, 50), (380, 50)], fill=220, width=3)
    draw.line([(100, 90), (300, 290)], fill=220, width=3)
    segments = sm.line_segments(image)
    angles = sorted(round(math.degrees(math.atan2(abs(s[3] - s[1]), abs(s[2] - s[0])))) for s in segments)
    lengths = [math.hypot(s[2] - s[0], s[3] - s[1]) for s in segments]
    assert any(abs(a) <= 1 for a in angles)
    assert any(abs(a - 45) <= 2 for a in angles)
    assert max(lengths) > 330 and sorted(lengths)[-2] > 260


def test_road_vanishing_point_and_horizon():
    image = _road()
    view = sm.estimate_view(image)
    finite = [vp for vp in view["vanishing_points"] if not vp["at_infinity"]]
    assert finite, view
    best = max(finite, key=lambda vp: vp["inliers"])
    assert best["x"] == pytest.approx(0.56, abs=0.01)
    assert best["y"] == pytest.approx(0.42, abs=0.01)
    assert view["horizon_y"] == pytest.approx(0.42, abs=0.01)
    # One VP cannot give a focal length: hfov must be reported as unknown, not invented.
    assert view["hfov_deg"] is None and view["pitch_deg"] is None


@pytest.mark.parametrize("camera", [
    dict(hfov=90, pitch=-15, yaw=-40),
    dict(hfov=60, pitch=-8, yaw=-30, roll=5),
    dict(hfov=45, pitch=0, yaw=20),
])
def test_box_scene_recovers_horizon_fov_pitch_and_roll(camera):
    image, horizon = _scene(**camera)
    view = sm.estimate_view(image)
    assert view["horizon_y"] == pytest.approx(horizon, abs=0.015)
    assert view["hfov_deg"] == pytest.approx(camera["hfov"], abs=4)
    assert view["pitch_deg"] == pytest.approx(camera["pitch"], abs=1.5)
    assert view["roll_deg"] == pytest.approx(camera.get("roll", 0), abs=1)
    assert view["confidence"] in ("medium", "high")


def test_random_box_scenes_confidence_is_calibrated():
    """Over random cameras: 'high' is always right, reported values are mostly right, misses say low."""
    rng = np.random.default_rng(7)
    horizon_errors, hfov_errors, reported = [], [], 0
    for index in range(24):
        camera = dict(hfov=float(rng.uniform(40, 95)), pitch=float(rng.uniform(-20, 2)),
                      yaw=float(rng.uniform(-50, 50)), roll=float(rng.uniform(-4, 4)))
        image, horizon = _scene(size=(640, 360) if index % 2 else (960, 540), **camera)
        view = sm.estimate_view(image)
        if view["confidence"] == "high":
            assert view["horizon_y"] == pytest.approx(horizon, abs=0.02), camera
            # Focal length within 10 % (about 4 deg at 60 deg hfov, 5 deg at 90).
            focal_ratio = math.tan(math.radians(camera["hfov"]) / 2) / math.tan(math.radians(view["hfov_deg"]) / 2)
            assert focal_ratio == pytest.approx(1, abs=0.1), camera
        if view["confidence"] != "low" and view["horizon_y"] is not None:
            horizon_errors.append(abs(view["horizon_y"] - horizon))
        if view["hfov_deg"] is not None:
            reported += 1
            hfov_errors.append(abs(view["hfov_deg"] - camera["hfov"]))
    assert len(horizon_errors) >= 10 and float(np.median(horizon_errors)) < 0.01
    assert reported >= 6 and float(np.median(hfov_errors)) < 2.5


def test_focal_from_orthogonal_vps_matches_projection_and_rejects_implausible_pairs():
    width, height, hfov = 1000, 600, 70.0
    focal = (width / 2) / math.tan(math.radians(hfov) / 2)
    principal = (width / 2, height / 2)
    # Two orthogonal horizontal directions at yaw 35 degrees, camera level.
    v1 = (principal[0] + focal * math.tan(math.radians(35)), principal[1])
    v2 = (principal[0] - focal / math.tan(math.radians(35)), principal[1])
    assert sm.focal_from_orthogonal_vps(v1, v2, principal) == pytest.approx(focal, rel=1e-6)
    assert sm.hfov_from_focal(focal, width) == pytest.approx(hfov)
    assert sm.focal_from_orthogonal_vps((600, 300), (700, 300), principal) is None


def test_blank_image_reports_nothing_rather_than_guessing():
    view = sm.estimate_view(Image.new("RGB", (320, 180), (90, 90, 90)))
    assert view["horizon_y"] is None and view["hfov_deg"] is None and view["roll_deg"] is None
    assert view["vanishing_points"] == [] and view["confidence"] == "low"


def test_pitch_from_horizon_sign():
    assert sm.pitch_from_horizon(0.3, 60, 16, 9) < 0  # horizon above centre: looking down
    assert sm.pitch_from_horizon(0.5, 60, 16, 9) == pytest.approx(0)
    assert sm.pitch_from_horizon(0.7, 60, 16, 9) > 0


# Camera rates ------------------------------------------------------------------------------

def test_camera_rates_sign_and_scale():
    rng = np.random.default_rng(3)
    texture = Image.fromarray((rng.random((400, 900)) * 255).astype(np.uint8)).resize((1800, 800))
    texture = np.asarray(texture, dtype=np.float32)
    width, height, hfov = 384, 216, 60.0
    focal = (width / 2) / math.tan(math.radians(hfov) / 2)
    step = 6  # pixels per frame: content moves left = the camera turns right
    frames = [texture[200:200 + height, 300 + i * step:300 + i * step + width] for i in range(7)]
    times = [i / 6 for i in range(7)]
    rates = sm.camera_rates(frames, times, hfov)
    expected = math.degrees(math.atan(step / focal)) * 6
    assert rates["summary"]["confident_pairs"] == 6
    assert rates["summary"]["yaw_deg_per_s_median"] == pytest.approx(expected, rel=0.05)
    assert abs(rates["summary"]["pitch_deg_per_s_median"]) < 0.5
    # Content moving down = the camera tilts up.
    frames = [texture[300 - i * step:300 - i * step + height, 400:400 + width] for i in range(4)]
    rates = sm.camera_rates(frames, [i / 6 for i in range(4)], hfov)
    assert rates["summary"]["pitch_deg_per_s_median"] == pytest.approx(expected, rel=0.05)


# Tool wrappers -------------------------------------------------------------------------------

def _scene_video(path: Path) -> Path:
    """A 3 s MP4 of the box scene panning left at 10 deg/s (60 deg hfov)."""
    import imageio_ffmpeg

    path.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = path.parent / "scene-frames"
    frames_dir.mkdir()
    for index in range(30):
        image, _horizon = _scene(yaw=-25 - index, size=(640, 360))
        image.save(frames_dir / f"{index:04d}.png")
    completed = subprocess.run(
        (imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-framerate", "10",
         "-i", str(frames_dir / "%04d.png"), "-pix_fmt", "yuv420p", "-y", str(path)),
        capture_output=True, timeout=180, check=False)
    if completed.returncode or not path.is_file():
        pytest.skip("the bundled FFmpeg build could not encode a synthetic MP4")
    for frame in frames_dir.iterdir():
        frame.unlink()
    frames_dir.rmdir()
    return path


@pytest.fixture
def scene_service(tmp_path):
    from bench_builder.video_agent_tools import VideoAgentToolService

    package = tmp_path / "package"
    _scene_video(package / "input" / "scene.mp4")
    return VideoAgentToolService(package / "input", package / "overview", package / "samples")


def test_measure_view_without_cv_runtime_still_measures_geometry(scene_service, tmp_path, monkeypatch):
    from bench_builder import video_agent_inventory as inventory

    monkeypatch.setattr(inventory, "cv_runtime", lambda: (tmp_path / "missing-python", tmp_path / "missing-model"))
    result = scene_service.measure_view("scene", [1.0, 2.0],
                                        boxes=[{"id": "box", "bbox_xyxy": [100, 100, 200, 200]}])
    assert result["depth"]["status"] == "unavailable"
    assert "CV runtime missing" in result["depth"]["reason"]
    assert len(result["frames"]) == 2
    for frame in result["frames"]:
        grid = scene_service.package_dir / frame["grid_path"]
        assert grid.is_file() and frame["grid_path"].endswith("-grid.png")
        with Image.open(grid) as opened:
            assert list(opened.size) == frame["image_size"] == [640, 360]
        assert frame["boxes"][0]["box_normalised"] == [0.1562, 0.2778, 0.3125, 0.5556]
        view = frame["view"]
        assert view["horizon_y"] == pytest.approx(0.2836, abs=0.03)
        assert view["hfov_deg"] is None or view["hfov_deg"] == pytest.approx(60, abs=8)


def test_measure_view_rejects_bad_requests(scene_service):
    from bench_builder.video_agent_tools import VideoAgentToolError

    with pytest.raises(VideoAgentToolError, match="timestamps"):
        scene_service.measure_view("scene", [])
    with pytest.raises(VideoAgentToolError, match="within"):
        scene_service.measure_view("scene", [99.0])
    with pytest.raises(VideoAgentToolError, match="boxes"):
        scene_service.measure_view("scene", [1.0], boxes=[{"id": "x", "bbox_xyxy": [5, 5, 1, 1]}])


def test_measure_camera_motion_reads_a_known_pan(scene_service):
    given = scene_service.measure_camera_motion("scene", 0.2, 2.8, hfov_deg=60)
    assert given["hfov_source"] == "caller"
    summary = given["summary"]
    assert summary["confident_pairs"] >= summary["pairs"] - 1
    # Rotation about the camera, not about the viewpoint, also translates near geometry; allow 25 %.
    assert summary["yaw_deg_per_s_median"] == pytest.approx(-10, rel=0.25)
    assert abs(summary["pitch_deg_per_s_median"]) < 2
    estimated = scene_service.measure_camera_motion("scene", 0.2, 2.8)
    assert estimated["hfov_source"] == "default" or estimated["hfov_deg"] == pytest.approx(60, abs=8)


# CV environment integration ------------------------------------------------------------------

CV_PYTHON = Path(__file__).resolve().parents[1] / "runs/cv-runtime/bin/python"


@pytest.mark.skipif(not CV_PYTHON.is_file(), reason="CV runtime (runs/cv-runtime) is not installed")
def test_cv_spatial_writes_depth_png_and_box_stats(tmp_path):
    import os

    frame = tmp_path / "frame.png"
    _road(size=(320, 180)).save(frame)
    items = [{"frame_path": str(frame), "boxes": [{"id": "road", "bbox_xyxy": [100, 140, 220, 180]},
                                                  {"id": "sky", "bbox_xyxy": [0, 0, 320, 40]}]}]
    (tmp_path / "frames.json").write_text(json.dumps(items), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "bench_builder/cv_spatial.py"
    completed = subprocess.run(
        [str(CV_PYTHON), str(script), str(tmp_path / "frames.json"), "--output", str(tmp_path / "out")],
        capture_output=True, text=True, timeout=300, env={**os.environ, "HF_HUB_OFFLINE": "1"})
    if completed.returncode and ("offline" in completed.stderr.lower() or "cache" in completed.stderr.lower()):
        pytest.skip("depth model is not in the local Hugging Face cache")
    assert completed.returncode == 0, completed.stderr[-2000:]
    record = json.loads((tmp_path / "out/depth.jsonl").read_text(encoding="utf-8").splitlines()[0])
    with Image.open(record["depth_path"]) as depth:
        assert depth.size == (320, 180) and depth.mode == "L"
    boxes = {box["id"]: box for box in record["boxes"]}
    assert boxes["road"]["median_nearness"] > boxes["sky"]["median_nearness"]
    assert len(record["grid_rows_top_to_bottom"]) == 4
    assert all(len(row) == 6 for row in record["grid_rows_top_to_bottom"])
