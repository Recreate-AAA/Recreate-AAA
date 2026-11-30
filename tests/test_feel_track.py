"""The feel track: the recorded hands beside what the source's picture did."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from bench_builder import feel_track


def _sticks(seconds: int, look, move=lambda t: (0.0, 0.0)):
    times = np.arange(0, seconds, 1 / 30)
    return times, np.array([move(t) for t in times]), np.array([(look(t), 0.0) for t in times])


def _motion(seconds: int, pan, energy=lambda t: 0.05):
    return {"rows": [{"t": round(i / 6 + 1 / 12, 3), "pan": pan(i / 6 + 1 / 12), "energy": energy(i / 6 + 1 / 12),
                      "confidence": 0.9} for i in range(seconds * 6)]}


def test_the_look_response_is_recovered_from_the_stick_and_the_picture():
    # The stick steps through three deflections; the source turns 20, 40 and 120 deg/s for them, 0.1 s late.
    level = lambda t: (0.3, 0.6, 0.9)[int(t // 4) % 3] * (1 if int(t // 12) % 2 == 0 else -1)   # noqa: E731
    rate = lambda x: math.copysign({0.3: 20.0, 0.6: 40.0, 0.9: 120.0}[abs(x)], x)   # noqa: E731
    times, left, right = _sticks(72, level)
    motion = _motion(72, lambda t: rate(level(max(0.0, t - 0.1))) / 80.0)
    look = feel_track.look_response(times, left, right, motion, 80.0)
    by = {row["from"]: row["deg_per_s"] for row in look["curve"]}
    assert by[0.2] == pytest.approx(20, abs=2) and by[0.5] == pytest.approx(40, abs=3)
    assert by[0.75] == pytest.approx(120, abs=6) and look["full_deg_per_s"] == by[0.75]
    # Rows are a sixth of a second wide, so the lag is good to about a tenth of a second.
    assert look["lag_s"] == pytest.approx(0.1, abs=0.11) and look["correlation"] > 0.9
    assert look["reliable"] and "Look response" in feel_track.describe({"look": look})
    # A picture that turns on its own (steering, an orbit camera) leaves the stick explaining little:
    # the curve is kept but marked untrusted, and nothing is held against it.
    rng = np.random.default_rng(5)
    drift = _motion(72, lambda t: rate(level(max(0.0, t - 0.1))) / 80.0 + float(rng.normal(0, 3.0)))
    weak = feel_track.look_response(times, left, right, drift, 80.0)
    assert weak["correlation"] < 0.6 and not weak["reliable"]
    assert "No look response" in feel_track.describe({"look": weak})
    probe = {"status": "measured", "feel": {"stick_turn_deg_per_s": 400.0}}
    assert "look_against_source" not in feel_track.look_against_source(probe, {"look": weak})
    # Without any turning there is nothing to fit.
    assert feel_track.look_response(*_sticks(30, lambda t: 0.0), _motion(30, lambda t: 0.0), 80.0) is None


def test_stick_time_becomes_a_path_and_only_counts_while_the_picture_moves():
    # Ten seconds forward, then a 90 degree right turn over two seconds, then ten seconds forward again;
    # the last five of those are pushed against a wall (the picture stands still).
    move = lambda t: (0.0, -1.0) if t < 10 or 12 <= t < 22 else (0.0, 0.0)   # noqa: E731
    look = lambda t: 0.9 if 10 <= t < 12 else 0.0   # noqa: E731
    times, left, right = _sticks(24, look, move)
    motion = _motion(24, lambda t: 45.0 / 80.0 if 10 <= t < 12 else 0.0, lambda t: 0.0 if 17 <= t < 22 else 0.05)
    seconds = feel_track.travel_seconds(times, left, right, motion, 80.0, 0.0)
    feel = {"seconds": seconds}
    assert sum(math.hypot(row[1], row[2]) for row in seconds) == pytest.approx(15, abs=0.6)
    end = feel_track.path(feel, 2.0, 0, 24)[-1]
    assert end["yaw_deg"] == pytest.approx(90, abs=4)
    assert end["z_m"] == pytest.approx(-20, abs=1.5) and end["x_m"] == pytest.approx(10, abs=1.5)


def _place(name, start, end, length):
    return {"id": name, "time_spans": [[start, end]],
            "route": [{"t": start, "x_m": 0, "z_m": 0, "yaw_deg": 0}, {"t": end, "x_m": 0, "z_m": -length, "yaw_deg": 0}]}


def test_a_route_the_hands_cannot_have_walked_is_disputed_and_not_held_against_the_build(tmp_path):
    from bench_builder.spatial_compare import compare_run, space_gate, spatial_feedback

    # The stick is pushed fully for all 120 s. Hall and yard are drawn at 3 m/s, the garage at 0.5 m/s.
    feel = {"seconds": [[t, 1.0, 0.0, 0.0] for t in range(120)]}
    design = {"places": [_place("garage", 0, 40, 20), _place("hall", 40, 80, 120), _place("yard", 80, 120, 130)]}
    budget = {row["place"]: row for row in feel_track.route_budget(design, feel)}
    assert budget["garage"]["implied_mps"] == 0.5 and budget["hall"]["implied_mps"] == 3.0
    disputed = feel_track.disputed_routes(design, feel)
    assert set(disputed) == {"garage"} and "leaves out most of the walking" in disputed["garage"]
    hints = feel_track.route_hints(design, feel)
    assert hints["garage"][-1]["z_m"] == pytest.approx(-120, abs=4)   # 40 s at the typical 3 m/s
    assert feel_track.disputed_routes({"places": design["places"][:1]}, feel) == {}   # nothing to compare with
    assert feel_track.disputed_routes(design, None) == {}

    # A build that walks the garage at 3 m/s leaves its drawn route; with the feel track that is a dispute.
    log = tmp_path / "probe.json"
    log.write_text(json.dumps({"schema": "gamedevbench.scene-probe-log.v1", "samples": [
        {"t": t, "camera": {"place": {"id": "garage", "x_m": 0, "z_m": -3.0 * t, "yaw_deg": 0}}} for t in range(0, 40, 2)]}))
    plain = compare_run(design, log)
    assert plain["routes"][0]["status"] == "off" and space_gate(plain, None)["status"] == "fail"
    fair = compare_run(design, log, feel=feel)
    assert fair["routes"][0]["status"] == "disputed" and fair["summary"]["routes"]["disputed"] == 1
    assert space_gate(fair, None)["status"] != "fail"
    assert "not held against you" in "\n".join(spatial_feedback(fair))


def _frames(count: int, flashes, block=(13, 5)) -> np.ndarray:
    """Noisy moving frames at 10 per second with a bright patch appearing 0.3 s after each time in ``flashes``."""
    rng = np.random.default_rng(3)
    frames = rng.normal(90, 6, (count, 90, 160)).astype(np.float32)
    frames += np.linspace(0, 40, count)[:, None, None] % 17      # the whole picture drifts (camera motion)
    column, row = block
    for t in flashes:
        frames[int(t * 10) + 3:int(t * 10) + 12, row * 10:row * 10 + 10, column * 10:column * 10 + 10] += 90
    return frames


def test_a_button_the_picture_answers_is_found_and_a_build_that_ignores_it_is_named(tmp_path, monkeypatch):
    answered = [float(t) for t in range(5, 115, 9)]            # `e`: a panel appears after every press
    ignored = [float(t) + 4.5 for t in range(5, 115, 9)]       # `q`: nothing follows
    trace = tmp_path / "input.jsonl"
    events = [{"event": "key_press", "key": key, "time_ns": int(t * 1e9)}
              for key, times in (("e", answered), ("q", ignored), ("w", answered), ("x", [3.0])) for t in times]
    events.append({"event": "key_press", "key": "e", "time_ns": int(5.1e9), "repeat": True})
    trace.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    presses = feel_track.trace_presses(trace)
    assert set(presses) == {"e", "q", "x"} and len(presses["e"]) == len(answered)   # stick keys and repeats left out
    # I/J/K/L are stick directions only in a trace made from a gamepad; on a keyboard `i` is a button.
    pad_trace = tmp_path / "pad/input.jsonl"
    (pad_trace.parent / "nitrogen").mkdir(parents=True)
    (pad_trace.parent / "nitrogen/gamepad.jsonl").write_text("")
    for path in (pad_trace, tmp_path / "keys.jsonl"):
        path.write_text("\n".join(json.dumps({"event": "key_press", "key": key, "time_ns": int(1e9)}) for key in "iwe"))
    assert set(feel_track.trace_presses(pad_trace)) == {"e"}
    assert set(feel_track.trace_presses(tmp_path / "keys.jsonl")) == {"i", "e"}

    videos = {"source.mp4": _frames(1200, answered), "good.webm": _frames(1200, answered, block=(2, 7)),
              "dead.webm": _frames(1200, [])}
    monkeypatch.setattr(feel_track, "_small_frames", lambda video, start, end: videos[video.name])
    found = feel_track.press_feedback(tmp_path / "source.mp4", presses)
    assert found["e"]["responds"] and found["e"]["area"] == [0.84, 0.61] and found["e"]["share"] > 0.9
    assert found["q"]["responds"] is False and "responds" not in found["x"]     # one press is not judged

    good = feel_track.compare_feedback(tmp_path / "source.mp4", tmp_path / "good.webm", trace, 0.0, 120.0)
    assert good["score"] == 1.0 and good["missing"] == [] and good["unjudged"] == ["x"]
    dead = feel_track.compare_feedback(tmp_path / "source.mp4", tmp_path / "dead.webm", trace, 0.0, 120.0)
    assert dead["score"] == 0.0 and "`e`: 100% of 13 presses change the source's picture" in dead["missing"][0]
    # A source that answers nothing sets no target.
    quiet = feel_track.compare_feedback(tmp_path / "dead.webm", tmp_path / "dead.webm", trace, 0.0, 120.0)
    assert quiet["score"] is None

    from bench_builder import independent_review

    text = "\n".join(independent_review.channel_feedback({"feedback": dead}))
    assert "Reactions to button presses" in text and "`e`: 100% of 13 presses" in text
    assert independent_review.channel_feedback({"feedback": good}) == []


def test_the_builds_stick_turn_rate_is_held_against_the_sources_look_response():
    from bench_builder.controls_probe import controls_feedback

    feel = {"look": {"curve": [{"from": 0.5, "to": 0.75, "deg_per_s": 40.0, "upper_deg_per_s": 60.0},
                               {"from": 0.75, "to": 1.0, "deg_per_s": 80.0, "upper_deg_per_s": 100.0}]}}
    probe = lambda rate: {"status": "measured", "passed": 16, "checks": [], "feel": {"stick_turn_deg_per_s": rate}}   # noqa: E731
    near = feel_track.look_against_source(probe(120.0), feel)
    assert near["look_against_source"]["within"] and controls_feedback(near) == []
    fast = feel_track.look_against_source(probe(300.0), feel)
    assert fast["look_against_source"]["range_deg_per_s"] == [56.0, 160.0] and not fast["look_against_source"]["within"]
    assert "turns the build at 300 deg/s; the source turns at about 80 (up to 100)" in "\n".join(controls_feedback(fast))
    assert "look_against_source" not in feel_track.look_against_source(probe(120.0), None)


def test_the_summary_and_the_saved_file(tmp_path):
    feel = {"schema": feel_track.SCHEMA, "look": {"lag_s": 0.1, "hfov_deg": 80.0, "curve": [
        {"from": 0.75, "to": 1.0, "deg_per_s": 80.0, "upper_deg_per_s": 100.0, "samples": 40}]},
        "seconds": [[0, 1.0, 0.0, 0.0], [1, 0.0, 0.0, 0.0]],
        "feedback": {"e": {"presses": 17, "share": 0.65, "area": [0.84, 0.61], "responds": True},
                     "q": {"presses": 29, "responds": False}, "x": {"presses": 1}}}
    text = feel_track.describe(feel)
    assert "0.75-1: 80" in text and "pushed, with the picture moving, for 1 of 2 s" in text
    assert "`e` (65% of 17 presses, around (0.84, 0.61))" in text and "without a repeatable visible answer: `q`" in text
    (tmp_path / feel_track.FILE).write_text(json.dumps(feel))
    assert feel_track.load_feel_track(tmp_path)["look"]["lag_s"] == 0.1
    assert feel_track.load_feel_track(tmp_path / "missing") is None
    assert feel_track.save_feel_track(tmp_path / "no-package", tmp_path / "empty") == ""   # no recording: no file
