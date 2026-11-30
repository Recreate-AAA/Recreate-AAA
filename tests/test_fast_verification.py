"""Fast build verification: story beats from the contract, beat grading, and segmented replays.

The headless browser is replaced by FixtureBrowser, a Python model of the fixture game in
tests/fixtures/beat_game/ (test_fixture_page_matches_the_browser_model runs the real game.js
under node and checks the two report the same beats).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from bench_builder import replay_compare_tools as rc
from bench_builder import story_beats as sb

FIXTURE = Path(__file__).parent / "fixtures" / "beat_game"


class FixtureBrowser:
    """Stands in for the evaluator's headless replay of tests/fixtures/beat_game.

    It plays the replayed trace slice from the requested checkpoint with the fixture's rules
    (story.json) and writes the beat log the real page would produce. ``scale`` simulates wall
    time: browser startup plus real-time playback, multiplied by ``scale``.
    """

    def __init__(self, variant: str = "", *, scale: float = 0.0, startup_seconds: float = 8.0):
        self.story = json.loads((FIXTURE / "story.json").read_text())
        self.variant, self.scale, self.startup_seconds = variant, scale, startup_seconds
        self.jobs: list[dict] = []
        self.active = self.peak = 0
        self._lock = threading.Lock()

    def __call__(self, job: dict, limit: float) -> None:
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            trace = Path(job["trajectory"])
            events = [json.loads(line) for line in (trace / "input.jsonl").read_text().splitlines()]
            duration = json.loads((trace / "session_metadata.json").read_text())["timing"]["duration_seconds"]
            checkpoint = (job["checkpoint"] or {}).get("id")
            self.jobs.append({"checkpoint": checkpoint, "duration": duration, "events": events, "limit": limit})
            if self.variant == "crash" and checkpoint == "cp.door":
                raise subprocess.CalledProcessError(1, ["replay"], "", "RuntimeError: page crashed\n")
            beats = [] if self.variant == "silent" else self.play(checkpoint, events, duration)
            Path(job["beats"]).write_text(json.dumps({"schema": sb.BEAT_LOG_SCHEMA, "replay_started": True,
                                                      "beats": beats}))
            time.sleep((self.startup_seconds + duration) * self.scale)
        finally:
            with self._lock:
                self.active -= 1

    def play(self, checkpoint: str | None, events: list[dict], duration: float) -> list[dict]:
        story, text = self.story, self.story["text"]
        beats = []

        def push(t: float, kind: str, value: str = "", beat_id: str = "") -> None:
            beats.append({"kind": kind, "id": beat_id, "text": value, "t": round(t, 3)})

        x, stage = 0.0, 0
        restored = story["checkpoints"].get(checkpoint) if self.variant != "no_checkpoints" else None
        if restored:
            x, stage = float(restored["x"]), restored["stage"]
            push(-0.5, "checkpoint", beat_id=checkpoint)
        push(-0.5, "objective", text["start"] if stage < 2 else text["after_door"] if stage < 4 else text["exit_objective"])
        speed = story["speed"] * (0.8 if self.variant == "slow" else 1.0)
        held, pending, step = set(), list(events), 0.01
        for tick in range(int(round(duration / step)) + 1):
            t = tick * step
            while pending and pending[0]["time_ns"] / 1e9 <= t + 1e-9:
                event = pending.pop(0)
                if event["event"] == "key_press":
                    held.add(event["code"])
                    if event["code"] == "KeyE" and stage == 1 and self.variant != "broken_door":
                        stage = 2
                        push(t, "interaction", beat_id="gameplay.door_opens")
                        push(t, "objective", text["after_door"])
                elif event["event"] == "key_release":
                    held.discard(event["code"])
            if "KeyD" in held:
                x += speed * step
                if stage < 2:
                    x = min(x, story["door_x"])
            if stage == 0 and x >= story["prompt_x"]:
                stage = 1
                push(t, "prompt", text["prompt"])
            if stage == 2 and x >= story["subtitle_x"]:
                stage = 3
                push(t, "subtitle", text["subtitle"])
            if stage == 3 and x >= story["exit_objective_x"]:
                stage = 4
                push(t, "objective", text["exit_objective"])
            if stage == 4 and x >= story["exit_x"]:
                stage = 5
                push(t, "interaction", text["exit"])
        return beats


def _run(tmp_path: Path) -> tuple[Path, Path]:
    run = tmp_path / "run"
    shutil.copytree(FIXTURE / "session", run / "public-inputs" / "recordings" / "beat-fixture")
    analysis = run / "public-inputs" / "video_agent" / "analysis"
    analysis.mkdir(parents=True)
    shutil.copy(FIXTURE / "game_design.json", analysis / "game_design.json")
    shutil.copy(FIXTURE / "checkpoints.json", run / "public-inputs" / "checkpoints.json")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    for name in ("index.html", "game.js", "story.json"):
        shutil.copy(FIXTURE / name, candidate / name)
    return run, candidate


@pytest.fixture(autouse=True)
def _no_ffmpeg(monkeypatch):
    monkeypatch.setattr(rc, "_frame", lambda video, at, output: None)


def _statuses(report: dict) -> dict[str, str]:
    return {item["id"]: item["status"] for item in report["beats"]["items"]}


# Beat timeline -----------------------------------------------------------------------------------

def test_fixture_contract_yields_one_beat_per_story_event():
    timeline = sb.derive_timeline(json.loads((FIXTURE / "game_design.json").read_text()))
    beats = {beat["id"]: beat for beat in timeline["beats"]}
    assert [(b["t_ref"], b["kind"], b["text"]) for b in timeline["beats"]] == [
        (0.0, "objective", "Walk to the door."), (20.0, "prompt", "Press E to open the door"),
        (22.5, "objective", "Ride the elevator up."), (22.5, "interaction", ""),
        (42.5, "subtitle", "Hold on, going up."), (62.5, "objective", "Find the exit."),
        (82.5, "interaction", "Reached the exit"),
    ]
    # First seen at 2.5 s, but the 0 s frame already quotes it: the reference moves to its onset.
    assert beats["flow.objective_sequence#1"]["window_s"] == [0.0, 3.0]
    # 2.5 s sampling: the beat may start one gap before its frame, plus 3 s replay jitter.
    assert beats["ui.door_prompt"]["window_s"] == [14.5, 23.0]
    assert beats["gameplay.door_opens"]["checkpoint_id"] == "cp.door" and beats["gameplay.door_opens"]["label"]
    # Listed by cp.elevator (60 s) but cited only at 42.5 s: timed by its own frame.
    assert beats["seq.elevator_line"]["checkpoint_id"] is None
    assert not {"ctrl.walk", "visual.door.color"} & set(beats)  # a control and an appearance, not beats
    assert [(c["id"], c["t"]) for c in timeline["checkpoints"]] == [("cp.door", 30.0), ("cp.elevator", 60.0)]


def test_quoted_texts_keep_apostrophes_inside_quotations():
    sentence = ("After T-Bug says 'Try hackin' the door.' and 'Think you can trip it on your own, V?' with "
                "Jackie at the door, 'Hack the door.' becomes active; Jackie's line 'Grr, are we fuckin' late?!'")
    assert sb.quoted_texts(sentence) == ["Try hackin' the door.", "Think you can trip it on your own, V?",
                                         "Hack the door.", "Grr, are we fuckin' late?!"]
    assert sb.quoted_texts("a cyan 'X' glyph followed by 'Take'") == ["Take"]  # too short to match on
    assert sb.quoted_texts('Shows "AREA: HOSTILE" on the minimap') == ["AREA: HOSTILE"]
    assert sb.quoted_texts("任务栏显示“进入电梯。”") == sb.quoted_texts("显示「进入电梯。」") == ["进入电梯。"]
    assert sb.quoted_texts('目标"进入电梯"出现') == ["进入电梯"]


def test_contract_can_abbreviate_a_subtitle_but_the_game_must_emit_its_words():
    expected = {"id": "line", "requirement_ids": [], "kind": "subtitle", "texts": ["We're in time, Bug - we. ..."]}
    full = "We're in time, Bug - we. Sure, you're on 'phones, but... that don't make you any less a part of this squad."
    assert sb._compatible(expected, {"id": "", "kind": "subtitle", "text": full})
    assert not sb._compatible({**expected, "texts": [full]}, {"id": "", "kind": "subtitle", "text": "We're in time…"})
    assert not sb._compatible({**expected, "texts": ["We're…"]}, {"id": "", "kind": "subtitle", "text": full})
    assert not sb._compatible(expected, {"id": "", "kind": "prompt", "text": full})


def test_texts_in_any_script_match():
    assert sb.normalize_text("ＪＡＣＫＩＥ: Make moves, mano!") == "jackie make moves mano"
    assert sb.text_matches("进入电梯。", "进入电梯") and sb.text_matches("Войти в лифт.", "войти в лифт")
    assert not sb.text_matches("进入电梯。", "离开电梯。。。。")
    beat = {"id": "b", "kind": "objective", "text": "进入电梯。", "texts": ["进入电梯。"], "label": "",
            "t_ref": 10.0, "window_s": [5.0, 13.0], "requirement_ids": ["r"]}
    report = sb.score_beats([beat], [{"kind": "objective", "id": "", "text": "进入电梯", "t": 11.0}], horizon=60.0)
    assert report["items"][0]["status"] == "on_time"


def test_only_lists_of_on_screen_texts_are_sequences():
    briefing = ("Subtitles in order: T-Bug 'Target's Sandra Dorsett.' -> T-Bug '\"Squad.\" Charming.' -> "
                "dialogue choice -> V 'Calm the hell down.'")
    assert sb._sequence_items(briefing) == ["Target's Sandra Dorsett.", '"Squad." Charming.', None,
                                            "Calm the hell down."]
    assert sb._sequence_items("Objectives appear in order: Follow Jackie. -> Talk to T-Bug. (after boarding)") == [
        "Follow Jackie.", "Talk to T-Bug."]
    assert sb._sequence_items("Executing 'OPEN' reduces RAM from 4/4 to 2/4 (bars 4 -> 2)") is None
    assert sb._sequence_items("No list here") is None


def test_sequence_frames_pair_with_items_and_requirements_merge_into_their_beat():
    frames = [{"id": f"ev.t{t}", "timestamp_seconds": t, "description": d} for t, d in
              [(0.5, "tracker Follow Jackie."), (6.0, "garage"), (9.0, "tracker Follow Jackie."),
               (94.5, "call panel"), (97.5, "tracker Enter the elevator + green Follow Jackie"),
               (147.5, "tracker Follow Jackie.")]]
    contract = {
        "evidence": frames,
        "observable_requirements": [
            {"id": "flow.objective_sequence", "category": "lifecycle", "evaluation_unit": "event",
             "attribute": "objective order", "evidence_status": "observed",
             "expected_observations": ["Lines in order: 'Follow Jackie.' -> 'Enter the elevator.' -> 'Follow Jackie.'"],
             "evidence_refs": ["ev.t9.0", "ev.t97.5", "ev.t147.5"]},
            {"id": "flow.obj_enter_elevator", "category": "gameplay", "evaluation_unit": "event", "priority": "important",
             "attribute": "objective change at elevator", "evidence_status": "observed",
             "expected_observations": ["'Enter the elevator.' appears above 'Follow Jackie.' shown green"],
             "evidence_refs": ["ev.t94.5", "ev.t97.5"]},
        ],
    }
    beats = sb.derive_timeline(contract)["beats"]
    assert [(b["id"], b["t_ref"]) for b in beats] == [
        ("flow.objective_sequence#1", 0.5), ("flow.objective_sequence#2", 97.5), ("flow.objective_sequence#3", 147.5)]
    assert beats[1]["requirement_ids"] == ["flow.objective_sequence", "flow.obj_enter_elevator"]


def test_repeated_texts_match_in_story_order_and_statuses_cover_every_case():
    beats = [
        {"id": "a", "kind": "objective", "text": "Follow Jackie.", "texts": ["Follow Jackie."], "label": "",
         "t_ref": 0.5, "window_s": [0.0, 3.5], "requirement_ids": ["seq"]},
        {"id": "b", "kind": "objective", "text": "Follow Jackie.", "texts": ["Follow Jackie."], "label": "",
         "t_ref": 147.5, "window_s": [143.0, 150.5], "requirement_ids": ["seq"]},
        {"id": "c", "kind": "interaction", "text": "", "texts": [], "label": "door opens",
         "t_ref": 200.0, "window_s": [195.0, 203.0], "requirement_ids": ["gameplay.door_opens"]},
        {"id": "d", "kind": "subtitle", "text": "Make moves, mano.", "texts": ["Make moves, mano."], "label": "",
         "t_ref": 250.0, "window_s": [245.0, 253.0], "requirement_ids": ["seq.lines"]},
        {"id": "e", "kind": "prompt", "text": "HOSTILE AREA", "texts": ["HOSTILE AREA"], "label": "",
         "t_ref": 290.0, "window_s": [286.0, 293.0], "requirement_ids": ["flow.hostile"]},
        {"id": "f", "kind": "prompt", "text": "Late prompt", "texts": ["Late prompt"], "label": "",
         "t_ref": 297.0, "window_s": [293.0, 300.5], "requirement_ids": ["late"]},
    ]
    emitted = [
        # Only the second "Follow Jackie." is reported: it must not be credited to the first.
        {"kind": "objective", "id": "", "text": "follow jackie", "t": 149.0},
        {"kind": "interaction", "id": "gameplay.door_opens", "text": "", "t": 190.0},
        {"kind": "subtitle", "id": "", "text": "JACKIE: Make moves, mano.", "t": 261.0},
        {"kind": "prompt", "id": "", "text": "Something else entirely", "t": 120.0},
        {"kind": "checkpoint", "id": "cp.x", "text": "", "t": 0.0},
    ]
    report = sb.score_beats(beats, emitted, horizon=300.0)
    items = {item["id"]: item for item in report["items"]}
    assert {k: v["status"] for k, v in items.items()} == {
        "a": "missing", "b": "on_time", "c": "early", "d": "late", "e": "missing", "f": "unchecked"}
    assert items["c"]["label"] == "door opens" and items["d"]["delta_s"] == 11.0
    assert report["first_missed"]["id"] == "a" and report["first_late"]["id"] == "d"
    assert report["summary"] == {"expected": 6, "on_time": 1, "early": 1, "late": 1, "missing": 2, "unchecked": 1}
    assert [item["text"] for item in report["unexpected"]] == ["Something else entirely"]
    silent = sb.score_beats(beats, [], horizon=300.0)
    assert not silent["instrumented"] and silent["first_missed"] is None
    assert {item["status"] for item in silent["items"]} == {"unchecked"}


def test_sliced_session_restores_held_input_state_and_shifts_time(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "session_metadata.json").write_text(json.dumps(
        {"schema": "gamegym.browser.session.v1", "status": "complete",
         "timing": {"duration_seconds": 90.0, "source_duration_seconds": 90.0},
         "video": {"duration_seconds": 90.0, "frame_count": 2700, "frame_rate": "30"}}))
    events = [
        {"time_ns": 0, "seq": 0, "event": "pointer_lock", "locked": True},
        {"time_ns": 1_000_000_000, "seq": 1, "event": "key_press", "code": "KeyW", "repeat": False},
        {"time_ns": 2_000_000_000, "seq": 2, "event": "mouse_press", "button": 0},
        {"time_ns": 3_000_000_000, "seq": 3, "event": "key_press", "code": "KeyW", "repeat": True},
        {"time_ns": 4_000_000_000, "seq": 4, "event": "key_press", "code": "KeyJ"},
        {"time_ns": 5_000_000_000, "seq": 5, "event": "key_release", "code": "KeyJ"},
        {"time_ns": 12_000_000_000, "seq": 6, "event": "mouse_release", "button": 0},
        {"time_ns": 15_000_000_000, "seq": 7, "event": "key_press", "code": "KeyE"},
        {"time_ns": 40_000_000_000, "seq": 8, "event": "key_release", "code": "KeyW"},
    ]
    (source / "input.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    out = rc.sliced_session(source, tmp_path / "slice", 10.0, 20.0)
    sliced = [json.loads(line) for line in (out / "input.jsonl").read_text().splitlines()]
    assert [(e["event"], e.get("code", e.get("button")), e["time_ns"]) for e in sliced] == [
        ("pointer_lock", None, 0), ("key_press", "KeyW", 0), ("mouse_press", 0, 0),
        ("mouse_release", 0, 2_000_000_000), ("key_press", "KeyE", 5_000_000_000),
        ("key_release", "KeyW", 10_000_000_000), ("key_release", "KeyE", 10_000_000_000),
    ]
    assert sliced[0]["locked"] is True and sliced[1]["repeat"] is False
    assert [e["seq"] for e in sliced] == list(range(len(sliced)))
    metadata = json.loads((out / "session_metadata.json").read_text())
    assert metadata["timing"]["duration_seconds"] == 10.0 and metadata["video"]["frame_count"] == 300


def test_segment_plan_plays_transitions_into_each_checkpoint():
    timeline = sb.derive_timeline(json.loads((FIXTURE / "game_design.json").read_text()))
    plan = sb.segment_plan(timeline["checkpoints"], timeline["beats"], 90.0)
    assert [(s["start"], s["end"], s["checkpoint"], s["replay_end"]) for s in plan] == [
        (0.0, 30.0, None, 32.0), (30.0, 60.0, "cp.door", 67.5), (60.0, 90.0, "cp.elevator", 90.0)]
    # "Find the exit." (62.5 s) may start before the 60 s checkpoint, so the slice before it plays it.
    assert plan[1]["beat_ids"] == ["seq.elevator_line", "flow.objective_sequence#3"]
    short = sb.segment_plan([{"id": "early", "t": 10.0}, {"id": "mid", "t": 45.0}, {"id": "end", "t": 80.0}], [], 90.0)
    assert [s["checkpoint"] for s in short] == [None, "mid"]


# Replays with the fixture model -----------------------------------------------------------------------

def test_full_replay_grades_every_beat_on_time(tmp_path):
    run, candidate = _run(tmp_path)
    browser = FixtureBrowser()
    report = rc.ReplayCompareService(run, candidate, runner=browser).replay_compare(seconds=90, every_seconds=10)
    assert set(_statuses(report).values()) == {"on_time"} and len(_statuses(report)) == 7
    assert report["first_missed_beat"] is None and report["beats"]["unexpected"] == []
    assert browser.jobs[0]["checkpoint"] == "clip-start"
    assert report["sheets"] and (candidate / "verification" / "replay-compare").is_dir()


def test_broken_story_chain_names_the_first_missed_beat(tmp_path):
    run, candidate = _run(tmp_path)
    report = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser("broken_door")).replay_compare(seconds=90)
    statuses = _statuses(report)
    assert statuses["ui.door_prompt"] == "on_time"
    assert {statuses[k] for k in statuses if k not in ("ui.door_prompt", "flow.objective_sequence#1")} == {"missing"}
    assert report["first_missed_beat"]["id"] == "flow.objective_sequence#2"
    assert report["first_missed_beat"]["text"] == "Ride the elevator up."


def test_late_and_uninstrumented_builds(tmp_path):
    run, candidate = _run(tmp_path)
    slow = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser("slow")).replay_compare(seconds=90)
    assert _statuses(slow)["ui.door_prompt"] == "late" and slow["beats"]["first_late"]["id"] == "ui.door_prompt"
    silent = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser("silent")).replay_compare(seconds=90)
    assert not silent["beats"]["instrumented"] and silent["first_missed_beat"] is None
    quick = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser()).replay_compare(seconds=30)
    assert quick["beats"]["summary"]["expected"] == 4 and quick["beats"]["beats_after_horizon"] == 3


def test_segments_replay_checkpoint_slices_in_parallel(tmp_path):
    run, candidate = _run(tmp_path)
    browser = FixtureBrowser(scale=0.005)
    report = rc.ReplayCompareService(run, candidate, runner=browser).replay_compare(segments=True, max_parallel=3)
    assert report["mode"] == "segments" and report["authoritative"] is False and report["replayed_seconds"] == 90
    assert sorted((job["checkpoint"], job["duration"]) for job in browser.jobs) == [
        ("clip-start", 32.0), ("cp.door", 37.5), ("cp.elevator", 30.0)]
    assert browser.peak == 3
    door = next(job for job in browser.jobs if job["checkpoint"] == "cp.door")
    # D was held across the 30 s cut, so the slice presses it again at its start.
    assert (door["events"][0]["event"], door["events"][0]["code"], door["events"][0]["time_ns"]) == ("key_press", "KeyD", 0)
    assert set(_statuses(report).values()) == {"on_time"} and len(_statuses(report)) == 7
    assert [item["segment"] for item in report["beats"]["items"]] == [0, 0, 0, 0, 1, 1, 2]
    assert [s["checkpoint_restored"] for s in report["segments"]] == [None, True, True]
    assert report["checkpoints_not_restored"] == [] and report["beats"]["unexpected"] == []
    assert report["first_missed_beat"] is None
    assert (candidate / "verification" / "replay-segments").is_dir()
    assert not (candidate / "verification" / "replay-compare").exists()  # fidelity evidence stays full-replay only


def test_segments_isolate_a_broken_chain_and_flag_unrestored_checkpoints(tmp_path):
    run, candidate = _run(tmp_path)
    broken = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser("broken_door")).replay_compare(segments=True)
    statuses = _statuses(broken)
    # The chain break stays in the first slice; the next slices start from restored checkpoints.
    assert broken["first_missed_beat"]["id"] == "flow.objective_sequence#2"
    assert statuses["seq.elevator_line"] == statuses["gameplay.reach_exit"] == "on_time"
    ignored = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser("no_checkpoints")).replay_compare(
        segments=True)
    assert ignored["checkpoints_not_restored"] == ["cp.door", "cp.elevator"]
    assert _statuses(ignored)["seq.elevator_line"] == "missing"


def test_a_failed_segment_leaves_its_beats_unchecked(tmp_path):
    run, candidate = _run(tmp_path)
    report = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser("crash")).replay_compare(segments=True)
    failed = report["segments"][1]
    assert failed["status"] == "failed" and "page crashed" in failed["error"]
    statuses = _statuses(report)
    assert statuses["seq.elevator_line"] == "unchecked" and statuses["gameplay.reach_exit"] == "on_time"
    assert report["first_missed_beat"] is None


def test_segmented_full_length_check_is_faster_than_the_single_replay(tmp_path, capsys):
    import bench_builder.program_bench  # noqa: F401 - imported by the first replay; keep it out of the timing

    run, candidate = _run(tmp_path)
    # Simulated wall time: 8 s browser startup + real-time playback, scaled down 50x.
    service = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser(scale=0.02))
    started = time.monotonic()
    single = service.replay_compare(seconds=90)
    single_seconds = time.monotonic() - started
    started = time.monotonic()
    segmented = service.replay_compare(segments=True, max_parallel=3)
    segmented_seconds = time.monotonic() - started
    speedup = single_seconds / segmented_seconds
    with capsys.disabled():
        print(f"\nfixture 90 s trace, {len(segmented['segments'])} segments, 3 parallel: single "
              f"{single_seconds:.2f} s, segmented {segmented_seconds:.2f} s (simulated x0.02) -> {speedup:.2f}x")
    assert _statuses(single) == _statuses(segmented)
    assert speedup > 1.6
    assert segmented["serial_replay_seconds"] > 1.5 * segmented["replay_wall_seconds"]


def test_arguments_are_validated(tmp_path):
    run, candidate = _run(tmp_path)
    service = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser())
    with pytest.raises(rc.ReplayCompareError, match="max_parallel"):
        service.replay_compare(segments=True, max_parallel=rc.MAX_PARALLEL + 1)
    with pytest.raises(rc.ReplayCompareError, match="seconds"):
        service.replay_compare(seconds=400, segments=True)


# Wiring -----------------------------------------------------------------------------------------

def test_mcp_server_exposes_the_beat_timeline(tmp_path):
    run, candidate = _run(tmp_path)
    server = rc.create_replay_compare_mcp_server(rc.ReplayCompareService(run, candidate, runner=FixtureBrowser()))

    async def exercise():
        listed = {tool.name: tool.input_schema for tool in await server.list_tools()}
        assert set(listed) == {"replay_compare", "replay_result", "beat_timeline", "grade_match", "look_fit",
                               "rule_probes", "controls_check"}
        assert {"replay_id", "wait_seconds"} == set(listed["replay_result"]["properties"])
        assert {"segments", "max_parallel", "seconds"} <= set(listed["replay_compare"]["properties"])
        timeline = await server.call_tool("beat_timeline", {})
        assert not timeline.is_error
        return timeline.structured_content

    content = asyncio.run(exercise())
    assert "window.__gameBeats" in content["page_contract"]
    assert [c["id"] for c in content["checkpoints"]] == ["cp.door", "cp.elevator"]
    door = next(beat for beat in content["beats"] if beat["id"] == "gameplay.door_opens")
    assert door["label"] == "door opens on E" and "texts" not in door


def test_prompt_asks_for_beats_and_checkpoint_restores(tmp_path):
    run, candidate = _run(tmp_path)
    prompt, servers = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent",
                                                engine="webgame")
    assert "window.__gameBeats" in prompt and "first_missed_beat" in prompt and "beat_timeline" in prompt
    assert "reference_checkpoints" in prompt and "segments: true" in prompt and "authoritative" in prompt
    assert [server["name"] for server in servers] == ["reference_replay"]
    (run / "public-inputs" / "video_agent" / "analysis" / "game_design.json").write_text(json.dumps(
        {"observable_requirements": [{"id": "r1"}]}))
    prompt, _ = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame")
    assert "window.__gameBeats" in prompt and "reference_checkpoints" not in prompt
    # A malformed contract never blocks the build launch or a replay.
    (run / "public-inputs" / "video_agent" / "analysis" / "game_design.json").write_text(json.dumps(
        {"input_videos": {"id": "v"}, "observable_requirements": [
            {"id": "r1", "category": "gameplay", "evaluation_unit": "event", "priority": "critical",
             "evidence_refs": ["ev.t1.0"], "expected_observations": 5}]}))
    prompt, _ = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame")
    assert "reference_checkpoints" not in prompt
    timeline = rc.ReplayCompareService(run, candidate, runner=FixtureBrowser()).beat_timeline()
    assert timeline["beats"] == [] and "TypeError" in timeline["notes"][0]
    (run / "public-inputs" / "video_agent" / "analysis" / "game_design.json").write_text(json.dumps(
        {"observable_requirements": 5, "reference_checkpoints": "cp"}))
    (run / "requirement_additions.json").write_text(json.dumps({"base_contract_sha256": "x", "revisions": 5}))
    prompt, _ = rc.prepare_replay_compare("P", run_dir=run, candidate=candidate, plugin_id="own-agent", engine="webgame")
    assert "window.__gameBeats" in prompt and rc.beat_timeline_for(run)["beats"] == []


def test_run_browser_records_the_beats_a_page_reports(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from bench_builder import webgame_playwright as runtime
    from bench_builder.evaluation import sessions

    scripts, page_calls = [], []

    class Tracing:
        def start(self, **_kwargs):
            pass

        def stop(self, path):
            Path(path).write_text("trace")

    context = SimpleNamespace(add_init_script=scripts.append, tracing=Tracing())

    class Page:
        def __init__(self):
            self.context = context

        def evaluate(self, script):
            page_calls.append(script)
            return {"start": 1000.0, "beats": [
                {"kind": "objective", "id": "", "text": "Walk to the door.", "performance_ms": 500.0},
                {"kind": "prompt", "id": "", "text": "Press E", "performance_ms": 21000.0}]}

        def screenshot(self, path):
            Path(path).write_text("png")

    def replay(**kwargs):
        kwargs["options"].configure_context(context)
        kwargs["options"].on_finished(Page())

    @contextmanager
    def serve(_project):
        yield "http://127.0.0.1:8765/index.html"

    monkeypatch.setattr(sessions, "load_browser_session", lambda path: (path, {
        "schema": "gamegym.browser.session.v1", "status": "complete", "timing": {"duration_seconds": 30}}, []))
    monkeypatch.setattr(sessions, "replay_browser_url", replay)
    monkeypatch.setattr(runtime, "_project", lambda project: project)
    monkeypatch.setattr(runtime, "_serve", serve)
    monkeypatch.setattr(runtime, "_write_diagnostics", lambda *_args, **_kwargs: None)
    for name in ("_install_network_guard", "_install_context_diagnostics", "_install_deterministic_random"):
        monkeypatch.setattr(runtime, name, lambda *_args, **_kwargs: None)
    trajectory = tmp_path / "session"
    shutil.copytree(FIXTURE / "session", trajectory)
    output = tmp_path / "out"
    args = SimpleNamespace(project=tmp_path, trajectory=trajectory, video=output / "recording.webm",
                           screenshot=output / "last.png", trace=output / "trace.zip",
                           diagnostics=output / "diagnostics.json", beats=output / "beats.json",
                           checkpoint={"id": "cp.door"}, timeout_seconds=10, headless=True, signal_precleared=True)
    sessions.run_browser(args, recording=False)
    assert scripts == [sb.BEAT_RECORDER_SCRIPT]
    log = json.loads((output / "beats.json").read_text())
    assert [(b["text"], b["t"]) for b in log["beats"]] == [("Walk to the door.", -0.5), ("Press E", 20.0)]
    assert sb.load_beat_log(output / "beats.json", offset=30.0) == [
        {"kind": "objective", "id": "", "text": "Walk to the door.", "t": 30.0, "before_start": True},
        {"kind": "prompt", "id": "", "text": "Press E", "t": 50.0, "before_start": False}]
    del args.beats
    scripts.clear()
    sessions.run_browser(args, recording=False)
    assert scripts == []


NODE_HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const [recorder, game, story, trace, checkpoint, duration] = process.argv.slice(2);
let clock = -500, frames = [];
const listeners = {};
Object.defineProperty(globalThis, "performance", {value: {now: () => clock}, configurable: true});
globalThis.window = globalThis;
globalThis.addEventListener = (type, listener) => (listeners[type] = listeners[type] || []).push(listener);
globalThis.requestAnimationFrame = callback => frames.push(callback);
const drawing = new Proxy({}, {get: () => () => {}, set: () => true});
globalThis.document = {querySelector: () => ({width: 640, height: 360, getContext: () => drawing})};
globalThis.location = {search: checkpoint ? "?checkpoint=" + encodeURIComponent(checkpoint) : ""};
const storyJson = JSON.parse(fs.readFileSync(story, "utf8"));
globalThis.fetch = async () => ({json: async () => storyJson});
const tick = () => { const due = frames; frames = []; due.forEach(callback => callback(clock)); };
(async () => {
  vm.runInThisContext(fs.readFileSync(recorder, "utf8"));
  // A page that keeps its own array still reports through the recorder; copying it re-logs nothing.
  window.__gameBeats = [{kind: "probe", text: "assigned before load"}];
  window.__gameBeats = window.__gameBeats.slice();
  vm.runInThisContext(fs.readFileSync(game, "utf8"));
  for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve));
  for (; clock < 0; clock += 1000 / 60) tick();  // the page runs before the replay starts
  const events = fs.readFileSync(trace, "utf8").trim().split("\n").map(line => JSON.parse(line));
  let next = 0;
  for (let step = 0; step <= Number(duration) * 60; step++) {
    clock = step * 1000 / 60;
    while (next < events.length && events[next].time_ns / 1e6 <= clock) {
      const event = events[next++];
      const type = {key_press: "keydown", key_release: "keyup"}[event.event];
      (listeners[type] || []).forEach(listener => listener({code: event.code, key: event.key}));
    }
    tick();
  }
  process.stdout.write(JSON.stringify(window.__gameBeatLog));
})();
"""


@pytest.mark.skipif(os.environ.get("GBB_BROWSER_TESTS") != "1",
                    reason="real headless replays (about 2.5 min): set GBB_BROWSER_TESTS=1")
def test_real_headless_replays_of_the_fixture_game(tmp_path, capsys):
    # Parallel headless browsers slow a live build's own replays (input lateness, dropped frames).
    if subprocess.run(["pgrep", "-f", "bench_builder.benchmark_pipeline _worker"], capture_output=True).returncode == 0:
        pytest.skip("a benchmark pipeline worker is running")
    run, candidate = _run(tmp_path)
    service = rc.ReplayCompareService(run, candidate)
    segmented = service.replay_compare(segments=True, max_parallel=3, every_seconds=15)
    single = service.replay_compare(seconds=90, every_seconds=15)
    with capsys.disabled():
        print(f"\nreal replays: single {single['wall_seconds']} s, segmented {segmented['wall_seconds']} s, "
              f"input lateness {[s['max_input_lateness_ms'] for s in segmented['segments']]} ms")
    assert [s["status"] for s in segmented["segments"]] == ["ok", "ok", "ok"]
    assert [s["checkpoint_restored"] for s in segmented["segments"]] == [None, True, True]
    assert set(_statuses(segmented).values()) == {"on_time"}
    assert set(_statuses(single).values()) == {"on_time"}


@pytest.mark.parametrize("checkpoint", [None, "cp.door"])
def test_fixture_page_matches_the_browser_model(tmp_path, checkpoint):
    """Runs the real game.js (and the beat recorder) under node with a fake clock and DOM."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness, recorder = tmp_path / "harness.js", tmp_path / "recorder.js"
    harness.write_text(NODE_HARNESS)
    recorder.write_text(sb.BEAT_RECORDER_SCRIPT)
    start, end = (0.0, 90.0) if checkpoint is None else (30.0, 67.5)
    trace = rc.sliced_session(FIXTURE / "session", tmp_path / "slice", start, end)
    result = subprocess.run([node, str(harness), str(recorder), str(FIXTURE / "game.js"), str(FIXTURE / "story.json"),
                             str(trace / "input.jsonl"), checkpoint or "", str(end - start)],
                            capture_output=True, text=True, timeout=60, check=True)
    page = [(b["kind"], b["id"], b["text"], b["performance_ms"] / 1000) for b in json.loads(result.stdout)]
    assert page[0][:3] == ("probe", "", "assigned before load")
    events = [json.loads(line) for line in (trace / "input.jsonl").read_text().splitlines()]
    model = FixtureBrowser().play(checkpoint, events, end - start)
    assert [beat[:3] for beat in page[1:]] == [(b["kind"], b["id"], b["text"]) for b in model]
    for beat, expected in zip(page[1:], model):
        assert abs(beat[3] - expected["t"]) < 0.05, (beat, expected)


def test_a_cinematic_contract_times_every_cut_and_scores_shots_by_id():
    contract = {"source_mode": "cinematic", "observable_requirements": [], "shot_list": [
        {"id": "shot-01", "start_seconds": 0.0, "end_seconds": 2.0},
        {"id": "shot-02", "start_seconds": 2.0, "end_seconds": 5.5},
        {"id": "shot-03", "start_seconds": 5.5, "end_seconds": 9.0}]}
    timeline = sb.derive_timeline(contract)
    shots = [beat for beat in timeline["beats"] if beat["kind"] == "shot"]
    assert [(b["id"], b["t_ref"], b["window_s"]) for b in shots] == [
        ("shot-01", 0.0, [0.0, 0.5]), ("shot-02", 2.0, [1.5, 2.5]), ("shot-03", 5.5, [5.0, 6.0])]
    emitted = [{"kind": "shot", "id": "shot-01", "text": "", "t": 0.05},
               {"kind": "shot", "id": "shot-02", "text": "", "t": 2.1},
               {"kind": "shot", "id": "shot-03", "text": "", "t": 7.2}]
    report = sb.score_beats(timeline["beats"], emitted, horizon=10.0)
    statuses = {item["id"]: item["status"] for item in report["items"]}
    assert statuses == {"shot-01": "on_time", "shot-02": "on_time", "shot-03": "late"}
    assert sb.derive_timeline({**contract, "source_mode": "gameplay"})["beats"] == []
