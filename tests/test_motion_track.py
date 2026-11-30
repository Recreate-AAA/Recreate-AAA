"""motion_track on synthetic videos with known motion, and compare_motion on hand-made tracks."""

from __future__ import annotations

import subprocess

import numpy as np
import pytest
from PIL import Image

from bench_builder import motion_track as mt

WIDTH, HEIGHT, RATE = 320, 180, 30
PAN, ZOOM, PAN_AFTER_CUT = 0.25, 0.3, 0.3   # frame-widths/s, 1/s, frame-widths/s
STILL_END, PAN_END, ZOOM_END, CUT, END = 2.0, 5.0, 8.0, 10.0, 13.0


def _texture(seed: int, width: int = 1400, height: int = 500) -> np.ndarray:
    """Smooth multi-scale noise: texture at every block scale, no grid a correlation could lock onto."""
    rng = np.random.default_rng(seed)
    total = np.zeros((height, width), dtype=np.float32)
    for scale in (6, 12, 24, 48, 96):
        noise = rng.random((height // scale + 2, width // scale + 2)).astype(np.float32)
        total += np.asarray(Image.fromarray(noise).resize((width, height), Image.BICUBIC)) * scale ** 0.5
    total = (total - total.min()) / (total.max() - total.min())
    return (total * 255).astype(np.uint8)


def _view(texture: np.ndarray, x: float, y: float = 250.0, zoom: float = 1.0) -> np.ndarray:
    xs = np.round(x + (np.arange(WIDTH) - WIDTH / 2) / zoom).astype(int)
    ys = np.round(y + (np.arange(HEIGHT) - HEIGHT / 2) / zoom).astype(int)
    return texture[np.ix_(ys, xs)]


def _write(path, frames) -> None:
    try:
        ffmpeg = mt._ffmpeg()
    except RuntimeError:
        pytest.skip("ffmpeg is not available")
    process = subprocess.Popen(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{WIDTH}x{HEIGHT}",
         "-r", str(RATE), "-i", "-", "-c:v", "mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p", str(path)],
        stdin=subprocess.PIPE)
    process.stdin.write(b"".join(np.ascontiguousarray(frame).tobytes() for frame in frames))
    process.stdin.close()
    if process.wait() != 0:
        pytest.skip("ffmpeg could not encode the synthetic clip")


def _story(direction: float = 1.0) -> list[np.ndarray]:
    """Still, pan (right when direction is +1), zoom in, still, hard cut to another texture panning left."""
    first, second = _texture(1), _texture(2)
    frames = []
    for index in range(int(END * RATE)):
        t = index / RATE
        panned = direction * PAN * WIDTH * (min(t, PAN_END) - STILL_END) if t > STILL_END else 0.0
        if t < CUT:
            zoom = float(np.exp(ZOOM * (min(t, ZOOM_END) - PAN_END))) if t > PAN_END else 1.0
            frames.append(_view(first, 600 + panned, zoom=zoom))
        else:  # the camera turns left: the view moves left over the texture
            frames.append(_view(second, 900 - PAN_AFTER_CUT * WIDTH * (t - CUT)))
    return frames


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("motion")
    _write(folder / "reference.mp4", _story())
    _write(folder / "mirrored.mp4", _story(direction=-1.0))
    return folder


@pytest.fixture(scope="module")
def track(clips):
    return mt.measure_motion(clips / "reference.mp4")


def _rows(track, start, end):
    return [row for row in track["rows"] if start <= row["t"] <= end]


def _mean(rows, key):
    return float(np.mean([row[key] for row in rows]))


def test_track_shape(track):
    assert track["schema"] == mt.TRACK_SCHEMA == "gamedevbench.motion-track.v1"
    assert track["fps"] == 6.0
    assert track["duration"] == pytest.approx(END, abs=0.2)
    assert len(track["rows"]) == pytest.approx(END * 6, abs=2)
    assert {"t", "pan", "tilt", "expand", "energy", "cut"} <= set(track["rows"][0])
    assert all({"start", "end", "kind", "pan", "expand", "energy"} <= set(s) for s in track["segments"])
    assert all(s["kind"] in mt.KINDS for s in track["segments"])


def test_pan_right_has_positive_sign_and_the_known_rate(track):
    rows = _rows(track, STILL_END + 0.4, PAN_END - 0.4)
    assert _mean(rows, "pan") == pytest.approx(PAN, abs=0.04)   # view moves right = content moves left
    assert _mean(rows, "energy") == pytest.approx(PAN, abs=0.04)
    assert abs(_mean(rows, "tilt")) < 0.02
    assert abs(_mean(rows, "expand")) < 0.05


def test_pan_after_the_cut_is_negative(track):
    rows = _rows(track, CUT + 0.4, END - 0.4)
    assert _mean(rows, "pan") == pytest.approx(-PAN_AFTER_CUT, abs=0.04)


def test_zoom_in_reads_as_expansion(track):
    rows = _rows(track, PAN_END + 0.4, ZOOM_END - 0.4)
    assert _mean(rows, "expand") == pytest.approx(ZOOM, abs=0.08)
    assert abs(_mean(rows, "pan")) < 0.03
    assert abs(_mean(rows, "tilt")) < 0.03


def test_still_stretches(track):
    assert all(row["energy"] < mt.STILL_ENERGY for row in _rows(track, 0.2, STILL_END - 0.3))
    first = track["segments"][0]
    assert first["kind"] == "still"
    assert first["start"] == pytest.approx(0.0, abs=0.01)
    assert first["end"] == pytest.approx(STILL_END, abs=0.35)
    assert any(s["kind"] == "still" and s["start"] >= ZOOM_END - 0.4 and s["end"] <= CUT + 0.2
               for s in track["segments"])


def test_segments_follow_the_story(track):
    kinds = [segment["kind"] for segment in track["segments"]]
    assert kinds == ["still", "turning_right", "forward", "still", "turning_left"]
    turning = track["segments"][1]
    assert turning["start"] == pytest.approx(STILL_END, abs=0.35)
    assert turning["end"] == pytest.approx(PAN_END, abs=0.35)
    assert turning["pan"] > 0.15


def test_hard_cut_is_found_at_its_time(track):
    assert len(track["cuts"]) == 1
    assert track["cuts"][0] == pytest.approx(CUT, abs=0.3)
    flagged = [row["t"] for row in track["rows"] if row["cut"]]
    assert len(flagged) == 1 and flagged[0] == pytest.approx(CUT, abs=0.3)
    assert any(segment["start"] == pytest.approx(CUT, abs=0.3) for segment in track["segments"])


def test_start_and_end_select_a_window(clips):
    part = mt.measure_motion(clips / "reference.mp4", start=2.5, end=4.5)
    assert part["duration"] == pytest.approx(2.0, abs=0.2)
    assert 2.5 <= part["rows"][0]["t"] < 2.7 and part["rows"][-1]["t"] <= 4.5
    assert _mean(part["rows"], "pan") == pytest.approx(PAN, abs=0.04)
    assert part["cuts"] == []


def test_higher_row_rate_gives_more_rows(clips):
    fine = mt.measure_motion(clips / "reference.mp4", end=5.0, fps=10.0)
    assert fine["fps"] == 10.0
    assert len(fine["rows"]) == pytest.approx(50, abs=2)
    assert _mean(_rows(fine, STILL_END + 0.4, PAN_END - 0.4), "pan") == pytest.approx(PAN, abs=0.04)


def test_identical_tracks_score_one(track):
    result = mt.compare_motion(track, track)
    assert result["score"] > 0.95
    assert result["score"] == pytest.approx(1.0)
    assert result["pan_correlation"] == pytest.approx(1.0)
    assert result["energy_ratio"] == pytest.approx(1.0)
    assert result["cut_recall"] == result["cut_precision"] == 1.0
    assert result["still_mismatch_share"] == 0.0
    assert result["worst"] == []
    assert result["best_lag"] == 0.0
    assert isinstance(result["how_to_read"], str) and "score" in result["how_to_read"]


def test_wrong_direction_build_scores_lower_and_says_which_way(track, clips):
    mirrored = mt.measure_motion(clips / "mirrored.mp4")
    result = mt.compare_motion(track, mirrored)
    assert result["score"] < 0.85
    assert result["score"] < mt.compare_motion(track, track)["score"] - 0.15
    assert result["pan_correlation"] < 0.5
    worst = result["worst"][0]
    assert worst["reason"].startswith("reference turns right for")
    assert worst["reason"].endswith("the build turns left")
    assert worst["start"] == pytest.approx(STILL_END, abs=1.0)
    assert worst["end"] == pytest.approx(PAN_END, abs=1.0)
    assert len(result["worst"]) <= mt.MAX_WORST


def test_shifted_build_scores_lower_and_reports_the_lag(track):
    late = mt.compare_motion(track, track, offset=0.5)
    assert late["score"] < 0.9
    assert late["best_lag"] == pytest.approx(0.5)
    assert late["score_at_best_lag"] == pytest.approx(1.0)
    far = mt.compare_motion(track, track, offset=3.0)
    assert far["score"] < late["score"]
    assert far["cut_recall"] == 0.0
    assert any("jumps" in item["reason"] for item in far["worst"])


def test_describe_names_the_motion(track):
    text = mt.describe(track)
    assert "turning right" in text and "turning left" in text and "moving forward" in text
    assert "1 cut at 10.0 s" in text
    assert "camera turns right" in text
    assert len(text.splitlines()) <= 16


def _hud_frames(seconds: float = 4.0) -> list[np.ndarray]:
    """A still scene; the right 64% is a "HUD" whose content scrolls, and a ticker runs in the bottom margin."""
    scene, hud = _view(_texture(3), 600), _texture(4)
    frames = []
    for index in range(int(seconds * RATE)):
        frame = scene.copy()
        moved = 0.3 * WIDTH * index / RATE
        frame[:, int(0.36 * WIDTH):] = _view(hud, 400 + moved)[:, int(0.36 * WIDTH):]
        frame[int(0.92 * HEIGHT):] = _view(hud, 800 - moved)[int(0.92 * HEIGHT):]
        frames.append(frame)
    return frames


def test_masked_hud_box_does_not_count(tmp_path):
    video = tmp_path / "hud.mp4"
    _write(video, _hud_frames())
    plain = mt.measure_motion(video)
    assert _mean(plain["rows"], "pan") == pytest.approx(0.3, abs=0.05)   # unmasked, the scrolling box wins
    assert plain["segments"][0]["kind"] == "turning_right"
    masked = mt.measure_motion(video, masks=[(0.34, 0.0, 1.0, 1.0)])
    assert all(row["confidence"] == 1.0 for row in masked["rows"])       # the blocks left of the box all match
    assert all(row["energy"] < mt.STILL_ENERGY for row in masked["rows"])
    assert abs(_mean(masked["rows"], "pan")) < 0.005
    assert [segment["kind"] for segment in masked["segments"]] == ["still"]


def test_margins_are_ignored_by_default(tmp_path):
    video = tmp_path / "ticker.mp4"
    scene, ticker = _view(_texture(5), 600), _texture(6)
    frames = []
    for index in range(3 * RATE):
        frame = scene.copy()
        moved = 0.4 * WIDTH * index / RATE
        frame[:int(0.1 * HEIGHT)] = _view(ticker, 300 + moved)[:int(0.1 * HEIGHT)]
        frame[:, :int(0.1 * WIDTH)] = _view(ticker, 700 + moved)[:, :int(0.1 * WIDTH)]
        frames.append(frame)
    _write(video, frames)
    result = mt.measure_motion(video)
    assert [segment["kind"] for segment in result["segments"]] == ["still"]
    assert max(row["energy"] for row in result["rows"]) < mt.STILL_ENERGY
    assert result["cuts"] == []


def test_missing_video_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        mt.measure_motion(tmp_path / "nothing.mp4")


# compare_motion on hand-made tracks: no video needed ------------------------------------------

def _made(seconds: int, motion, cuts=(), fps: float = 6.0) -> dict:
    """A track whose rows come from motion(t) -> (pan, expand, energy)."""
    rows = []
    for index in range(int(seconds * fps)):
        t = (index + 0.5) / fps
        pan, expand, energy = motion(t)
        rows.append({"t": round(t, 3), "pan": pan, "tilt": 0.0, "expand": expand, "energy": energy,
                     "cut": any(abs(t - cut) < 0.5 / fps for cut in cuts),
                     "change": 0.0 if energy == 0 else 0.05})
    return {"schema": mt.TRACK_SCHEMA, "fps": fps, "duration": float(seconds), "rows": rows,
            "cuts": list(cuts), "segments": []}


def _drive(t: float) -> tuple[float, float, float]:
    if t < 10:
        return 0.0, 0.0, 0.0            # parked
    if t < 20:
        return 0.2, 0.0, 0.2            # turning right
    if t < 30:
        return 0.0, 0.3, 0.1            # driving forward
    return -0.2, 0.0, 0.2               # turning left


def test_compare_identical_made_tracks():
    reference = _made(40, _drive, cuts=(10.0, 30.0))
    result = mt.compare_motion(reference, reference)
    assert result["schema"] == mt.COMPARE_SCHEMA
    assert result["score"] == pytest.approx(1.0)
    assert result["parts"] == {"pan": 1.0, "expand": 1.0, "energy": 1.0, "still": 1.0, "cuts": 1.0}
    assert result["calibration"] == "default"      # 40 s is too short to measure its own baseline
    assert result["compared_seconds"] == 40


def test_compare_names_each_kind_of_disagreement():
    reference = _made(40, _drive, cuts=(10.0, 30.0))

    def other(t):
        if t < 10:
            return 0.0, 0.0, 0.15       # moving while the reference is parked
        if t < 20:
            return 0.0, 0.0, 0.0        # frozen while the reference turns right
        if t < 30:
            return 0.0, -0.3, 0.1       # backward instead of forward
        return -0.9, 0.0, 0.9           # the same turn, far too fast

    result = mt.compare_motion(reference, _made(40, other, cuts=(10.2, 25.0)))
    reasons = " | ".join(item["reason"] for item in result["worst"])
    assert "reference turns right for 10 s here, the build keeps facing the same way" in reasons
    assert "reference holds still for 10 s here, the build's picture keeps moving" in reasons
    assert "reference moves forward for 10 s here, the build moves backward" in reasons
    assert "both turn left for 10 s here, the build about 4.5x faster than the reference" in reasons
    assert "the reference picture jumps" in reasons and "at 30.0 s" in reasons
    assert "the build's picture jumps" in reasons and "at 25.0 s" in reasons
    assert result["cut_recall"] == 0.5 and result["cut_precision"] == 0.5
    assert result["still_mismatch_share"] == pytest.approx(0.5)
    assert result["score"] < 0.5
    assert result["worst"] == sorted(result["worst"], key=lambda item: -item["severity"])
    assert all(0 <= item["start"] < item["end"] <= 40.5 for item in result["worst"])


def test_compare_uses_the_offset_and_energy_ratio():
    reference = _made(40, _drive)
    build = _made(36, lambda t: tuple(0.5 * value for value in _drive(t + 4)))   # starts 4 s into the story
    aligned = mt.compare_motion(reference, build, offset=4.0)
    assert aligned["window"] == [4.0, 40.0]
    assert aligned["pan_correlation"] == pytest.approx(1.0)
    assert aligned["energy_ratio"] == pytest.approx(0.5)
    assert aligned["parts"]["pan"] == pytest.approx(2 / 3, abs=0.01)
    assert mt.compare_motion(reference, build, offset=0.0)["score"] < aligned["score"]


def test_long_reference_calibrates_on_itself():
    def wander(t):
        return 0.3 * np.sin(t / 3.0) * np.sin(t / 7.3), 0.3 * max(0.0, np.cos(t / 5.1)), 0.1 + 0.1 * np.sin(t) ** 2

    reference = _made(120, wander, cuts=(20.0, 50.0, 95.0))
    same = mt.compare_motion(reference, reference)
    assert same["calibration"] == "reference" and same["score"] == pytest.approx(1.0)
    unrelated = mt.compare_motion(reference, reference, offset=37.0)
    assert 0.35 < unrelated["score"] < 0.65       # an unrelated moment of the same clip sits near 0.5
    steps = [mt.compare_motion(reference, reference, offset=shift)["score"] for shift in (0.0, 0.5, 2.0)]
    assert steps[0] > steps[1] > steps[2] > unrelated["score"] - 0.1


def test_too_little_data_gives_no_score():
    short = _made(3, _drive)
    result = mt.compare_motion(short, short)
    assert result["score"] is None and "too little" in result["reason"]
    apart = mt.compare_motion(_made(40, _drive), _made(40, _drive), offset=100.0)
    assert apart["score"] is None and "reason" in apart
    assert mt.compare_motion({"rows": []}, {"rows": []})["score"] is None
    assert mt.describe({"rows": []}).startswith("Motion track: no frames")


def test_a_jump_instead_of_a_turn_is_said_so():
    reference = _made(40, _drive)
    build = _made(40, lambda t: (0.0, 0.0, 0.0) if 10 <= t < 20 else _drive(t), cuts=(15.0,))
    reasons = [item["reason"] for item in mt.compare_motion(reference, build)["worst"]]
    assert reasons[0] == ("reference turns right for 10 s here, the build does not turn: "
                          "its picture jumps at 15.0 s instead")
