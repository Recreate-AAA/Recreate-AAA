"""Strict completion through `recreate review`: the pipeline's own review round, with every reviewer a subagent of
the agent that runs the command. Nothing here starts an agent."""

from __future__ import annotations

import inspect
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest

from bench_builder.independent_review import IndependentReviewError, make_completion_review
from bench_builder.workflow_features import builder_options
from recreate import building, config, project, review

HARNESS = "gamedev_bench_harness"


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(project, "WORK", tmp_path / "work")
    had = HARNESS in sys.modules
    yield tmp_path / "work"
    if not had:
        sys.modules.pop(HARNESS, None)      # the review's record stays with the test that asked for it


def answer(folder: Path, replies: list[str], seen: list[str]) -> threading.Thread:
    """The agent's side: each new brief under ``folder``'s asks/ is given its reply in turn."""

    def run() -> None:
        for text in replies:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                asks = sorted(p for p in folder.glob("**/asks/ask-*.md") if review.ASK.fullmatch(p.name)
                              and not p.with_suffix(".done").exists())
                if asks:
                    break
                time.sleep(0.01)
            else:
                return
            brief = asks[0]
            seen.append(brief.read_text(encoding="utf-8"))
            brief.with_suffix(".reply.md").write_text(text, encoding="utf-8")
            brief.with_suffix(".done").write_text("", encoding="utf-8")

    helper = threading.Thread(target=run)
    helper.start()
    return helper


def test_a_reviewer_is_a_subagent_that_the_agent_answers(tmp_path, capsys):
    seen: list[str] = []
    helper = answer(tmp_path, ['{"requirements": []}'], seen)
    reply = review.handover(timeout_seconds=10, poll=0.01)(None, tmp_path, "Grade the window 0-30 s.")
    helper.join(timeout=5)
    assert reply == '{"requirements": []}'
    assert seen[0].startswith(review.brief_header(tmp_path)) and seen[0].endswith("Grade the window 0-30 s.")
    out = capsys.readouterr().out
    assert "REVIEWER: give" in out and str(tmp_path / "asks" / "ask-01.md") in out


def test_briefs_asked_at_once_get_files_of_their_own(tmp_path):
    seen: list[str] = []
    helper = answer(tmp_path, ["a", "b", "c"], seen)
    ask, replies = review.handover(timeout_seconds=10, poll=0.01), []
    askers = [threading.Thread(target=lambda n=n: replies.append(ask(None, tmp_path, f"window {n}"))) for n in range(3)]
    for asker in askers:
        asker.start()
    for asker in askers:
        asker.join(timeout=10)
    helper.join(timeout=5)
    assert sorted(replies) == ["a", "b", "c"]
    assert sorted(p.name for p in (tmp_path / "asks").glob("ask-*.md") if review.ASK.fullmatch(p.name)) == [
        "ask-01.md", "ask-02.md", "ask-03.md"]


def test_an_unanswered_brief_fails_that_reviewer(tmp_path):
    with pytest.raises(IndependentReviewError, match="no reply"):
        review.handover(timeout_seconds=0, poll=0.01)(None, tmp_path, "Grade it.")


def test_the_review_takes_only_its_record_from_the_harness():
    source = inspect.getsource(make_completion_review)
    assert re.findall(r"from gamedev_bench_harness[\w.]* import (\w+)", source) == ["CompletionReview"]
    review.completion_record()
    from gamedev_bench_harness import CompletionReview

    record = CompletionReview(False, "fix the sky", {"round": 1})
    assert (record.confirmed, record.feedback, dict(record.summary), record.stop_reason) == (
        False, "fix the sky", {"round": 1}, "")


def _run(tmp_path: Path, options: dict[str, str]) -> Path:
    run = tmp_path / "runs" / "video-demo" / "20260101T000000Z-own-agent"
    (run / "candidate").mkdir(parents=True)
    (run / "candidate" / "index.html").write_text("<canvas></canvas>", encoding="utf-8")
    (run / "result.json").write_text(json.dumps({"build": {"completion_threshold_percent": 90,
                                                           "harness_options": options}}), encoding="utf-8")
    return run


def test_a_scene_review_is_the_pipelines_round_with_the_critic_as_a_subagent(tmp_path):
    run = _run(tmp_path, {"independent_review": "on", "align_videos": "on"})

    def packet(run_dir, candidate, output, rows, **options):     # the replay: one comparison sheet
        (output / "replay" / "video-0001").mkdir(parents=True)
        (output / "replay" / "video-0001" / "sheet-001.jpg").write_bytes(b"jpg")

    critique = "Modeling and materials\n\n" + "The walls are flat grey boxes where the footage has carved stone. " * 5
    seen: list[str] = []
    helper = answer(run / "agent" / "reviews", [critique], seen)
    outcome, output = review.review_build(run, scene_only=True, runner=review.handover(timeout_seconds=10, poll=0.01),
                                          packet_builder=packet)
    helper.join(timeout=5)
    assert output == (run / "agent" / "reviews" / "scene-001").resolve()
    assert outcome.confirmed is False and outcome.summary["scene_only"] is True
    assert "replay/video-0001/sheet-001.jpg" in seen[0] and str(output) in seen[0]
    latest = (run / "candidate" / "verification" / "latest-review.md").read_text(encoding="utf-8")
    assert "carved stone" in latest and latest == (output / "FEEDBACK.md").read_text(encoding="utf-8")


def test_strict_completion_needs_a_confirmed_review_of_the_build_as_it_stands(tmp_path, monkeypatch, capsys):
    run = _run(tmp_path, {"independent_review": "on"})
    reviews = run / "agent" / "reviews"
    reviews.mkdir(parents=True)
    (reviews / "latest.json").write_text("{}", encoding="utf-8")
    past = time.time() - 60
    os.utime(run / "candidate" / "index.html", (past, past))
    project.save("demo", {"name": "demo", "task_id": "video-demo", "status": "building",
                          "build": {"run": str(run), "target": 90}})
    summary = {"round": 3, "confirmed": True, "weighted_confirmed_percent": 93.0, "target_percent": 90}
    monkeypatch.setattr(building, "checks", lambda name: None)
    monkeypatch.setattr(building, "progress", lambda name: {
        "passed": 5, "total": 10, "targetSatisfied": False, "runtimeSatisfied": True, "independentReview": summary})

    def status() -> dict:
        assert building.status(["demo"]) == 0
        return json.loads(capsys.readouterr().out)["build"]

    out = status()                  # the reviewers' confirmation decides, not the builder's own 5 of 10
    assert out["complete"] is True and out["review"]["confirmed"] is True and out["review"]["current"] is True
    (run / "candidate" / "verification").mkdir()
    (run / "candidate" / "verification" / "latest-review.md").write_text("findings", encoding="utf-8")
    assert status()["complete"] is True    # the review's own write-up is not a change to the build
    (run / "candidate" / "index.html").write_text("<canvas id=new></canvas>", encoding="utf-8")
    out = status()
    assert out["complete"] is False and out["review"]["current"] is False and "again" in out["review"]["note"]


def test_a_strict_handoff_has_subagents_mark_what_the_footage_cannot_show(tmp_path):
    from types import SimpleNamespace

    from bench_builder.contract_audit import is_informational
    from recreate import analysis

    folder = tmp_path / "task" / "video_agent"
    (folder / "analysis").mkdir(parents=True)
    (folder / "input-manifest.json").write_text(json.dumps({"input_videos": [{"path": "clip.mp4", "duration_seconds": 20}]}))
    contract = folder / "analysis" / "game_design.json"
    contract.write_text(json.dumps({"observable_requirements": [
        {"id": "hud-health", "acceptance": "A health bar is drawn top left."},
        {"id": "boss-second-phase", "acceptance": "The boss changes its attacks at half health."}]}))
    reply = json.dumps({"requirements": [
        {"id": "hud-health", "evidence_quality": "clear", "reason": "drawn in every frame"},
        {"id": "boss-second-phase", "evidence_quality": "not_visible", "reason": "the footage ends before it"}]})
    seen: list[str] = []
    stop = threading.Event()

    def subagents() -> None:                            # your side: every brief the audit hands out gets its reply
        while not stop.is_set():
            for brief in folder.glob("**/asks/ask-*.md"):
                if review.ASK.fullmatch(brief.name) and not brief.with_suffix(".done").exists():
                    seen.append(brief.read_text(encoding="utf-8"))
                    brief.with_suffix(".reply.md").write_text(reply, encoding="utf-8")
                    brief.with_suffix(".done").write_text("", encoding="utf-8")
            time.sleep(0.01)

    def frame(video, at, output):                       # in place of FFmpeg: the clip is not a real video
        output.parent.mkdir(parents=True, exist_ok=True)
        return bool(output.write_bytes(b"frame"))

    helper = threading.Thread(target=subagents)
    helper.start()
    package = SimpleNamespace(package_dir=folder, analysis_dir=folder / "analysis")
    ask = review.handover(timeout_seconds=10, poll=0.01)
    try:
        line = analysis.audit(package, ask=ask, renderer=frame)
        asked = len(seen)
        again = analysis.audit(package, ask=ask, renderer=frame)
    finally:
        stop.set()
        helper.join(timeout=5)
    assert "1 clear, 0 weak, 1 not visible" in line
    assert asked and all("not_visible" in brief for brief in seen) and any("boss-second-phase" in brief for brief in seen)
    rows = {row["id"]: row for row in json.loads(contract.read_text())["observable_requirements"]}
    assert is_informational(rows["boss-second-phase"]) and not is_informational(rows["hud-health"])
    assert again == line and len(seen) == asked         # audited and unchanged: nobody is asked again
    assert "--review" in config._flags("analyze", "demo", {"footage": dict(config.DEFAULTS["footage"]),
                                                            "options": {**config.DEFAULTS["options"], "review": True}})
    assert "REVIEWER" in analysis.instructions("demo", tmp_path, SimpleNamespace(
        package_dir=folder, manifest_path=folder / "input-manifest.json", overview_dir=folder, analysis_dir=folder), False, True)


def test_the_build_page_turns_strict_completion_on():
    from recreate import web

    assert "build demo --review" in web._build_command("demo", ["replay_tools", "strict_completion", "render_kit"], 90)
    assert "--review" not in web._build_command("demo", ["replay_tools", "render_kit"], 90)


def test_review_is_an_option_of_the_file_and_of_build(tmp_path):
    settings = {"footage": dict(config.DEFAULTS["footage"]), "options": {**config.DEFAULTS["options"], "review": True}}
    assert "--review" in config._flags("build", "demo", settings)
    assert "--review" not in config._flags("build", "demo", {**settings, "options": config.DEFAULTS["options"]})
    assert builder_options({}, [*building.CORE_FEATURES, "strict_completion"])["independent_review"] == "on"
    prompt = tmp_path / "prompt.md"
    prompt.write_text("When you declare the goal complete, the Harness replays your build.\n", encoding="utf-8")
    prepared = {"candidate": tmp_path / "candidate", "prompt": prompt, "tools": ["builder_progress"]}
    assert "recreate review" not in building.instructions("demo", prepared, 90)
    text = building.instructions("demo", {**prepared, "reviewed": True}, 90)
    assert "uv run python -m recreate review demo" in text and "REVIEWER" in text and "--scene-only" in text
    source = inspect.getsource(building.prepare)
    assert "independent_review=reviewed" in source and "prepare_independent_review(" in source
