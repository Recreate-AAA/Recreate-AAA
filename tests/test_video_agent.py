from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bench_builder import video_agent as video_agent_module
from bench_builder.builder_evidence import BUILDER_EVIDENCE_NAME
from bench_builder.video_agent import (
    VIDEO_AGENT_DOCUMENT_NAMES,
    VideoAgentError,
    bind_video_agent_to_task,
    cancel_video_agent_job,
    load_video_agent_job,
    poll_video_agent_job,
    prepare_video_agent_input,
    start_video_agent_job,
    require_video_agent_complete,
)
from bench_builder.program_bench import ProgramBenchTask, load_task
from bench_builder.video_agent_goal_runner import (
    VideoAgentRunnerConfig,
    VideoAgentRunnerResult,
    build_video_agent_codex_argv,
    run_video_agent_goal_loop,
)


def _synthetic_video(path: Path, *, seconds: int = 3) -> Path:
    import imageio_ffmpeg

    path.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        (
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x180:rate=10:duration={seconds}",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(path),
        ),
        capture_output=True,
        timeout=180,
        check=False,
    )
    if completed.returncode != 0 or not path.is_file():
        pytest.skip("the bundled FFmpeg build could not render synthetic video")
    return path


def test_prepare_normalizes_multiple_sources_and_seeds_overview_handoff(
    tmp_path: Path,
) -> None:
    recording = _synthetic_video(tmp_path / "source" / "recording.webm", seconds=3)
    upload = _synthetic_video(tmp_path / "source" / "clip.mp4", seconds=4)
    package_dir = tmp_path / "dataset" / "task" / "demo" / "video_agent"

    package = prepare_video_agent_input(
        [recording, upload],
        package_dir,
        source_binding={"source_kind": "fixture", "task_id": "demo"},
    )

    assert package.package_dir == package_dir.resolve()
    assert sorted(path.name for path in package.input_dir.glob("*.mp4")) == [
        "video-0001.mp4",
        "video-0002.mp4",
    ]
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    from bench_builder.taxonomy import TAXONOMY_VERSION
    assert manifest["taxonomy_version"] == TAXONOMY_VERSION
    # Only a job with the tripo_assets workflow feature pins the asset manifest.
    assert "asset_manifest_version" not in manifest
    assert manifest["source_binding"] == {
        "source_kind": "fixture",
        "task_id": "demo",
    }
    assert manifest["analysis_dir"] == "analysis"
    assert manifest["overview_dir"] == "overview"
    assert manifest["samples_dir"] == "samples"
    assert [video["id"] for video in manifest["input_videos"]] == [
        "video-0001",
        "video-0002",
    ]
    assert [video["path"] for video in manifest["input_videos"]] == [
        "input/video-0001.mp4",
        "input/video-0002.mp4",
    ]
    assert all(video["duration_seconds"] > 0 for video in manifest["input_videos"])
    assert all(video["overview_frames"] for video in manifest["input_videos"])
    for video in manifest["input_videos"]:
        assert all((package_dir / path).is_file() for path in video["overview_frames"])
        assert all(path.startswith(f"overview/{video['id']}/") for path in video["overview_frames"])

    gameplay = package.gameplay_path.read_text(encoding="utf-8")
    assert "## Game overview" in gameplay
    assert "## Core loop" in gameplay
    assert "## Victory and failure conditions" in gameplay
    assert "## Generated document index" in gameplay
    assert "## Recommended reading order" in gameplay
    for video in manifest["input_videos"]:
        assert video["path"] in gameplay
        assert video["overview_frames"][0] in gameplay

    design = json.loads(package.game_design_path.read_text(encoding="utf-8"))
    assert set(design) == {
        "schema_version",
        "taxonomy_version",
        "input_videos",
        "game_identity",
        "core_loop",
        "documents",
        "mechanics",
        "observable_requirements",
        "object_catalog",
        "interval_inventory",
        "reference_instances",
        "coverage_matrix",
        "requirement_dependencies",
        "reference_checkpoints",
        "lifecycle",
        "entities",
        "places",
        "evidence_path",
        "video_agent",
    }
    assert design["documents"] == [{"path": "GAMEPLAY.md", "topics": []}]
    assert design["taxonomy_version"] == TAXONOMY_VERSION
    assert design["observable_requirements"] == []
    assert design["requirement_dependencies"] == []
    assert design["reference_checkpoints"] == []
    assert design["lifecycle"] == {
        "victory_conditions": [],
        "failure_conditions": [],
        "restart": {"status": "awaiting_video_analysis"},
    }
    assert design["input_videos"] == ["video-0001", "video-0002"]
    assert VIDEO_AGENT_DOCUMENT_NAMES == (
        "GAMEPLAY.md",
        "MECHANICS.md",
        "ENTITIES.md",
        "WORLD.md",
        "PRESENTATION.md",
        "EVIDENCE.md",
        "game_design.json",
        "space_track.json",
        "motion_track.json",
        "audio_track.json",
        "feel_track.json",
    )
    assert not any(
        (package.analysis_dir / name).exists()
        for name in VIDEO_AGENT_DOCUMENT_NAMES
        if name not in {"GAMEPLAY.md", "game_design.json"}
    )

    from bench_builder.video_agent_skill import SKILL_SOURCE
    prompt = video_agent_module._video_agent_prompt(package, SKILL_SOURCE / "SKILL.md", 600)
    assert "$video-to-game-understanding" in prompt
    assert str(package.manifest_path) in prompt
    assert "600 seconds" in prompt
    assert "required execution sequence" not in prompt


def test_existing_package_keeps_its_binding_and_analysis_after_source_mutation(
    tmp_path: Path,
) -> None:
    source = _synthetic_video(tmp_path / "source.mp4")
    package_dir = tmp_path / "video_agent"
    original = prepare_video_agent_input(
        [source], package_dir, source_binding={"task_id": "original"}
    )
    original.gameplay_path.write_text("agent-authored analysis\n", encoding="utf-8")
    source.write_bytes(b"changed after binding")

    reopened = prepare_video_agent_input(
        [source], package_dir, source_binding={"task_id": "replacement"}
    )

    assert reopened == original
    manifest = json.loads(reopened.manifest_path.read_text(encoding="utf-8"))
    assert manifest["source_binding"] == {"task_id": "original"}
    assert reopened.gameplay_path.read_text(encoding="utf-8") == "agent-authored analysis\n"
    assert [path.name for path in reopened.input_dir.glob("*.mp4")] == [
        "video-0001.mp4"
    ]


def test_reopening_legacy_package_does_not_migrate_or_rewrite_contract(tmp_path: Path) -> None:
    package = _prepared_package(tmp_path)
    for path in (package.manifest_path, package.game_design_path):
        content = json.loads(path.read_text())
        del content["taxonomy_version"]
        path.write_text(json.dumps(content, indent=3) + "\n")
    before = {path: path.read_bytes() for path in (package.manifest_path, package.game_design_path)}
    reopened = prepare_video_agent_input([], package.package_dir, source_binding={"task_id": "ignored"})
    assert reopened == package
    assert all(path.read_bytes() == raw for path, raw in before.items())


def test_prepare_rejects_a_symlinked_manifest(tmp_path: Path) -> None:
    package_dir = tmp_path / "video_agent"
    package_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"schema_version": 1}', encoding="utf-8")
    try:
        (package_dir / "input-manifest.json").symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is unavailable")

    with pytest.raises(VideoAgentError, match="manifest must not be a symlink"):
        prepare_video_agent_input(
            [], package_dir, source_binding={"task_id": "symlink"}
        )


def _runner_config(tmp_path: Path) -> VideoAgentRunnerConfig:
    package = tmp_path / "video-agent"
    analysis = package / "analysis"
    input_dir = package / "input"
    overview = package / "overview"
    samples = package / "samples"
    for directory in (analysis, input_dir, overview, samples):
        directory.mkdir(parents=True, exist_ok=True)
    return VideoAgentRunnerConfig(
        analysis_dir=analysis,
        input_dir=input_dir,
        overview_dir=overview,
        samples_dir=samples,
        codex_home=tmp_path / "run" / "codex-home",
        model="fixture-model",
        timeout_seconds=30,
        codex_binary="fixture-codex",
        mcp_command=("fixture-python", "fixture-video-agent-tools.py"),
    )


def _turn(
    lines: list[dict[str, Any]],
    *,
    returncode: int = 0,
    timed_out: bool = False,
):
    def execute(_argv, **kwargs):
        for event in lines:
            kwargs["on_stdout_line"](json.dumps(event) + "\n")
        return subprocess.CompletedProcess(
            _argv,
            returncode,
            stdout="",
            stderr="turn failed" if returncode else "",
        ), timed_out

    return execute


def test_turn_streams_stderr_before_the_process_finishes(tmp_path: Path) -> None:
    import os
    import sys
    from bench_builder.video_agent_goal_runner import _execute_turn

    acknowledged = tmp_path / "stderr-observed"
    seen = []

    def on_stderr(line):
        seen.append(line)
        acknowledged.write_text("received", encoding="utf-8")

    # The child exits successfully only if the callback runs while it is alive.
    code = (
        "import pathlib, sys, time\n"
        "marker = pathlib.Path(sys.argv[1])\n"
        "print('live diagnostic', file=sys.stderr, flush=True)\n"
        "deadline = time.monotonic() + 3\n"
        "while not marker.exists() and time.monotonic() < deadline: time.sleep(0.02)\n"
        "sys.exit(0 if marker.exists() else 7)\n"
    )
    completed, timed_out = _execute_turn(
        [sys.executable, "-u", "-c", code, str(acknowledged)],
        cwd=tmp_path, env=os.environ, input_text="", timeout_seconds=5,
        on_stdout_line=lambda _: None, on_stderr_line=on_stderr,
        cancellation_requested=lambda: False,
    )
    assert completed.returncode == 0
    assert not timed_out
    assert seen == ["live diagnostic\n"]
    assert completed.stderr == "live diagnostic\n"


@pytest.mark.parametrize("streamed", [True, False])
def test_goal_runner_retains_stderr_exactly_once(tmp_path: Path, streamed: bool) -> None:
    captured = []

    def execute(argv, **kwargs):
        if streamed:
            kwargs["on_stderr_line"]("diagnostic\n")
            assert captured == ["diagnostic\n"]
        kwargs["on_stdout_line"](json.dumps({"type": "goal.terminal", "goal_status": "complete"}))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="diagnostic\n"), False

    result = run_video_agent_goal_loop(
        _runner_config(tmp_path), "Analyze", turn_executor=execute,
        terminal_log_callback=captured.append,
    )
    assert result.status == "completed"
    assert captured == ["diagnostic\n"]


def test_goal_runner_stops_resuming_a_budget_exhausted_goal(tmp_path: Path, monkeypatch) -> None:
    from bench_builder import video_agent_goal_runner as runner

    monkeypatch.setattr(runner, "_persisted_goal_status", lambda *_: "budget_limited")
    result = run_video_agent_goal_loop(
        _runner_config(tmp_path), "Analyze the video",
        turn_executor=_turn([{"type": "thread.started", "thread_id": "spent-goal"}]),
    )
    assert result.status == "failed"
    assert result.turn_count == 1
    assert result.returncode == 75
    assert "token budget" in result.message


@pytest.mark.parametrize("native_status,expected,returncode", [
    ("blocked", "blocked", 2),
    ("budget_limited", "failed", 75),
    ("active", "failed", 1),
    ("complete", "completed", 0),
])
def test_inventory_correction_refreshes_native_goal_state(tmp_path, native_status, expected, returncode):
    config = replace(_runner_config(tmp_path), max_turns=2)
    prompts = []

    def execute(argv, **kwargs):
        prompts.append(kwargs["input_text"])
        with sqlite3.connect(config.codex_home / "goals_1.sqlite") as database:
            if len(prompts) == 1:
                database.execute("CREATE TABLE thread_goals (thread_id TEXT PRIMARY KEY, status TEXT NOT NULL)")
                database.execute("INSERT INTO thread_goals VALUES (?, ?)", ("inventory-correction", "complete"))
                kwargs["on_stdout_line"](json.dumps({"type": "thread.started", "thread_id": "inventory-correction"}))
                kwargs["on_stdout_line"](json.dumps({"type": "goal.terminal", "goal_status": "complete"}))
            else:
                assert "missing source evidence" in kwargs["input_text"]
                database.execute("UPDATE thread_goals SET status = ?", (native_status,))
                # The current native state need not be reported in the CLI's
                # recognized goal.terminal shape on this correction turn.
                kwargs["on_stdout_line"](json.dumps({"type": "item.completed", "item": {"type": "agent_message"}}))
        return subprocess.CompletedProcess(argv, 0, "", ""), False

    result = run_video_agent_goal_loop(
        config, "analyze", turn_executor=execute,
        completion_check=lambda: ["missing source evidence"] if len(prompts) == 1 else [],
    )
    assert result.status == expected and result.returncode == returncode
    assert result.turn_count == 2
    assert (result.goal_status == "complete") == (native_status == "complete")


def test_goal_runner_persists_thread_before_consuming_next_event(
    tmp_path: Path,
) -> None:
    config = _runner_config(tmp_path)
    observed: list[str] = []
    persisted: list[str] = []

    def execute(_argv, **kwargs):
        kwargs["on_stdout_line"](
            json.dumps({"type": "thread.started", "thread_id": "thread-1"}) + "\n"
        )
        assert persisted == ["thread-1"]
        kwargs["on_stdout_line"](
            json.dumps(
                {"type": "goal.terminal", "goal_status": "complete", "message": "done"}
            )
            + "\n"
        )
        return subprocess.CompletedProcess(_argv, 0, stdout="", stderr=""), False

    result = run_video_agent_goal_loop(
        config,
        "Analyze the videos",
        event_callback=lambda event: observed.append(str(event["type"])),
        thread_bound_callback=persisted.append,
        turn_executor=execute,
    )

    assert result.status == "completed"
    assert result.thread_id == "thread-1"
    assert observed == ["video_agent.budget", "thread.started", "goal.terminal"]


def test_goal_runner_automatically_continues_until_goal_complete(tmp_path: Path) -> None:
    config = _runner_config(tmp_path)
    calls: list[tuple[tuple[str, ...], str, str]] = []
    turns = iter(
        (
            _turn([{"type": "thread.started", "thread_id": "thread-1"}]),
            _turn([{"type": "item.completed", "item": {"type": "agent_message"}}]),
            _turn(
                [
                    {
                        "type": "goal.terminal",
                        "goal_status": "complete",
                        "message": "analysis complete",
                    }
                ]
            ),
        )
    )

    def execute(argv, **kwargs):
        calls.append((tuple(argv), kwargs["input_text"], kwargs["env"]["CODEX_HOME"]))
        return next(turns)(argv, **kwargs)

    result = run_video_agent_goal_loop(
        config,
        "Analyze the videos",
        turn_executor=execute,
    )

    assert result.status == "completed"
    assert result.goal_status == "complete"
    assert result.turn_count == 3
    assert "resume" not in calls[0][0]
    assert all("resume" in argv for argv, _prompt, _home in calls[1:])
    assert all("get_goal" in prompt for _argv, prompt, _home in calls[1:])
    assert len({home for _argv, _prompt, home in calls}) == 1


def test_goal_runner_resume_uses_exact_session_and_isolated_home(tmp_path: Path) -> None:
    config = _runner_config(tmp_path)
    calls: list[tuple[tuple[str, ...], str, dict[str, str]]] = []

    def execute(argv, **kwargs):
        calls.append((tuple(argv), kwargs["input_text"], kwargs["env"]))
        return _turn(
            [
                {
                    "type": "goal.terminal",
                    "goal_status": "complete",
                    "message": "done",
                }
            ]
        )(argv, **kwargs)

    result = run_video_agent_goal_loop(
        config,
        "unused initial prompt",
        thread_id="thread-existing",
        turn_executor=execute,
    )

    argv, prompt, env = calls[0]
    assert result.thread_id == "thread-existing"
    assert calls == [(argv, prompt, env)]
    assert argv == build_video_agent_codex_argv(
        config, thread_id="thread-existing"
    )
    assert argv.count("thread-existing") == 1
    assert "resume" in argv
    assert "get_goal" in prompt
    assert "--ignore-user-config" in argv
    assert "--ignore-rules" in argv
    assert env["CODEX_HOME"] == str(config.codex_home.resolve())

    config_text = (config.codex_home / "config.toml").read_text(encoding="utf-8")
    assert config_text.count("[mcp_servers.") == 1
    assert "[mcp_servers.video_agent]" in config_text
    assert "fixture-video-agent-tools.py" in config_text
    assert "get_video_metadata" in config_text
    assert "sample_frames" in config_text
    assert "startup_timeout_sec = 120" in config_text
    assert "tool_timeout_sec = 180" in config_text

    joined = "\n".join(argv)
    assert "mcp_servers={}" in joined
    assert "features.plugins=false" in joined
    assert "features.apps=false" in joined
    assert "features.computer_use=false" in joined
    assert "features.skill_search=false" in joined
    assert "mcp_servers.video_agent.startup_timeout_sec=120" in joined
    assert "mcp_servers.video_agent.tool_timeout_sec=180" in joined
    assert "--sandbox" in argv
    assert "danger-full-access" in argv


def test_goal_runner_seeds_existing_codex_login_into_job_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _runner_config(tmp_path)
    host_home = tmp_path / "host-codex"
    host_home.mkdir()
    (host_home / "auth.json").write_text('{"tokens":"fixture"}\n', encoding="utf-8")
    config = replace(config, auth_path=host_home / "auth.json")

    result = run_video_agent_goal_loop(
        config,
        "Analyze",
        thread_id="thread-existing",
        turn_executor=_turn(
            [
                {
                    "type": "goal.terminal",
                    "goal_status": "complete",
                    "message": "done",
                }
            ]
        ),
    )

    assert result.status == "completed"
    assert (config.codex_home / "auth.json").read_text(encoding="utf-8") == (
        '{"tokens":"fixture"}\n'
    )


def test_goal_runner_projects_persisted_complete_goal_as_terminal_event(
    tmp_path: Path,
) -> None:
    config = _runner_config(tmp_path)
    config.codex_home.mkdir(parents=True)
    database = sqlite3.connect(config.codex_home / "goals_1.sqlite")
    database.execute(
        "CREATE TABLE thread_goals (thread_id TEXT PRIMARY KEY, status TEXT NOT NULL)"
    )
    database.execute(
        "INSERT INTO thread_goals(thread_id, status) VALUES (?, ?)",
        ("thread-existing", "complete"),
    )
    database.commit()
    database.close()
    observed: list[dict[str, Any]] = []

    result = run_video_agent_goal_loop(
        config,
        "Analyze",
        thread_id="thread-existing",
        event_callback=observed.append,
        turn_executor=_turn([]),
    )

    assert result.status == "completed"
    assert result.goal_status == "complete"
    assert [e for e in observed if e["type"] != "video_agent.budget"] == [
        {
            "type": "goal.terminal",
            "thread_id": "thread-existing",
            "goal_status": "complete",
            "message": "Video Agent goal complete",
            "source": "persisted_goal_state",
        }
    ]


@pytest.mark.parametrize(
    ("events", "returncode", "timed_out", "cancelled", "expected"),
    [
        ([{"type": "goal.terminal", "goal_status": "blocked"}], 0, False, False, "blocked"),
        ([], 1, False, False, "failed"),
        ([], 124, True, False, "timed_out"),
        ([], 130, False, True, "cancelled"),
    ],
)
def test_goal_runner_infrastructure_outcomes_never_complete(
    tmp_path: Path,
    events: list[dict[str, Any]],
    returncode: int,
    timed_out: bool,
    cancelled: bool,
    expected: str,
) -> None:
    result = run_video_agent_goal_loop(
        _runner_config(tmp_path),
        "Analyze",
        thread_id="thread-existing",
        cancellation_requested=lambda: cancelled,
        turn_executor=_turn(events, returncode=returncode, timed_out=timed_out),
    )

    assert result.status == expected
    assert result.status != "completed"
    assert result.goal_status != "complete"


def test_goal_runner_unavailable_persisted_session_never_starts_replacement(
    tmp_path: Path,
) -> None:
    config = _runner_config(tmp_path)
    calls: list[tuple[str, ...]] = []

    def execute(argv, **kwargs):
        calls.append(tuple(argv))
        return _turn([], returncode=1)(argv, **kwargs)

    result = run_video_agent_goal_loop(
        config,
        "Analyze",
        thread_id="thread-missing",
        turn_executor=execute,
    )

    assert result.status == "failed"
    assert len(calls) == 1
    assert "resume" in calls[0]
    assert "thread-missing" in calls[0]


def _prepared_package(tmp_path: Path, *, package_dir: Path | None = None, task_id: str = "demo"):
    source = _synthetic_video(tmp_path / "source" / "fixture.mp4")
    return prepare_video_agent_input(
        [source],
        package_dir or tmp_path / "package",
        source_binding={"source_kind": "fixture", "task_id": task_id},
    )


def _install_inline_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    def launch(job_id: str, run_root: Path) -> None:
        try:
            video_agent_module._video_agent_worker_main(job_id, run_root)
        except KeyboardInterrupt:
            pass

    monkeypatch.setattr(video_agent_module, "_launch_video_agent_worker", launch)


def test_video_agent_freezes_full_harness_configuration(tmp_path, monkeypatch):
    package = _prepared_package(tmp_path)
    monkeypatch.setattr(video_agent_module, "_launch_video_agent_worker", lambda *_: None)
    selected = {"id": "analysis-claude", "name": "Claude analysis", "plugin_id": "acpx",
                "model": None, "options": {"agent": "claude"}, "goal_mode": True,
                "timeout_seconds": 1234}
    job = start_video_agent_job(package, job_id="saved-config", run_root=tmp_path / "runs",
                                model="ignored-legacy-model", timeout_seconds=10, harness_config=selected)
    assert job.harness_config == selected
    assert job.model == "" and job.timeout_seconds == 1234
    assert "selected agent" in job.prompt_path.read_text(encoding="utf-8")
    assert "do not call unavailable Codex goal" in job.prompt_path.read_text(encoding="utf-8")
    selected["options"]["agent"] = "gemini"
    selected["name"] = "Changed settings"
    reloaded = start_video_agent_job(package, job_id=job.job_id, run_root=tmp_path / "runs",
                                    harness_config=selected)
    assert reloaded.harness_config["options"] == {"agent": "claude"}
    assert reloaded.harness_config["name"] == "Claude analysis"
    assert job.harness_config["options"] == {"agent": "claude"}


def test_old_video_agent_job_restores_codex_without_model_literal(tmp_path, monkeypatch):
    package = _prepared_package(tmp_path)
    monkeypatch.setattr(video_agent_module, "_launch_video_agent_worker", lambda *_: None)
    job = start_video_agent_job(package, job_id="old-job", run_root=tmp_path / "runs")
    record = job.run_dir / "job.json"
    payload = json.loads(record.read_text(encoding="utf-8"))
    del payload["harness_config"]
    del payload["model"]
    del payload["wiki"]
    record.write_text(json.dumps(payload), encoding="utf-8")
    old = load_video_agent_job(job.job_id, run_root=tmp_path / "runs")
    assert old.model == ""
    assert old.harness_config["plugin_id"] == "codex_goals"
    assert old.harness_config["model"] is None
    assert old.wiki["enabled"] is False
    assert not (package.package_dir / "wiki").exists()


@pytest.mark.parametrize("plugin_id", ["codex_goals", "acpx"])
def test_optional_wiki_configuration_is_frozen_with_source_scope(tmp_path, monkeypatch, plugin_id):
    package = _prepared_package(tmp_path)
    monkeypatch.setattr(video_agent_module, "_launch_video_agent_worker", lambda *_: None)
    harness = {"plugin_id": plugin_id, "goal_mode": True, "timeout_seconds": 60,
               "options": {} if plugin_id == "codex_goals" else {"agent": "gemini"}}
    wiki = {"enabled": True, "game_name": "Celeste", "game_version": "1.4",
            "seed_urls": ["https://celeste.ink/wiki/Dashing"], "max_pages": 12}
    job = start_video_agent_job(package, job_id="wiki", run_root=tmp_path / "runs",
                                harness_config=harness, wiki=wiki)
    assert job.wiki == wiki
    assert json.loads((job.run_dir / "job.json").read_text(encoding="utf-8"))["wiki"] == wiki
    config_path = package.package_dir / "wiki/config.json"
    saved_config = config_path.read_bytes()
    prompt = job.prompt_path.read_text(encoding="utf-8")
    assert "Wiki research is ENABLED" in prompt and "Optional Wiki research" not in prompt
    assert "wiki_research.systems and wiki_research.maps" in prompt  # a required part of the handoff
    # A new job with research pins the systems table; the analysis then owes it (bench_builder.wiki_systems).
    assert json.loads(package.manifest_path.read_text(encoding="utf-8"))["wiki_systems_version"] == 1
    assert all(name in prompt for name in ("search_wiki", "read_wiki_page", "get_wiki_status"))
    assert str(config_path) in prompt
    assert "External game knowledge is authorized ONLY through these bound tools" in prompt
    provenance = json.loads((job.run_dir / "instructions.json").read_text(encoding="utf-8"))
    skill_dir = Path(provenance["skill_directory"])
    assert str(skill_dir / "SKILL.md") in prompt
    skill = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    contract = (skill_dir / "references/contract.md").read_text(encoding="utf-8")
    assert "## Wiki research" in skill and "read its article through every chunk" in skill
    assert "`wiki_research.systems` and `wiki_research.maps`" in skill
    assert "`systems`: `[{id, system, inputs, type_ids" in contract and "`maps`: `{status" in contract
    assert "source_refs" in contract and "evidence_status: documented" in contract
    assert "Do not inspect external game knowledge" not in prompt
    assert "Only bound source videos" not in prompt
    wiki["seed_urls"].append("https://celeste.ink/wiki/Jumping")
    reopened = start_video_agent_job(package, job_id="wiki", run_root=tmp_path / "runs",
                                     wiki={"enabled": False})
    assert reopened.wiki["enabled"] is True
    assert reopened.wiki["seed_urls"] == ["https://celeste.ink/wiki/Dashing"]
    assert config_path.read_bytes() == saved_config
    assert reopened.prompt_path.read_text(encoding="utf-8") == prompt


def test_wiki_is_disabled_by_default_without_network_tools(tmp_path, monkeypatch):
    package = _prepared_package(tmp_path)
    monkeypatch.setattr(video_agent_module, "_launch_video_agent_worker", lambda *_: None)
    job = start_video_agent_job(package, job_id="video-only", run_root=tmp_path / "runs")
    prompt = job.prompt_path.read_text(encoding="utf-8")
    assert job.wiki["enabled"] is False
    assert "Only bound source videos" in prompt
    assert "Do not inspect external game knowledge" in prompt
    assert "read_wiki_page" not in prompt
    assert not (package.package_dir / "wiki").exists()
    # Silent when off: no systems-table pin, and the job's skill has no Wiki research section.
    assert "wiki_systems_version" not in json.loads(package.manifest_path.read_text(encoding="utf-8"))
    provenance = json.loads((job.run_dir / "instructions.json").read_text(encoding="utf-8"))
    assert "## Wiki research" not in (Path(provenance["skill_directory"]) / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("enabled", [False, True])
def test_native_resume_preserves_optional_wiki_source_permission(tmp_path, enabled):
    config = replace(_runner_config(tmp_path), wiki_enabled=enabled)
    prompts = []

    def execute(argv, **kwargs):
        prompts.append(kwargs["input_text"])
        return _turn([{"type": "goal.terminal", "goal_status": "complete"}])(argv, **kwargs)

    result = run_video_agent_goal_loop(config, "initial", thread_id="retained",
                                       turn_executor=execute)
    assert result.status == "completed"
    assert ("read_wiki_page" in prompts[0]) is enabled
    assert ("only the bound video evidence" in prompts[0]) is not enabled


def test_video_agent_worker_dispatches_saved_harness_with_completion_gate(tmp_path, monkeypatch):
    package = _prepared_package(tmp_path)
    _install_inline_worker(monkeypatch)
    selected = {"id": "analysis-gemini", "name": "Gemini analysis", "plugin_id": "acpx",
                "model": None, "options": {"agent": "gemini"}, "goal_mode": True,
                "timeout_seconds": 1234}
    calls = []

    def run(config, prompt, **kwargs):
        calls.append(kwargs)
        assert config.model == "" and config.timeout_seconds == 1234
        assert kwargs["harness_config"] == selected
        assert kwargs["completion_check"]()  # The freshly seeded contract cannot complete yet.
        assert "do not call unavailable Codex goal" in prompt
        return VideoAgentRunnerResult("failed", None, None, 1, 1, False, "fixture stopped")

    monkeypatch.setattr(video_agent_module, "run_video_agent_harness", run)
    monkeypatch.setattr(video_agent_module, "run_video_agent_goal_loop", lambda *a, **k: pytest.fail("wrong runner"))
    job = start_video_agent_job(package, job_id="dispatch", run_root=tmp_path / "runs",
                                harness_config=selected)
    assert len(calls) == 1 and job.status == "failed"


@pytest.mark.parametrize("plugin_id", ["native_cli", "dsh", "cursor_cloud"])
def test_video_agent_rejects_unsupported_harness_before_creating_job(tmp_path, monkeypatch, plugin_id):
    package = _prepared_package(tmp_path)
    monkeypatch.setattr(video_agent_module, "_launch_video_agent_worker", lambda *_: pytest.fail("must not launch"))
    with pytest.raises(VideoAgentError, match="does not support Video Agent"):
        start_video_agent_job(package, job_id="unsupported", run_root=tmp_path / "runs",
                              harness_config={"plugin_id": plugin_id})
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("thread_id", [None, "existing-thread"])
def test_codex_video_agent_configured_model_omits_override(tmp_path, thread_id):
    config = replace(_runner_config(tmp_path), model="")
    argv = build_video_agent_codex_argv(config, thread_id=thread_id)
    assert "-m" not in argv
    assert "--model" not in argv


def test_video_agent_job_persists_thread_before_next_event_and_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _prepared_package(tmp_path)
    run_root = tmp_path / "runs" / "video_agent"
    _install_inline_worker(monkeypatch)
    event_types: list[str] = []

    def fake_goal_loop(config, prompt, **kwargs):
        assert config.analysis_dir == package.analysis_dir
        assert kwargs["completion_check"]()  # A new uninspected package cannot hand off.
        assert "detect_objects" in prompt
        assert str(package.overview_dir) in prompt
        from bench_builder.video_agent_skill import SKILL_SOURCE, WIKI_SECTION, without_section
        snapshot = config.codex_home / "skills/video-to-game-understanding/SKILL.md"
        from bench_builder.asset_manifest import without_skill_section
        # Without the tripo_assets feature the skill is the one before asset manifests existed, and
        # without Wiki research it has no Wiki research section.
        assert snapshot.read_text(encoding="utf-8") == without_section(without_skill_section(
            (SKILL_SOURCE / "SKILL.md").read_text(encoding="utf-8")), WIKI_SECTION)
        assert "## Asset manifest" not in snapshot.read_text(encoding="utf-8")
        assert "## Wiki research" not in snapshot.read_text(encoding="utf-8")
        assert "draft_asset_manifest" not in prompt
        provenance = json.loads((config.codex_home.parent / "instructions.json").read_text())
        import hashlib
        assert provenance["skill_files_sha256"]["SKILL.md"] == hashlib.sha256(snapshot.read_bytes()).hexdigest()
        assert str(snapshot) in prompt
        kwargs["event_callback"](
            {"type": "thread.started", "thread_id": "thread-job-1"}
        )
        bound = load_video_agent_job("demo-analysis", run_root=run_root)
        assert bound.thread_id == "thread-job-1"
        event_types.append("thread persisted")
        kwargs["event_callback"](
            {"type": "item.completed", "item": {"type": "agent_message"}}
        )
        event_types.append("next event")
        return VideoAgentRunnerResult(
            status="completed",
            goal_status="complete",
            thread_id="thread-job-1",
            turn_count=3,
            returncode=0,
            timed_out=False,
            message="done",
        )

    monkeypatch.setattr(video_agent_module, "run_video_agent_goal_loop", fake_goal_loop)

    job = start_video_agent_job(
        package,
        job_id="demo-analysis",
        run_root=run_root,
        model="fixture-model",
    )

    assert event_types == ["thread persisted", "next event"]
    assert job.status == "completed"
    assert job.goal_status == "complete"
    assert job.thread_id == "thread-job-1"
    assert job.attempt == 1
    assert not (package.analysis_dir / "MECHANICS.md").exists()
    assert (
        start_video_agent_job(
            package,
            job_id="demo-analysis",
            run_root=run_root,
            model="ignored-after-binding",
        )
        == job
    )
    assert event_types == ["thread persisted", "next event"]
    raw = json.loads((run_root / job.job_id / "job.json").read_text(encoding="utf-8"))
    assert raw["thread_id"] == "thread-job-1"
    assert raw["status"] == "completed"
    assert [json.loads(line)["type"] for line in job.events_path.read_text().splitlines()] == [
        "thread.started",
        "item.completed",
    ]


def test_video_agent_poll_recovers_exact_thread_and_incremental_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _prepared_package(tmp_path)
    run_root = tmp_path / "runs" / "video_agent"
    _install_inline_worker(monkeypatch)
    calls: list[str | None] = []

    def fake_goal_loop(_config, _prompt, **kwargs):
        calls.append(kwargs["thread_id"])
        if len(calls) == 1:
            kwargs["event_callback"](
                {"type": "thread.started", "thread_id": "thread-recovered"}
            )
            package.gameplay_path.write_text("first turn markdown\n", encoding="utf-8")
            package.game_design_path.write_text(
                '{"schema_version": 1, "video_agent": {"status": "running"}}\n',
                encoding="utf-8",
            )
            raise KeyboardInterrupt("simulated process loss")
        assert kwargs["thread_id"] == "thread-recovered"
        assert package.gameplay_path.read_text(encoding="utf-8") == "first turn markdown\n"
        assert "running" in package.game_design_path.read_text(encoding="utf-8")
        return VideoAgentRunnerResult(
            "completed", "complete", "thread-recovered", 1, 0, False, "done"
        )

    monkeypatch.setattr(video_agent_module, "run_video_agent_goal_loop", fake_goal_loop)

    started = start_video_agent_job(
        package, job_id="recover-analysis", run_root=run_root
    )
    assert started.status == "running"
    assert started.thread_id == "thread-recovered"

    recreated = load_video_agent_job(started.job_id, run_root=run_root)
    assert recreated.thread_id == "thread-recovered"
    (package.input_dir / "video-0001.mp4").write_bytes(b"mutated after binding")

    recovered = poll_video_agent_job(started.job_id, run_root=run_root)

    assert calls == [None, "thread-recovered"]
    assert recovered.status == "completed"
    assert recovered.goal_status == "complete"
    assert recovered.thread_id == "thread-recovered"
    assert recovered.attempt == 2
    assert package.gameplay_path.read_text(encoding="utf-8") == "first turn markdown\n"
    assert "running" in package.game_design_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("runner_status", "goal_status", "expected_status"),
    [
        ("completed", None, "failed"),
        ("blocked", "blocked", "blocked"),
        ("failed", None, "failed"),
        ("timed_out", None, "timed_out"),
    ],
)
def test_video_agent_only_complete_goal_projects_completed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner_status: str,
    goal_status: str | None,
    expected_status: str,
) -> None:
    package = _prepared_package(tmp_path)
    run_root = tmp_path / runner_status / "video_agent"
    _install_inline_worker(monkeypatch)
    monkeypatch.setattr(
        video_agent_module,
        "run_video_agent_goal_loop",
        lambda *_args, **_kwargs: VideoAgentRunnerResult(
            runner_status,
            goal_status,
            "thread-terminal",
            1,
            0 if runner_status in {"completed", "blocked"} else 1,
            runner_status == "timed_out",
            runner_status,
        ),
    )

    job = start_video_agent_job(
        package,
        job_id=f"{runner_status}-analysis",
        run_root=run_root,
    )

    assert job.status == expected_status
    assert job.status != "completed"
    assert job.goal_status != "complete"


def test_video_agent_cancel_and_active_source_mutation_are_nonsemantic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _prepared_package(tmp_path)
    run_root = tmp_path / "runs" / "video_agent"
    launches: list[str] = []
    monkeypatch.setattr(
        video_agent_module,
        "_launch_video_agent_worker",
        lambda job_id, _root: launches.append(job_id),
    )

    started = start_video_agent_job(
        package, job_id="active-analysis", run_root=run_root
    )
    package.gameplay_path.write_text("durable analysis\n", encoding="utf-8")
    (package.input_dir / "added.mp4").write_bytes(b"changed input")
    loaded = load_video_agent_job(started.job_id, run_root=run_root)

    assert loaded.job_id == started.job_id
    assert loaded.status == "running"
    assert loaded.thread_id == started.thread_id
    assert launches == [started.job_id]
    assert package.gameplay_path.read_text(encoding="utf-8") == "durable analysis\n"

    cancelled = cancel_video_agent_job(started.job_id, run_root=run_root)
    assert cancelled.status == "cancelled"
    assert cancelled.goal_status is None
    assert cancelled.cancel_path.is_file()
    assert poll_video_agent_job(started.job_id, run_root=run_root).status == "cancelled"
    assert launches == [started.job_id]

    resumed = start_video_agent_job(
        package, job_id=started.job_id, run_root=run_root
    )
    assert resumed.status == "running"
    assert resumed.thread_id == started.thread_id
    assert not resumed.cancel_path.exists()
    assert launches == [started.job_id, started.job_id]


def _binding_task(tmp_path: Path, *, source_origin: str) -> ProgramBenchTask:
    package = tmp_path / "tasks" / f"{source_origin}-task"
    package.mkdir(parents=True)
    manifest = {
        "task_id": package.name,
        "name": package.name,
        "engine": "webgame",
        "instruction": "Recreate the game.",
        "source": {"origin": source_origin},
        "inputs": {"design": [], "assets": [], "frames": [], "reference": []},
    }
    (package / "benchmark.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return load_task(package)


def _builder_record(task: ProgramBenchTask) -> dict[str, object]:
    return {
        "record_id": f"fixture:{task.task_id}",
        "repository": task.name,
        "url": "",
        "source_kind": "local",
        "task_id": task.task_id,
        "source_engine": task.engine,
        "runtime_engine": task.engine,
        "ready": True,
    }


@pytest.mark.parametrize("completed", [True, False])
def test_worker_publishes_completed_handoff_without_frontend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, completed: bool,
) -> None:
    task = _binding_task(tmp_path, source_origin="gameplay_video")
    package = _prepared_package(
        tmp_path, package_dir=task.package_dir / "video_agent", task_id=task.task_id,
    )
    package.analysis_dir.joinpath("EVIDENCE.md").write_text("Observed evidence\n")
    analysis = {path.name: path.read_bytes() for path in package.analysis_dir.iterdir()}
    original_manifest = task.manifest_path.read_bytes()
    _install_inline_worker(monkeypatch)
    monkeypatch.setattr(video_agent_module, "run_video_agent_goal_loop", lambda *a, **kw:
        VideoAgentRunnerResult(
            "completed" if completed else "timed_out", "complete" if completed else None,
            "worker-thread", 1, 0, not completed, "done",
        ))
    job = start_video_agent_job(package, job_id="automatic-handoff", run_root=tmp_path / "runs")
    if completed:
        bound = load_task(task.package_dir)
        assert require_video_agent_complete(bound) == job
        assert "video_agent/analysis/EVIDENCE.md" in bound.manifest["inputs"]["video_agent_documents"]
    else:
        assert task.manifest_path.read_bytes() == original_manifest
    assert analysis == {path.name: path.read_bytes() for path in package.analysis_dir.iterdir()}


@pytest.mark.parametrize("already_bound", [True, False])
def test_completed_poll_repairs_handoff_and_is_idempotent(tmp_path: Path, already_bound: bool) -> None:
    task = _binding_task(tmp_path, source_origin="gameplay_video")
    package = _prepared_package(
        tmp_path, package_dir=task.package_dir / "video_agent", task_id=task.task_id,
    )
    job = video_agent_module._new_video_agent_job(
        package, job_id="recover-handoff", run_root=tmp_path / "runs", model="fixture", timeout_seconds=60,
    )
    if already_bound:
        bind_video_agent_to_task(task, job)  # Same job ID, but old status and document list.
    package.analysis_dir.joinpath("EVIDENCE.md").write_text("Observed evidence\n")
    completed = replace(job, status="completed", goal_status="complete")
    video_agent_module._save_video_agent_job(completed)
    assert poll_video_agent_job(job.job_id, run_root=job.run_dir.parent) == completed
    bound = load_task(task.package_dir)
    assert require_video_agent_complete(bound) == completed
    assert bound.manifest["video_agent"]["status"] == "completed"
    assert "video_agent/analysis/EVIDENCE.md" in bound.manifest["inputs"]["video_agent_documents"]
    modified = task.manifest_path.stat().st_mtime_ns
    poll_video_agent_job(job.job_id, run_root=job.run_dir.parent)
    assert task.manifest_path.stat().st_mtime_ns == modified


def test_bind_video_agent_uses_one_manifest_shape_for_both_source_families(
    tmp_path: Path,
) -> None:
    bindings = []
    for origin in ("repository_recording", "gameplay_video"):
        task = _binding_task(tmp_path, source_origin=origin)
        package = _prepared_package(
            tmp_path / origin, package_dir=task.package_dir / "video_agent"
        )
        package.analysis_dir.joinpath("MECHANICS.md").write_text(
            "mechanics\n", encoding="utf-8"
        )
        job = video_agent_module._new_video_agent_job(
            package,
            job_id=f"binding-shape-{origin}",
            run_root=tmp_path / "runs" / "video_agent",
            model="fixture",
            timeout_seconds=60,
        )
        bound = bind_video_agent_to_task(task, job)
        assert bound.manifest["requires_video_agent"] is True
        assert bound.manifest["inputs"]["video_agent_documents"] == [
            f"video_agent/analysis/{package.gameplay_path.name}",
            "video_agent/analysis/MECHANICS.md",
            f"video_agent/analysis/{package.game_design_path.name}",
        ]
        bindings.append(set(bound.manifest["video_agent"]))

    assert bindings[0] == bindings[1]
    assert "review" not in bindings[0]
    assert "score" not in bindings[0]


@pytest.mark.parametrize(
    ("status", "goal_status"),
    [
        ("running", None),
        ("blocked", "blocked"),
        ("failed", None),
        ("cancelled", None),
        ("completed", None),
    ],
)
def test_marked_task_rejects_every_non_complete_video_agent_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    goal_status: str | None,
) -> None:
    from bench_builder import benchmark_pipeline

    task = _binding_task(tmp_path, source_origin="repository_recording")
    package = _prepared_package(
        tmp_path, package_dir=task.package_dir / "video_agent"
    )
    job = video_agent_module._new_video_agent_job(
        package,
        job_id=f"guard-{status}-{goal_status or 'none'}",
        run_root=tmp_path / "runs" / "video_agent",
        model="fixture",
        timeout_seconds=60,
    )
    video_agent_module._save_video_agent_job(
        replace(job, status=status, goal_status=goal_status)
    )
    task = bind_video_agent_to_task(
        task,
        load_video_agent_job(job.job_id, run_root=job.run_dir.parent),
    )

    launches: list[str] = []
    monkeypatch.setattr(
        benchmark_pipeline,
        "_launch",
        lambda job_id, _root: launches.append(job_id),
    )
    with pytest.raises(VideoAgentError, match="must complete"):
        benchmark_pipeline.start_agent_build(
            _builder_record(task),
            task_id=task.task_id,
            task_root=task.package_dir.parent,
            run_root=tmp_path / "builder-runs",
            pipeline_root=tmp_path / "pipelines",
        )
    assert launches == []


def test_marked_task_accepts_only_persisted_complete_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bench_builder import benchmark_pipeline

    task = _binding_task(tmp_path, source_origin="gameplay_video")
    package = _prepared_package(
        tmp_path, package_dir=task.package_dir / "video_agent"
    )
    design = json.loads(package.game_design_path.read_text(encoding="utf-8"))
    design["observable_requirements"] = [
        {
            "id": "core.primary_action",
            "priority": "critical",
            "evidence_status": "observed",
            "evidence_refs": ["overview/video-0001/frame.png"],
        }
    ]
    package.game_design_path.write_text(
        json.dumps(design, indent=2) + "\n", encoding="utf-8"
    )
    job = video_agent_module._new_video_agent_job(
        package,
        job_id="guard-complete",
        run_root=tmp_path / "runs" / "video_agent",
        model="fixture",
        timeout_seconds=60,
    )
    completed = replace(job, status="completed", goal_status="complete")
    video_agent_module._save_video_agent_job(completed)
    task = bind_video_agent_to_task(
        task, completed
    )

    assert require_video_agent_complete(task) == completed
    launches: list[str] = []
    monkeypatch.setattr(
        benchmark_pipeline,
        "_launch",
        lambda job_id, _root: launches.append(job_id),
    )
    build = benchmark_pipeline.start_agent_build(
        _builder_record(task),
        task_id=task.task_id,
        task_root=task.package_dir.parent,
        run_root=tmp_path / "builder-runs",
        pipeline_root=tmp_path / "pipelines",
    )
    assert launches == [build["job_id"]]
    ledger = json.loads(
        (
            tmp_path
            / "pipelines"
            / build["job_id"]
            / BUILDER_EVIDENCE_NAME
        ).read_text(encoding="utf-8")
    )
    assert ledger["task_id"] == task.task_id
    assert ledger["build_id"] == build["build_id"]
    assert [item["id"] for item in ledger["requirements"]] == [
        "core.primary_action"
    ]
    assert ledger["summary"]["pending"] == 1


def test_builder_guard_rejects_missing_binding_but_preserves_legacy_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bench_builder import benchmark_pipeline

    marked = _binding_task(tmp_path, source_origin="repository_recording")
    marked.manifest["requires_video_agent"] = True
    marked.manifest_path.write_text(
        json.dumps(marked.manifest, indent=2) + "\n", encoding="utf-8"
    )
    launches: list[str] = []
    monkeypatch.setattr(
        benchmark_pipeline,
        "_launch",
        lambda job_id, _root: launches.append(job_id),
    )
    with pytest.raises(VideoAgentError, match="binding is missing"):
        benchmark_pipeline.start_agent_build(
            _builder_record(marked),
            task_id=marked.task_id,
            task_root=marked.package_dir.parent,
            run_root=tmp_path / "builder-runs",
            pipeline_root=tmp_path / "pipelines",
        )

    legacy = _binding_task(tmp_path, source_origin="legacy")
    build = benchmark_pipeline.start_agent_build(
        _builder_record(legacy),
        task_id=legacy.task_id,
        task_root=legacy.package_dir.parent,
        run_root=tmp_path / "builder-runs",
        pipeline_root=tmp_path / "pipelines",
    )
    assert launches == [build["job_id"]]


def _workspace_task(tmp_path: Path) -> ProgramBenchTask:
    package = tmp_path / "workspace-task"
    (package / "starter").mkdir(parents=True)
    (package / "public" / "reference").mkdir(parents=True)
    (package / "reference_video").mkdir()
    analysis = package / "video_agent" / "analysis"
    analysis.mkdir(parents=True)
    (package / "public" / "design_still.png").write_bytes(b"design-still")
    (package / "public" / "frame.png").write_bytes(b"timestamped-frame")
    (package / "public" / "trajectory.jsonl").write_text(
        '{"keys":["W"]}\n', encoding="utf-8"
    )
    (package / "reference_video" / "clip.mp4").write_bytes(b"source-clip")
    (package / "public" / "design.json").write_text(
        json.dumps({"screenshots": ["public/design_still.png"], "brief": "legacy"}),
        encoding="utf-8",
    )
    (package / "public" / "reference" / "reference-manifest.json").write_text(
        json.dumps(
            {
                "sequences": [
                    {
                        "input_path": "public/trajectory.jsonl",
                        "frames": [
                            {
                                "path": "public/frame.png",
                                "timestamp_seconds": 1.25,
                                "held_keys": ["W"],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    gameplay = b"# Authoritative gameplay\n\nExact Video Agent prose.\n"
    game_design = b'{"schema_version":1,"core_loop":"exact"}\n'
    (analysis / "GAMEPLAY.md").write_bytes(gameplay)
    (analysis / "MECHANICS.md").write_bytes(b"# Mechanics\n")
    (analysis / "game_design.json").write_bytes(game_design)
    documents = [
        "video_agent/analysis/GAMEPLAY.md",
        "video_agent/analysis/MECHANICS.md",
        "video_agent/analysis/WORLD.md",
        "video_agent/analysis/game_design.json",
    ]
    manifest = {
        "task_id": package.name,
        "name": package.name,
        "engine": "webgame",
        "instruction": "Recreate the game.",
        "source": {"kind": "local_task", "origin": "gameplay_video"},
        "inputs": {
            "starter": "starter",
            "design": ["public/design.json", "public/design_still.png"],
            "assets": [],
            "frames": ["public/frame.png"],
            "reference": [
                "public/reference/reference-manifest.json",
                "public/trajectory.jsonl",
                "reference_video/clip.mp4",
            ],
            "video_agent_documents": documents,
        },
    }
    (package / "benchmark.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return load_task(package)


def test_builder_materializes_authoritative_documents_and_direct_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bench_builder import agent_toolchain, program_bench

    task = _workspace_task(tmp_path)
    evidence = task.package_dir / "video_agent" / "samples"
    evidence.mkdir()
    (evidence / "region.png").write_bytes(b"native-region")
    (evidence / "inventory.json").write_text('{"checkpoints": []}', encoding="utf-8")
    task.manifest["inputs"]["video_agent_evidence"] = ["video_agent/samples"]
    monkeypatch.setattr(
        agent_toolchain,
        "ensure_agent_toolchain",
        lambda **_kwargs: SimpleNamespace(
            node_version="24.0.0",
            chromium_revision="fixture",
            godot_version=None,
            dependencies={},
        ),
    )
    monkeypatch.setattr(
        agent_toolchain,
        "materialize_agent_toolchain",
        lambda _toolchain, destination: (
            Path(destination).mkdir(parents=True),
            "a" * 64,
        )[1],
    )
    monkeypatch.setattr(
        agent_toolchain,
        "materialize_project_dependencies",
        lambda _toolchain, destination: Path(destination).mkdir(parents=True),
    )
    monkeypatch.setattr(agent_toolchain, "harness_scripts_sha256", lambda: "b" * 64)

    public_inputs = tmp_path / "public-inputs"
    program_bench._prepare_public_inputs(task, public_inputs)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    workspace = program_bench._prepare_shell_workspace(
        task, candidate=candidate, public_inputs=public_inputs, root=tmp_path / "runs"
    )

    analysis = task.package_dir / "video_agent" / "analysis"
    for name in ("GAMEPLAY.md", "MECHANICS.md", "game_design.json"):
        assert (candidate / name).read_bytes() == (analysis / name).read_bytes()
    assert not (candidate / "WORLD.md").exists()
    assert (workspace.public / "source_clip.mp4").read_bytes() == b"source-clip"
    assert (workspace.public / "design_still.png").read_bytes() == b"design-still"
    assert (workspace.public / "frame_0000_t001250ms.png").read_bytes() == b"timestamped-frame"
    assert (workspace.public / "timeline.jsonl").is_file()
    assert (workspace.public / "trajectory.jsonl").is_file()
    assert (workspace.public / "video_agent/samples/region.png").read_bytes() == b"native-region"
    assert (workspace.public / "video_agent/samples/inventory.json").is_file()

    for name in ("GAMEPLAY.md", "MECHANICS.md", "game_design.json"):
        (candidate / name).write_text("candidate edit\n", encoding="utf-8")
    continued = tmp_path / "continued"
    shutil.copytree(
        candidate,
        continued,
        ignore=shutil.ignore_patterns(
            ".runtime", "reference_screenshots", *program_bench._video_agent_document_names(), "node_modules",
        ),
    )
    continued_public_inputs = tmp_path / "continued-public-inputs"
    program_bench._prepare_public_inputs(task, continued_public_inputs)
    program_bench._prepare_shell_workspace(
        task,
        candidate=continued,
        public_inputs=continued_public_inputs,
        root=tmp_path / "continued-runs",
    )
    for name in ("GAMEPLAY.md", "MECHANICS.md", "game_design.json"):
        assert (continued / name).read_bytes() == (analysis / name).read_bytes()
    assert (continued / "reference_screenshots/video_agent/samples/region.png").read_bytes() == b"native-region"


def test_goal_loop_shares_timeout_across_native_continuations(tmp_path, monkeypatch):
    from bench_builder import video_agent_goal_runner as runner
    clock = [100.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    allowances = []
    def execute(argv, **kwargs):
        allowances.append(kwargs["timeout_seconds"])
        kwargs["on_stdout_line"](json.dumps({"type": "thread.started", "thread_id": "timed-session"}))
        clock[0] += 20
        return subprocess.CompletedProcess(argv, 0, "", ""), False
    result = run_video_agent_goal_loop(_runner_config(tmp_path), "analyze", turn_executor=execute)
    assert allowances == [30, 10]
    assert result.status == "timed_out"
    assert result.turn_count == 2


def test_expired_persisted_job_does_not_start_another_cli(tmp_path):
    from dataclasses import replace
    config = replace(_runner_config(tmp_path), started_at="2000-01-01T00:00:00Z")
    def unexpected(*args, **kwargs):
        raise AssertionError("expired job launched CLI")
    assert run_video_agent_goal_loop(config, "analyze", turn_executor=unexpected).status == "timed_out"


@pytest.mark.parametrize("native_status,late_commit,pending,expected", [
    ("complete", False, [], "completed"),
    ("active", False, [], "timed_out"),
    ("complete", True, [], "timed_out"),
    ("complete", False, ["missing evidence"], "timed_out"),
])
def test_timeout_respects_native_goal_committed_before_deadline(tmp_path, native_status, late_commit, pending, expected):
    from datetime import datetime, timezone
    config = _runner_config(tmp_path)
    def execute(argv, **kwargs):
        kwargs["on_stdout_line"](json.dumps({"type": "thread.started", "thread_id": "finishing"}))
        db = sqlite3.connect(config.codex_home / "goals_1.sqlite")
        db.execute("CREATE TABLE thread_goals (thread_id TEXT, status TEXT, updated_at_ms INTEGER)")
        committed = datetime.now(timezone.utc).timestamp() + (60 if late_commit else 0)
        db.execute("INSERT INTO thread_goals VALUES (?,?,?)", ("finishing", native_status, int(committed * 1000)))
        db.commit()
        db.close()
        return subprocess.CompletedProcess(argv, 124, "", ""), True
    result = run_video_agent_goal_loop(config, "analyze", turn_executor=execute,
                                      completion_check=lambda: pending)
    assert result.status == expected
    assert result.timed_out  # Retain the transport outcome even when semantics completed.
    assert (result.goal_status == "complete") == (expected == "completed")
