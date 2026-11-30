from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from PIL import Image
import pytest

from bench_builder import video_agent_inventory as inventory
from bench_builder.video_agent_goal_runner import VideoAgentRunnerConfig, run_video_agent_goal_loop
from bench_builder.video_agent_tools import create_video_agent_mcp_server
from test_video_agent_tools import _service


def _workflow(tmp_path):
    video = _service(tmp_path)
    analysis = video.package_dir / "analysis"
    analysis.mkdir()
    return inventory.VideoInventoryService(video, analysis)


def test_agent_selects_checkpoints_and_optional_native_regions_are_reused(tmp_path):
    workflow = _workflow(tmp_path)
    plan = workflow.get_inventory_status()
    assert plan["ready"] is False
    assert plan["checkpoints"] == []
    checkpoint = workflow.inspect_checkpoint(video="video-0001", timestamp_seconds=1, include_regions=True)
    assert checkpoint["frame"]["image_size"] == [320, 180]
    coverage = Image.new("1", (320, 180))
    for region in checkpoint["regions"]:
        bounds = region["source_bbox_xyxy"]
        with Image.open(workflow.video.package_dir / region["path"]) as image:
            assert list(image.size) == [bounds[2] - bounds[0], bounds[3] - bounds[1]]
        coverage.paste(1, tuple(bounds))
    assert coverage.getextrema() == (1, 1)
    before = sorted(workflow.video.samples_dir.rglob("*.png"))
    assert workflow.inspect_checkpoint(checkpoint["checkpoint_id"]) == checkpoint
    assert sorted(workflow.video.samples_dir.rglob("*.png")) == before
    event = workflow.inspect_checkpoint(video="video-0001", timestamp_seconds=1.1)
    assert event["timestamp_seconds"] == pytest.approx(1.1)


def test_va_registers_inventory_tools_but_builder_keeps_sampling_only(tmp_path):
    workflow = _workflow(tmp_path)
    va = create_video_agent_mcp_server(workflow.video, workflow.analysis_dir)
    assert {t.name for t in asyncio.run(va.list_tools())} == {
        "get_video_metadata", "sample_frames", "get_inventory_status", "inspect_checkpoint", "detect_objects",
        "measure_view", "measure_camera_motion", "measure_room", "scan_walkthrough"}


def test_parallel_checkpoint_calls_preserve_each_ledger_update(tmp_path):
    workflow = _workflow(tmp_path)
    # Separate service instances model independent native subagents with their own locks.
    services = [inventory.VideoInventoryService(workflow.video, workflow.analysis_dir) for _ in range(3)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda pair: pair[1].inspect_checkpoint(video="video-0001", timestamp_seconds=.5 + pair[0] * .5), enumerate(services)))
    saved = inventory._read(workflow.path)["checkpoints"]
    assert len(saved) == 3
    assert all(c.get("frame") for c in saved)


def test_ledger_lock_serializes_independent_processes_on_first_use(tmp_path):
    ledger = tmp_path / "samples" / "inventory.json"
    script = """
import sys
import time
from pathlib import Path
from bench_builder.video_agent_inventory import _ledger_lock, _read, _save

path = Path(sys.argv[1])
sys.stdin.readline()
for _ in range(20):
    with _ledger_lock(path):
        count = _read(path).get('count', 0)
        time.sleep(.002)
        _save(path, {'count': count + 1})
"""
    workers = []
    try:
        for _ in range(4):
            workers.append(subprocess.Popen(
                [sys.executable, "-c", script, str(ledger)],
                cwd=Path(inventory.__file__).resolve().parents[1],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8",
            ))
        for worker in workers:
            worker.stdin.write("start\n")
            worker.stdin.flush()
        for worker in workers:
            _, error = worker.communicate(timeout=20)
            assert worker.returncode == 0, error
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.communicate(timeout=5)
    assert inventory._read(ledger)["count"] == 80


def _exemplar(workflow, checkpoint):
    design = {"object_catalog": [{"type_id": "object.red", "states": ["visible"],
                                "exemplars": [{"frame_path": checkpoint["frame"]["path"],
                                               "bbox_xyxy": [1, 2, 30, 40]}]}]}
    inventory._save(workflow.analysis_dir / "game_design.json", design)
    return design


@pytest.mark.parametrize("direct_frames", [False, True])
def test_worker_results_preserve_timebase_and_require_explicit_review(tmp_path, monkeypatch, direct_frames):
    workflow = _workflow(tmp_path)
    if direct_frames:
        frame = workflow.video.sample_frames("video-0001", 1.0, 1.2, count=1)["frames"][0]
        checkpoint = {"frame": frame}
        assert workflow.get_inventory_status()["checkpoints"] == []
    else:
        checkpoint = workflow.inspect_checkpoint(video="video-0001", timestamp_seconds=1.1)
    _exemplar(workflow, checkpoint)
    python, model = tmp_path / "python", tmp_path / "model"
    python.touch()
    model.touch()
    monkeypatch.setattr(inventory, "cv_runtime", lambda: (python, model))

    def worker(argv, **kwargs):
        frames = json.loads(Path(argv[2]).read_text())
        assert frames[0]["timestamp_seconds"] == pytest.approx(1.1)
        output = Path(argv[argv.index("--output") + 1])
        output.mkdir()
        (output / "detections.jsonl").write_text(json.dumps({"objects": [
            {"observation_id": "frame-0.detection-0", "type_id": "object.red",
             "bbox_xyxy": [1, 2, 30, 40], "confidence": .99, "identity_status": "proposal"}]}))
        (output / "performance.json").write_text('{"frames":1,"timebase":"source_sample_manifest"}')
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(inventory.subprocess, "run", worker)
    arguments = {"frame_paths": [checkpoint["frame"]["path"]]} if direct_frames else {"checkpoint_ids": [checkpoint["checkpoint_id"]]}
    result = workflow.detect_objects(**arguments)
    proposal = result["checkpoints"][0]["detection"]["objects"][0]
    assert proposal["identity_status"] == "proposal"
    assert "instance_id" not in proposal
    status = workflow.get_inventory_status()
    assert not status["ready"]
    full_status = inventory.inventory_status(workflow.video.samples_dir, workflow.analysis_dir)
    assert any(proposal["proposal_id"] in item for item in full_status["pending"])
    # A second inference creates new proposal IDs; old decisions cannot auto-pass.
    rerun = workflow.detect_objects(**arguments)
    assert rerun["checkpoints"][0]["detection"]["objects"][0]["proposal_id"] != proposal["proposal_id"]
    assert not list(workflow.video.samples_dir.rglob("performance.json"))


def test_invalid_exemplar_and_missing_runtime_do_not_claim_inference(tmp_path, monkeypatch):
    workflow = _workflow(tmp_path)
    checkpoint = workflow.inspect_checkpoint(video="video-0001", timestamp_seconds=1)
    design = _exemplar(workflow, checkpoint)
    design["object_catalog"][0]["exemplars"][0]["bbox_xyxy"] = [0, 0, 640, 360]
    inventory._save(workflow.analysis_dir / "game_design.json", design)
    with pytest.raises(ValueError, match="actual frame pixels"):
        workflow.detect_objects([checkpoint["checkpoint_id"]])
    _exemplar(workflow, checkpoint)
    monkeypatch.setattr(inventory, "cv_runtime", lambda: (tmp_path / "missing-python", tmp_path / "missing-model"))
    with pytest.raises(RuntimeError, match="no detector ran"):
        workflow.detect_objects([checkpoint["checkpoint_id"]])
    assert not inventory._read(workflow.path)["cv_runs"]


def test_status_detects_missing_coverage_and_bundled_appearance():
    ledger = {"checkpoints": [{"checkpoint_id": "cp.1", "frame": {"path": "native.png"},
        "regions": [{"region_id": "cp.1.r1c1"}],
        "detection": {"status": "completed", "objects": [{"proposal_id": "p.1"}]}}]}
    design = {"object_catalog": [{"type_id": "obj", "states": ["visible"]}],
              "reference_instances": [{"instance_id": "i.1", "type_id": "obj"}],
              "observable_requirements": [{"id": "obj.parts", "target_instance_ids": ["i.1"],
                  "category": "visual", "attribute": "eyes_mouth", "expected_observations": ["eyes", "mouth"]}],
              "interval_inventory": [{"checkpoint_id": "cp.1", "regions": [
                  {"region_id": "cp.1.r1c1", "evidence_ref": "E1", "instance_ids": ["i.1"]}],
                  "proposal_reviews": [{"proposal_id": "p.1", "status": "accepted", "instance_id": "i.1"}]}]}
    status = inventory._status(ledger, design)
    assert any("split appearance" in p for p in status["pending"])
    assert any("obj/visible" in p for p in status["pending"])
    design["observable_requirements"][0].update(attribute="eyes", expected_observations=["eyes"])
    design["coverage_matrix"] = [{"type_id": "obj", "state": "visible", "requirement_ids": ["obj.parts"]}]
    assert inventory._status(ledger, design)["ready"]
    design["interval_inventory"][0]["proposal_reviews"] = []
    assert not inventory._status(ledger, design)["ready"]


def test_runner_continues_same_session_when_native_goal_finishes_before_inventory(tmp_path):
    config = VideoAgentRunnerConfig(analysis_dir=tmp_path / "analysis", input_dir=tmp_path / "input",
        overview_dir=tmp_path / "overview", samples_dir=tmp_path / "samples", codex_home=tmp_path / "codex-home",
        mcp_command=("fixture-python", "fixture-tools.py"), max_turns=3)
    for directory in (config.analysis_dir, config.input_dir, config.overview_dir, config.samples_dir):
        directory.mkdir()
    prompts = []
    events = []

    def execute(argv, **kwargs):
        prompts.append(kwargs["input_text"])
        kwargs["on_stdout_line"](json.dumps({"type": "thread.started", "thread_id": "inventory-session"}))
        kwargs["on_stdout_line"](json.dumps({"type": "goal.terminal", "goal_status": "complete"}))
        if len(prompts) > 1:
            assert "resume" in argv and "inventory-session" in argv
        return subprocess.CompletedProcess(argv, 0, "", ""), False

    result = run_video_agent_goal_loop(config, "analyze", turn_executor=execute,
        event_callback=events.append,
        completion_check=lambda: ["cp.1: missing review"] if len(prompts) == 1 else [])
    assert result.status == "completed" and result.turn_count == 2
    assert "detect_objects" in prompts[1] and "cp.1: missing review" in prompts[1]
    assert any(e["type"] == "video_agent.inventory_pending" for e in events)


def _ready_design(workflow):
    frame = workflow.video.sample_frames("video-0001", .5, .7, count=1)["frames"][0]
    design = {
        "player_camera": {"mode": "side_2d"},
        "evidence": [{"id": "e.1", "video_id": "video-0001", "frame_path": frame["path"],
                      "timestamp_seconds": frame["timestamp_seconds"], "image_size": frame["image_size"]}],
        "object_catalog": [{"type_id": "shape", "states": ["visible"]}],
        "reference_instances": [{"instance_id": "i.1", "type_id": "shape", "state": "visible",
                                 "evidence_ref": "e.1", "bbox_xyxy": [0, 0, 20, 20]}],
        "observable_requirements": [{"id": "shape.outline", "priority": "important", "category": "visual",
            "attribute": "outline", "evaluation_unit": "instance", "target_instance_ids": ["i.1"],
            "preconditions": [], "action": "inspect", "expected_observations": ["rectangular outline"],
            "forbidden_observations": [], "acceptance": "matching outline", "evaluation_method": "crop",
            "evidence_status": "observed", "evidence_refs": ["e.1"], "confidence": "medium"}],
        "interval_inventory": [{"id": "survey", "video_id": "video-0001", "evidence_refs": ["e.1"],
                                 "remaining_unknowns": ["Other times uninspected"]}],
        "coverage_matrix": [{"type_id": "shape", "state": "visible", "requirement_ids": ["shape.outline"]}],
        "lifecycle": {"victory_conditions": [{"evidence_status": "not_observed"}],
                      "failure_conditions": [{"evidence_status": "not_observed"}],
                      "restart": {"evidence_status": "not_observed"}},
        # Gameplay footage without a recorded trace: the inputs read from it (bench_builder.inferred_input).
        "input_timeline": {"controls": {"jump": "Space"}, "mouse_deg_per_px": 0.1,
                           "control": [{"start": 0.0, "end": 1.0, "camera": "none"}],
                           "actions": [{"t": 0.5, "action": "jump"}]}}
    return design, frame


def test_skill_contract_can_complete_without_detector_and_rejects_wrong_source_time(tmp_path):
    workflow = _workflow(tmp_path)
    design, frame = _ready_design(workflow)
    inventory._save(workflow.analysis_dir / "game_design.json", design)
    status = workflow.get_inventory_status()
    assert status["ready"], status["pending"]
    assert status["counts"]["checkpoints"] == status["counts"]["proposals"] == 0
    design["evidence"][0]["timestamp_seconds"] = 2.5
    inventory._save(workflow.analysis_dir / "game_design.json", design)
    assert any("video/time" in issue for issue in workflow.get_inventory_status()["pending"])
    design["evidence"][0]["timestamp_seconds"] = frame["timestamp_seconds"]
    design["reference_instances"][0]["bbox_xyxy"][2] = 999
    inventory._save(workflow.analysis_dir / "game_design.json", design)
    assert any("bbox" in issue for issue in workflow.get_inventory_status()["pending"])


def test_taxonomy_is_required_by_new_manifest_without_changing_source_evidence(tmp_path):
    import copy
    from bench_builder.taxonomy import TAXONOMY_VERSION

    workflow = _workflow(tmp_path)
    design, _ = _ready_design(workflow)
    original = copy.deepcopy(design)
    design_path = workflow.analysis_dir / "game_design.json"
    inventory._save(design_path, design)
    # The same unannotated source contract remains valid for a legacy package.
    assert workflow.get_inventory_status()["ready"]

    manifest_path = workflow.video.package_dir / "input-manifest.json"
    manifest = inventory._read(manifest_path)
    manifest["taxonomy_version"] = TAXONOMY_VERSION
    inventory._save(manifest_path, manifest)
    pending = workflow.get_inventory_status()
    assert not pending["ready"]
    assert any("bound input manifest" in issue for issue in pending["pending"])
    assert any("shape.outline.taxonomy" in issue for issue in pending["pending"])

    design["taxonomy_version"] = TAXONOMY_VERSION
    design["observable_requirements"][0]["taxonomy"] = {
        "primary_domain": "visuals.assets", "level": "structure",
        "requirement_group_id": "shape_appearance", "secondary_domains": [],
    }
    inventory._save(design_path, design)
    before = design_path.read_bytes()
    ready = workflow.get_inventory_status()
    assert ready["ready"], ready["pending"]
    assert design_path.read_bytes() == before
    stripped = copy.deepcopy(inventory._read(design_path))
    del stripped["taxonomy_version"]
    del stripped["observable_requirements"][0]["taxonomy"]
    assert stripped == original  # IDs, category, scope, acceptance and evidence all survive.

    # A taxonomy label never replaces the old category's atomicity rules.
    design["observable_requirements"][0]["expected_observations"].append("second attribute")
    inventory._save(design_path, design)
    assert any("split appearance" in issue for issue in workflow.get_inventory_status()["pending"])
    design["observable_requirements"][0]["expected_observations"].pop()

    del design["taxonomy_version"]
    del design["observable_requirements"][0]["taxonomy"]
    inventory._save(design_path, design)
    assert not workflow.get_inventory_status()["ready"]
    for invalid in (None, "unsupported"):
        manifest["taxonomy_version"] = invalid
        inventory._save(manifest_path, manifest)
        status = workflow.get_inventory_status()
        assert not status["ready"]
        assert any("input-manifest.json.taxonomy_version" in issue for issue in status["pending"])


def test_reopened_v1_package_keeps_its_pinned_taxonomy(tmp_path):
    from bench_builder.taxonomy import TAXONOMY_VERSION

    workflow = _workflow(tmp_path)
    design, _ = _ready_design(workflow)
    design["taxonomy_version"] = "gamedev-requirements-v1-draft"
    design["observable_requirements"][0]["taxonomy"] = {
        "primary_domain": "visuals.assets", "level": "structure",
        "requirement_group_id": "shape_appearance", "secondary_domains": [],
    }
    path = workflow.analysis_dir / "game_design.json"
    inventory._save(path, design)
    manifest_path = workflow.video.package_dir / "input-manifest.json"
    manifest = inventory._read(manifest_path)
    manifest["taxonomy_version"] = design["taxonomy_version"]
    inventory._save(manifest_path, manifest)
    before = path.read_bytes()
    assert workflow.get_inventory_status()["ready"]
    assert path.read_bytes() == before
    manifest["taxonomy_version"] = TAXONOMY_VERSION
    inventory._save(manifest_path, manifest)
    assert not workflow.get_inventory_status()["ready"]
    assert path.read_bytes() == before


def test_runner_repairs_missing_taxonomy_before_handoff_in_same_session(tmp_path):
    from bench_builder.taxonomy import TAXONOMY_VERSION

    workflow = _workflow(tmp_path)
    design, _ = _ready_design(workflow)
    design["taxonomy_version"] = TAXONOMY_VERSION
    inventory._save(workflow.analysis_dir / "game_design.json", design)
    config = VideoAgentRunnerConfig(
        analysis_dir=workflow.analysis_dir, input_dir=workflow.video.package_dir / "input",
        overview_dir=workflow.video.package_dir / "overview",
        samples_dir=workflow.video.samples_dir, codex_home=tmp_path / "codex-home",
        mcp_command=("fixture-python", "fixture-tools.py"), max_turns=3,
    )
    prompts = []

    def execute(argv, **kwargs):
        prompts.append(kwargs["input_text"])
        if len(prompts) == 2:
            assert "resume" in argv and "taxonomy-session" in argv
            assert "shape.outline.taxonomy" in prompts[-1]
            design["observable_requirements"][0]["taxonomy"] = {
                "primary_domain": "visuals.assets", "level": "structure",
                "requirement_group_id": "shape_appearance", "secondary_domains": [],
            }
            inventory._save(workflow.analysis_dir / "game_design.json", design)
        kwargs["on_stdout_line"](json.dumps({"type": "thread.started", "thread_id": "taxonomy-session"}))
        kwargs["on_stdout_line"](json.dumps({"type": "goal.terminal", "goal_status": "complete"}))
        return subprocess.CompletedProcess(argv, 0, "", ""), False

    result = run_video_agent_goal_loop(
        config, "analyze", turn_executor=execute,
        completion_check=lambda: workflow.get_inventory_status()["pending"],
    )
    assert result.status == "completed" and result.turn_count == 2
    assert workflow.get_inventory_status()["ready"]


def test_cinematic_shot_list_must_tile_the_clip_cite_evidence_label_content_and_have_checkpoints():
    from bench_builder.video_agent_inventory import shot_list_pending

    evidence = {"ev.s1", "ev.s2"}
    good = {"shot_list": [
        {"id": "shot-01", "start_seconds": 0.0, "end_seconds": 2.4, "content": "non_game", "evidence_refs": ["ev.s1"]},
        {"id": "shot-02", "start_seconds": 2.4, "end_seconds": 5.0, "content": "game", "evidence_refs": ["ev.s2"]}],
        "reference_checkpoints": [{"id": "shot-01"}, {"id": "shot-02"}]}
    assert shot_list_pending(good, evidence) == []
    assert shot_list_pending({}, evidence) == ["shot_list: a cinematic source needs one entry per shot"]
    gap = {**good, "shot_list": [good["shot_list"][0], {**good["shot_list"][1], "start_seconds": 3.0}]}
    assert any("tile the clip" in item for item in shot_list_pending(gap, evidence))
    order = {**good, "shot_list": [good["shot_list"][0], {**good["shot_list"][1], "id": "shot-07"}]}
    assert any("expected shot-02" in item for item in shot_list_pending(order, evidence))
    unknown = {**good, "shot_list": [good["shot_list"][0], {**good["shot_list"][1], "evidence_refs": ["ev.x"]}]}
    assert any("cite evidence" in item for item in shot_list_pending(unknown, evidence))
    unlabelled = {**good, "shot_list": [good["shot_list"][0], {k: v for k, v in good["shot_list"][1].items()
                                                               if k != "content"}]}
    assert shot_list_pending(unlabelled, evidence) == [
        "shot-02: set content to game, or non_game for a title/logo/platform/rating card"]
    no_checkpoint = {**good, "reference_checkpoints": [{"id": "shot-01"}]}
    assert shot_list_pending(no_checkpoint, evidence) == ["reference_checkpoints: add one per shot (missing shot-02)"]
