"""Web replays run on a fixed-step clock: the same inputs give the same game on any machine."""

from __future__ import annotations

import json

import pytest

from bench_builder.evaluation.sessions import REPLAY_CLOCK_HZ, replay_clock_hz
from bench_builder.replay_compare_tools import _clock_instructions, _input_timing, replay_clock

PAGE = r"""<!doctype html><canvas id=c width=320 height=180 style="width:320px;height:180px"></canvas><script>
window.__gamegymRenderedFrames = 2;          // the harness's capture shim counts these on a real replay
const s = window.s = {frames: 0, x: 0, steps: [], beeps: 0, once: 0};
let last = performance.now();
setInterval(() => s.beeps++, 100);
setTimeout(() => s.once++, 1500);
function frame(now) { const dt = (now - last) / 1000; last = now; s.frames++; s.x += 3 * dt; s.steps.push(dt);
  requestAnimationFrame(frame); }
requestAnimationFrame(frame);
</script>"""

STATE = "() => ({frames: s.frames, x: s.x, beeps: s.beeps, once: s.once, now: performance.now(), date: Date.now()})"


def _browser() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
            return True
    except Exception:  # noqa: BLE001
        return False


def test_the_switch_picks_the_step_rate_or_the_wall_clock():
    assert replay_clock_hz({}) == REPLAY_CLOCK_HZ == 30
    assert replay_clock_hz({"GBB_REPLAY_CLOCK": "off"}) == 0 and replay_clock_hz({"GBB_REPLAY_CLOCK": "wall"}) == 0
    assert replay_clock_hz({"GBB_REPLAY_CLOCK": "60"}) == 60
    assert replay_clock_hz({"GBB_REPLAY_CLOCK": "1000"}) == 240 and replay_clock_hz({"GBB_REPLAY_CLOCK": "soon"}) == 30


def test_a_report_says_how_the_replay_was_timed_and_names_a_slow_build(tmp_path, monkeypatch):
    assert replay_clock({"replay_timing_mode": "wall_clock"}) is None
    timing = {"replay_timing_mode": "logical_clock", "logical_clock_hz": 30, "logical_clock_ticks": 2700,
              "logical_clock_completed": True, "replay_speed": 0.998}
    assert replay_clock(timing) == {"hz": 30, "speed": 0.998, "completed": True, "repeatable": True}
    slow = replay_clock({**timing, "replay_speed": 0.5})
    assert "0.50x real time" in slow["note"] and "about 15 frames a second" in slow["note"]
    assert "the machine was busy" in slow["note"]
    cut = replay_clock({**timing, "logical_clock_completed": False, "logical_clock_ticks": 900})
    assert cut["completed"] is False and "cut short after 30 s" in cut["note"]

    (tmp_path / "session_metadata.json").write_text(json.dumps(
        {"timing": timing, "replay": {"event_statistics": {"max_event_lateness_ns": 33333333}}}))
    assert _input_timing(tmp_path) == {"max_input_lateness_ms": 33.3, "replay_clock": replay_clock(timing)}

    assert "30 steps a second" in _clock_instructions() and "never by a constant per frame" in _clock_instructions()
    monkeypatch.setenv("GBB_REPLAY_CLOCK", "off")
    assert _clock_instructions() == ""


@pytest.mark.skipif(not _browser(), reason="needs Playwright's Chromium")
def test_time_moves_one_fixed_step_per_frame_and_waits_for_the_replay(tmp_path):
    from gamegym.browser import logical_clock_script
    from playwright.sync_api import sync_playwright

    (tmp_path / "index.html").write_text(PAGE)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        def replay(ticks: int) -> tuple[dict, dict, dict, list]:
            context = browser.new_context(viewport={"width": 320, "height": 180})
            context.add_init_script(logical_clock_script(30))
            page = context.new_page()
            page.goto((tmp_path / "index.html").as_uri())
            # Two frames after the canvas is ready the page holds until the replay begins.
            # (Polled from outside: a page-side wait that began before the hold is held with the game.)
            for _ in range(500):
                if page.evaluate("window.__gamegymClock.held === true"):
                    break
                page.wait_for_timeout(20)
            held = page.evaluate(STATE)
            page.wait_for_timeout(300)
            assert page.evaluate(STATE) == held          # nothing in the game moves during the hold
            page.evaluate("ticks => window.__gamegymClock.begin(ticks)", ticks)
            page.wait_for_function("ticks => window.__gamegymClock.replayTick() >= ticks", arg=ticks, timeout=30_000)
            done = page.evaluate(STATE)
            page.wait_for_timeout(300)
            assert page.evaluate(STATE) == done          # ... and it stops on the last step
            timeline = page.evaluate("() => window.__gamegymClock.timeline")
            steps = page.evaluate("() => s.steps")
            page.evaluate("() => window.__gamegymClock.release()")
            page.wait_for_function("frames => s.frames > frames + 3", arg=done["frames"], timeout=10_000)
            context.close()
            return held, done, timeline, steps

        held, done, timeline, steps = replay(60)
        again_held, again_done, _timeline, _steps = replay(60)
        browser.close()

    assert done["frames"] - held["frames"] == 60                       # one frame per step
    assert done["now"] - held["now"] == pytest.approx(2000, abs=1e-6)   # two seconds of game time, exactly
    assert done["date"] - held["date"] == 2000
    assert done["x"] - held["x"] == pytest.approx(6.0, abs=1e-9)        # 3 m/s for 2 s
    assert done["beeps"] - held["beeps"] == 20                          # a 100 ms interval, 20 times
    assert all(step == pytest.approx(1 / 30, abs=1e-9) for step in steps[1:])
    assert [item["replay_tick"] for item in timeline] == list(range(1, 61))
    assert timeline[-1]["timestamp_ms"] - timeline[0]["timestamp_ms"] >= 59 * 1000 / 30 - 60   # never faster than real time
    # A second load of the same page reaches the same state at the same step.
    assert {key: again_held[key] for key in ("frames", "x", "beeps", "once")} == {
        key: held[key] for key in ("frames", "x", "beeps", "once")}
    assert again_done["x"] == done["x"] and again_done["beeps"] == done["beeps"] and again_done["once"] == done["once"]


def test_a_review_carries_the_slowest_replay_clock_and_a_usage_limit_is_worded_as_a_pause(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from bench_builder import benchmark_pipeline as pipeline
    from bench_builder.independent_review import replay_clock_of

    fast = {"hz": 30, "speed": 0.99, "completed": True, "repeatable": True}
    slow = {**fast, "speed": 0.4, "note": "slow"}
    report = tmp_path / "replay.json"
    assert replay_clock_of(report) is None
    report.write_text(json.dumps({"replayed_seconds": 60, "replay_clock": fast}))
    assert replay_clock_of(report) == fast
    report.write_text(json.dumps({"a": {"replayed_seconds": 60, "replay_clock": fast},
                                  "b": {"replayed_seconds": 60, "replay_clock": slow}}))
    assert replay_clock_of(report) == slow
    report.write_text(json.dumps({"replayed_seconds": 60}))      # a wall-clock replay
    assert replay_clock_of(report) is None

    def bound(evidence):
        return lambda _context: SimpleNamespace(result={"agent": {"process": {"container_evidence": evidence}}})

    monkeypatch.setattr(pipeline, "_load_bound_run", bound({"limit_message": "Try again at Nov 13th."}))
    assert pipeline._usage_limit_reason(None) == "Try again at Nov 13th."
    monkeypatch.setattr(pipeline, "_load_bound_run", bound({"goal_status": "usageLimited"}))
    assert pipeline._usage_limit_reason(None) == "the provider reported a usage limit"
    monkeypatch.setattr(pipeline, "_load_bound_run", bound({"goal_status": "complete"}))
    assert pipeline._usage_limit_reason(None) is None
    monkeypatch.setattr(pipeline, "_load_bound_run", lambda _context: SimpleNamespace(result={"diagnostics": [
        "Harness plugin execution failed: Claude Code is not signed in on this machine."]}))
    assert pipeline._run_diagnostic(None) == "Claude Code is not signed in on this machine."
    monkeypatch.setattr(pipeline, "_load_bound_run", lambda _context: SimpleNamespace(result={}))
    assert pipeline._run_diagnostic(None) is None
