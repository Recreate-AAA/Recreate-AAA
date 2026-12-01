"""The stages as the agent that runs the skill does them: nothing here starts an agent, the harness is not in the
repository, and the pipeline's own preparation is called step by step through the functions these tests pin."""

from __future__ import annotations

import inspect
import json
import re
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
    assert not (RECREATE / "pipeline.py").exists()
    assert set(commands.COMMANDS) == {"doctor", "init", "check", "confirm", "prepare", "analyze", "handoff", "build", "tool",
                                      "status", "review", "deliver", "wait", "inbox", "done", "serve"}
    for name in ("analysis", "building", "footage", "tools", "config", "doctor", "deliver", "inbox", "web", "project",
                 "review"):
        source = (RECREATE / f"{name}.py").read_text(encoding="utf-8")
        if name == "review":     # it gives make_completion_review the record it imports by that name, and imports none
            assert not re.search(r"(from|import) gamedev_bench_harness", source)
            source = source.replace('"gamedev_bench_harness"', "")
        for started in ("subprocess.Popen", "codex login", "claude auth", "npx", "CODEX_HOME", "start_agent_build",
                        "run_agent_build(", "start_video_agent_job", "load_video_agent_job", "poll_benchmark_pipeline",
                        "harness_plugins", "gamedev_bench_harness", "harness_settings", "benchmark_pipeline"):
            assert started not in source, f"recreate/{name}.py: {started}"


def test_the_harness_is_not_carried():
    root = RECREATE.parent
    assert not (root / "harness_runtime").exists()
    for gone in ("harness_plugins/dsh.py", "harness_plugins/registry.py", "harness_settings.py", "harness_conversation.py"):
        assert not (root / "bench_builder" / gone).exists(), gone
    from bench_builder import benchmark_pipeline, video_agent_goal_runner, video_agent_harness_runner
    from bench_builder.harness_plugins import acpx, get_harness_plugin

    for stand_in in (get_harness_plugin, acpx._resolve_acpx_command, benchmark_pipeline._process_alive,
                     video_agent_goal_runner.run_video_agent_goal_loop, video_agent_harness_runner.run_video_agent_harness):
        with pytest.raises(RuntimeError, match="does not carry"):
            stand_in()
    assert "gamedev-bench-harness" not in (root / "pyproject.toml").read_text(encoding="utf-8")


def test_the_pipeline_still_has_the_steps_the_build_preparation_calls():
    from bench_builder import program_bench as pb
    from bench_builder.asset_pregen import prepare_asset_pregeneration
    from bench_builder.builder_progress_tools import LOCAL_BUILDER_PROGRESS_HARNESSES, prepare_builder_progress_prompt
    from bench_builder.reconstruction import prepare_reconstruction
    from bench_builder.replay_compare_tools import prepare_replay_compare
    from bench_builder.tripo_tools import TRIPO_HARNESSES, prepare_tripo_skill

    for name in ("load_task", "validate_agent_build_inputs", "_require_indexed_workflow", "_new_run_dir", "_reject_links",
                 "is_local_task", "_prepare_workspace_assets", "_make_unprivileged_tree_writable", "_container_user",
                 "_prepare_public_inputs", "_write_json", "_prepare_shell_workspace", "agent_harness_prompt_text",
                 "_component_scores", "RUN_ROOT", "RESULT_NAME", "SCHEMA_VERSION"):
        assert hasattr(pb, name), name
    assert {"shell_workspace", "goal_mode", "completion_threshold_percent", "progress_tools_available",
            "independent_review"} <= set(inspect.signature(pb.agent_harness_prompt_text).parameters)
    for prepare in (prepare_builder_progress_prompt, prepare_tripo_skill, prepare_asset_pregeneration, prepare_replay_compare):
        assert "plugin_id" in inspect.signature(prepare).parameters
    assert LOCAL_BUILDER_PROGRESS_HARNESSES == TRIPO_HARNESSES == {building.RUN_LABEL}
    source = inspect.getsource(prepare_replay_compare)
    assert f'plugin_id != "{building.RUN_LABEL}"' in source and '"acpx"' not in source
    assert {"run_dir", "candidate", "public", "fresh", "figures", "view"} <= set(inspect.signature(prepare_reconstruction).parameters)


def test_the_pipeline_still_has_what_the_analysis_uses():
    from bench_builder import video_agent, video_agent_inventory, video_agent_skill
    from bench_builder.contract_audit import audit_video_agent_job

    for name in ("_bind_asset_manifest", "_bind_wiki_systems", "_atomic_write_text", "prepare_video_agent_input",
                 "VIDEO_AGENT_DOCUMENT_NAMES"):
        assert hasattr(video_agent, name), name
    assert list(inspect.signature(video_agent_inventory.inventory_status).parameters) == ["samples_dir", "analysis_dir"]
    assert {"analysis_dir", "codex_home", "run_dir", "native_codex"} <= set(inspect.signature(video_agent_skill.snapshot_skill).parameters)
    assert {"mode", "command", "reviewer_runner", "progress"} <= set(inspect.signature(audit_video_agent_job).parameters)


def test_handoff_binds_the_contract_where_the_build_reads_it(tmp_path):
    from bench_builder.program_bench import _video_agent_document_inputs

    package_dir = tmp_path / "task" / "video_agent"
    (package_dir / "analysis").mkdir(parents=True)
    (package_dir / "overview").mkdir()
    for name in ("GAMEPLAY.md", "game_design.json"):
        (package_dir / "analysis" / name).write_text("{}" if name.endswith(".json") else "# Game\n", encoding="utf-8")
    (package_dir / "input-manifest.json").write_text("{}", encoding="utf-8")
    manifest = {"inputs": {"starter": "task"}, "video_agent": {"status": "prepared"}}
    (tmp_path / "task" / "benchmark.json").write_text(json.dumps(manifest), encoding="utf-8")
    task = SimpleNamespace(package_dir=tmp_path / "task", manifest=manifest, manifest_path=tmp_path / "task" / "benchmark.json")
    package = SimpleNamespace(package_dir=package_dir, analysis_dir=package_dir / "analysis",
                              manifest_path=package_dir / "input-manifest.json")
    import bench_builder.program_bench as pb

    loaded = []
    original = pb.load_task
    pb.load_task = lambda path: loaded.append(path)
    try:
        analysis.bind(task, package)
    finally:
        pb.load_task = original
    written = json.loads(task.manifest_path.read_text(encoding="utf-8"))
    assert written["inputs"]["video_agent_documents"] == ["video_agent/analysis/GAMEPLAY.md", "video_agent/analysis/game_design.json"]
    assert written["inputs"]["video_agent_evidence"] == ["video_agent/overview"] and written["inputs"]["starter"] == "task"
    assert written["video_agent"]["status"] == "completed" and loaded == [tmp_path / "task"]
    assert _video_agent_document_inputs(SimpleNamespace(manifest=written)) == tuple(written["inputs"]["video_agent_documents"])


def test_the_analysis_state_comes_from_the_recreations_own_record():
    project.save("demo", {"name": "demo", "task_id": "video-demo"})
    assert analysis.state("demo")["status"] == "not_started"
    project.save("demo", {"name": "demo", "task_id": "video-demo", "analysis": {
        "features": ["tripo_assets"], "wiki": None, "started_at": "t0", "updated_at": "t1", "handed_off_at": None}})
    assert analysis.state("demo") == {"status": "running", "handedOff": False, "features": ["tripo_assets"],
                                      "wiki": {"enabled": False}, "startedAt": "t0", "updatedAt": "t1"}
    project.save("demo", {"name": "demo", "task_id": "video-demo", "analysis": {"handed_off_at": "t2"}})
    assert analysis.state("demo")["handedOff"] is True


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
    skill = tmp_path / "analysis" / "skills" / "video"
    package = SimpleNamespace(package_dir=tmp_path / "package", manifest_path=tmp_path / "package" / "input-manifest.json",
                              overview_dir=tmp_path / "package" / "overview", analysis_dir=tmp_path / "package" / "analysis")
    package.package_dir.mkdir()
    package.manifest_path.write_text("{}", encoding="utf-8")
    plain = analysis.instructions("demo", skill, package, wiki=False)
    assert str(skill / "SKILL.md") in plain
    assert "uv run python -m recreate tool demo TOOL" in plain and "uv run python -m recreate handoff demo" in plain
    assert "do not look it up" in plain and "search_wiki" not in plain and "draft_asset_manifest" not in plain
    researched = analysis.instructions("demo", skill, package, wiki=True)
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
