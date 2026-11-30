"""The builder's own checks: rule probes and controls count on the build as it stands."""
from __future__ import annotations

import json

import pytest

from bench_builder import self_check
from bench_builder.builder_progress import BuilderProgressService


@pytest.fixture
def run(tmp_path):
    run = tmp_path / "task/run"
    contract = run / "public-inputs/video_agent/analysis/game_design.json"
    contract.parent.mkdir(parents=True)
    contract.write_text(json.dumps({
        "observable_requirements": [
            {"id": "r1", "category": "gameplay", "acceptance": "Ashina Cross winds up for 2.8 s"},
            {"id": "r2", "category": "visual", "acceptance": "A red player"}],
        "rule_probes": [
            {"id": "p1", "requirement_id": "r1", "checkpoint": None, "inputs": [], "duration_seconds": 5,
             "expect": [{"kind": "state", "path": "boss.windup_seconds", "op": "approx", "value": 2.8, "at": 3}]},
            {"id": "p2", "requirement_id": "r2", "checkpoint": None, "inputs": [], "duration_seconds": 5,
             "observe": "The player is red."}],
        "player_camera": {"mode": "third_person", "hfov_deg": 60, "eye_height_m": 2.2}}), encoding="utf-8")
    (run / "candidate").mkdir(parents=True)
    (run / "candidate/index.html").write_text("<canvas></canvas>", encoding="utf-8")
    (run / "result.json").write_text(json.dumps({"build": {"completion_threshold_percent": 100}}), encoding="utf-8")
    return run


def _report(service, request_id):
    return service.update_progress(request_id=request_id, preview={"mode": "none"}, checks=[
        {"requirement_id": "r1", "status": "passed", "reason": "winds up"},
        {"requirement_id": "r2", "status": "passed", "reason": "red"}])


def test_only_scored_probes_gate_their_requirements(run):
    contract = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())
    assert self_check.scored_probes(contract) == {"r1": ["p1"]}   # an observe-only probe is not scored
    assert self_check.probe_gate(contract, run / "candidate", "v1") == {"r1": "p1 not run on this build"}
    self_check.record_probes(run / "candidate", "v1", [{"id": "p1", "verdict": "fail", "reason": "wind-up 0.4 s"}], "out")
    assert self_check.probe_gate(contract, run / "candidate", "v1") == {"r1": "p1 fail: wind-up 0.4 s"}
    self_check.record_probes(run / "candidate", "v1", [{"id": "p1", "verdict": "pass", "reason": "ok"}], "out")
    assert self_check.probe_gate(contract, run / "candidate", "v1") == {}
    assert self_check.probe_gate(contract, run / "candidate", "v2") == {"r1": "p1 not run on this build"}


def test_a_probed_requirement_takes_its_status_from_its_probes_on_this_build(run):
    service = BuilderProgressService(run)
    version = service.get_progress()["current_version"]
    first = _report(service, "first")
    statuses = {row["requirement_id"]: row["status"] for row in service.get_progress()["checks"]}
    assert statuses == {"r1": "partial", "r2": "passed"} and first["progress"]["passed"] == 1
    assert any(warning.startswith("r1: counted once their rule probes pass") for warning in first["progress"]["warnings"])
    # Passing probes are the pass: nothing has to be reported again.
    self_check.record_probes(run / "candidate", version, [{"id": "p1", "verdict": "pass"}], "out")
    now = service.get_progress()
    assert now["progress"]["passed"] == 2
    row = next(row for row in now["checks"] if row["requirement_id"] == "r1")
    assert row["status"] == "passed" and row["evidence"] == [{"source_path": self_check.PROBES, "build_version": version}]
    # Any change to the game is a new build: the pass waits for the probes again.
    (run / "candidate/index.html").write_text("<canvas id=changed></canvas>", encoding="utf-8")
    now = service.get_progress()
    assert now["current_version"] != version and now["progress"]["passed"] == 1
    assert {row["requirement_id"]: row["status"] for row in now["checks"]}["r1"] == "partial"


def test_completion_needs_the_target_the_probes_and_controls_from_load_on_this_build(run):
    service = BuilderProgressService(run)
    version = service.get_progress()["current_version"]
    _report(service, "first")
    findings = self_check.completion_findings(run)
    assert "1 of 2 requirements passed" in findings and "r1: p1 not run on this build" in findings
    assert "`controls_check` (no checkpoint" in findings
    self_check.record_probes(run / "candidate", version, [{"id": "p1", "verdict": "pass"}], "out")
    # A check from a checkpoint is not what a player meets: only one from load counts.
    self_check.record_controls(run / "candidate", version, "fight", {"checks": [{"id": "mouse_look", "verdict": "pass"}]}, "o")
    assert "has not run on this build" in self_check.completion_findings(run)
    stuck = self_check.record_controls(run / "candidate", version, "", {"checks": [
        {"id": "mouse_look", "verdict": "fail"}, {"id": "move_forward", "verdict": "fail"}]}, "o")
    assert stuck["playable"] is False
    findings = self_check.completion_findings(run)
    assert "found no key or mouse input" in findings and "opening cinematic" in findings
    assert "requirements passed" not in findings   # the probe passed, so the ledger meets the target now
    self_check.record_controls(run / "candidate", version, "", {"checks": [{"id": "mouse_look", "verdict": "pass"}]}, "o")
    assert self_check.completion_findings(run) is None
    (run / "candidate/index.html").write_text("<canvas id=changed></canvas>", encoding="utf-8")
    findings = self_check.completion_findings(run)
    assert "p1 not run on this build" in findings and "has not run on this build" in findings
