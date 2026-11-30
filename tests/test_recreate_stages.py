"""The stages as the agent that runs the skill does them: nothing here starts an agent, and the pipeline's own
preparation is reused through the few places these tests pin."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from recreate import __main__ as commands
from recreate import analysis, building, project, tools

RECREATE = Path(commands.__file__).parent


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(project, "WORK", tmp_path / "work")
    return tmp_path / "work"


def test_no_command_is_routed_to_code_that_starts_an_agent():
    modules = {module for module, _function in commands.COMMANDS.values()}
    assert "recreate.pipeline" not in modules
    assert set(commands.COMMANDS) == {"doctor", "init", "check", "prepare", "analyze", "handoff", "build", "tool",
                                      "status", "deliver", "wait", "inbox", "done", "serve"}
    for name in ("analysis", "building", "tools", "config", "doctor", "deliver", "inbox", "web"):
        source = (RECREATE / f"{name}.py").read_text(encoding="utf-8")
        for started in ("subprocess.Popen", "codex login", "claude auth", "npx", "CODEX_HOME", "start_agent_build",
                        "start_video_agent_job", "poll_video_agent_job", "poll_benchmark_pipeline"):
            assert started not in source, f"recreate/{name}.py: {started}"


def test_the_pipeline_still_has_the_places_the_build_preparation_stands_in():
    from bench_builder import program_bench

    hand_over = inspect.signature(program_bench._run_lite_harness_plugin).parameters
    assert {"workspace", "prompt_path", "agent_dir", "mcp_servers"} <= set(hand_over)
    assert list(inspect.signature(program_bench._agent_workspace_lifecycle).parameters) == ["candidate", "mode", "engine"]
    assert list(inspect.signature(program_bench._new_run_dir).parameters) == ["root", "task_id", "agent_name"]
    assert {"task", "profile", "mode", "goal_mode", "harness_plugin_id", "harness_options", "timeout_seconds",
            "completion_threshold_percent"} <= set(inspect.signature(program_bench.run_agent_build).parameters)
    for name in ("_remove_unfinished_round_leftovers", "_write_json", "ProcessOutcome", "AgentProfile", "load_task"):
        assert hasattr(program_bench, name), name


def test_the_pipeline_still_has_what_the_analysis_uses():
    from bench_builder import video_agent, video_agent_inventory

    assert {"package", "job_id", "run_root", "model", "timeout_seconds", "harness_config", "wiki", "features"} <= set(
        inspect.signature(video_agent._new_video_agent_job).parameters)
    for name in ("load_video_agent_job", "_replace_job", "_save_video_agent_job", "_now", "_audit_contract",
                 "sync_video_agent_task_binding", "VIDEO_AGENT_RUN_ROOT"):
        assert hasattr(video_agent, name), name
    assert list(inspect.signature(video_agent_inventory.inventory_status).parameters) == ["samples_dir", "analysis_dir"]


def test_the_workspace_stays_open_after_the_preparation(tmp_path):
    candidate = tmp_path / "run" / "candidate"
    candidate.mkdir(parents=True)
    with building._open_workspace(candidate, mode="lite", engine="webgame"):
        state = json.loads((tmp_path / "run" / "workspace-state.json").read_text(encoding="utf-8"))
        assert state["status"] == "preparing"
        (candidate / "reference_screenshots").mkdir()                           # what the preparation lays out
        (candidate / "reference_screenshots" / "frame.png").write_bytes(b"png")
    assert json.loads((tmp_path / "run" / "workspace-state.json").read_text(encoding="utf-8"))["status"] == "open"
    assert (candidate / "reference_screenshots" / "frame.png").is_file()        # the pipeline's own lifecycle removes it


def test_the_tool_servers_are_kept_where_a_harness_would_be_started(tmp_path):
    captured: dict = {}
    workspace = SimpleNamespace(candidate=tmp_path / "candidate", public=tmp_path / "candidate" / "reference_screenshots")
    workspace.public.mkdir(parents=True)
    (workspace.public / "source_clip.mp4").write_bytes(b"clip")
    progress = {"name": "builder_progress", "command": "python", "args": ["progress.py", "--stdio"], "env": []}
    outcome, events, artifacts = building._hand_over(captured)(
        None, workspace=workspace, prompt_path=tmp_path / "prompt.md", agent_dir=tmp_path / "agent",
        mcp_servers=(progress,), plugin_id="x", profile=None, goal_mode=True)
    assert outcome.succeeded and outcome.duration_seconds == 0.0 and artifacts == {}
    saved = json.loads((tmp_path / "agent" / tools.SERVERS_FILE).read_text(encoding="utf-8"))["mcpServers"]
    assert [server["name"] for server in saved] == ["video_reference", "builder_progress"]
    assert captured["tools"] == ["video_reference", "builder_progress"] and captured["candidate"] == workspace.candidate


def test_build_instructions_turn_tool_names_into_commands(tmp_path):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Call `mcp__reference_replay__replay_compare`, then `mcp__builder_progress__update_progress`; "
                      "models come from `mcp__tripo3d__tripo_*`.\n", encoding="utf-8")
    text = building.instructions("demo", {"candidate": tmp_path / "candidate", "prompt": prompt,
                                          "tools": ["video_reference", "builder_progress"]}, 90)
    assert "mcp__" not in text
    assert "Call `replay_compare`, then `update_progress`; models come from `tripo_*`." in text
    assert "uv run python -m recreate tool demo TOOL" in text and "(90%)" in text
    assert str(tmp_path / "candidate") in text and "video_reference, builder_progress" in text
    for agent in ("Codex", "Claude", "acpx"):
        assert agent not in text.split("---", 1)[0]


def test_analysis_instructions_name_the_skill_the_tools_and_the_handoff(tmp_path):
    run = tmp_path / "job"
    run.mkdir()
    (run / "instructions.json").write_text(json.dumps({"skill_directory": str(run / "skills" / "video")}), encoding="utf-8")
    package = SimpleNamespace(package_dir=tmp_path / "package", manifest_path=tmp_path / "package" / "input-manifest.json",
                              overview_dir=tmp_path / "package" / "overview", analysis_dir=tmp_path / "package" / "analysis")
    package.package_dir.mkdir()
    package.manifest_path.write_text("{}", encoding="utf-8")
    plain = analysis.instructions("demo", SimpleNamespace(run_dir=run, wiki={"enabled": False}), package)
    assert str(run / "skills" / "video" / "SKILL.md") in plain
    assert "uv run python -m recreate tool demo TOOL" in plain and "uv run python -m recreate handoff demo" in plain
    assert "do not look it up" in plain and "search_wiki" not in plain and "draft_asset_manifest" not in plain
    researched = analysis.instructions("demo", SimpleNamespace(run_dir=run, wiki={"enabled": True}), package)
    assert "search_wiki" in researched and "get_wiki_status" in researched


def test_tools_come_from_the_build_once_there_is_one(tmp_path, monkeypatch):
    project.save("demo", {"name": "demo", "task_id": "video-demo"})
    monkeypatch.setattr(tools, "footage_server", lambda name: {"name": "footage", "command": "python", "args": []})
    assert [server["name"] for server in tools.servers("demo")] == ["footage"]
    run = tmp_path / "run"
    (run / "agent").mkdir(parents=True)
    (run / "agent" / tools.SERVERS_FILE).write_text(json.dumps({"mcpServers": [{"name": "builder_progress"}]}), encoding="utf-8")
    project.save("demo", {"name": "demo", "task_id": "video-demo", "build": {"run": str(run), "gl_backend": "gpu"}})
    assert [server["name"] for server in tools.servers("demo")] == ["builder_progress"]
    monkeypatch.delenv("GBB_GL_BACKEND", raising=False)
    tools._graphics("demo")
    import os

    assert os.environ.pop("GBB_GL_BACKEND") == "gpu"


def test_a_tools_answer_is_read_as_data():
    text = lambda value: SimpleNamespace(content=[SimpleNamespace(text=value)], structured_content=None, is_error=False)
    assert tools._value(text('{"status": "running", "replay_id": "r1"}')) == {"status": "running", "replay_id": "r1"}
    assert tools._value(text("not json")) == "not json"
    assert tools._value(SimpleNamespace(content=[], structured_content={"result": [1, 2]}, is_error=False)) == [1, 2]
    assert tools._value(SimpleNamespace(content=[SimpleNamespace(text="no such video")], structured_content=None,
                                        is_error=True)) == {"error": "no such video"}


def test_status_reports_the_builds_own_record(monkeypatch, capsys):
    project.save("demo", {"name": "demo", "task_id": "video-demo", "status": "building",
                          "build": {"run": "runs/video-demo/20260101T000000Z-own-agent", "target": 90}})
    monkeypatch.setattr(building, "progress", lambda name: {
        "passed": 9, "total": 10, "percentage": 90.0, "targetPercent": 90, "targetSatisfied": True,
        "runtimeSatisfied": False, "runtimeChecks": [{"id": "startup", "status": "pending"}]})
    assert building.status(["demo"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["build"]["passed"] == 9 and out["build"]["complete"] is False and "contract" not in out
