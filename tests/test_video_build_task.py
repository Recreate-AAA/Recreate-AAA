import json
import shutil
from pathlib import Path

import pytest

from bench_builder.development_inputs import freeze
from bench_builder.program_bench import load_task
from bench_builder.video_build_task import VideoBuildTaskError, prepare_cinematic_task
from bench_builder.video_recreation import (create_video_project, materialize_video_clip, prepare_video_project,
                                           update_gameplay_brief)
from tests.test_video_recreation import _synthetic_mp4

CONTRACT = {
    "source_mode": "cinematic",
    "shot_list": [{"id": "shot-01", "start_seconds": 0.0, "end_seconds": 1.4, "evidence_refs": ["ev.1"]},
                  {"id": "shot-02", "start_seconds": 1.4, "end_seconds": 3.0, "evidence_refs": ["ev.2"]}],
    "reference_checkpoints": [{"id": "shot-01", "description": "Causeway at dusk"},
                              {"id": "shot-02", "description": "Alley turn"}],
    "observable_requirements": [],
}
SETTINGS = {"recommended_clip_seconds": 30, "frame_interval_seconds": 1.0, "frame_width": 640, "frame_height": 360,
            "sampling_strategy": "uniform", "generate_gameplay_md": False, "gameplay_language": "english"}


def _video_task(tmp_path: Path, contract: dict, *, wiki: bool = True) -> Path:
    source = _synthetic_mp4(tmp_path / "source.mp4")
    project = create_video_project(task_root=tmp_path / "tasks", name="Night Chase", engine="webgame",
                                   upload_name="chase.mp4", upload_bytes=source.read_bytes())
    project = materialize_video_clip(project, start_seconds=0.0, end_seconds=3.0)
    project = update_gameplay_brief(project, "An original pursuit game: invent the crew and the city.")
    _project, task, _artifacts = prepare_video_project(project, processor_id="ffmpeg_frames_v1", settings=SETTINGS)
    package = task.package_dir
    analysis = package / "video_agent" / "analysis"
    analysis.mkdir(parents=True, exist_ok=True)
    (analysis / "game_design.json").write_text(json.dumps(contract))
    (analysis / "GAMEPLAY.md").write_text("# Chase\n")
    if wiki:
        pages = package / "video_agent" / "wiki" / "pages"
        pages.mkdir(parents=True)
        (pages.parent / "manifest.json").write_text("{}")
        (pages / "wiki-1.txt").write_text("Port Meridian")
    return package


def test_a_cinematic_video_task_gets_a_silent_session_and_a_complete_draft(tmp_path):
    from bench_builder.replay_compare_tools import recording_sessions

    package = _video_task(tmp_path, CONTRACT)
    brief = "An original pursuit game: invent the crew and the city."
    task = prepare_cinematic_task(package)
    session = package / "recordings" / "trailer"
    metadata = json.loads((session / "session_metadata.json").read_text())
    assert metadata["schema"] == "gamegym.browser.session.v1" and metadata["status"] == "complete"
    assert metadata["input"]["event_count"] == 0 and (session / "input.jsonl").read_text() == ""
    assert abs(metadata["timing"]["duration_seconds"] - 3.0) < 0.2
    draft = package / "development/drafts/default"
    assert json.loads((draft / "selection.json").read_text()) == {
        "recording_ids": ["imported-trailer"], "recording_mode": "session"}
    files = draft / "files"
    design = json.loads((files / "video_agent/analysis/game_design.json").read_text())
    assert design == CONTRACT
    assert (files / "wiki/pages/wiki-1.txt").read_text() == "Port Meridian"
    checkpoints = json.loads((files / "checkpoints.json").read_text())
    assert [c["id"] for c in checkpoints["checkpoints"]] == ["clip-start", "shot-01", "shot-02"]
    assert checkpoints["recordings"] == {"imported-trailer": "clip-start"}
    instruction = (files / "instruction.md").read_text()
    assert "Trailer mode (scored)" in instruction and "2 shots" in instruction and "Never put the" in instruction
    # The recipe's brief is kept, last, and wins on look, identity and play mode.
    assert brief and instruction.rstrip().endswith(brief.strip()) and "the brief wins" in instruction

    # A build freezes the draft: the session arrives as a replayable recording next to the contract.
    revision = freeze(task, "default")
    assert (revision / "files/video_agent/analysis/game_design.json").is_file()
    run = tmp_path / "run"
    (run / "public-inputs/recordings").mkdir(parents=True)
    shutil.copytree(session, run / "public-inputs/recordings/imported-trailer")
    assert [path.name for path in recording_sessions(run)] == ["imported-trailer"]

    # Refreshing after a new Video Agent pass rewrites the draft, keeps one session and one brief.
    prepare_cinematic_task(package)
    assert sorted(p.name for p in (package / "recordings").iterdir()) == ["trailer"]
    assert (files / "instruction.md").read_text() == instruction


def test_gameplay_footage_without_an_input_trace_is_refused(tmp_path):
    package = _video_task(tmp_path, {**CONTRACT, "source_mode": "gameplay"}, wiki=False)
    with pytest.raises(VideoBuildTaskError, match="recorded input"):
        prepare_cinematic_task(package)
    assert not (package / "recordings" / "trailer").exists()


def test_title_cards_are_left_out_of_a_cinematic_task(tmp_path):
    contract = {**CONTRACT, "object_catalog": [{"type_id": "ui_title"}, {"type_id": "env_causeway"}],
                "shot_list": [{**CONTRACT["shot_list"][0], "subjects": ["env_causeway"], "requirement_ids": ["shot-01.cut"]},
                              {**CONTRACT["shot_list"][1], "subjects": ["ui_title"], "requirement_ids": ["shot-02.text1"]}],
                "observable_requirements": [{"id": "shot-01.cut", "target_type_ids": []},
                                            {"id": "shot-02.text1", "target_type_ids": ["ui_title"]}]}
    package = _video_task(tmp_path, contract, wiki=False)
    prepare_cinematic_task(package, non_game_types=["ui_title"])
    files = package / "development/drafts/default/files"
    # The contract is unchanged (the review leaves non-game time out); the instruction says what to skip.
    design = json.loads((files / "video_agent/analysis/game_design.json").read_text())
    assert design == contract
    instruction = (files / "instruction.md").read_text()
    assert "Only the game itself" in instruction and "`shot-02` 1.4-3 s" in instruction


def test_a_gameplay_video_task_hands_its_contract_and_measurements_to_the_build(tmp_path):
    from bench_builder.video_build_task import prepare_gameplay_task, write_silent_session

    contract = {**CONTRACT, "source_mode": "gameplay", "shot_list": [],
                "player_camera": {"mode": "first_person", "hfov_deg": 75, "eye_height_m": 1.7},
                "places": [{"id": "hall", "kind": "rooms", "rooms": [{"id": "a"}]}]}
    package = _video_task(tmp_path, contract)
    analysis = package / "video_agent" / "analysis"
    for name in ("space_track.json", "motion_track.json", "audio_track.json"):
        (analysis / name).write_text("{}")
    (analysis / "feel_track.json").write_text(json.dumps({
        "schema": "gamedevbench.feel-track.v1", "summary": "measured", "seconds": [],
        "look": {"lag_s": 0.1, "hfov_deg": 75, "curve": [
            {"from": 0.75, "to": 1.0, "deg_per_s": 80.0, "upper_deg_per_s": 100.0, "samples": 40}]},
        "feedback": {"e": {"presses": 17, "share": 0.65, "area": [0.84, 0.61], "responds": True}}}))
    with pytest.raises(VideoBuildTaskError, match="not in the video project"):
        prepare_gameplay_task(package, "imported-play")
    write_silent_session(package / "reference_video" / "clip.mp4", package / "recordings" / "play",
                         title="Night Chase", url="")
    task = prepare_gameplay_task(package, "imported-play")
    draft = package / "development/drafts/default"
    assert json.loads((draft / "selection.json").read_text()) == {
        "recording_ids": ["imported-play"], "recording_mode": "session"}
    files = draft / "files"
    # Everything the Video Agent wrote and measured travels with the build, and so does the saved Wiki.
    assert {p.name for p in (files / "video_agent" / "analysis").iterdir()} == {
        "GAMEPLAY.md", "game_design.json", "space_track.json", "motion_track.json", "audio_track.json",
        "feel_track.json"}
    assert (files / "wiki" / "pages" / "wiki-1.txt").read_text() == "Port Meridian"
    instruction = (files / "instruction.md").read_text()
    assert "## Space (build it to size" in instruction and "## Motion and sound" in instruction
    # What the recorded hands measured reaches the builder as numbers to build to.
    assert "## Feel and feedback" in instruction and "0.75-1: 80" in instruction and "`feedback_check`" in instruction
    assert "buildRooms(place)" in instruction and "An original pursuit game" in instruction
    revision = freeze(load_task(package))
    assert (revision / "files" / "video_agent" / "analysis" / "game_design.json").is_file()
    assert task.task_id == load_task(package).task_id
    with pytest.raises(VideoBuildTaskError, match="cinematic"):
        (analysis / "game_design.json").write_text(json.dumps(CONTRACT))
        prepare_gameplay_task(package, "imported-play")
