from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from bench_builder import video_agent_harness_runner as runner
from bench_builder.harness_plugins import HarnessRunResult
from bench_builder.video_agent_goal_runner import VideoAgentRunnerConfig


def _config(tmp_path: Path) -> VideoAgentRunnerConfig:
    package = tmp_path / "package"
    for name in ("analysis", "input", "overview", "samples"):
        (package / name).mkdir(parents=True)
    return VideoAgentRunnerConfig(
        analysis_dir=package / "analysis", input_dir=package / "input",
        overview_dir=package / "overview", samples_dir=package / "samples",
        codex_home=tmp_path / "run" / "codex-home", timeout_seconds=30,
        mcp_command=("fixture-python", "video_agent_tools.py"),
    )


def _selection(plugin_id="acpx", *, goal_mode=True):
    return {"id": "saved-analysis", "name": "Saved analysis", "plugin_id": plugin_id,
            "model": None, "options": {"agent": "gemini"}, "goal_mode": goal_mode,
            "timeout_seconds": 30}


def _result(*, status="complete", goal_status="complete", returncode=0, timed_out=False, stdout=""):
    return HarnessRunResult(command=("fixture",), returncode=returncode, stdout=stdout, stderr="",
                            duration_seconds=0.1, timed_out=timed_out,
                            evidence={"goal_status": goal_status}, events_name="events.jsonl", status=status)


def _plugin(monkeypatch, callback, plugin_id="acpx"):
    plugin = SimpleNamespace(
        descriptor=SimpleNamespace(plugin_id=plugin_id, events_name="plugin-events.jsonl", supports_goal_mode=True),
        validate_options=lambda options: dict(options), run=callback,
    )
    monkeypatch.setattr(runner, "get_harness_plugin", lambda _: plugin)
    return plugin


def _archive(request):
    payload = {"session": {"state": {"acp_session_id": "native-session"}}}
    path = request.evidence_dir / runner._ARCHIVES["acpx"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_saved_harness_gets_all_video_tools_and_configured_model(tmp_path, monkeypatch):
    config = _config(tmp_path)
    requests = []

    def run(request):
        requests.append(request)
        _archive(request)
        return _result(stdout='{"type":"agent_message","text":"done"}\n')

    _plugin(monkeypatch, run)
    events, threads = [], []
    result = runner.run_video_agent_harness(
        config, "Analyze only supplied videos", harness_config=_selection(),
        run_dir=tmp_path / "run", job_id="analysis", completion_check=lambda: [],
        event_callback=events.append, thread_bound_callback=threads.append,
    )
    request = requests[0]
    assert result.status == "completed" and result.goal_status == "complete"
    assert request.model == ""
    assert request.options == {"agent": "gemini"}
    assert request.candidate == config.analysis_dir
    assert request.conversation_id == "video-agent:analysis"
    assert request.previous_session_archive is None
    assert request.retry_count == 0
    assert request.mcp_servers == ({
        "name": "video_agent", "command": "fixture-python",
        "args": ["video_agent_tools.py", "--input-dir", str(config.input_dir),
                 "--overview-dir", str(config.overview_dir), "--samples-dir", str(config.samples_dir),
                 "--analysis-dir", str(config.analysis_dir)], "env": [],
    },)
    assert threads == ["native-session"]
    assert [event["type"] for event in events] == ["video_agent.budget", "item.updated", "goal.terminal"]
    assert events[1]["item"]["type"] == "agent_message"


def test_generic_harness_events_are_visible_before_completion(tmp_path, monkeypatch):
    observed = threading.Event()

    usage = json.dumps({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn", "usage": {
        "inputTokens": 12, "outputTokens": 340, "cachedReadTokens": 5_000, "totalTokens": 5_352}}})

    def run(request):
        (request.evidence_dir / "plugin-events.jsonl").write_text(
            '{"type":"tool_call","name":"sample_frames"}\n' + usage + "\n", encoding="utf-8",
        )
        assert observed.wait(3), "event must be forwarded while plugin is still running"
        return _result(stdout='{"type":"tool_call","name":"sample_frames"}\n')

    _plugin(monkeypatch, run)
    events = []

    def on_event(event):
        events.append(event)
        if event["type"] == "item.updated":
            observed.set()

    result = runner.run_video_agent_harness(
        _config(tmp_path), "analyze", harness_config=_selection(), run_dir=tmp_path / "run",
        job_id="streaming", event_callback=on_event,
    )
    assert result.status == "completed"
    assert sum(event["type"] == "item.updated" for event in events) == 1
    # The job's tokens are kept across turns although each turn replaces the event file.
    metrics = json.loads((tmp_path / "run" / "metrics.json").read_text(encoding="utf-8"))
    assert (metrics["output_tokens"], metrics["cached_input_tokens"]) == (340, 5_000)


@pytest.mark.parametrize("native", [True, False])
def test_acp_activity_merges_chunks_and_tools_without_rendering_images(native):
    adapter = runner._ActivityAdapter("native_acp" if native else "acpx")

    def emit(update):
        event = ({"type": "acp_session_update", "update": update} if native
                 else {"method": "session/update", "params": {"update": update}})
        return adapter.translate(event)

    first = emit({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Inspecting "}})
    second = emit({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "frames"}})
    assert first["item"]["id"] == second["item"]["id"]
    assert second["item"]["text"] == "Inspecting frames"
    thought = emit({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "private reasoning"}})
    assert thought["item"]["type"] == "reasoning"  # Existing activity UI excludes these.
    start = emit({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "sample_frames",
                  "rawInput": {"video": "video-0001"}, "status": "in_progress"})
    done = emit({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed",
                 "content": [{"type": "content", "content": {"type": "text", "text": "3 frames"}},
                             {"type": "content", "content": {"type": "image", "data": "binary-image"}}]})
    assert start["item"]["id"] == done["item"]["id"]
    assert done["type"] == "item.completed" and done["item"]["tool"] == "sample_frames"
    assert done["item"]["arguments"] == {"video": "video-0001"}
    assert done["item"]["result"]["content"] == [{"type": "text", "text": "3 frames"}]
    assert "native_event" in done


@pytest.mark.parametrize("wiki_enabled", [False, True])
def test_inventory_gaps_continue_exact_session_instead_of_completing(tmp_path, monkeypatch, wiki_enabled):
    from bench_builder.video_agent_skill import task_prompt

    config = replace(_config(tmp_path), wiki_enabled=wiki_enabled)
    package = SimpleNamespace(package_dir=config.analysis_dir.parent, analysis_dir=config.analysis_dir,
                              overview_dir=config.overview_dir,
                              manifest_path=config.analysis_dir.parent / "input-manifest.json")
    prompt = task_prompt(package, tmp_path / "SKILL.md", 30, native_goals=False,
                         wiki={"enabled": wiki_enabled})
    requests, prompts = [], []

    def run(request):
        requests.append(request)
        prompts.append(request.prompt_path.read_text(encoding="utf-8"))
        _archive(request)
        return _result()

    _plugin(monkeypatch, run)
    pending = iter([["object-1 has no source evidence"], []])
    result = runner.run_video_agent_harness(
        config, prompt, harness_config=_selection(), run_dir=tmp_path / "run",
        job_id="inventory", completion_check=lambda: next(pending),
    )
    assert result.status == "completed" and result.turn_count == 2
    assert requests[1].previous_session_archive.name == "acpx-session.json"
    assert requests[1].conversation_id == requests[0].conversation_id
    assert requests[1].turn_index == 2 and requests[1].resume_interrupted
    assert "object-1 has no source evidence" in prompts[1]
    assert requests[0].mcp_servers == requests[1].mcp_servers
    assert all(("read_wiki_page" in content) is wiki_enabled for content in prompts)
    assert all(("Only bound source videos" in content) is not wiki_enabled for content in prompts)


def test_inventory_gaps_without_archive_cannot_complete(tmp_path, monkeypatch):
    _plugin(monkeypatch, lambda _: _result())
    result = runner.run_video_agent_harness(
        _config(tmp_path), "analyze", harness_config=_selection(), run_dir=tmp_path / "run",
        job_id="no-archive", completion_check=lambda: ["missing evidence"],
    )
    assert result.status == "failed" and result.goal_status is None
    assert "retained no session archive" in result.message


def test_interrupted_native_session_resumes_archive_at_original_turn(tmp_path, monkeypatch):
    config = _config(tmp_path)
    requests = []

    def run(request):
        requests.append(request)
        _archive(request)
        if len(requests) == 1:
            raise KeyboardInterrupt("worker loss")
        return _result()

    _plugin(monkeypatch, run)
    kwargs = dict(harness_config=_selection(), run_dir=tmp_path / "run", job_id="recovery")
    with pytest.raises(KeyboardInterrupt):
        runner.run_video_agent_harness(config, "analyze", **kwargs)
    result = runner.run_video_agent_harness(config, "analyze", **kwargs)
    assert result.status == "completed"
    assert requests[1].turn_index == requests[0].turn_index == 1
    assert requests[1].resume_interrupted
    assert requests[1].previous_session_archive.is_file()


def test_interrupted_session_without_archive_never_creates_replacement(tmp_path, monkeypatch):
    config = _config(tmp_path)
    requests = []

    def run(request):
        requests.append(request)
        if len(requests) == 1:
            raise KeyboardInterrupt("worker loss")
        assert request.resume_interrupted
        assert request.previous_session_archive is None
        # ACPX owns safe attachment to the previously named session without creating one.
        return _result()

    _plugin(monkeypatch, run)
    kwargs = dict(harness_config=_selection(), run_dir=tmp_path / "run", job_id="recovery")
    with pytest.raises(KeyboardInterrupt):
        runner.run_video_agent_harness(config, "analyze", **kwargs)
    assert runner.run_video_agent_harness(config, "analyze", **kwargs).status == "completed"


@pytest.mark.parametrize("mode", ["cancelled", "timed_out", "blocked", "failed", "missing_goal"])
def test_generic_harness_infrastructure_outcomes_never_complete(tmp_path, monkeypatch, mode):
    clock = [100.0]
    cancelled = [False]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])

    def run(request):
        if mode == "cancelled":
            cancelled[0] = True
        if mode == "timed_out":
            clock[0] = 131.0
            assert request.cancel_requested()
        return _result(status=mode, returncode=1 if mode == "failed" else 0,
                       goal_status="blocked" if mode == "blocked" else None)

    _plugin(monkeypatch, run)
    result = runner.run_video_agent_harness(
        _config(tmp_path), "analyze", harness_config=_selection(), run_dir=tmp_path / "run",
        job_id="outcomes", cancellation_requested=lambda: cancelled[0],
    )
    assert result.status == ("failed" if mode == "missing_goal" else mode)
    assert result.goal_status != "complete"


def test_generic_harness_deadline_includes_previous_worker_attempts(tmp_path, monkeypatch):
    _plugin(monkeypatch, lambda _: pytest.fail("expired job must not launch"))
    config = replace(_config(tmp_path), started_at="2020-01-01T00:00:00+00:00")
    result = runner.run_video_agent_harness(
        config, "analyze", harness_config=_selection(), run_dir=tmp_path / "run", job_id="expired",
    )
    assert result.status == "timed_out" and result.turn_count == 0


def test_single_turn_profile_preserves_goal_mode_choice(tmp_path, monkeypatch):
    def run(request):
        assert request.goal_mode is False
        return _result(goal_status=None)

    _plugin(monkeypatch, run)
    result = runner.run_video_agent_harness(
        _config(tmp_path), "analyze", harness_config=_selection(goal_mode=False),
        run_dir=tmp_path / "run", job_id="single-turn", completion_check=lambda: [],
    )
    assert result.status == "completed"


def test_a_planned_session_rollover_rebinds_the_thread_but_a_stray_session_still_fails(tmp_path, monkeypatch):
    """The acpx plugin replaces the conversation when its context passes the budget and counts it in
    session-generation.json. A long analysis continues on the fresh thread; an unexplained change fails."""
    def turn(session_id, generation=None):
        def run(request):
            payload = {"session": {"state": {"acp_session_id": session_id}}}
            (request.evidence_dir / runner._ARCHIVES["acpx"]).write_text(json.dumps(payload), encoding="utf-8")
            if generation is not None:
                (request.evidence_dir / "session-generation.json").write_text(json.dumps({"generation": generation}))
            return _result()
        return run

    for label, second, expected in (("rolled", turn("fresh-session", 1), "completed"), ("stray", turn("other"), None)):
        steps = iter([turn("first-session"), second])
        _plugin(monkeypatch, lambda request: next(steps)(request))
        pending = iter([["places.floor: a view sees through a wall"], []])
        bound = []
        base = tmp_path / label
        base.mkdir()
        arguments = dict(harness_config=_selection(), run_dir=base / "run", job_id=label,
                         completion_check=lambda: next(pending), thread_bound_callback=bound.append)
        config = _config(base)
        if expected:
            result = runner.run_video_agent_harness(config, "prompt", **arguments)
            assert result.status == expected and result.turn_count == 2 and bound == ["first-session", "fresh-session"]
        else:
            with pytest.raises(runner.VideoAgentRunnerError, match="different Video Agent session"):
                runner.run_video_agent_harness(config, "prompt", **arguments)
