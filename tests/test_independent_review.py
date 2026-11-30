import dataclasses
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from bench_builder import independent_review as review
from bench_builder.build_progress import read_build_progress
from bench_builder.builder_progress import BuilderProgressService
from bench_builder.builder_progress_tools import prepare_builder_progress_prompt


@pytest.fixture(autouse=True)
def no_play_ceilings(tmp_path, monkeypatch):
    """Tests never read a calibration file a developer measured into the package."""
    monkeypatch.setattr(review, "PLAY_CEILINGS_FILE", tmp_path / "play_ceilings.json")


@pytest.fixture
def run(tmp_path):
    run = tmp_path / "task/run"
    contract = run / "public-inputs/video_agent/analysis/game_design.json"
    contract.parent.mkdir(parents=True)
    contract.write_text(json.dumps({"observable_requirements": [
        {"id": "hud.objective", "category": "ui", "acceptance": "Tracker reads Follow Jackie.",
         "evidence_refs": ["ev.r01.t7.5", "ev.r02.t31.5"]},
        {"id": "v.hands", "category": "visual", "acceptance": "Hands at bottom centre",
         "evidence_refs": ["ev.r12.t31.5"]},
        {"id": "late.door", "category": "visual", "acceptance": "Grey slatted door", "evidence_refs": ["ev.r9.t50"]},
        {"id": "global.style", "category": "visual", "acceptance": "Teal garage palette"},
    ]}), encoding="utf-8")
    (run / "candidate/verification/replay-compare/20261021T150000").mkdir(parents=True)
    (run / "candidate/index.html").write_text("<html></html>")
    return run


def _frame(seed):
    """A 640x360 frame of random coloured blocks (a stand-in for decoded footage)."""
    rng = np.random.default_rng(seed)
    image = np.zeros((360, 640, 3), np.float32)
    for _ in range(12):
        x0, y0 = int(rng.integers(0, 540)), int(rng.integers(0, 280))
        image[y0:y0 + int(rng.integers(30, 150)), x0:x0 + int(rng.integers(40, 200))] = rng.random(3)
    return (image * 255).astype(np.uint8)


def _packet(run, rows):
    requirements = tuple({"id": r["id"], "category": r.get("category"), "attribute": r.get("attribute", r["id"]),
                          "acceptance": r.get("acceptance", ""), "times": review.requirement_times(r),
                          "pairs": []} for r in rows)
    return review.ReviewPacket(run / "packet", 60.0, tuple(float(t) for t in range(0, 61, 5)), requirements)


def test_fidelity_windows_join_the_contract_once_through_the_additions_file(run):
    assert review.ensure_fidelity_additions(run, 65.0) == 3
    assert review.ensure_fidelity_additions(run, 65.0) == 0
    rows, _ = BuilderProgressService(run).contract()
    ids = [r["id"] for r in rows["observable_requirements"]]
    assert ids[-3:] == ["fidelity.replay.000-030", "fidelity.replay.030-060", "fidelity.replay.060-065"]
    assert review.requirement_times(rows["observable_requirements"][-1]) == [60.0, 65.0]
    progress = BuilderProgressService(run).get_progress()["progress"]
    assert progress["total"] == 7 and progress["pending"] == 7
    prompt, _ = prepare_builder_progress_prompt("P", run_dir=run, candidate=run / "candidate",
                                                public=run / "public-inputs", plugin_id="own-agent", resume=False)
    assert "User-expanded requirement scope" not in prompt


def test_fidelity_window_needs_replay_compare_evidence_to_pass(run):
    review.ensure_fidelity_additions(run, 30.0)
    service = BuilderProgressService(run)
    replay = run / "candidate/verification/replay-compare/20261021T150000/sheet-01.jpg"
    Image.new("RGB", (8, 8), "teal").save(replay)
    Image.new("RGB", (8, 8), "teal").save(run / "candidate/verification/picked.png")
    version = service.get_progress()["current_version"]
    first = service.update_progress("a", preview={"mode": "none"}, checks=[{
        "requirement_id": "fidelity.replay.000-030", "status": "passed", "reason": "looks right",
        "evidence": [{"path": "verification/picked.png", "build_version": version}]}])
    row = next(r for r in service.snapshot(first["snapshot_id"])["checks"] if r["requirement_id"] == "fidelity.replay.000-030")
    assert row["status"] == "partial"
    assert any("replay_compare evidence" in e for e in service.snapshot(first["snapshot_id"])["attachment_errors"])
    second = service.update_progress("b", base_snapshot_id=first["snapshot_id"], preview={"mode": "none"}, checks=[{
        "requirement_id": "fidelity.replay.000-030", "status": "passed", "reason": "replay matches",
        "evidence": [{"path": "verification/replay-compare/20261021T150000/sheet-01.jpg", "build_version": version}]}])
    row = next(r for r in service.snapshot(second["snapshot_id"])["checks"] if r["requirement_id"] == "fidelity.replay.000-030")
    assert row["status"] == "passed"


def test_windows_split_tied_timestamps_evenly(run):
    rows = [{"id": f"r{i}", "evidence_refs": ["ev.r1.t7.5"]} for i in range(8)] + \
           [{"id": f"s{i}", "evidence_refs": [f"ev.r1.t{40 + i}"]} for i in range(4)]
    windows = review.split_windows(_packet(run, rows), 3)
    assert [len(reqs) for _start, _end, reqs in windows] == [4, 4, 4]
    assert all(start <= end for start, end, _reqs in windows)


def test_windows_balance_requirements_and_keep_untimed_ones(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    windows = review.split_windows(_packet(run, rows), 2)
    assert [(start, [r["id"] for r in reqs]) for start, _end, reqs in windows] == [
        (0.0, ["hud.objective", "global.style"]), (31.5, ["v.hands", "late.door"])]
    prompt = review.reviewer_prompt(_packet(run, rows), *windows[1])
    assert "YOUR WINDOW: 31.5 s to 61 s." in prompt and "pairs/pair_0035.0.jpg" in prompt
    assert '"id": "v.hands"' in prompt and "global.style" not in prompt


def test_reply_parsing_accepts_fenced_or_bare_json():
    assert review.parse_reviewer_reply('Here:\n```json\n{"samples": [], "requirements": []}\n```')["samples"] == []
    assert review.parse_reviewer_reply('{"requirements": [{"id": "x"}]}')["requirements"][0]["id"] == "x"
    with pytest.raises(review.IndependentReviewError):
        review.parse_reviewer_reply("I could not open the images.")


def test_merge_confirms_only_reviewed_passes_and_feedback_names_disputed_self_checks(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = _packet(run, rows)
    replies = [
        {"samples": [{"t": 0, "score": 3, "gap": ""}, {"t": 30, "score": 1, "gap": "garage empty"}],
         "requirements": [{"id": "hud.objective", "verdict": "pass", "reason": "matches"},
                          {"id": "v.hands", "verdict": "partial", "reason": "31.5 s: two beige blocks"},
                          {"id": "bogus", "verdict": "pass"}],
         "top_gaps": [{"title": "Fists", "times": [31.5], "fix": "Model open hands with black nails"}]},
        {"samples": [{"t": 45, "score": 2, "gap": "dim"}],
         "requirements": [{"id": "late.door", "verdict": "fail", "reason": "no door"}]},
    ]
    merged = review.merge_reviews(packet, replies, target_percent=50, min_fidelity=2.0)
    assert merged["counts"] == {"pass": 1, "partial": 1, "fail": 1, "blocked": 0, "missing": 1}
    assert merged["confirmed_percent"] == 25.0 and merged["fidelity_mean"] == 2.0
    assert merged["confirmed"] is False
    feedback = review.render_feedback(merged, {"v.hands": "passed", "late.door": "partial"})
    assert "Reviewer confirmed 1 of 4 requirements: weighted 14.2% (target 50%; 25.0% unweighted)" in feedback
    assert "**Fists** (31.5 s): Model open hands with black nails" in feedback
    assert "30 s (score 1/3): garage empty" in feedback
    assert "`v.hands` (partial): 31.5 s: two beige blocks" in feedback
    assert "late.door" not in feedback.split("did not")[-1]


def test_completion_hook_writes_review_rounds_and_feeds_back_until_confirmed(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    replies = iter([
        {"samples": [{"t": t, "score": 1, "gap": "empty"} for t in range(0, 61, 5)], "requirements": [{"id": r["id"], "verdict": "fail"} for r in rows]},
        {"samples": [{"t": t, "score": 3, "gap": ""} for t in range(0, 61, 5)], "requirements": [{"id": r["id"], "verdict": "pass"} for r in rows]},
    ])
    prompts: list[str] = []

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        assert output == run_dir.resolve() / "agent/reviews" / f"round-{len(prompts) + 1:03d}"
        return _packet(run_dir, contract_rows)

    def reviewer(command, cwd, prompt):
        prompts.append(prompt)
        return next(replies)

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5[xhigh]")
    hook = review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=1,
                                         reviewer_runner=reviewer, packet_builder=builder)
    first = hook(1)
    assert first.confirmed is False and "Reviewer confirmed 0 of 4" in first.feedback
    assert first.summary["round"] == 1 and first.summary["counts"]["fail"] == 4
    assert json.loads((run / "agent/reviews/review-001.json").read_text())["snapshot_commit"] is None
    second = hook.for_snapshot(2, "a" * 40)
    assert json.loads((run / "agent/reviews/review-002.json").read_text())["snapshot_commit"] == "a" * 40
    assert second.confirmed is True and second.feedback == ""
    assert json.loads((run / "agent/reviews/review-001.json").read_text())["confirmed"] is False
    assert review.latest_review_summary(run)["round"] == 2
    assert read_build_progress(run.parent.parent, "task", "run", 90) is not None


def _scored(*scores):
    return [{"weighted_confirmed_percent": score, "confirmed_percent": score + 5} for score in scores]


def test_reviews_stop_when_the_mean_stops_rising_and_noise_alone_does_not_decide():
    flat = [70, 74, 71, 73, 72, 72, 70, 74, 71, 73]
    assert "last 5 reviews average 72.0% weighted, the best earlier 5 averaged 72.0%" in review.review_stop_reason(
        _scored(*flat), 5)
    assert review.review_stop_reason(_scored(*flat[:-1]), 5) == ""  # too few reviews to compare two windows
    assert review.review_stop_reason(_scored(*flat, 72), 5) == ""  # checked only when a window ends
    assert review.review_stop_reason(_scored(*flat), 0) == ""  # switched off
    assert review.review_stop_reason(_scored(60, 62, 61, 63, 62, 66, 65, 67, 66, 68), 5) == ""
    # One lucky review does not keep a stalled build going, and one bad review does not stop a rising one.
    assert "stopped rising" in review.review_stop_reason(_scored(*[70] * 9, 74), 5)
    assert review.review_stop_reason(_scored(*[60] * 5, 70, 70, 70, 70, 50), 5) == ""


def test_a_recovery_to_an_old_level_is_not_progress():
    assert "stopped rising" in review.review_stop_reason(_scored(*[75] * 5, *[70] * 5, *[75] * 5), 5)
    assert review.review_stop_reason(_scored(*[75] * 5, *[70] * 5, *[76] * 5), 5) == ""


def test_a_continue_after_a_stop_gets_a_full_new_window_of_reviews():
    stopped = _scored(*[72] * 10)
    stopped[-1]["stop_reason"] = "the score stopped rising"
    assert review.review_stop_reason([*stopped, *_scored(*[72] * 4)], 5) == ""
    assert "stopped rising" in review.review_stop_reason([*stopped, *_scored(*[72] * 5)], 5)
    assert review.review_stop_reason([*stopped, *_scored(*[80] * 5)], 5) == ""


def test_the_stop_rule_does_not_mix_weighted_and_plain_scores():
    rows = _scored(*[70] * 10)
    del rows[0]["weighted_confirmed_percent"]
    assert "average 75.0% confirmed" in review.review_stop_reason(rows, 5)


def test_completion_hook_reports_a_stalled_score_and_keeps_it_with_the_review(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    reply = {"samples": [{"t": 0, "score": 1, "gap": "empty"}], "requirements": [{"id": r["id"], "verdict": "fail"} for r in rows]}

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        return _packet(run_dir, contract_rows)

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5[xhigh]")
    hook = review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=1,
                                         review_stop_window=1, reviewer_runner=lambda *_: reply, packet_builder=builder)
    assert hook(1).stop_reason == ""
    second = hook(2)
    assert second.confirmed is False and "stopped rising" in second.stop_reason and second.feedback
    assert "stopped rising" in json.loads((run / "agent/reviews/review-002.json").read_text())["stop_reason"]


def test_the_stop_window_option_reaches_the_review_hook(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from bench_builder import builder_progress, program_bench
    from bench_builder.harness_plugins import acpx

    seen = []
    monkeypatch.setattr(review, "independent_review_enabled", lambda *_: True)
    monkeypatch.setattr(review, "make_completion_review", lambda *_args, **kwargs: seen.append(kwargs))
    monkeypatch.setattr(acpx, "_resolve_acpx_command", lambda: ("acpx",))
    monkeypatch.setattr(builder_progress, "BuilderProgressService", lambda _run: SimpleNamespace(target=lambda: 90))
    task = SimpleNamespace(engine="webgame")
    for options in ({"agent": "claude", "review_stop_window": "0"}, {"agent": "claude"}):
        program_bench._independent_completion_review(task, options, "claude-opus-5-5", tmp_path, tmp_path)
    assert seen[0]["review_stop_window"] == 0 and "review_stop_window" not in seen[1]


def test_build_progress_exposes_the_latest_independent_review(run):
    service = BuilderProgressService(run)
    service.update_progress("a", preview={"mode": "none"}, checks=[])
    reviews = run / "agent/reviews"
    reviews.mkdir(parents=True)
    (reviews / "latest.json").write_text(json.dumps({
        "round": 1, "confirmed": False, "confirmed_percent": 25.0, "fidelity_mean": 1.5, "target_percent": 90,
        "min_fidelity": 2.0, "counts": {"pass": 1, "partial": 1, "fail": 1, "missing": 1}, "total": 4,
        "requirements": {"secret": "not exposed"}}))
    progress = read_build_progress(run.parent.parent, "task", "run", 90)
    assert progress["independentReview"]["confirmed_percent"] == 25.0
    assert "requirements" not in progress["independentReview"]
    assert progress["scoredBy"] == "self_checks"
    # A build run with the review on is scored by it alone.
    (run / "result.json").write_text(json.dumps({"build": {"harness_options": {"independent_review": "on"}}}))
    assert read_build_progress(run.parent.parent, "task", "run", 90)["scoredBy"] == "independent_review"


def test_reviewer_command_is_read_only_and_drops_the_effort_suffix(tmp_path):
    argv = review.ReviewerCommand(acpx=("npx", "-y", "acpx@0.13.1"), agent="claude",
                                  model="claude-opus-5-5[xhigh]").argv(tmp_path)
    assert argv[argv.index("--allowed-tools") + 1] == "Read"
    assert "--approve-reads" in argv and "--approve-all" not in argv
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert argv[-4:] == ("claude", "exec", "--file", "-")


def test_reviewer_effort_suffix_becomes_the_claude_project_setting(tmp_path):
    import subprocess
    message = {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": '{"requirements": []}'}}}}
    seen = []

    def runner(argv, **kwargs):
        seen.append(json.loads((tmp_path / ".claude/settings.json").read_text()))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(message) + "\n", stderr="")

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5[max]")
    assert review.run_reviewer(command, tmp_path, "P", runner=runner) == {"requirements": []}
    assert seen == [{"effortLevel": "max"}]
    plain = tmp_path / "plain"
    plain.mkdir()
    review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5").prepare(plain)
    assert not (plain / ".claude").exists()


def test_reviewer_reply_is_read_from_agent_messages(tmp_path):
    message = {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": '{"samples": [], "requirements": []}'}}}}

    def runner(argv, **kwargs):
        assert kwargs["input"] == "PROMPT" and kwargs["cwd"] == str(tmp_path)
        import subprocess
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(message) + "\n", stderr="")

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude")
    assert review.run_reviewer(command, tmp_path, "PROMPT", runner=runner) == {"samples": [], "requirements": []}


def test_reviewer_with_a_denied_permission_still_counts_when_the_turn_ended(tmp_path):
    import subprocess
    message = {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": '{"requirements": []}'}}}}
    ended = {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}}
    stdout = json.dumps(message) + "\n" + json.dumps(ended, separators=(",", ":")) + "\n"
    command = review.ReviewerCommand(acpx=("acpx",), agent="claude")
    ok = lambda argv, **kwargs: subprocess.CompletedProcess(argv, 5, stdout=stdout, stderr="")
    assert review.run_reviewer(command, tmp_path, "P", runner=ok) == {"requirements": []}
    crashed = lambda argv, **kwargs: subprocess.CompletedProcess(argv, 5, stdout=json.dumps(message), stderr="boom")
    with pytest.raises(review.IndependentReviewError, match="exited with 5"):
        review.run_reviewer(command, tmp_path, "P", runner=crashed)


def test_reviewer_passes_behind_a_failed_prerequisite_are_blocked_and_weighted(run):
    rows = [{"id": "flow.board", "category": "gameplay"}, {"id": "flow.call", "category": "gameplay"}] + [
        {"id": f"ui.hud{i}", "category": "ui"} for i in range(8)]
    packet = _packet(run, rows)
    reply = {"samples": [{"t": 0, "score": 3, "gap": ""}],
             "requirements": [{"id": "flow.board", "verdict": "fail", "reason": "V misses the doorway"},
                              {"id": "flow.call", "verdict": "pass", "reason": "call prompt shown"}]
             + [{"id": f"ui.hud{i}", "verdict": "pass", "reason": "matches"} for i in range(8)]}
    merged = review.merge_reviews(packet, [reply], target_percent=80, min_fidelity=2.0,
                                  dependencies={"flow.call": ("flow.board",)})
    assert merged["counts"] == {"pass": 8, "partial": 0, "fail": 1, "blocked": 1, "missing": 0}
    assert merged["requirements"]["flow.call"]["blocked_by"] == ["flow.board"]
    assert merged["confirmed_percent"] == 80.0 and merged["weighted_confirmed_percent"] == 57.1
    assert merged["confirmed"] is False  # plain share meets 80 %, the weighted share does not
    assert merged["categories"]["gameplay"] == {"passed": 0, "total": 2, "unconfirmed_weight": 6}
    assert merged["categories"]["ui"]["unconfirmed_weight"] == 0
    feedback = review.render_feedback(merged)
    assert "weighted 57.1% (target 80%; 80.0% unweighted)" in feedback
    assert "- `flow.call` needs `flow.board`" in feedback


def test_the_weighted_share_alone_decides_completion(run):
    rows = [{"id": "flow.board", "category": "gameplay"}, {"id": "flow.call", "category": "gameplay"}] + [
        {"id": f"ui.hud{i}", "category": "ui"} for i in range(8)]
    reply = {"samples": [{"t": t, "score": 3} for t in range(0, 61, 5)],
             "requirements": [{"id": key, "verdict": "pass"} for key in ("flow.board", "flow.call")]
             + [{"id": f"ui.hud{i}", "verdict": "pass" if i < 4 else "fail"} for i in range(8)]}
    merged = review.merge_reviews(_packet(run, rows), [reply], target_percent=70, min_fidelity=2.0)
    # 6 of 10 rows (60 %) but 10 of 14 weight (71.4 %): the story beats carry the target.
    assert merged["confirmed_percent"] == 60.0 and merged["weighted_confirmed_percent"] == 71.4
    assert merged["confirmed"] is True


def test_completion_hook_caps_reviewer_passes_with_contract_dependencies(run):
    path = run / "public-inputs/video_agent/analysis/game_design.json"
    contract = json.loads(path.read_text())
    contract["requirement_dependencies"] = [{"requirement_id": "v.hands", "depends_on": ["hud.objective"]}]
    path.write_text(json.dumps(contract))
    rows = contract["observable_requirements"]
    verdicts = {"hud.objective": "fail", "v.hands": "pass", "late.door": "pass", "global.style": "pass"}

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        return _packet(run_dir, contract_rows)

    def reviewer(command, cwd, prompt):
        return {"samples": [{"t": 0, "score": 3, "gap": ""}],
                "requirements": [{"id": key, "verdict": value} for key, value in verdicts.items()]}

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude")
    outcome = review.make_completion_review(run, run / "candidate", command, target_percent=60, reviewers=1,
                                            reviewer_runner=reviewer, packet_builder=builder)(1)
    assert outcome.confirmed is False  # 2 of 4 confirmed once the blocked pass is removed
    assert outcome.summary["counts"]["blocked"] == 1 and outcome.summary["counts"]["pass"] == 2
    assert outcome.summary["weighted_confirmed_percent"] == review.weighted_percentage(rows, {"late.door", "global.style"})
    assert review.latest_review_summary(run)["weighted_confirmed_percent"] == outcome.summary["weighted_confirmed_percent"]
    assert "`v.hands` needs `hud.objective`" in outcome.feedback


def test_merge_records_the_frame_metric_beside_reviewer_scores_without_deciding(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    plain = _packet(run, rows + review.fidelity_requirement_rows(60.0)[:1])
    packet = dataclasses.replace(plain, fidelity_metric={"id": "replay-frame-similarity.v1", "calibration": "reference",
                                                         "samples": {0.0: 0.62, 30.0: 0.31, 45.0: 0.4}})
    replies = [{"samples": [{"t": 0, "score": 3}, {"t": 30, "score": 1}, {"t": 45, "score": 2}],
                "requirements": [{"id": "hud.objective", "verdict": "pass"},
                                 {"id": "fidelity.replay.000-030", "verdict": "partial", "reason": "crude"}]}]
    merged = review.merge_reviews(packet, replies, target_percent=50, min_fidelity=2.0)
    without = review.merge_reviews(plain, replies, target_percent=50, min_fidelity=2.0)
    assert without["fidelity_metric"] is None
    decisive = ("counts", "confirmed", "confirmed_percent", "fidelity_mean")
    assert {key: merged[key] for key in decisive} == {key: without[key] for key in decisive}
    assert [s.get("fidelity_metric") for s in merged["samples"]] == [0.62, 0.31, 0.4]
    assert merged["requirements"]["fidelity.replay.000-030"]["fidelity_metric"] == pytest.approx(0.465)
    metric = merged["fidelity_metric"]
    first, second = metric["windows"]
    assert first["id"] == "fidelity.replay.000-030" and first["samples"] == 2 and first["min"] == 0.31
    # The window verdict is derived from the reviewers' moment scores (mean 2.0 reaches the threshold).
    assert first["reviewer_mean"] == 2.0 and first["verdict"] == "pass"
    assert second["mean"] == pytest.approx(0.355, abs=1e-3) and "verdict" not in second
    assert metric["spearman_vs_reviewers"] == 1.0 and metric["paired_samples"] == 3 and metric["mean"] == 0.443
    assert metric["calibration"] == "reference" and "samples" not in metric


def test_a_replay_the_host_stalled_is_replayed_before_it_is_graded(run, monkeypatch):
    from bench_builder import replay_compare_tools, replay_fidelity

    session = run / "public-inputs/recordings/clip"
    session.mkdir(parents=True)
    (session / "session_metadata.json").write_text(json.dumps({"video": {"duration_seconds": 20.0}}))
    (session / "input.jsonl").write_text("")
    (session / "recording.mp4").write_bytes(b"stub")
    lateness, limits = [476.1, 40.0], []

    def replay_to(self, output, seconds, every_seconds, stall_ms=None):
        limits.append(stall_ms)   # a replay_to that can answer a stall early is told the limit
        return {"candidate_video": str(run / "replay.webm"), "video_offset_seconds": 0.0,
                "max_input_lateness_ms": lateness.pop(0)}

    monkeypatch.setattr(replay_compare_tools.ReplayCompareService, "replay_to", replay_to)
    monkeypatch.setattr(replay_fidelity, "grab", lambda path, at, size=replay_fidelity.DECODE_SIZE: _frame(round(at)))
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    first = review.build_review_packet(run, run / "candidate", run / "packet", rows, sample_seconds=5)
    assert lateness == [] and limits == [review.REPLAY_STALL_MS] * 2  # the stalled replay was redone once
    # The Harness runs a failed round again in the same folder: an unchanged build is not replayed again.
    again = review.build_review_packet(run, run / "candidate", run / "packet", rows, sample_seconds=5)
    assert (again.samples, again.requirements, again.duration) == (first.samples, first.requirements, first.duration)
    assert json.loads((run / "packet/status.json").read_text())["message"].startswith("the build has not changed")
    lateness.extend([476.1] * review.REPLAY_ATTEMPTS)
    (run / "candidate/index.html").write_text("<canvas></canvas><!-- edited -->")
    with pytest.raises(review.IndependentReviewError, match="ms late after"):
        review.build_review_packet(run, run / "candidate", run / "packet", rows, sample_seconds=5)


def test_review_packet_keeps_pairs_inside_the_clip_and_scores_every_sample(run, monkeypatch):
    from bench_builder import replay_compare_tools, replay_fidelity

    session = run / "public-inputs/recordings/clip"
    session.mkdir(parents=True)
    (session / "session_metadata.json").write_text(json.dumps({"video": {"duration_seconds": 20.0}}))
    (session / "input.jsonl").write_text("")
    (session / "recording.mp4").write_bytes(b"stub")
    video = run / "replay.webm"
    video.write_bytes(b"stub")
    monkeypatch.setattr(replay_compare_tools.ReplayCompareService, "replay_to",
                        lambda self, output, seconds, every_seconds: {"candidate_video": str(video),
                                                                      "video_offset_seconds": 0.5})

    def grab(path, at, size=replay_fidelity.DECODE_SIZE):
        if Path(path) == video:  # the replay matches the reference until 10 s, then shows something else
            return _frame(round(at - 0.5)) if at - 0.5 <= 10 else _frame(999)
        return _frame(round(at)) if at < 20.0 else None  # like FFmpeg: no frame at the clip's end

    monkeypatch.setattr(replay_fidelity, "grab", grab)
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = review.build_review_packet(run, run / "candidate", run / "packet",
                                        rows + review.fidelity_requirement_rows(20.0), sample_seconds=5)
    assert packet.samples == (0.0, 5.0, 10.0, 15.0, 19.5)
    window = next(r for r in packet.requirements if r["id"] == "fidelity.replay.000-020")
    assert window["times"] == [0.0, 5.0, 10.0, 15.0, 19.5] and window["pairs"][-1] == "pairs/pair_0019.5.jpg"
    assert (run / "packet/pairs/pair_0019.5.jpg").is_file() and not (run / "packet/pairs/pair_0020.0.jpg").exists()
    scores = packet.fidelity_metric["samples"]
    assert sorted(scores) == list(packet.samples)  # every reviewed pair has a real reference frame
    assert scores[0.0] == pytest.approx(1.0, abs=1e-3) and scores[10.0] == pytest.approx(1.0, abs=1e-3)
    assert scores[15.0] < 0.8 and scores[19.5] < 0.8
    assert packet.fidelity_metric["calibration"] == "reference"
    assert (run / "packet/pairs/pair_0007.5.jpg").is_file()
    assert json.loads((run / "packet/fidelity_metric.json").read_text())["samples"]["15.0"] == scores[15.0]


def test_review_replays_every_recording_on_one_timeline(tmp_path, monkeypatch):
    from bench_builder import replay_compare_tools, replay_fidelity

    # A recordings task: a fallback contract and two WebM sessions, each with its own checkpoint.
    run = tmp_path / "task/run"
    (run / "candidate").mkdir(parents=True)
    (run / "candidate/index.html").write_text("<html></html>")
    (run / "progress-contract.json").write_text(json.dumps({"observable_requirements": [
        {"id": "recreate-game", "acceptance": "Recreate the game."}], "generated_fallback": True}))
    for name, seconds in (("imported-a", 12.0), ("imported-b", 7.0)):
        session = run / "public-inputs/recordings" / name
        session.mkdir(parents=True)
        (session / "session_metadata.json").write_text(json.dumps(
            {"video": {"duration_seconds": seconds, "filename": "recording.webm"}}))
        (session / "input.jsonl").write_text("")
        (session / "recording.webm").write_bytes(b"stub")
    calls = []

    def replay_to(self, output, seconds, every_seconds, recording_id=""):
        calls.append((recording_id, seconds))
        video = run / f"replay-{recording_id}.webm"
        video.write_bytes(b"stub")
        return {"candidate_video": str(video), "video_offset_seconds": 0.0}

    def grab(path, at, size=replay_fidelity.DECODE_SIZE):
        path = Path(path)
        if path.name == "recording.webm":  # each reference shows its own scenes and has no frame at its end
            seed = {"imported-a": 0, "imported-b": 100}[path.parent.name]
            return _frame(seed + round(at)) if at < {"imported-a": 12, "imported-b": 7}[path.parent.name] else None
        # The build matches recording a and shows something else throughout recording b.
        return _frame(round(at)) if path.name == "replay-imported-a.webm" else _frame(999)

    monkeypatch.setattr(replay_compare_tools.ReplayCompareService, "replay_to", replay_to)
    monkeypatch.setattr(replay_fidelity, "grab", grab)
    segments = review.review_segments(run)
    assert [(s.name, s.start, s.seconds, s.last) for s in segments] == [
        ("imported-a", 0, 12, 11.5), ("imported-b", 13, 7, 6.5)]
    prompt = review.prepare_independent_review("P", run_dir=run, target_percent=90)
    assert "replays all 2 public recordings, each from its own checkpoint" in prompt
    rows = BuilderProgressService(run).contract()[0]["observable_requirements"]
    assert [r["id"] for r in rows] == ["recreate-game", "fidelity.replay.000-012", "fidelity.replay.013-020"]
    assert "Replaying recording imported-b from its own checkpoint" in rows[2]["acceptance"]
    assert "between 0 s and 7 s of it (review timeline 13-20 s)" in rows[2]["acceptance"]

    packet = review.build_review_packet(run, run / "candidate", run / "packet", rows, sample_seconds=5)
    assert calls == [("imported-a", 12), ("imported-b", 7)]
    assert packet.samples == (0.0, 5.0, 10.0, 13.0, 18.0) and packet.duration == 20.0
    times = {r["id"]: r["times"] for r in packet.requirements}
    assert times == {"recreate-game": [], "fidelity.replay.000-012": [0.0, 5.0, 10.0],
                     "fidelity.replay.013-020": [13.0, 18.0]}
    assert (run / "packet/pairs/pair_0018.0.jpg").is_file()
    assert "imported-b 13-20 s" in packet.context
    scores = packet.fidelity_metric["samples"]
    assert sorted(scores) == list(packet.samples)
    assert all(scores[t] == pytest.approx(1.0, abs=1e-3) for t in (0.0, 5.0, 10.0))
    assert scores[13.0] < 0.8 and scores[18.0] < 0.8
    assert set(packet.fidelity_metric["recordings"]) == {"imported-a", "imported-b"}

    reply = {"samples": [{"t": t, "score": 3 if t < 13 else 0} for t in packet.samples], "requirements": []}
    merged = review.merge_reviews(packet, [reply], target_percent=50, min_fidelity=2.0)
    verdicts = {key: value["verdict"] for key, value in merged["requirements"].items()}
    assert verdicts == {"fidelity.replay.000-012": "pass", "fidelity.replay.013-020": "fail"}
    assert [w["id"] for w in merged["fidelity_metric"]["windows"]] == ["fidelity.replay.000-012",
                                                                      "fidelity.replay.013-020"]


def test_fidelity_windows_are_the_reviewers_moment_scores_averaged(tmp_path):
    rows = review.fidelity_requirement_rows(60.0)
    packet = review.ReviewPacket(tmp_path, 60.0, tuple(float(t) for t in range(0, 61, 5)), tuple(
        {"id": r["id"], "category": "fidelity", "attribute": r["attribute"], "acceptance": r["acceptance"],
         "times": review.requirement_times(r), "pairs": []} for r in rows))
    reply = {"samples": [{"t": t, "score": 3 if t < 30 else 1} for t in range(0, 61, 5)],
             "requirements": [{"id": "fidelity.replay.000-030", "verdict": "fail", "reason": "frame 10 s differs"}]}
    merged = review.merge_reviews(packet, [reply], target_percent=90, min_fidelity=2.0)
    first, second = merged["requirements"]["fidelity.replay.000-030"], merged["requirements"]["fidelity.replay.030-060"]
    assert first["verdict"] == "pass" and first["reviewer_verdict"] == "fail" and "mean 2.71/3" in first["reason"]
    assert second["verdict"] == "partial" and "mean 1.00/3" in second["reason"]
    prompt = review.reviewer_prompt(packet, 0.0, 61.0, list(packet.requirements))
    assert "fidelity.replay.000-030" not in prompt.split("## Requirements", 1)[1]


def test_evidence_ids_without_a_time_resolve_through_the_contract():
    contract = {"evidence": [{"id": "ev.ov.design", "timestamp_seconds": 195.0},
                             {"id": "ev.r15.t115.5", "timestamp_seconds": 115.5}],
                "reference_instances": [{"instance_id": "inst.tbug", "evidence_ref": "ev.r15.t115.5"}]}
    door = {"id": "visual.door_intercom", "evidence_refs": ["ev.ov.design"]}
    hair = {"id": "visual.tbug.hair_color", "evidence_refs": [], "target_instance_ids": ["inst.tbug"]}
    both = {"id": "x", "evidence_refs": ["ev.r1.t7.5", "ev.ov.design"], "target_instance_ids": ["inst.tbug"]}
    assert review.requirement_times(door) == [] and review.requirement_times(door, contract) == [195.0]
    assert review.requirement_times(hair) == [] and review.requirement_times(hair, contract) == [115.5]
    # A row's own evidence wins; its target instances are only the fallback.
    assert review.requirement_times(both, contract) == [7.5, 195.0]
    assert review.requirement_times(door, ["not", "a", "contract"]) == []


def test_review_packet_pairs_rows_whose_evidence_id_carries_no_time(run, monkeypatch):
    from bench_builder import replay_compare_tools, replay_fidelity

    contract_path = run / "public-inputs/video_agent/analysis/game_design.json"
    contract = json.loads(contract_path.read_text())
    contract["evidence"] = [{"id": "ev.ov.design", "timestamp_seconds": 12.0}]
    contract["observable_requirements"].append(
        {"id": "visual.door_intercom", "category": "visual", "acceptance": "Wall intercom", "evidence_refs": ["ev.ov.design"]})
    contract_path.write_text(json.dumps(contract))
    session = run / "public-inputs/recordings/clip"
    session.mkdir(parents=True)
    (session / "session_metadata.json").write_text(json.dumps({"video": {"duration_seconds": 20.0}}))
    (session / "input.jsonl").write_text("")
    (session / "recording.mp4").write_bytes(b"stub")
    monkeypatch.setattr(replay_compare_tools.ReplayCompareService, "replay_to",
                        lambda self, output, seconds, every_seconds: {"candidate_video": str(run / "replay.webm"),
                                                                      "video_offset_seconds": 0.0})
    monkeypatch.setattr(replay_fidelity, "grab", lambda path, at, size=replay_fidelity.DECODE_SIZE: _frame(round(at)))
    packet = review.build_review_packet(run, run / "candidate", run / "packet", contract["observable_requirements"],
                                        sample_seconds=10)
    door = next(r for r in packet.requirements if r["id"] == "visual.door_intercom")
    assert door["times"] == [12.0] and door["pairs"] == ["pairs/pair_0012.0.jpg"]
    assert (run / "packet/pairs/pair_0012.0.jpg").is_file()
    assert next(r for r in packet.requirements if r["id"] == "global.style")["times"] == []


def test_reviewer_prompt_asks_for_per_time_verdicts_and_keeps_fail_for_what_did_not_happen(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = _packet(run, rows)
    prompt = review.reviewer_prompt(packet, 0.0, 61.0, list(packet.requirements))
    assert "do not use fail for something that happens imperfectly" in prompt
    assert '"times":{"283.5":"fail","337.5":"pass"}' in prompt
    listed = json.loads(prompt.split("## Requirements", 1)[1])
    assert next(r for r in listed if r["id"] == "hud.objective")["times"] == [7.5, 31.5]


def test_per_time_verdicts_let_a_dependent_rely_on_its_own_instance(run):
    rows = [{"id": "ui.qh.ram_cost", "category": "ui", "evidence_refs": ["ev.r23.t28.5", "ev.r07.t33.5"]},
            {"id": "gameplay.qh_ram_deduction", "category": "gameplay", "evidence_refs": ["ev.r35.t42.1"]},
            {"id": "ui.first_scan.hint", "category": "ui", "evidence_refs": ["ev.r23.t30"]}]
    packet = _packet(run, rows)
    dependencies = {"gameplay.qh_ram_deduction": ("ui.qh.ram_cost",), "ui.first_scan.hint": ("ui.qh.ram_cost",)}
    reply = {"samples": [{"t": t, "score": 3, "gap": ""} for t in range(0, 61, 5)], "requirements": [
        {"id": "ui.qh.ram_cost", "verdict": "partial", "reason": "33.5 s: 2 RAM COST; 28.5 s: no panel",
         "times": {"33.5": "pass", "28.5": "fail", "59": "pass"}},
        {"id": "gameplay.qh_ram_deduction", "verdict": "pass", "reason": "4/4 -> 2/4"},
        {"id": "ui.first_scan.hint", "verdict": "pass", "reason": "hint shown"}]}
    merged = review.merge_reviews(packet, [reply], target_percent=50, min_fidelity=2.0, dependencies=dependencies)
    assert merged["counts"] == {"pass": 1, "partial": 1, "fail": 0, "blocked": 1, "missing": 0}
    assert merged["requirements"]["ui.qh.ram_cost"]["times"] == {"28.5": "fail", "33.5": "pass"}
    hint = merged["requirements"]["ui.first_scan.hint"]
    assert hint["blocked_by"] == ["ui.qh.ram_cost"]
    assert hint["blockers"] == [{"id": "ui.qh.ram_cost", "time": 28.5, "verdict": "fail"}]
    assert "- `ui.first_scan.hint` needs `ui.qh.ram_cost` at 28.5 s (did not happen)" in review.render_feedback(merged)
    # Round 4 had no per-time verdicts: the partial prerequisite happened, so both dependents count.
    del reply["requirements"][0]["times"]
    merged = review.merge_reviews(packet, [reply], target_percent=50, min_fidelity=2.0, dependencies=dependencies)
    assert merged["counts"]["pass"] == 2 and merged["counts"]["blocked"] == 0
    assert "times" not in merged["requirements"]["ui.qh.ram_cost"]


def test_a_missed_elevator_still_blocks_every_reviewed_pass_after_it(run):
    chain = [("flow.board", (), 10), ("flow.call", ("flow.board",), 15), ("seq.ride", ("flow.call",), 25),
             ("gameplay.door", ("seq.ride",), 40), ("flow.hostile", ("gameplay.door",), 50)]
    packet = _packet(run, [{"id": key, "category": "gameplay", "evidence_refs": [f"ev.r1.t{t}"]} for key, _, t in chain])
    reply = {"samples": [{"t": t, "score": 3, "gap": ""} for t in range(0, 61, 5)], "requirements": [
        {"id": "flow.board", "verdict": "fail", "reason": "V grazes the jamb and never boards"}] + [
        {"id": key, "verdict": "pass", "reason": "the HUD line still appears on time"} for key, _, _ in chain[1:]]}
    merged = review.merge_reviews(packet, [reply], target_percent=50, min_fidelity=2.0,
                                  dependencies={key: deps for key, deps, _ in chain if deps})
    assert merged["counts"]["pass"] == 0 and merged["counts"]["blocked"] == 4
    assert merged["requirements"]["flow.hostile"]["blockers"] == [
        {"id": "gameplay.door", "time": 40.0, "verdict": "blocked",
         "because": [{"id": "flow.board", "time": 10.0, "verdict": "fail"}]}]
    assert ("- `flow.hostile` needs `gameplay.door` at 40 s, which needs `flow.board` at 10 s (did not happen)"
            in review.render_feedback(merged))


def test_reference_footage_inside_a_build_is_found_and_refuses_completion(tmp_path):
    game = tmp_path / "candidate"
    (game / "src").mkdir(parents=True)
    (game / "lib").mkdir()
    (game / "verification").mkdir()
    (game / "index.html").write_text("<canvas></canvas><script src='src/main.js'></script>")
    (game / "src/main.js").write_text("import * as THREE from '../lib/three.module.js';\n")
    (game / "lib/three.module.js").write_text("class VideoTexture {}\n")
    (game / "verification/replay.webm").write_bytes(b"evidence")
    assert review.source_footage_findings(game) == []
    (game / "src/shots.js").write_text("const v = document.createElement('video'); new THREE.VideoTexture(v);\n")
    (game / "assets").mkdir()
    (game / "assets/shot07.mp4").write_bytes(b"clip")
    findings = review.source_footage_findings(game)
    assert "`assets/shot07.mp4` is a video file" in findings
    assert "`src/shots.js` uses a created <video> element" in findings and "`src/shots.js` uses a VideoTexture" in findings
    feedback = review.render_feedback({"counts": {"pass": 1, "partial": 0, "fail": 0, "missing": 0}, "total": 1,
                                       "confirmed_percent": 100.0, "weighted_confirmed_percent": 100.0,
                                       "target_percent": 85, "fidelity_mean": 3.0,
                                       "min_fidelity": 2.0, "requirements": {}, "samples": [], "top_gaps": [],
                                       "source_footage": findings})
    assert "Completion is refused" in feedback and "`assets/shot07.mp4` is a video file" in feedback


def test_tools_are_not_game_content_unless_the_game_loads_them(tmp_path):
    game = tmp_path / "candidate"
    (game / "tools").mkdir(parents=True)
    (game / "src").mkdir()
    (game / "tools/replay.mjs").write_text("const ref = 'public-inputs/recordings/x/recording.mp4';\n")
    (game / "src/main.js").write_text("import './hud.js';\n")
    assert review.source_footage_findings(game) == []
    (game / "src/main.js").write_text("import '../tools/replay.mjs';\n")
    assert review.source_footage_findings(game) == ["`src/main.js` uses files from an evidence or tools folder"]


def test_review_packet_grades_no_moment_inside_a_non_game_shot(run, monkeypatch):
    from bench_builder import replay_compare_tools, replay_fidelity

    contract_path = run / "public-inputs/video_agent/analysis/game_design.json"
    contract = json.loads(contract_path.read_text())
    contract.update(source_mode="cinematic", game_scope={"intervals": [[4.0, 6.0]], "non_game_shots": ["shot-02"]})
    contract["observable_requirements"].append(
        {"id": "shot-03.framing", "category": "visual", "acceptance": "Skyline", "evidence_refs": ["ev.r3.t5", "ev.r3.t12"]})
    contract_path.write_text(json.dumps(contract))
    session = run / "public-inputs/recordings/clip"
    session.mkdir(parents=True)
    (session / "session_metadata.json").write_text(json.dumps({"video": {"duration_seconds": 20.0}}))
    (session / "input.jsonl").write_text("")
    (session / "recording.mp4").write_bytes(b"stub")
    monkeypatch.setattr(replay_compare_tools.ReplayCompareService, "replay_to",
                        lambda self, output, seconds, every_seconds: {"candidate_video": str(run / "replay.webm"),
                                                                      "video_offset_seconds": 0.0})
    monkeypatch.setattr(replay_fidelity, "grab", lambda path, at, size=replay_fidelity.DECODE_SIZE: _frame(round(at)))
    packet = review.build_review_packet(run, run / "candidate", run / "packet", contract["observable_requirements"],
                                        sample_seconds=5)
    assert 5.0 not in packet.samples and packet.samples[:2] == (0.0, 10.0)
    assert next(r for r in packet.requirements if r["id"] == "shot-03.framing")["times"] == [12.0]
    prompt = review.reviewer_prompt(packet, 0.0, 21.0, list(packet.requirements))
    assert "edited trailer" in prompt and "no frames are graded during the non-game shots (4-6 s)" in prompt


def test_a_reviewed_build_is_told_the_review_is_its_only_score():
    from bench_builder.program_bench import _build_completion_prompt

    own = _build_completion_prompt(85, progress_tools_available=True)
    reviewed = _build_completion_prompt(85, progress_tools_available=True, independent_review=True)
    assert "no independent Judge is enabled" in own and "no independent Judge" not in reviewed
    assert "do not grade the requirements yourself" in reviewed and "runtime_checks" in reviewed
    assert "85%" in reviewed


def test_a_reviewer_that_cannot_be_read_is_asked_again_and_then_left_out(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    attempts: dict[str, int] = {}

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        return _packet(run_dir, contract_rows)

    def reviewer(command, cwd, prompt):
        window = prompt.split("YOUR WINDOW: ", 1)[1].split(" s", 1)[0]
        attempts[window] = attempts.get(window, 0) + 1
        if window == "0":
            raise review.IndependentReviewError("reviewer reply did not contain the review JSON")
        ids = [r["id"] for r in json.loads(prompt.split("## Requirements", 1)[1])]
        return {"samples": [{"t": t, "score": 2} for t in range(0, 61, 5)], "requirements": [{"id": key, "verdict": "pass"} for key in ids]}

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5")
    hook = review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=2,
                                         reviewer_runner=reviewer, packet_builder=builder)
    outcome = hook(1)
    result = json.loads((run / "agent/reviews/latest.json").read_text())
    assert attempts["0"] == review.REVIEWER_ATTEMPTS and len(result["reviewer_failures"]) == 2
    assert result["counts"]["missing"] > 0 and result["counts"]["pass"] > 0 and outcome.confirmed is False


def test_a_reviewer_that_skips_rows_is_asked_again_for_just_those(run):
    asked: list[list[str]] = []

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        return _packet(run_dir, contract_rows)

    def reviewer(command, cwd, prompt):
        ids = [r["id"] for r in json.loads(prompt.split("## Requirements", 1)[1])]
        asked.append(ids)
        graded = ids[:1] if len(asked) == 1 else ids  # the first reply grades one row and stops
        return {"samples": [], "requirements": [{"id": key, "verdict": "pass"} for key in graded]}

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5")
    review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=1,
                                  reviewer_runner=reviewer, packet_builder=builder)(1)
    result = json.loads((run / "agent/reviews/latest.json").read_text())
    assert len(asked) == 2 and asked[1] == asked[0][1:]
    assert result["counts"]["missing"] == 0 and result["counts"]["pass"] == result["total"]


@pytest.mark.parametrize("complete_retry", [False, True])
def test_cross_window_requirements_need_all_evidence_and_retry_only_incomplete_rows(run, complete_retry):
    path = run / "public-inputs/video_agent/analysis/game_design.json"
    contract = json.loads(path.read_text())
    contract["observable_requirements"][0]["evidence_refs"] = ["ev.r1.t7.5", "ev.r9.t50"]
    path.write_text(json.dumps(contract))
    attempts = []

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        return _packet(run_dir, contract_rows)

    def reviewer(command, cwd, prompt):
        rows = json.loads(prompt.split("## Requirements", 1)[1])
        ids = [row["id"] for row in rows]
        if "hud.objective" in ids:
            attempts.append(ids)
            row = next(row for row in rows if row["id"] == "hud.objective")
            assert row["times"] == [7.5, 50.0] and row["require_all_times"] is True
            assert "outside this window" in prompt
        items = [{"id": key, "verdict": "pass", "reason": "matches"} for key in ids]
        for item in items:
            if item["id"] == "hud.objective":
                item["times"] = {"7.5": "pass"}
                # An invalid verdict is not evidence coverage.
                item["times"]["50"] = "pass" if complete_retry and len(attempts) == 2 else "unseen"
        return {"samples": [{"t": t, "score": 2} for t in range(0, 61, 5)],
                "requirements": items}

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude")
    review.make_completion_review(run, run / "candidate", command, reviewers=2,
                                  reviewer_runner=reviewer, packet_builder=builder)(1)
    result = json.loads((run / "agent/reviews/latest.json").read_text())
    assert attempts == [["hud.objective", "global.style"], ["hud.objective"]]
    assert result["counts"]["missing"] == (0 if complete_retry else 1)
    assert ("hud.objective" in result["requirements"]) is complete_retry
    failure = next(f for f in result["reviewer_failures"] if "missing_times" in f)
    assert failure["missing_times"] == {"hud.objective": ["50"]}
    if complete_retry:
        assert result["requirements"]["hud.objective"]["times"] == {"7.5": "pass", "50": "pass"}


def test_replay_fidelity_windows_left_to_the_moment_scores_are_not_asked_again(run):
    asked: list[list[str]] = []

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        return _packet(run_dir, [*contract_rows, *review.fidelity_requirement_rows(20.0)])

    def reviewer(command, cwd, prompt):
        ids = [r["id"] for r in json.loads(prompt.split("## Requirements", 1)[1])]
        asked.append(ids)
        return {"samples": [{"t": t, "score": 2} for t in range(0, 61, 5)], "requirements": [{"id": key, "verdict": "pass"} for key in ids
                                                if not key.startswith(review.FIDELITY_PREFIX)]}

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5")
    review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=1,
                                  reviewer_runner=reviewer, packet_builder=builder)(1)
    assert len(asked) == 1  # the windows are in the packet but no reviewer is asked for them again


def test_a_trailing_comma_does_not_void_a_review():
    text = '```json\n{"samples": [{"t": 0, "score": 2, "gap": "x"},], "requirements": []}\n```'
    assert review.parse_reviewer_reply(text)["samples"][0]["score"] == 2


def test_one_malformed_item_loses_only_that_item():
    text = ('Still reviewing...{"samples":[{"t":0,"score":2,"gap":"a \\"quoted\\" {brace}"}],'
            '"requirements":[{"id":"a","verdict":"pass","reason":"ok"},{"id":"end.scope":"","verdict":"partial"},'
            '{"id":"b","verdict":"fail","reason":"no } here"}],"top_gaps":[]}')
    reply = review.parse_reviewer_reply(text)
    assert [item["id"] for item in reply["requirements"]] == ["a", "b"]
    assert reply["samples"][0]["gap"] == 'a "quoted" {brace}'


def test_feedback_lists_every_open_requirement_and_puts_gaps_every_review_saw_first():
    def reqs(**verdicts):
        return {key: {"verdict": v, "reason": f"{key} looks wrong"} for key, v in verdicts.items()}

    review_now = {"counts": {"pass": 1}, "total": 4, "weighted_confirmed_percent": 25.0, "confirmed_percent": 25.0,
                  "target_percent": 85, "fidelity_mean": 1.6, "min_fidelity": 1.2, "top_gaps": [], "samples": [],
                  "requirements": reqs(jeep="fail", menu="partial", hud="pass", sign="fail")}
    history = [reqs(jeep="partial", menu="pass", hud="fail"), reqs(jeep="fail", menu="partial", hud="pass")]
    text = review.render_feedback(review_now, {}, history)
    persistent = text.split("(fix these first)")[1].split("###")[0]
    assert "`jeep` (fail): jeep looks wrong" in persistent and "`sign`" in persistent and "menu" not in persistent
    assert "`menu` (partial): menu looks wrong" in text.split("passed in an earlier review")[1].split("###")[0]
    assert "`hud`" in text.split("not in every earlier review")[1]
    first = review.render_feedback(review_now, {}, history[:1])  # too little history to tell gaps from variance
    assert "fix these first" not in first and all(f"`{key}` (" in first for key in ("jeep", "menu", "sign"))


def test_missing_or_invented_moment_cannot_confirm_a_build(run):
    packet = _packet(run, [{"id": "door", "category": "gameplay"}])
    result = review.merge_reviews(packet, [{"requirements": [{"id": "door", "verdict": "pass"}],
        "samples": [{"t": 0, "score": 3}, {"t": 5, "score": "nan"}, {"t": 10, "score": 4},
                    {"t": 99, "score": 3}]}], target_percent=90, min_fidelity=2.0)
    assert result["weighted_confirmed_percent"] == 100 and not result["confirmed"]
    assert result["missing_samples"] == list(packet.samples[1:])
    assert [item["t"] for item in result["samples"]] == [0]


def test_moments_are_scored_for_space_and_look_apart(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = _packet(run, rows)
    reply = {"samples": [{"t": 0, "space": 3, "look": 1, "gap": "flat textures"},
                         {"t": 5, "score": 2, "gap": "older single-score reply"}], "requirements": []}
    merged = review.merge_reviews(packet, [reply], target_percent=50, min_fidelity=2.0)
    first, second = merged["samples"][:2]
    # The lower of the two counts while the look is graded against the reference...
    assert first == {"t": 0.0, "score": 1.0, "gap": "flat textures", "space": 3.0, "look": 1.0}
    assert second["score"] == 2.0 and "space" not in second
    assert merged["space_mean"] == 3.0 and merged["look_mean"] == 1.0 and merged["look_excused"] is False
    # ... and space alone when the build's look is deliberately its own.
    excused = review.merge_reviews(dataclasses.replace(packet, look_excused=True), [reply], target_percent=50,
                                   min_fidelity=2.0)
    assert excused["samples"][0]["score"] == 3.0
    feedback = review.render_feedback(merged)
    assert "0 s (score 1/3: space 3, look 1): flat textures" in feedback
    # Graders still score looks (the critic's report has no number), but no longer write the look feedback.
    prompt = review.reviewer_prompt(dataclasses.replace(packet, look_excused=True), 0, 61, list(packet.requirements))
    assert "space (where, and seen how)" in prompt and "Only space decides the moment's fidelity" in prompt
    assert '"unmet"' in prompt and '"look":1' in prompt and "top_gaps" not in prompt


def test_the_scene_critic_gets_the_brief_word_for_word_and_every_sheet(tmp_path):
    (tmp_path / "replay").mkdir()
    for name in ("sheet-02.jpg", "sheet-01.jpg"):
        (tmp_path / "replay" / name).write_bytes(b"jpg")
    brief = review.CRITIC_PROMPT_FILE.read_text(encoding="utf-8").rstrip()
    seen = {}

    def critic(command, cwd, prompt):
        seen.update(cwd=cwd, prompt=prompt)
        return ("**Priorities.**\n1. The ground has no material (M1, L2).\n\n## Modeling and materials\n\n"
                "**M1** [REF] slabs [BUILD] one grey plane [DIFF] UNMATERIALED [FIX] code lever\n" + "x" * 200)

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude")
    report = review.scene_critique(tmp_path, command, critic)
    assert seen["prompt"].startswith(brief) and seen["cwd"] == tmp_path
    assert "1. `replay/sheet-01.jpg`\n2. `replay/sheet-02.jpg`" in seen["prompt"]
    assert "no asset generator" not in seen["prompt"]
    off = review.critic_prompt(["replay/sheet-01.jpg"], asset_generator=False)
    assert off.startswith(brief) and "no asset generator" in off
    assert (tmp_path / review.CRITIQUE_NAME).read_text().startswith("**Priorities.**")
    priorities, sections = review.split_critique(report)
    assert priorities.endswith("(M1, L2).") and sections.startswith("## Modeling and materials")
    # In the feedback the priorities are what the builder is sent; the sections stay in the file.
    merged = {"counts": {"pass": 1}, "total": 4, "weighted_confirmed_percent": 14.2, "target_percent": 50,
              "confirmed_percent": 25.0, "fidelity_mean": 2.0, "min_fidelity": 2.0, "top_gaps": [], "samples": [],
              "requirements": {}}
    feedback = review.render_feedback(merged, critique=report)
    head, mark, rest = feedback.partition(review.DETAILS_MARK)
    assert mark and "The ground has no material" in head and "**M1**" not in head and "**M1**" in rest
    with pytest.raises(review.IndependentReviewError, match="no comparison sheets"):
        review.scene_critique(tmp_path / "replay", command, critic)


def test_original_look_tells_reviewers_to_grade_space_not_resemblance():
    context = review.source_context({"source_mode": "cinematic", "original_look": {"reason": "an invented crew."}})
    assert "deliberately has its own look: an invented crew." in context
    assert "own equivalent in the same role, place and size" in context
    assert review.look_excused({"original_look": {"reason": "x"}}) and review.look_excused({"restyle": {"reason": "y"}})
    assert not review.look_excused({})


def test_a_partial_must_name_a_clause_of_its_own_acceptance_text():
    acceptance = "Tailgate reads CANIS with a small star below."
    assert not review.unscoped_downgrade({"verdict": "pass"}, acceptance)
    assert not review.unscoped_downgrade({"verdict": "fail"}, acceptance)  # absent: the whole text is unmet
    assert review.unscoped_downgrade({"verdict": "partial"}, acceptance)
    assert review.unscoped_downgrade({"verdict": "partial", "unmet": "letters lack the strong outline"}, acceptance)
    assert not review.unscoped_downgrade({"verdict": "partial", "unmet": "a small star below"}, acceptance)


def test_partials_without_an_unmet_clause_are_asked_again_once(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = _packet(run, rows)
    samples = [{"t": t, "space": 2, "look": 2, "gap": ""} for t in range(0, 61, 5)]
    replies = iter([
        {"samples": samples, "requirements": [
            {"id": "hud.objective", "verdict": "partial", "unmet": "font is narrower"},
            {"id": "v.hands", "verdict": "partial", "unmet": "Hands at bottom centre"},
            {"id": "late.door", "verdict": "pass"}, {"id": "global.style", "verdict": "pass"}]},
        {"samples": [], "requirements": [{"id": "hud.objective", "verdict": "pass", "reason": "reads Follow Jackie"}]},
    ])
    prompts = []

    def reviewer(command, cwd, prompt):
        prompts.append(prompt)
        return next(replies)

    command = review.ReviewerCommand(acpx=("acpx",), agent="codex", model="gpt-6-astra")
    got, failures, _ = review.grade_packet(packet, command, 1, reviewer)
    assert len(prompts) == 2 and "Re-grade these requirements" in prompts[1]
    assert 'hud.objective (partial): you wrote unmet = "font is narrower"' in prompts[1]
    assert "v.hands (partial)" not in prompts[1]  # its clause is the acceptance text itself
    merged = review.merge_reviews(packet, got, target_percent=50, min_fidelity=2.0)
    assert merged["requirements"]["hud.objective"]["verdict"] == "pass"
    assert merged["requirements"]["v.hands"] == {"verdict": "partial", "reason": "", "unmet": "Hands at bottom centre"}
    assert merged["unscoped_downgrades"] == []
    assert any(f.get("ids") == ["hud.objective"] for f in failures)


def test_no_fidelity_window_is_shorter_than_one_sample_step():
    ids = lambda duration: [row["id"].rsplit(".", 1)[-1] for row in review.fidelity_requirement_rows(duration)]  # noqa: E731
    assert ids(60.0) == ["000-030", "030-060"] and ids(65.0) == ["000-030", "030-060", "060-065"]
    # A 60.3 s recording made a 060-060 window with no sampled moment: it was missing in every review.
    assert ids(60.3) == ["000-030", "030-060"] and ids(64.0) == ["000-030", "030-064"] and ids(3.0) == ["000-003"]
    assert review.fidelity_requirement_rows(60.3)[-1]["fidelity_window"] == [30, 60]
    assert review.pair_name(50.8) == "pair_0050.8.jpg" and review.pair_name(19.5) == "pair_0019.5.jpg"
    assert review.pair_name(50.833333) != review.pair_name(50.8) != review.pair_name(50.866667)


def test_a_window_without_a_gradable_moment_is_left_out_and_close_times_get_their_own_pairs(run, monkeypatch):
    from bench_builder import replay_compare_tools, replay_fidelity

    contract_path = run / "public-inputs/video_agent/analysis/game_design.json"
    contract = json.loads(contract_path.read_text())
    contract.update(game_scope={"intervals": [[58.0, 63.0]]})    # an end card over the last window's only sample
    contract["observable_requirements"].append(
        {"id": "shot-12.framing", "category": "visual", "acceptance": "Bridge", "evidence_refs": [
            "ev.s12.t50.8", "ev.s12.t50.833333", "ev.s12.t50.866667"]})
    contract_path.write_text(json.dumps(contract))
    session = run / "public-inputs/recordings/clip"
    session.mkdir(parents=True)
    (session / "session_metadata.json").write_text(json.dumps({"video": {"duration_seconds": 62.0}}))
    (session / "input.jsonl").write_text("")
    (session / "recording.mp4").write_bytes(b"stub")
    monkeypatch.setattr(replay_compare_tools.ReplayCompareService, "replay_to",
                        lambda self, output, seconds, every_seconds: {"candidate_video": str(run / "replay.webm"),
                                                                      "video_offset_seconds": 0.0})
    monkeypatch.setattr(replay_fidelity, "grab", lambda path, at, size=replay_fidelity.DECODE_SIZE: _frame(round(at)))
    old_tail = {"id": "fidelity.replay.060-062", "category": "fidelity", "fidelity_window": [60, 62]}
    packet = review.build_review_packet(
        run, run / "candidate", run / "packet",
        contract["observable_requirements"] + review.fidelity_requirement_rows(60.0) + [old_tail], sample_seconds=5)
    ids = [row["id"] for row in packet.requirements]
    assert "fidelity.replay.030-060" in ids and "fidelity.replay.060-062" not in ids
    shot = next(row for row in packet.requirements if row["id"] == "shot-12.framing")
    assert shot["times"] == [50.8, 50.833333, 50.866667] and len(set(shot["pairs"])) == 3
    assert all((run / "packet" / pair).is_file() for pair in shot["pairs"])


def test_rows_no_reviewer_graded_are_named_and_a_bad_gap_cannot_lose_the_round(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = _packet(run, rows)
    reply = {"samples": [{"t": t, "space": 3, "look": 3, "gap": ""} for t in range(0, 61, 5)],
             "requirements": [{"id": key, "verdict": "pass"} for key in ("hud.objective", "v.hands", "late.door")]
             + [{"id": ["not", "an", "id"], "verdict": "pass"}],
             "top_gaps": [{"title": "Door", "times": ["12-15", 50, "51.5", None, float("inf")], "fix": "Slats"},
                          {"title": "Palette", "times": "all of it", "fix": "Teal"}, {"fix": 7, "times": 3}]}
    merged = review.merge_reviews(packet, [reply], target_percent=50, min_fidelity=2.0)
    assert merged["missing_requirements"] == ["global.style"] and merged["confirmed"] is False
    assert [gap["times"] for gap in merged["top_gaps"]] == [[50.0, 51.5], [], [3.0]]
    assert merged["top_gaps"][2] == {"title": "Gap", "times": [3.0], "fix": "7"}
    feedback = review.render_feedback(merged)
    assert "Not graded by the reviewers (harness side, not your build): `global.style`." in feedback
    assert "- **Door** (50 s, 51.5 s): Slats" in feedback


def test_a_verdict_asked_again_stands_when_the_second_ask_fails(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    packet = _packet(run, rows)
    first = {"samples": [{"t": t, "space": 2, "look": 2, "gap": ""} for t in range(0, 61, 5)], "requirements": [
        {"id": "hud.objective", "verdict": "partial", "unmet": "font is narrower", "reason": "narrow font"},
        {"id": "v.hands", "verdict": "pass"}, {"id": "late.door", "verdict": "pass"},
        {"id": "global.style", "verdict": "pass"}]}
    calls = []

    def reviewer(command, cwd, prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise review.IndependentReviewError("reviewer exited with 1: quota")
        return first

    command = review.ReviewerCommand(acpx=("acpx",), agent="codex", model="gpt-6-astra")
    got, failures, _ = review.grade_packet(packet, command, 1, reviewer)
    merged = review.merge_reviews(packet, got, target_percent=50, min_fidelity=2.0)
    assert len(calls) == 2 and merged["counts"]["missing"] == 0 and merged["missing_requirements"] == []
    assert merged["requirements"]["hud.objective"] == {"verdict": "partial", "reason": "narrow font",
                                                       "unmet": "font is narrower", "unscoped": True}


def test_the_review_is_saved_before_its_feedback_is_written(run, monkeypatch):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    reply = {"samples": [{"t": t, "space": 3, "look": 3, "gap": ""} for t in range(0, 61, 5)],
             "requirements": [{"id": row["id"], "verdict": "partial", "unmet": row["acceptance"]} for row in rows]}
    monkeypatch.setattr(review, "render_feedback", lambda *args, **kwargs: 1 / 0)
    hook = review.make_completion_review(
        run, run / "candidate", review.ReviewerCommand(acpx=("acpx",), agent="codex"), target_percent=50,
        reviewers=1, reviewer_runner=lambda command, cwd, prompt: reply,
        packet_builder=lambda run_dir, candidate, output, contract_rows, **_: _packet(run_dir, contract_rows))
    outcome = hook(1)
    saved = json.loads((run / "agent/reviews/review-001.json").read_text())
    assert saved["counts"]["partial"] == 4 and not outcome.confirmed
    assert "could not be written (ZeroDivisionError" in outcome.feedback and "review-001.json" in outcome.feedback


def test_probes_the_build_gives_no_state_for_count_against_the_rules_part():
    from bench_builder.independent_review import play_score

    blind = {"id": "p2", "verdict": "inconclusive", "reason": "the replay recorded no window.__gameState, so no check could be read"}
    frames_only = {"id": "p3", "verdict": "inconclusive", "reason": "state cannot show this rule; a reviewer checks the captured frames"}
    result = {"rule_probes": {"counts": {"pass": 1, "fail": 0, "inconclusive": 2},
                              "probes": [{"id": "p1", "verdict": "pass"}, blind, frames_only]}}
    assert play_score(result)["parts"]["rules"] == 0.5  # the frames-only probe is nobody's fault and is left out
    silent = {"rule_probes": {"counts": {"pass": 0, "fail": 0, "inconclusive": 1}, "probes": [blind]}}
    assert play_score(silent)["parts"]["rules"] == 0.0
    assert play_score({"rule_probes": {"counts": {"pass": 0, "fail": 0, "inconclusive": 1}, "probes": [frames_only]}}) is None


def test_one_reviewer_reads_the_scene_while_the_others_grade_and_an_interrupt_gets_the_scene_alone(run):
    rows = json.loads((run / "public-inputs/video_agent/analysis/game_design.json").read_text())["observable_requirements"]
    graded: list[str] = []

    def builder(run_dir, candidate, output, contract_rows, *, sample_seconds):
        (output / "replay").mkdir(parents=True, exist_ok=True)
        (output / "replay" / "sheet-01.jpg").write_bytes(b"jpg")
        (output / "replay.json").write_text(json.dumps({"replayed_seconds": 60, "scorecard": {"values": {"scene": 0.41}}}))
        return _packet(run_dir, contract_rows)

    def grader(command, cwd, prompt):
        graded.append(prompt)
        return {"samples": [{"t": t, "space": 1, "gap": "empty"} for t in range(0, 61, 5)],
                "requirements": [{"id": r["id"], "verdict": "fail"} for r in rows]}

    def critic(command, cwd, prompt):
        return ("**Priorities.**\n1. Every wall is one flat colour (M1).\n\n## Modeling and materials\n\n"
                "**M1** [REF] brick [BUILD] flat grey [DIFF] UNMATERIALED [FIX] code lever: a brick surface\n" + "x" * 200)

    command = review.ReviewerCommand(acpx=("acpx",), agent="claude", model="claude-opus-5-5[xhigh]")
    hook = review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=4,
                                         reviewer_runner=grader, packet_builder=builder, critic_runner=critic)
    full = hook(1)
    # Four reviewers: one read the scene, at most three graded the list.
    assert json.loads((run / "agent/reviews/review-001.json").read_text())["reviewer"]["windows"] <= 3
    assert graded and full.confirmed is False
    head, mark, rest = full.feedback.partition(review.DETAILS_MARK)
    assert mark and "Every wall is one flat colour (M1)" in head and "**M1** [REF] brick" in rest
    assert "Reviewer confirmed 0 of 4" in head and (run / "agent/reviews/round-001" / review.CRITIQUE_NAME).is_file()
    assert json.loads((run / "agent/reviews/review-001.json").read_text())["scene_critique"] == review.CRITIQUE_NAME
    assert {"scene", "control", "audio"} <= set(full.summary)

    # The Harness interrupting a stalled turn asks for the scene alone: no grading, no review round used.
    before = len(graded)
    scene = hook.for_snapshot(2, None, True)
    assert len(graded) == before and scene.confirmed is False
    assert scene.summary == {"scene_only": True, "round": 1, "goal_turn": 2, "scene": 0.41}
    assert "Every wall is one flat colour" in scene.feedback.partition(review.DETAILS_MARK)[0]
    assert (run / "agent/reviews/scene-001" / review.CRITIQUE_NAME).is_file()
    assert not (run / "agent/reviews/review-002.json").exists() and review.latest_review_summary(run)["round"] == 1
    # A critic that fails does not cost the review its verdicts.
    broken = review.make_completion_review(run, run / "candidate", command, target_percent=90, reviewers=2,
                                           reviewer_runner=grader, packet_builder=builder,
                                           critic_runner=lambda *_: (_ for _ in ()).throw(review.IndependentReviewError("no")))
    assert review.DETAILS_MARK not in broken(3).feedback
    assert "scene_critic_error" in json.loads((run / "agent/reviews/review-002.json").read_text())
