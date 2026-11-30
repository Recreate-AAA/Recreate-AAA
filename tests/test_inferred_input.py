"""Inputs read from the footage: the replayed trace of gameplay footage that comes without a recorded one."""
from __future__ import annotations

import json

import pytest

from bench_builder import inferred_input as inferred
from bench_builder import video_agent_inventory as inventory

TIMELINE = {
    "controls": {"attack": "Mouse0", "guard": "Mouse2", "dodge": "ShiftLeft", "forward": "KeyW"},
    "mouse_deg_per_px": 0.1,
    "control": [{"start": 1.0, "end": 3.0, "camera": "mouse"}],
    "actions": [{"t": 1.2, "action": "forward", "hold": 1.0}, {"t": 1.5, "action": "attack"},
                {"t": 1.7, "action": "guard", "hold": 0.8}, {"t": 2.5, "action": "dodge"}],
}
GAMEPLAY = {"source_mode": "gameplay", "input_videos": [{"duration_seconds": 3.0}],
            "player_camera": {"mode": "third_person", "hfov_deg": 90, "eye_height_m": 2.0}}


def _package(tmp_path, design: dict):
    package = tmp_path / "task" / "video_agent"
    (package / "analysis").mkdir(parents=True)
    (package / "analysis" / "game_design.json").write_text(json.dumps(design), encoding="utf-8")
    return package


def test_gameplay_footage_without_a_recorded_trace_owes_a_timeline(tmp_path):
    package = _package(tmp_path, GAMEPLAY)
    assert inferred.required(package, GAMEPLAY)
    assert inferred.pending(package, GAMEPLAY)[0].startswith("input_timeline: missing.")
    assert not inferred.required(package, {**GAMEPLAY, "source_mode": "cinematic"})
    assert inferred.pending(package, {**GAMEPLAY, "input_timeline": TIMELINE}) == []
    # A recorded trace is replayed as it is; the session this module writes is not one.
    written = tmp_path / "task" / "recordings" / inferred.FOLDER
    written.mkdir(parents=True)
    (written / "input.jsonl").write_text('{"event":"key_press"}\n')
    (written / "session_metadata.json").write_text("{}")
    assert inferred.required(package, GAMEPLAY) and inferred.recorded_folder(tmp_path / "task") is None
    recorded = tmp_path / "task" / "recordings" / "play"
    recorded.mkdir(parents=True)
    (recorded / "input.jsonl").write_text('{"event":"key_press"}\n')
    assert not inferred.required(package, GAMEPLAY) and inferred.recorded_folder(tmp_path / "task") == "play"


@pytest.mark.parametrize("change, message", [
    (lambda t: t["controls"].update(attack="LeftClick"), "controls bind KeyboardEvent.code values"),
    (lambda t: t.update(mouse_deg_per_px=5), "mouse_deg_per_px is the look sensitivity"),
    (lambda t: t["control"].append({"start": 2.5, "end": 2.9, "camera": "mouse"}), "control intervals overlap"),
    (lambda t: t["control"][0].update(camera="free"), "camera is one of mouse, auto, none"),
    (lambda t: t["control"][0].update(end=9.0), "control[0] needs 0 <= start < end within the video"),
    (lambda t: t["actions"].append({"t": 2.0, "action": "parry"}), "actions name actions controls does not bind: parry"),
    (lambda t: t["actions"].append({"t": 0.1, "action": "attack"}), "1 action(s) fall outside every control interval"),
    (lambda t: t["actions"].append({"t": 2.0, "action": "attack", "hold": 99}), "need a time t within the video"),
])
def test_a_timeline_says_what_it_lacks(tmp_path, change, message):
    timeline = json.loads(json.dumps(TIMELINE))
    change(timeline)
    lines = inferred.pending(_package(tmp_path, GAMEPLAY), {**GAMEPLAY, "input_timeline": timeline})
    assert any(message in line for line in lines), lines


def test_a_sparse_reading_of_a_long_fight_is_not_enough(tmp_path):
    design = {**GAMEPLAY, "input_videos": [{"duration_seconds": 120.0}],
              "input_timeline": {**TIMELINE, "control": [{"start": 0.0, "end": 100.0, "camera": "auto"}]}}
    lines = inferred.pending(_package(tmp_path, design), design)
    assert any("only 4 action(s) in 100 s of control" in line for line in lines)


def test_the_trace_presses_what_was_read_and_turns_as_the_footage_turns():
    motion = {"fps": 6.0, "rows": [
        {"t": 0.5, "pan": 0.5, "tilt": 0.0, "confidence": 0.9},               # before the player steers
        {"t": 1.5, "pan": 0.1, "tilt": 0.02, "confidence": 0.9},              # 0.1 * 90 / 6 / 0.1 = 15 px right
        {"t": 1.7, "pan": 0.1, "tilt": 0.0, "confidence": 0.1},               # too few blocks matched
        {"t": 2.0, "pan": -0.1, "tilt": 0.0, "confidence": 0.9, "cut": True},  # a cut is not a turn
        {"t": 2.2, "pan": -0.04, "tilt": 0.0, "confidence": 0.9}]}            # 6 px left
    events = inferred.trace(TIMELINE, motion, 90.0, (1280, 720))
    kinds = [(round(e["time_ns"] / 1e9, 2), e["event"], e.get("code") or e.get("button")) for e in events]
    assert kinds[0] == (1.0, "pointer_lock", None)
    assert (1.2, "key_press", "KeyW") in kinds and (2.2, "key_release", "KeyW") in kinds
    assert (1.5, "mouse_press", 0) in kinds and (1.6, "mouse_release", 0) in kinds
    assert (1.7, "mouse_press", 2) in kinds and (2.5, "mouse_release", 2) in kinds
    assert (2.5, "key_press", "ShiftLeft") in kinds and (2.6, "key_release", "ShiftLeft") in kinds
    guard = next(e for e in events if e["event"] == "mouse_press" and e["button"] == 2)
    assert guard["buttons"] == 2 and guard["canvas_x"] == 640 and guard["pointer_locked"] is True
    moves = [(round(e["time_ns"] / 1e9, 1), e["dx"], e["dy"], e["buttons"]) for e in events if e["event"] == "mouse_move"]
    # Tilting up moves the mouse up; each move carries the buttons held then (the attack at 1.5, the guard at 2.2).
    assert moves == [(1.5, 15.0, -3.0, 1), (2.2, -6.0, 0.0, 2)]
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert events == sorted(events, key=lambda e: e["time_ns"])
    shift = next(e for e in events if e.get("code") == "ShiftLeft")
    assert shift["key"] == "Shift" and shift["keycode"] == 16


def test_the_video_agent_status_asks_for_the_timeline(tmp_path, monkeypatch):
    package = _package(tmp_path, GAMEPLAY)
    monkeypatch.setattr(inventory, "_status", lambda *_: {"ready": True, "pending": ["other work"], "counts": {}})
    status = inventory.inventory_status(package / "samples", package / "analysis")
    assert status["pending"][0].startswith("input_timeline: missing.") and not status["ready"]


def test_the_inferred_session_is_prepared_like_a_recorded_one(tmp_path):
    from bench_builder.video_build_task import prepare_gameplay_task
    from tests.test_video_build_task import CONTRACT, _video_task

    contract = {**CONTRACT, **GAMEPLAY, "shot_list": [], "input_timeline": TIMELINE}
    package = _video_task(tmp_path, contract)
    (package / "video_agent" / "analysis" / "motion_track.json").write_text(json.dumps(
        {"fps": 6.0, "rows": [{"t": 1.5, "pan": 0.1, "tilt": 0.0, "confidence": 0.9}]}))
    session = inferred.write_session(package)
    metadata = json.loads((session / "session_metadata.json").read_text())
    assert session.name == "inferred" and (session / "recording.mp4").is_file()
    assert metadata["input"]["inferred"] is True and metadata["source"]["kind"] == "gameplay"
    assert metadata["input"]["event_counts"]["mouse_move"] == 1
    lines = (session / "input.jsonl").read_text().splitlines()
    assert len(lines) == metadata["input"]["event_count"] and json.loads(lines[0])["event"] == "pointer_lock"
    prepare_gameplay_task(package, inferred.RECORDING_ID)
    assert json.loads((package / "development/drafts/default/selection.json").read_text()) == {
        "recording_ids": [inferred.RECORDING_ID], "recording_mode": "session"}
    # No timeline, no replay: the build does not start from a guess.
    (package / "video_agent" / "analysis" / "game_design.json").write_text(json.dumps({**contract, "input_timeline": None}))
    with pytest.raises(ValueError, match="no complete input_timeline"):
        inferred.write_session(package)
