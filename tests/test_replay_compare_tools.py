import json
import hashlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from bench_builder import replay_compare_tools as rc
from bench_builder import replay_fidelity as rf


def _scene(seed, shift=0):
    """A 640x360 frame of random coloured blocks; ``shift`` pans the blocks sideways."""
    rng = np.random.default_rng(seed)
    image = np.zeros((360, 640, 3), np.float32)
    for _ in range(12):
        x0, y0 = int(rng.integers(0, 540)) + shift, int(rng.integers(0, 280))
        image[y0:y0 + int(rng.integers(30, 150)), max(0, x0):max(0, x0 + int(rng.integers(40, 200)))] = rng.random(3)
    return (image * 255).astype(np.uint8)


def _session(root):
    session = root / "run" / "public-inputs" / "recordings" / "imported-clip"
    session.mkdir(parents=True)
    (session / "session_metadata.json").write_text(json.dumps({
        "schema": "gamegym.browser.session.v1",
        "video": {"duration_seconds": 360.0, "frame_count": 10800, "frame_rate": "30"},
        "timing": {"duration_seconds": 360.0, "source_duration_seconds": 360.0, "frame_rate": "30"},
    }))
    events = [
        {"time_ns": 0, "seq": 0, "event": "key_press", "code": "KeyW", "key": "w"},
        {"time_ns": 1_000_000_000, "seq": 1, "event": "key_press", "code": "KeyJ", "key": "j"},
        {"time_ns": 2_000_000_000, "seq": 2, "event": "key_release", "code": "KeyJ", "key": "j"},
        {"time_ns": 9_000_000_000, "seq": 3, "event": "key_release", "code": "KeyW", "key": "w"},
    ]
    (session / "input.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return session


def test_truncated_session_cuts_inputs_and_releases_held_keys(tmp_path):
    session = _session(tmp_path)
    out = rc.truncated_session(session, tmp_path / "cut", 5.0)
    events = [json.loads(line) for line in (out / "input.jsonl").read_text().splitlines()]
    assert [(e["event"], e["code"], e["time_ns"]) for e in events] == [
        ("key_press", "KeyW", 0), ("key_press", "KeyJ", 1_000_000_000),
        ("key_release", "KeyJ", 2_000_000_000), ("key_release", "KeyW", 5_000_000_000),
    ]
    assert [e["seq"] for e in events] == [0, 1, 2, 3]
    metadata = json.loads((out / "session_metadata.json").read_text())
    assert metadata["timing"]["duration_seconds"] == 5.0
    assert metadata["video"]["frame_count"] == 150


@pytest.mark.parametrize("segments", [False, True])
def test_replay_receipt_tracks_served_source_and_assets_after_candidate_changes(tmp_path, monkeypatch, segments):
    session = _session(tmp_path)
    candidate = tmp_path / "candidate"
    (candidate / "assets").mkdir(parents=True)
    (candidate / "index.html").write_bytes(b"original source")
    (candidate / "assets/model.glb").write_bytes(b"original model")
    (candidate / "verification").mkdir()
    (candidate / "verification/old-report.json").write_text("{}")

    def replay(job, _limit):
        served = Path(job["project"])
        assert (served / "index.html").read_bytes() == b"original source"
        assert (served / "assets/model.glb").read_bytes() == b"original model"
        assert not (served / "verification").exists()
        # Builders can edit the candidate while the frozen browser replay runs.
        (candidate / "index.html").write_bytes(b"modified source")
        (candidate / "assets/model.glb").write_bytes(b"modified model")

    service = rc.ReplayCompareService(tmp_path / "run", candidate, runner=replay)
    monkeypatch.setattr(rc, "beat_timeline_for", lambda _: {"beats": [], "checkpoints": [], "notes": []})
    monkeypatch.setattr(service, "_samples", lambda *a: [])
    monkeypatch.setattr(service, "_sheets", lambda *a: [])
    monkeypatch.setattr(service, "_fidelity", lambda *a: {})
    monkeypatch.setattr(rf, "scene_dropouts", lambda *a: {})
    if segments:
        report = service._run_segments(session, candidate, 5, 5, 1)
    else:
        report = service._replay_and_compare(session, candidate, 5, 5, tmp_path / "out",
                                            rc.SimpleNamespace(waited_seconds=0, queued_behind=[]))
    identity = report["candidate_snapshot"]
    receipt = json.loads(Path(identity["receipt"]).read_text())
    files = {row["path"]: row for row in receipt["files"]}
    assert set(files) == {"index.html", "assets/model.glb"}
    assert files["index.html"]["sha256"] == hashlib.sha256(b"original source").hexdigest()
    assert files["assets/model.glb"]["sha256"] == hashlib.sha256(b"original model").hexdigest()
    assert identity["file_count"] == 2
    assert identity["total_bytes"] == len(b"original sourceoriginal model")
    assert (candidate / "verification/old-report.json").read_text() == "{}"
    from bench_builder.agent_toolchain import tree_sha256
    # Same named-bytes digest as the other frozen preview tools.
    frozen = tmp_path / "expected"
    (frozen / "assets").mkdir(parents=True)
    (frozen / "index.html").write_bytes(b"original source")
    (frozen / "assets/model.glb").write_bytes(b"original model")
    assert identity["tree_sha256"] == tree_sha256(frozen)


def test_replay_tool_is_bound_only_for_local_web_runs_with_a_trace(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    run = tmp_path / "run"
    assert rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame") == ("P", ())
    _session(tmp_path)
    prompt, servers = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame")
    assert "mcp__reference_replay__replay_compare" in prompt and "node_modules" in prompt
    assert "mcp__reference_replay__replay_result" in prompt
    assert "mcp__reference_replay__grade_match" in prompt and "LUTPass" in prompt and "OutputPass" in prompt
    assert [server["name"] for server in servers] == ["reference_replay"]
    assert rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="godot") == ("P", ())
    assert rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="dsh", engine="webgame") == ("P", ())


def test_align_videos_reaches_the_tool_server_and_each_replay_job(tmp_path, monkeypatch):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    run = tmp_path / "run"
    _session(tmp_path)
    _, (server,) = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame")
    assert "--align-videos" not in server["args"]
    _, (server,) = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent",
                                             engine="webgame", align_videos=True)
    assert server["args"][-1] == "--align-videos"
    job = rc.ReplayCompareService(run, candidate, align_videos=True)._job(
        candidate, None, tmp_path / "input.jsonl", tmp_path / "out", tmp_path / "scratch")
    assert job["align_videos"] is True
    seen = {}
    monkeypatch.setattr("bench_builder.evaluation.sessions.run_browser",
                        lambda args, **_: seen.update(aligned=args.align_videos))
    job_path = tmp_path / "replay-job.json"
    job_path.write_text(json.dumps(job))
    assert rc._replay_worker(job_path) == 0 and seen == {"aligned": True}


# An aligned replay steps frame by frame and a fixed-step one plays a slow build in slow motion: both may
# take four times the recording. Only a wall-clock replay (GBB_REPLAY_CLOCK=off) keeps the plain limit.
@pytest.mark.parametrize("aligned, clock, limit", [
    (True, "", 10 * rc.ALIGNED_SLOWDOWN + rc.REPLAY_OVERHEAD_SECONDS),
    (False, "", 10 * rc.REPLAY_SLOWDOWN_LIMIT + rc.REPLAY_OVERHEAD_SECONDS),
    (False, "off", 10 + rc.REPLAY_OVERHEAD_SECONDS),
])
def test_aligned_and_fixed_step_replays_get_a_wider_wall_clock_limit(tmp_path, monkeypatch, aligned, clock, limit):
    monkeypatch.setenv("GBB_REPLAY_CLOCK", clock)
    limits = []
    rc.ReplayCompareService(tmp_path, tmp_path, lambda _job, seconds: limits.append(seconds),
                            align_videos=aligned)._replay({}, 10)
    assert limits == [limit]


def test_an_aligned_replay_waits_until_requests_settle_even_on_a_busy_page():
    from bench_builder.evaluation import sessions

    calls = []

    class Page:
        def wait_for_load_state(self, state, timeout):
            calls.append((state, timeout))
            raise TimeoutError("still fetching")

        def wait_for_timeout(self, milliseconds):
            calls.append(("settle", milliseconds))

    sessions.wait_until_loaded(Page(), limit=5, settle=1.5)
    assert calls == [("networkidle", 5000), ("settle", 1500)]


def test_reference_video_follows_the_session_metadata(tmp_path):
    session = _session(tmp_path)
    assert rc.reference_video(session) is None
    metadata = json.loads((session / "session_metadata.json").read_text())
    metadata["video"]["filename"] = "recording.webm"
    (session / "session_metadata.json").write_text(json.dumps(metadata))
    (session / "recording.webm").write_bytes(b"stub")
    assert rc.reference_video(session) == session / "recording.webm"


def test_replay_to_picks_a_recording_and_the_prompt_says_how(tmp_path, monkeypatch):
    run = tmp_path / "run"
    _session(tmp_path)
    second = run / "public-inputs" / "recordings" / "imported-second"
    second.mkdir()
    for name in ("session_metadata.json", "input.jsonl"):
        (second / name).write_text((run / "public-inputs/recordings/imported-clip" / name).read_text())
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    service = rc.ReplayCompareService(run, candidate)
    monkeypatch.setattr(service, "_run", lambda session, *args, **kwargs: {"recording": session.name})
    assert service.replay_to(tmp_path / "out", seconds=5, every_seconds=5)["recording"] == "imported-clip"
    assert service.replay_to(tmp_path / "out", seconds=5, every_seconds=5,
                             recording_id="imported-second")["recording"] == "imported-second"
    prompt, _ = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame")
    assert "This run has 2 public recordings: pass `recording_id`" in prompt


def test_a_replay_longer_than_one_call_is_collected_by_its_id(tmp_path, monkeypatch):
    import threading

    run = tmp_path / "run"
    _session(tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "index.html").write_text("<canvas></canvas>")
    service = rc.ReplayCompareService(run, candidate)
    release = threading.Event()

    def slow_run(session, project_dir, seconds, every, *args, **kwargs):
        release.wait(10)
        if seconds == 6:
            raise rc.ReplayCompareError("replay did not finish within 246 s and was stopped")
        return {"recording": session.name, "replayed_seconds": seconds}

    monkeypatch.setattr(service, "_run", slow_run)
    monkeypatch.setattr(rc, "CALL_WAIT_SECONDS", 0.2)  # a client that gives up long before the replay ends
    running = service.replay_compare(seconds=50, every_seconds=5)
    assert running["status"] == "running" and running["replay_id"] == "replay-1"
    with pytest.raises(rc.ReplayCompareError, match="collect it with replay_result"):
        service.replay_compare(seconds=50, every_seconds=5)
    assert service.replay_result("replay-1")["status"] == "running"
    release.set()
    assert service.replay_result("replay-1") == {"recording": "imported-clip", "replayed_seconds": 50}
    assert service.replay_result()["replayed_seconds"] == 50  # the newest replay by default
    with pytest.raises(rc.ReplayCompareError, match="replay did not finish"):
        service.replay_compare(seconds=6, every_seconds=2)  # its own error once it ends inside the call
    with pytest.raises(rc.ReplayCompareError, match="no replay 'replay-9'"):
        service.replay_result("replay-9")


def test_checkpoint_follows_the_evaluator_mapping(tmp_path):
    _session(tmp_path)
    run = tmp_path / "run"
    (run / "public-inputs" / "checkpoints.json").write_text(json.dumps({
        "checkpoints": [{"id": "clip-start", "description": "first frame"}],
        "recordings": {"imported-clip": "clip-start"},
    }))
    assert rc._checkpoint_for(run, "imported-clip") == {"id": "clip-start", "description": "first frame"}
    assert rc._checkpoint_for(run, "other") is None


def test_isolated_replay_kills_the_whole_process_group_on_timeout(tmp_path):
    import subprocess
    import sys
    import time

    import pytest

    from bench_builder.replay_compare_tools import run_isolated

    pid_file = tmp_path / "child.pid"
    script = ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
              f"open({str(pid_file)!r}, 'w').write(str(p.pid)); time.sleep(60)")
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_isolated([sys.executable, "-c", script], timeout=2)
    assert time.monotonic() - started < 15
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            import os
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("grandchild survived the timeout")


def test_isolated_replay_reports_worker_failures(tmp_path):
    import subprocess
    import sys

    import pytest

    from bench_builder.replay_compare_tools import run_isolated

    with pytest.raises(subprocess.CalledProcessError) as caught:
        run_isolated([sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(3)"], timeout=10)
    assert caught.value.returncode == 3 and "boom" in caught.value.stderr


# grade_match ----------------------------------------------------------------------------------
def _grade_scene(seed, size=(96, 160)):
    """Soft colour blobs on a dark base: varied hues and lightness, like a game frame."""
    import numpy as np

    rng = np.random.default_rng(seed)
    height, width = size
    yy, xx = np.mgrid[0:height, 0:width]
    yy, xx = yy / height, xx / width
    image = np.zeros((height, width, 3)) + rng.uniform(0.02, 0.1, 3)
    for _ in range(14):
        radius = rng.uniform(0.05, 0.3)
        weight = 0.8 * np.exp(-((yy - rng.uniform()) ** 2 + (xx - rng.uniform()) ** 2) / (2 * radius ** 2))
        image = image * (1 - weight[..., None]) + weight[..., None] * rng.uniform(0, 1, 3) ** 1.5
    return np.clip(image, 0, 1)


def _known_grade(rgb, stops=0.8, gamma=1.15, white_balance=(1.12, 1.0, 0.86), saturation=1.25):
    """What a colourist might do: warm white balance, exposure and gamma on luminance, more saturation."""
    import numpy as np

    from bench_builder import grade_match as gm

    weights = np.array([0.2126, 0.7152, 0.0722])
    linear = gm.srgb_to_linear(rgb) * np.array(white_balance)
    y = np.maximum(linear @ weights, 1e-6)
    linear = linear * (0.18 * 2 ** stops * (y / 0.18) ** gamma / y)[..., None]
    y = linear @ weights
    return gm.linear_to_srgb(np.clip(y[..., None] + saturation * (linear - y[..., None]), 0, 1))


def _oklab_error(rgb, want):
    import numpy as np

    from bench_builder import grade_match as gm

    return np.linalg.norm(gm.srgb_to_oklab(rgb) - gm.srgb_to_oklab(want), axis=-1)


def test_grade_fit_recovers_a_known_grade_from_frames_that_never_line_up():
    import math

    import numpy as np

    from bench_builder import grade_match as gm

    def pixels(frames):
        return np.concatenate([np.round(frame * 255).reshape(-1, 3) / 255 for frame in frames])

    build = [_grade_scene(seed) for seed in range(10)]
    # Same kind of content, never the same pixels: mirrored and shifted, then graded.
    reference = [_known_grade(np.roll(_grade_scene(seed)[:, ::-1], 23 * seed + 11, axis=1)) for seed in range(10)]
    build_rgb, reference_rgb = pixels(build), pixels(reference)
    lut = gm.bake_lut(gm.fit_grade(gm.srgb_to_oklab(build_rgb), gm.srgb_to_oklab(reference_rgb)))

    unseen = _grade_scene(99).reshape(-1, 3)
    before = _oklab_error(unseen, _known_grade(unseen))
    after = _oklab_error(gm.apply_lut(unseen, lut), _known_grade(unseen))
    assert after.mean() < 0.02 and after.mean() < 0.15 * before.mean()
    assert np.percentile(after, 95) < 0.04
    greys = np.linspace(0.1, 0.6, 6)[:, None].repeat(3, axis=1)
    assert _oklab_error(gm.apply_lut(greys, lut), _known_grade(greys)).max() < 0.03

    stops, gamma = gm.exposure_and_gamma(build_rgb, reference_rgb)
    graded = pixels([_known_grade(frame) for frame in build])
    true_stops = math.log2(np.median(gm.luminance(graded)) / np.median(gm.luminance(build_rgb)))
    assert abs(stops - true_stops) < 0.1 and abs(gamma - 1.15) < 0.1
    distance_before = gm.distances(gm.srgb_to_oklab(reference_rgb), gm.srgb_to_oklab(build_rgb))
    distance_after = gm.distances(gm.srgb_to_oklab(reference_rgb), gm.srgb_to_oklab(gm.apply_lut(build_rgb, lut)))
    assert distance_after["luminance"] < 0.1 * distance_before["luminance"]
    assert distance_after["colour"] < 0.3 * distance_before["colour"]


def test_identical_statistics_give_an_identity_lut():
    import numpy as np

    from bench_builder import grade_match as gm

    lab = gm.srgb_to_oklab(np.concatenate([_grade_scene(seed).reshape(-1, 3) for seed in range(4)]))
    axis = np.linspace(0, 1, gm.LUT_SIZE)
    lattice = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), axis=-1)
    assert np.abs(gm.bake_lut(gm.fit_grade(lab, lab)) - lattice).max() < 1e-3
    rgb = np.random.default_rng(1).uniform(0, 1, (200, 3))
    assert np.allclose(gm.apply_lut(rgb, lattice), rgb)


def test_far_from_the_builds_colours_only_the_cast_applies():
    import dataclasses

    import numpy as np

    from bench_builder import grade_match as gm

    rng = np.random.default_rng(5)
    # The build only ever shows warm beige walls; the reference shows them paler and cooler.
    walls = rng.uniform(0.15, 0.9, (20000, 1)) * np.array([1.0, 0.82, 0.62])
    build = np.clip(walls + rng.normal(0, 0.01, (20000, 3)), 0, 1)
    paler = rng.uniform(0.15, 0.9, (20000, 1)) * np.array([0.97, 0.93, 0.86])
    reference = np.clip(paler + rng.normal(0, 0.02, (20000, 3)), 0, 1)
    grade = gm.fit_grade(gm.srgb_to_oklab(build), gm.srgb_to_oklab(reference))
    identity = np.tile(np.eye(2), (len(grade.chroma_map), 1, 1))
    gated, affine, cast_only = (gm.bake_lut(dataclasses.replace(grade, **change))
                                for change in ({}, {"gate": None}, {"chroma_map": identity}))
    beige, greys = np.array([[0.5, 0.41, 0.31]]), np.array([0.3, 0.5, 0.7])[:, None].repeat(3, axis=1)

    def chroma(rgb, lut):
        return np.hypot(*gm.srgb_to_oklab(gm.apply_lut(rgb, lut))[:, 1:].T)

    # The walls get the full grade; neutral greys, which the build never showed, get the cooler cast
    # but not the stretch about the walls' warm mean that an affine map would extrapolate onto them.
    assert _oklab_error(gm.apply_lut(beige, gated), gm.apply_lut(beige, affine)).max() < 0.005
    assert _oklab_error(gm.apply_lut(greys, gated), gm.apply_lut(greys, cast_only)).max() < 0.012
    assert (chroma(greys, gated) < chroma(greys, affine) - 0.008).all()


def test_black_boxes_and_hud_margins_stay_out_of_the_fit():
    import numpy as np

    from bench_builder import grade_match as gm

    reference, build = [], []
    for seed in range(8):
        frame = np.round(_known_grade(_grade_scene(seed, (180, 320))) * 255).astype(np.uint8)
        frame[10:60, 8:70] = 0  # privacy boxes
        frame[140:178, 270:316] = 0
        frame[2:24, 250:316] = (255, 0, 255)  # a HUD panel only the reference has
        reference.append(frame)
        own = np.round(_grade_scene(seed, (180, 320)) * 255).astype(np.uint8)
        own[156:178, 4:90] = (0, 255, 255)  # and one only the build has
        build.append(own)
    boxes = gm.privacy_boxes(np.stack(reference))
    assert np.allclose(sorted(boxes), [(8 / 320, 10 / 180, 70 / 320, 60 / 180),
                                       (270 / 320, 140 / 180, 316 / 320, 178 / 180)], atol=0.005)
    assert gm.privacy_boxes(np.stack(build)) == []
    keep = gm.analysis_mask(gm.ANALYSIS_SIZE, boxes, gm.HUD_MARGIN)
    assert not keep[10:60, 8:70].any() and not keep[2:24, 250:316].any() and not keep[156:178, 4:90].any()
    assert keep[90, 160]

    def fitted(mask):
        def lab(frames):
            return np.concatenate([gm.srgb_to_oklab(frame[mask] / 255.0) for frame in frames])
        return gm.bake_lut(gm.fit_grade(lab(build), lab(reference)))

    unseen = _grade_scene(77).reshape(-1, 3)
    masked = _oklab_error(gm.apply_lut(unseen, fitted(keep)), _known_grade(unseen)).mean()
    unmasked = _oklab_error(gm.apply_lut(unseen, fitted(np.ones_like(keep))), _known_grade(unseen)).mean()
    assert masked < 0.02 and masked < 0.25 * unmasked


def test_lut_files_load_the_way_three_js_reads_them(tmp_path):
    import re

    import numpy as np
    from PIL import Image

    from bench_builder import grade_match as gm

    lut = np.random.default_rng(3).uniform(0, 1, (5, 5, 5, 3))
    text = gm.write_cube(tmp_path / "grade.cube", lut, 'a "quoted" title').read_text()
    assert "LUT_3D_SIZE 5" in text and 'TITLE "a quoted title"' in text
    # LUTCubeLoader fills texels in file order, x (red) fastest, then y (green), then z (blue).
    rows = re.findall(r"^([\d.e+-]+) +([\d.e+-]+) +([\d.e+-]+) *$", text, flags=re.M)
    texels = np.array(rows, dtype=float).reshape(5, 5, 5, 3)  # [z, y, x]
    assert np.allclose(texels.transpose(2, 1, 0, 3), lut, atol=1e-6)
    # LUTImageLoader (flip = false) stacks the strip's square tiles into a vertical strip and fills
    # texels from its pixels, x fastest: tile = blue, column = red, row = green.
    strip = np.asarray(Image.open(gm.write_lut_strip(tmp_path / "grade.png", lut)))
    assert strip.shape == (5, 25, 3)
    vertical = np.concatenate([strip[:, tile * 5:(tile + 1) * 5] for tile in range(5)], axis=0)
    assert np.array_equal(vertical.reshape(5, 5, 5, 3).transpose(2, 1, 0, 3), np.round(lut * 255).astype(np.uint8))


def test_default_windows_and_window_validation():
    import pytest

    from bench_builder import grade_match as gm

    assert gm.default_windows(95) == [(0.0, 30.0), (30.0, 60.0), (60.0, 95.0)]
    assert gm.default_windows(80) == [(0.0, 30.0), (30.0, 60.0), (60.0, 80.0)]
    assert gm.sample_times([(0, 5), (5, 9)], 2.0, 9.0) == [(0, 0), (2, 0), (4, 0), (5, 1), (7, 1)]
    with pytest.raises(gm.GradeMatchError):
        gm._normalise_windows([[10, 10.5]], 60)
    with pytest.raises(gm.GradeMatchError):
        gm._normalise_windows([[10]], 60)


def _encode(path, frames, rate, *codec):
    import subprocess

    import imageio_ffmpeg

    height, width = frames[0].shape[:2]
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                    "-s", f"{width}x{height}", "-r", str(rate), "-i", "-", *codec, str(path)],
                   input=b"".join(frame.tobytes() for frame in frames), check=True)


def test_grade_match_tool_reads_a_replay_and_writes_luts(tmp_path):
    import math

    import numpy as np
    from PIL import Image

    from bench_builder import grade_match as gm

    rate, lead, seconds = 10, 1.5, 12

    def content(t):  # a new shot every 2 s, changing at x.5 s so integer-second samples sit mid-shot
        return _grade_scene(int(math.floor((t + 0.5) / 2)), (180, 320))

    session = _session(tmp_path)
    reference = []
    for index in range(seconds * rate):
        frame = np.round(_known_grade(content(index / rate)) * 255).astype(np.uint8)
        frame[8:52, 6:66] = 0  # privacy boxes
        frame[150:176, 280:316] = 0
        reference.append(frame)
    _encode(session / "recording.mp4", reference, rate, "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
            "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-colorspace", "bt709",
            "-color_primaries", "bt709", "-color_trc", "bt709")
    # The replay capture starts 1.5 s before the clip clock (page load) like GameGym's screencast.
    replay = tmp_path / "candidate" / "verification" / "replay-compare" / "20261021T120000"
    replay.mkdir(parents=True)
    clock = [index / rate - lead for index in range(int((seconds + lead) * rate))]
    frames = [np.zeros((180, 320, 3), np.uint8) if t < 0 else np.round(content(t) * 255).astype(np.uint8)
              for t in clock]
    _encode(replay / "recording.webm", frames, rate, "-c:v", "libvpx", "-b:v", "4M", "-pix_fmt", "yuv420p")
    stamps = [{"sequence": index, "time_ns": round(t * 1e9)} for index, t in enumerate(clock)
              if not 8.4 < t < 10.6]  # the capture stalled here
    (replay / "frame_timestamps.jsonl").write_text("".join(json.dumps(item) + "\n" for item in stamps))
    (replay / "report.json").write_text(json.dumps({"recording": session.name, "replayed_seconds": seconds}))
    (tmp_path / "candidate" / "index.html").write_text("<html></html>")

    service = rc.ReplayCompareService(tmp_path / "run", tmp_path / "candidate")
    report = service.grade_match(windows=[[0, 6], [6, 12]], every_seconds=1)

    assert report["video_offset_seconds"] == 1.5
    assert report["replay_dir"] == "verification/replay-compare/20261021T120000"
    assert sorted(item["t"] for item in report["pairs"]["skipped"]) == [9.0, 10.0]
    assert np.allclose(sorted(report["masked"]["black_boxes"]),
                       [(6 / 320, 8 / 180, 66 / 320, 52 / 180), (280 / 320, 150 / 180, 316 / 320, 176 / 180)],
                       atol=0.01)
    assert abs(report["global"]["exposure_stops"] - 0.8) < 0.3
    for window in report["windows"]:
        for key in ("luminance", "colour"):
            assert window["distance_after_window_lut"][key] < 0.5 * window["distance_before"][key]
            assert window["distance_after_global_lut"][key] < 0.5 * window["distance_before"][key]
    output = tmp_path / "candidate" / Path(report["global"]["cube"]).parent
    assert report["global"]["cube"].startswith("verification/grade-match/")
    assert (output / "grade.cube").is_file() and (output / "report.json").is_file()
    assert Image.open(output / "grade-lut.png").size == (17 * 17, 17)
    assert len(list((output / "windows").glob("*.cube"))) == 2
    assert Image.open(output / "preview-01.jpg").size == (4 * gm.PREVIEW_SIZE[0], 2 * gm.PREVIEW_SIZE[1])


def test_frame_metric_ranks_the_same_moment_above_shifted_unrelated_and_blank_frames():
    reference = {float(t): _scene(t) for t in range(0, 361, 10)}
    scorer = rf.FrameSimilarity.calibrated(reference)
    assert scorer.calibration == "reference" and scorer.calibration_pairs == 595
    moment = reference[50.0]
    same = scorer.compare(moment, moment)["score"]
    shifted = scorer.compare(moment, _scene(50, shift=12))["score"]
    unrelated = float(np.median([scorer.compare(moment, reference[t])["score"] for t in (100.0, 200.0, 300.0)]))
    blank = scorer.compare(moment, np.zeros_like(moment))["score"]
    assert same == pytest.approx(1.0, abs=1e-4)
    assert same > shifted > unrelated > blank
    assert 0.35 < unrelated < 0.65  # calibrated: an unrelated moment sits near 0.5
    darker = scorer.compare(moment, (moment * 0.6).astype(np.uint8))  # exposure: edges ignore it, the rest see it
    assert darker["edges"] > 0.99 and darker["structure"] < 0.95 and darker["colour"] < 0.9 and darker["score"] > unrelated


def test_privacy_boxes_and_hud_margins_do_not_influence_the_score():
    box = (slice(250, 330), slice(20, 140))
    reference = {}
    for t in range(0, 361, 10):
        frame = _scene(t)
        frame[box] = 0  # a privacy box burnt into every reference frame
        reference[float(t)] = frame
    scorer = rf.FrameSimilarity.calibrated(reference)
    assert not scorer.valid[102:125, 34:54].any() and not scorer.valid[:17].any() and scorer.valid[72, 128]
    replay = _scene(70, shift=6)
    hidden = replay.copy()
    hidden[box] = 255
    hidden[:20] = 255
    visible = replay.copy()
    visible[150:210, 280:360] = 255
    base = scorer.compare(reference[70.0], replay)["score"]
    assert scorer.compare(reference[70.0], hidden)["score"] == pytest.approx(base, abs=1e-9)
    assert scorer.compare(reference[70.0], visible)["score"] < base


def test_recorded_privacy_boxes_are_read_in_source_pixels_through_the_crop(tmp_path):
    session = tmp_path / "session"
    (session / "nitrogen").mkdir(parents=True)
    render = {"sourceSize": [1280, 720], "crop": {"x": 160, "y": 0, "width": 960, "height": 720},
              "masks": [{"x": 160, "y": 600, "width": 240, "height": 120}, {"x": 0, "y": 0, "width": 100, "height": 90}]}
    (session / "nitrogen" / "import.json").write_text(json.dumps({"render": render}))
    assert rf.recorded_privacy_boxes(session) == [pytest.approx((0.0, 600 / 720, 0.25, 1.0))]
    render["crop"] = None
    (session / "nitrogen" / "import.json").write_text(json.dumps({"render": render}))
    assert rf.recorded_privacy_boxes(session)[1] == pytest.approx((0.0, 0.0, 100 / 1280, 0.125))
    assert rf.recorded_privacy_boxes(tmp_path / "missing") == []
    valid = rf.comparison_mask(boxes=rf.recorded_privacy_boxes(session), margin=0.0)
    assert not valid[-10:, 50].any() and not valid[5, 10] and valid[72, 128] and valid[-10:, 120].all()


def test_short_clips_fall_back_to_default_baselines():
    scorer = rf.FrameSimilarity.calibrated({0.0: _scene(0), 1.0: _scene(1)})
    assert scorer.calibration == "default" and scorer.baselines == rf.DEFAULT_BASELINES
    assert rf.calibration_times(360) == [float(t) for t in range(0, 361, 10)]
    assert rf.calibration_times(60)[:3] == [0.0, 5.0, 10.0] and rf.calibration_times(20)[-1] == 20.0


def test_spearman_averages_ties_and_rejects_constant_series():
    assert rf.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert rf.spearman([1, 2, 3, 4], [0, 0, 1, 1]) == pytest.approx(0.8944, abs=1e-4)
    assert rf.spearman([1, 2, 3], [5, 5, 5]) is None


def test_replay_compare_reports_a_fidelity_curve_per_sample_and_window(tmp_path, monkeypatch):
    session = _session(tmp_path)
    (session / "recording.mp4").write_bytes(b"stub")
    calls = []

    def grab(video, at, size=rf.DECODE_SIZE):
        calls.append(at)
        return _scene(int(at))

    monkeypatch.setattr(rf, "grab", grab)
    samples = []
    for t in range(0, 61, 10):
        ref, cand = tmp_path / f"ref-{t}.jpg", tmp_path / f"cand-{t}.jpg"
        Image.fromarray(_scene(t)).save(ref, quality=90)
        Image.fromarray(_scene(t, shift=8) if t < 30 else _scene(t + 500)).save(cand, quality=90)
        samples.append({"t": t, "reference": ref, "candidate": cand})
    service = rc.ReplayCompareService(tmp_path / "run", tmp_path)
    fidelity = service._fidelity(session, session / "recording.mp4", samples, 60)
    assert fidelity["calibration"] == "reference" and fidelity["samples"] == 7
    assert [w["id"] for w in fidelity["windows"]] == ["fidelity.replay.000-030", "fidelity.replay.030-060"]
    assert [w["samples"] for w in fidelity["windows"]] == [4, 4]  # t = 30 sits on both windows
    assert fidelity["windows"][0]["mean"] > fidelity["windows"][1]["mean"]
    assert samples[0]["fidelity_metric"] > 0.8 > samples[-1]["fidelity_metric"]
    assert set(samples[0]["fidelity_components"]) == {"structure", "edges", "colour"}
    decoded = len(calls)
    assert decoded == 37  # the whole recording's 10 s grid, not just the replayed minute
    service._fidelity(session, session / "recording.mp4", samples, 60)
    assert len(calls) == decoded  # calibration is cached per server process


def test_scene_dropout_windows_ignore_reference_fades_and_preserve_offsets(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from bench_builder import replay_fidelity

    ref, game = tmp_path / "reference.mp4", tmp_path / "candidate.webm"
    ref.touch()
    game.touch()
    inputs = []

    def decode(args, **_kwargs):
        path = args[args.index("-i") + 1]
        inputs.append((path, float(args[args.index("-ss") + 1])))
        values = [80, 0, 0, 80, 0, 80] if path == str(game) else [82, 70, 80, 50, 0, 80]
        return SimpleNamespace(stdout=bytes(x for value in values for x in [value] * 3))

    monkeypatch.setattr(replay_fidelity.subprocess, "run", decode)
    scan = replay_fidelity.scene_dropouts(ref, game, 0.225, 1)
    assert inputs == [(str(game), 0.225), (str(ref), 0.0)]
    assert scan["unexpected_dark_frames"] == 2
    assert scan["windows"] == [[0.04, 0.12]]
    assert scan["frames_checked"] == 6
    inputs.clear()
    late_capture = replay_fidelity.scene_dropouts(ref, game, -0.2, 1)
    assert inputs == [(str(game), 0.0), (str(ref), 0.2)]
    assert late_capture["windows"] == [[0.24, 0.32]]


def test_input_timing_identifies_the_trigger_and_reads_archived_statistics(tmp_path):
    stats = {"max_event_lateness_ns": 350_230_000}
    metadata = tmp_path / "session_metadata.json"
    metadata.write_text(json.dumps({"replay": {"event_statistics": stats}}))
    assert rc._input_timing(tmp_path) == {"max_input_lateness_ms": 350.2}
    stats.update(worst_event_time_ns=3_125_000_000, events_over_33ms=6)
    metadata.write_text(json.dumps({"replay": {"event_statistics": stats}}))
    assert rc._input_timing(tmp_path) == {
        "max_input_lateness_ms": 350.2, "worst_input_time_seconds": 3.125, "inputs_over_33ms": 6,
    }


def test_brief_keeps_headlines_and_points_to_the_full_report(tmp_path):
    receipt = tmp_path / "replay-snapshot.json"
    report = {
        "scorecard": {"values": {"look": 0.5, "play": 0.3}, "weakest": "play", "since_last_replay": {}},
        "recording": "clip", "replayed_seconds": 60,
        "candidate_snapshot": {"tree_sha256": "a" * 64, "receipt": str(receipt)},
        "spatial": {"summary": {"placement_score": 0.2}, "cameras": [{"t": i, "pose": [i] * 6} for i in range(400)],
                    "worst_instances": [{"t": i, "instance_id": f"box-{i}", "status": "missing"} for i in range(40)]},
        "response_check": {"score": 0.7, "pairs": [{"input": "left_x", "gain": [1.0] * 50}] * 30,
                           "worst": ["Left stick: half the source's turn rate."], "how_to_read": "x" * 900},
        "how_to_read": "guide " * 600,
    }
    short = rc.brief(report)
    assert short["scorecard"] == report["scorecard"] and short["recording"] == "clip"
    assert short["spatial"]["summary"] == {"placement_score": 0.2} and "cameras" not in short["spatial"]
    assert len(short["spatial"]["worst_instances"]) == rc.BRIEF_LIST_ITEMS
    assert short["response_check"] == {"score": 0.7, "worst": report["response_check"]["worst"]}
    assert short["report"] == str(tmp_path / "report.json") and short["more"] == ["spatial", "response_check"]
    assert "guide guide" in short["how_to_read"]
    later = rc.brief(report, guide=False)
    assert later["how_to_read"] == rc.BRIEF_NOTE
    assert len(json.dumps(later)) < len(json.dumps(report)) / 10
    assert rc.brief({"status": "running", "replay_id": "replay-1"}) == {"status": "running", "replay_id": "replay-1"}


# look_fit -------------------------------------------------------------------------------------

def test_look_fit_takes_poses_from_the_replay_probe_and_writes_the_fitted_look(tmp_path, monkeypatch):
    from contextlib import nullcontext

    from bench_builder import look_fit as fitter

    session = _session(tmp_path)
    candidate = tmp_path / "candidate"
    replay = candidate / "verification" / "replay-compare" / "20260101T000000"
    replay.mkdir(parents=True)
    (candidate / "index.html").write_text("<canvas></canvas>")
    (candidate / "look.json").write_text('{"post": {"exposure": 1}}')
    (replay / "report.json").write_text(json.dumps({"recording": session.name, "replayed_seconds": 30}))
    service = rc.ReplayCompareService(tmp_path / "run", candidate)
    monkeypatch.setattr(rc, "reference_video", lambda _session: tmp_path / "reference.mp4")
    monkeypatch.setattr(rc, "heavy_job", lambda *_a, **_k: nullcontext())
    with pytest.raises(rc.ReplayCompareError, match="no scene probe log"):
        service.look_fit()

    samples = [{"t": t, "camera": {"position": [t, 1.6, 0], "yaw_deg": 0, "pitch_deg": 0, "hfov_deg": 90}}
               for t in range(0, 41)]
    (replay / rc.PROBE_NAME).write_text(json.dumps({"samples": samples}))
    monkeypatch.setattr(rc, "_frame", lambda _video, at, output: (Image.new("RGB", (64, 36)).save(output), output)[1]
                        if at < 25 else None)
    seen = {}

    def fake_fit(site, shots, output, *, query, margin):
        seen.update(site_served=(site / "index.html").is_file(), shots=shots, query=query, margin=margin)
        (output / fitter.LOOK_FILE).write_text('{"post": {"exposure": 1.4}}')
        (output / "sheet.jpg").write_bytes(b"jpg")
        return {"schema": fitter.SCHEMA, "before": 0.5, "after": 0.1, "sheet": str(output / "sheet.jpg"),
                "look": str(output / fitter.LOOK_FILE)}

    monkeypatch.setattr(fitter, "fit_look", fake_fit)
    report = service.look_fit(query="checkpoint=lift", hud_margin=0.2)
    # Eight moments spread over the 30 replayed seconds; the reference has no frame from 25 s on.
    assert [shot["t"] for shot in seen["shots"]] == [2.75, 6.25, 9.75, 13.25, 16.75, 20.25, 23.75]
    assert seen["shots"][0]["pose"]["position"] == [3.0, 1.6, 0.0] and seen["shots"][0]["reference"].is_file()
    assert seen["site_served"] and seen["query"] == "checkpoint=lift" and seen["margin"] == 0.2
    assert json.loads((candidate / "look.json").read_text()) == {"post": {"exposure": 1.4}}
    output = candidate / report["sheet"].rsplit("/", 1)[0]
    assert json.loads((output / "look-before.json").read_text()) == {"post": {"exposure": 1}}
    assert report["look"] == "look.json" and report["after"] == 0.1 and "replay_compare" in report["next"]
    assert service.look_fit(times=[5.0])["before"] == 0.5 and [shot["t"] for shot in seen["shots"]] == [5.0]


def test_the_builder_can_run_the_rule_probes_itself(tmp_path, monkeypatch):
    from bench_builder import rule_probes as probes

    session = _session(tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    service = rc.ReplayCompareService(tmp_path / "run", candidate)
    monkeypatch.setattr(rc.story_beats, "load_contract", lambda _run: {})
    with pytest.raises(rc.ReplayCompareError, match="no rule probes"):
        service.rule_probes()
    monkeypatch.setattr(rc.story_beats, "load_contract", lambda _run: {"rule_probes": [{"id": "a"}, {"id": "b"}]})
    verdicts = {"a": {"id": "a", "requirement_id": "r1", "verdict": "pass", "reason": "ok"},
                "b": {"id": "b", "requirement_id": "r2", "verdict": "fail", "reason": "health stayed 100"}}
    runs: list[list[str]] = []

    def fake_run(contract, project, out):
        runs.append([probe["id"] for probe in contract["rule_probes"]])
        return [verdicts[probe["id"]] for probe in contract["rule_probes"]]

    monkeypatch.setattr(probes, "run_probes", fake_run)
    report = service.rule_probes()
    assert report["counts"]["pass"] == 1 and report["counts"]["fail"] == 1 and report["total"] == 2
    assert [probe["id"] for probe in report["probes"]] == ["b", "a"]  # failed first
    assert report["output"].startswith("verification/rule-probes/") and session.is_dir()
    assert runs == [["a"], ["b"]] and report["remaining"] == []
    # Verdicts are kept per build version: the next call runs only what this build has no result for.
    (candidate / "index.html").write_text("<canvas></canvas>", encoding="utf-8")
    first = service.rule_probes()
    assert first["build_version"] and first["this_build"] == {"probes": 2, "run": 2, "passed": 1}
    runs.clear()
    again = service.rule_probes()
    assert runs == [] and again["total"] == 0 and again["this_build"]["passed"] == 1
    assert service.rule_probes(probe_ids=["b"])["total"] == 1 and runs == [["b"]]
    with pytest.raises(rc.ReplayCompareError, match="no such rule probe"):
        service.rule_probes(probe_ids=["z"])
    (candidate / "index.html").write_text("<canvas id=changed></canvas>", encoding="utf-8")
    runs.clear()
    assert service.rule_probes()["this_build"]["run"] == 2 and runs == [["a"], ["b"]]   # a new build runs all again
    assert "rule_probes" in rc._completion_instructions(True) and "rule_probes" not in rc._completion_instructions(False)
