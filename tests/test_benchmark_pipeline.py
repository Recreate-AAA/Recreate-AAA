from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from bench_builder import benchmark_pipeline as pipeline


def _record(record_id: str = "threejs:owner/game") -> dict[str, object]:
    return {
        "index_file": "threejs_repositories.json",
        "record_id": record_id,
        "repository": "owner/game",
        "url": "https://github.com/owner/game",
        "source_engine": "threejs",
        "runtime_engine": "webgame",
        "category": "arcade",
        "recommendation": "test",
        "license": "MIT",
        "revision": "main",
        "adapter_id": "webgame",
        "ready": True,
        "blocked_reason": None,
    }


def test_local_task_record_does_not_require_repository_url():
    payload = pipeline._record_payload(
        {
            "record_id": "local:hand-built-game",
            "repository": "Hand-built game",
            "url": "",
            "source_kind": "local",
            "task_id": "hand-built-game",
            "source_engine": "godot",
            "runtime_engine": "godot",
            "adapter_id": "godot",
            "ready": True,
        }
    )

    assert payload["record_id"] == "local:hand-built-game"
    assert payload["url"] == ""


def _wait(job_id: str, root: Path, statuses: set[str], timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = pipeline.poll_benchmark_pipeline(
            job_id, pipeline_root=root, verify_artifacts=False
        )
        if job["status"] in statuses:
            return job
        time.sleep(0.01)
    raise AssertionError(f"pipeline did not reach {statuses}")


def _install_in_process_launcher(
    monkeypatch: pytest.MonkeyPatch,
    *,
    workers: list[threading.Thread] | None = None,
):
    """Keep stage-unit tests local; production launch coverage uses real processes."""

    def launch(job_id: str, root: Path) -> None:
        token = pipeline._acquire_worker_lease(job_id, root)
        if token is None:
            return

        def run() -> None:
            try:
                pipeline._run_pipeline(job_id, root.resolve())
            finally:
                pipeline._release_worker_lease(job_id, root, token)

        worker = threading.Thread(target=run, daemon=True)
        if workers is not None:
            workers.append(worker)
        worker.start()

    monkeypatch.setattr(pipeline, "_launch", launch)
    return launch


def _allow_missing_task_package(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stage orchestration tests do not need a materialized benchmark package."""

    from bench_builder import program_bench

    monkeypatch.setattr(
        program_bench,
        "load_task",
        lambda _path: SimpleNamespace(manifest={}),
    )


def _create_unlaunched_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    task_id: str,
) -> tuple[str, Path]:
    _allow_missing_task_package(monkeypatch)
    pipeline_root = (tmp_path / f"{task_id}-pipeline").resolve()
    original_launch = pipeline._launch
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    started = pipeline.start_agent_build(
        _record(f"threejs:owner/{task_id}"),
        task_id=task_id,
        task_root=tmp_path / f"{task_id}-tasks",
        run_root=tmp_path / f"{task_id}-runs",
        pipeline_root=pipeline_root,
    )
    monkeypatch.setattr(pipeline, "_launch", original_launch)
    return started["job_id"], pipeline_root


def _install_marker_stages(monkeypatch: pytest.MonkeyPatch, marker_root: Path) -> list[str]:
    calls: list[str] = []
    for stage in pipeline.PIPELINE_STAGES:
        marker = marker_root / f"{stage}.done"

        def driver(context, *, stage=stage, marker=marker):
            calls.append(stage)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(stage, encoding="utf-8")
            artifacts = {"marker": str(marker)}
            if stage == "reproduction":
                artifacts.update(
                    run_id="run-1",
                    result_path=str(marker_root / "run-1" / "result.json"),
                )
            if stage == "finalization":
                artifacts.update(export_relative="task/run/digest")
            return pipeline.StageResult(
                artifact_identity=f"{stage}-artifact",
                artifacts=artifacts,
            )

        def validator(context, *, marker=marker):
            return marker.is_file()

        monkeypatch.setattr(pipeline, "_stage_reproduction", driver)
        monkeypatch.setattr(pipeline, "_validate_agent_build_stage", validator)
    return calls


def _mark_job_completed(job_id: str, pipeline_root: Path, marker_root: Path) -> None:
    job = pipeline._load_job(job_id, pipeline_root)
    for stage in pipeline.PIPELINE_STAGES:
        marker = marker_root / f"{stage}.done"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(stage, encoding="utf-8")
        artifacts = {"marker": str(marker)}
        if stage == "reproduction":
            artifacts.update(run_id="old-run", result_path="old-result.json")
        if stage == "finalization":
            artifacts.update(export_relative="old/export")
        job["stages"][stage].update(
            status="completed",
            artifact_identity=f"{stage}-artifact",
            private_artifacts=artifacts,
            completed_at=pipeline._now(),
        )
    job.update(
        status="completed",
        current_stage="",
        progress=1.0,
        message="Benchmark export is ready",
        run_id="old-run",
        export_dir="old/export",
        completed_at=pipeline._now(),
    )
    pipeline._save_job(job, pipeline_root)


def _context(tmp_path: Path) -> pipeline.PipelineContext:
    return pipeline.PipelineContext(
        job_id="fixture-benchmark",
        task_id="fixture",
        mode="lite",
        model="gpt-5.6-terra",
        task_root=tmp_path / "tasks",
        run_root=tmp_path / "runs",
        export_root=tmp_path / "exports",
        pipeline_root=tmp_path / "pipeline",
        record=_record("threejs:owner/fixture"),
        job={"stages": {}},
        agent_backend="acpx",
    )


def test_agent_build_projects_use_independent_durable_job_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)
    pipeline_root = tmp_path / "pipeline"
    task_root = tmp_path / "tasks"
    run_root = tmp_path / "runs"

    first = pipeline.start_agent_build(
        _record("threejs:owner/multi-build"),
        task_id="multi-build-game",
        task_root=task_root,
        run_root=run_root,
        pipeline_root=pipeline_root,
    )
    second = pipeline.start_agent_build(
        _record("threejs:owner/multi-build"),
        task_id="multi-build-game",
        task_root=task_root,
        run_root=run_root,
        pipeline_root=pipeline_root,
        display_name="Street Fighter 6 without tripo ai",
    )

    assert first["job_id"] != second["job_id"]
    assert first["build_id"] != second["build_id"]
    assert second["display_name"] == "Street Fighter 6 without tripo ai"
    assert pipeline._load_job(second["job_id"], pipeline_root)["display_name"] == second["display_name"]
    assert (pipeline_root / first["job_id"] / "job.json").is_file()
    assert (pipeline_root / second["job_id"] / "job.json").is_file()
    listed = pipeline.list_agent_builds(
        "multi-build-game",
        pipeline_root=pipeline_root,
        task_root=task_root,
    )
    assert {item["job_id"] for item in listed} == {
        first["job_id"],
        second["job_id"],
    }


@pytest.mark.parametrize("previous_status", ["completed", "running", "failed", "cancelled"])
@pytest.mark.parametrize("limits", [{}, {"completion_threshold_percent": 95, "timeout_seconds": 3600}])
def test_continue_agent_build_reuses_candidate_for_one_new_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, previous_status: str, limits: dict
) -> None:
    from bench_builder import program_bench

    _allow_missing_task_package(monkeypatch)

    pipeline_root = tmp_path / "pipeline"
    task_root = tmp_path / "tasks"
    run_root = tmp_path / "runs"
    launches: list[tuple[str, Path]] = []
    monkeypatch.setattr(
        pipeline,
        "_launch",
        lambda job_id, root: launches.append((job_id, root)),
    )
    configuration = {
        "id": "shared-builder", "name": "Shared builder", "plugin_id": "acpx",
        "model": None, "options": {"agent": "codex"}, "goal_mode": True,
        "timeout_seconds": 2468,
    }
    started = pipeline.start_agent_build(
        _record("threejs:owner/continue-build"),
        task_id="continue-build-game",
        task_root=task_root,
        run_root=run_root,
        pipeline_root=pipeline_root,
        harness_config=configuration,
    )
    configuration["timeout_seconds"] = 999
    source_dir = run_root / "continue-build-game" / "run-1"
    source_candidate = source_dir / "candidate"
    source_candidate.mkdir(parents=True)
    (source_candidate / "round-one.txt").write_text("keep me", encoding="utf-8")
    source_result = {
        "task_id": "continue-build-game",
        "run_id": "run-1",
        "status": "agent_complete",
    }
    source_result_path = source_dir / "result.json"
    source_result_path.write_text(json.dumps(source_result), encoding="utf-8")
    raw = pipeline._load_job(started["job_id"], pipeline_root)
    raw.update(status=previous_status, run_id="run-1", completed_at=pipeline._now())
    raw["stages"]["reproduction"].update(
        status="completed",
        artifact_identity="run-1",
        private_artifacts={
            "run_id": "run-1",
            "result_path": str(source_result_path),
        },
    )
    pipeline._save_job(raw, pipeline_root)
    launches.clear()

    idle = pipeline.poll_benchmark_pipeline(started["job_id"], pipeline_root=pipeline_root)
    assert idle["worker_active"] is False
    assert launches == []  # Refresh never starts a new Builder turn.
    monkeypatch.setitem(pipeline._WORKER_PROCESSES, started["job_id"], SimpleNamespace(poll=lambda: None))
    active = pipeline.poll_benchmark_pipeline(started["job_id"], pipeline_root=pipeline_root)
    assert active["worker_active"] is True
    unchanged = pipeline.continue_agent_build(
        started["job_id"], pipeline_root=pipeline_root, task_root=task_root, run_root=run_root,
        **limits,
    )
    assert unchanged["build_round"] == 1
    assert unchanged["worker_active"] is True
    assert unchanged["completion_threshold_percent"] == 100
    assert unchanged["timeout_seconds"] == 2468
    assert "worker_active" not in pipeline._load_job(started["job_id"], pipeline_root)
    assert launches == []
    monkeypatch.delitem(pipeline._WORKER_PROCESSES, started["job_id"])

    continued = pipeline.continue_agent_build(
        started["job_id"],
        pipeline_root=pipeline_root,
        task_root=task_root,
        run_root=run_root,
        **limits,
    )

    assert continued["status"] == "running"
    assert continued["session_id"] == started["session_id"]
    assert continued["build_round"] == 2
    assert continued["goal_mode"] is True
    assert continued["parent_run_id"] == "run-1"
    assert continued["run_id"] == "run-1"
    assert continued["stages"]["reproduction"]["status"] == "pending"
    assert launches == [(started["job_id"], pipeline_root.resolve())]

    captured: dict[str, object] = {}
    task = SimpleNamespace(engine="webgame")
    profile = SimpleNamespace(profile_id="codex-shell")
    monkeypatch.setattr(program_bench, "load_task", lambda _path: task)
    monkeypatch.setattr(pipeline, "_pipeline_agent_profile", lambda *_args: profile)

    def fake_run_agent_build(
        _task: object, **kwargs: object
    ) -> program_bench.ProgramBenchRun:
        captured.update(kwargs)
        result_path = source_result_path
        result = {
            "task_id": "continue-build-game",
            "run_id": "run-1",
            "status": "agent_complete",
        }
        result_path.write_text(json.dumps(result), encoding="utf-8")
        run = program_bench.ProgramBenchRun(result_path, result)
        kwargs["on_started"](run)  # type: ignore[index,operator]
        return run

    monkeypatch.setattr(program_bench, "run_agent_build", fake_run_agent_build)
    context = pipeline._context(
        pipeline._load_job(started["job_id"], pipeline_root), pipeline_root
    )
    stage = pipeline._stage_reproduction(context)

    assert stage.artifact_identity == "run-1"
    assert captured["build_round"] == 2
    assert captured["goal_mode"] is True
    assert captured["timeout_seconds"] == limits.get("timeout_seconds", 2468)
    assert continued["harness_config"]["timeout_seconds"] == limits.get("timeout_seconds", 2468)
    assert captured["completion_threshold_percent"] == limits.get("completion_threshold_percent", 100)
    previous = captured["previous_run"]
    assert isinstance(previous, program_bench.ProgramBenchRun)
    assert previous.run_id == "run-1"
    assert (previous.run_dir / "candidate" / "round-one.txt").read_text(
        encoding="utf-8"
    ) == "keep me"


@pytest.mark.parametrize("model", [None, "gpt-6-astra[ultra]"])
def test_acpx_codex_builds_default_to_goal_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str | None
) -> None:
    pipeline_root = tmp_path / "pipeline"
    task_root = tmp_path / "tasks"
    run_root = tmp_path / "runs"
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)

    started = pipeline.start_agent_build(
        _record("threejs:owner/goal-build"),
        task_id="goal-build-game",
        model=model,
        task_root=task_root,
        run_root=run_root,
        pipeline_root=pipeline_root,
    )
    assert started["goal_mode"] is True
    assert started["autoplay_demo"] is False

    source_dir = run_root / "goal-build-game" / "run-1"
    (source_dir / "candidate").mkdir(parents=True)
    source_result_path = source_dir / "result.json"
    source_result_path.write_text(
        json.dumps(
            {
                "task_id": "goal-build-game",
                "run_id": "run-1",
                "status": "agent_complete",
            }
        ),
        encoding="utf-8",
    )
    raw = pipeline._load_job(started["job_id"], pipeline_root)
    raw.update(status="completed", run_id="run-1", completed_at=pipeline._now())
    raw["stages"]["reproduction"].update(
        status="completed",
        artifact_identity="run-1",
        private_artifacts={
            "run_id": "run-1",
            "result_path": str(source_result_path),
        },
    )
    pipeline._save_job(raw, pipeline_root)

    continued = pipeline.continue_agent_build(
        started["job_id"],
        pipeline_root=pipeline_root,
        task_root=task_root,
        run_root=run_root,
        goal_mode=False,
    )
    assert continued["session_id"] == started["session_id"]
    assert continued["goal_mode"] is True


def test_failed_goal_build_retries_with_the_same_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline_root = tmp_path / "pipeline"
    task_root = tmp_path / "tasks"
    run_root = tmp_path / "runs"
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)

    started = pipeline.start_agent_build(
        _record("threejs:owner/retry-goal-build"),
        task_id="retry-goal-build",
        task_root=task_root,
        run_root=run_root,
        pipeline_root=pipeline_root,
    )
    source_dir = run_root / "retry-goal-build" / "run-1"
    (source_dir / "candidate").mkdir(parents=True)
    source_result_path = source_dir / "result.json"
    source_result_path.write_text(
        json.dumps(
            {
                "task_id": "retry-goal-build",
                "run_id": "run-1",
                "status": "agent_failed",
            }
        ),
        encoding="utf-8",
    )
    raw = pipeline._load_job(started["job_id"], pipeline_root)
    raw.update(status="failed", run_id="run-1", completed_at=pipeline._now())
    raw["stages"]["reproduction"].update(
        status="failed",
        artifact_identity="run-1",
        private_artifacts={
            "run_id": "run-1",
            "result_path": str(source_result_path),
        },
    )
    pipeline._save_job(raw, pipeline_root)

    retried = pipeline.retry_benchmark_pipeline(
        started["job_id"],
        pipeline_root=pipeline_root,
        task_root=task_root,
        run_root=run_root,
    )

    assert retried["status"] == "running"
    assert retried["session_id"] == started["session_id"]
    assert retried["parent_run_id"] == "run-1"
    assert retried["build_round"] == 2
    assert retried["goal_mode"] is True


def test_agent_build_log_reader_exposes_current_harness_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)
    pipeline_root = tmp_path / "pipeline"
    run_root = tmp_path / "runs"
    started = pipeline.start_agent_build(
        _record("threejs:owner/build-log"),
        task_id="build-log-game",
        task_root=tmp_path / "tasks",
        run_root=run_root,
        pipeline_root=pipeline_root,
    )
    assert "Preparing the isolated acpx workspace" in pipeline.read_agent_build_log(
        started["job_id"], pipeline_root=pipeline_root
    )
    result_path = run_root / "build-log-game" / "run-1" / "result.json"
    events_path = result_path.parent / "agent" / "acpx-events.jsonl"
    metrics_path = result_path.parent / "agent" / "live-metrics.md"
    events_path.parent.mkdir(parents=True)
    result_path.write_text(
        json.dumps({"artifacts": {"harness_metrics": "agent/live-metrics.md"}})
        + "\n",
        encoding="utf-8",
    )
    raw = pipeline._load_job(started["job_id"], pipeline_root)
    raw["stages"]["reproduction"]["private_artifacts"] = {
        "run_id": "run-1",
        "result_path": str(result_path),
    }
    raw["run_id"] = "run-1"
    pipeline._save_job(raw, pipeline_root)

    paths = pipeline.agent_build_log_paths(
        started["job_id"], pipeline_root=pipeline_root
    )

    assert paths["events"] == events_path.resolve()
    assert paths["metrics"] == metrics_path.resolve()
    assert paths["workspace"] == (result_path.parent / "candidate").resolve()
    assert paths["prompt"] == (result_path.parent / "prompt.md").resolve()
    assert "Starting acpx" in pipeline.read_agent_build_log(
        started["job_id"], pipeline_root=pipeline_root
    )

    events_path.write_text(
        '{"type":"message","text":"building game"}\n', encoding="utf-8"
    )
    assert "building game" in pipeline.read_agent_build_log(
        started["job_id"], pipeline_root=pipeline_root
    )
    paths["metrics"].write_text("# Live build metrics\n", encoding="utf-8")
    assert "Live build metrics" in pipeline.read_agent_build_metrics(
        started["job_id"], pipeline_root=pipeline_root
    )
    events_path.write_text(
        json.dumps({"params": {"update": {
            "sessionUpdate": "tool_call", "toolCallId": "check", "title": "npm test",
        }}}) + "\n" + json.dumps({"params": {"update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "check",
            "status": "completed", "rawOutput": {"formatted_output": "All checks passed"},
        }}}) + "\n", encoding="utf-8",
    )
    conversation = pipeline.read_agent_build_conversation(
        started["job_id"], pipeline_root=pipeline_root
    )
    assert json.loads(conversation)["entry"] == {
        "id": "check", "role": "tool", "title": "npm test",
        "status": "completed", "text": "All checks passed",
    }


def test_completed_invalid_job_poll_is_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    pipeline_root = tmp_path / "pipeline"
    marker_root = tmp_path / "markers"
    _install_marker_stages(monkeypatch, marker_root)
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    started = pipeline.start_agent_build(
        _record("threejs:owner/revalidate"),
        task_id="revalidate-game",
        task_root=tmp_path / "tasks",
        run_root=tmp_path / "runs",
        pipeline_root=pipeline_root,
    )
    _mark_job_completed(started["job_id"], pipeline_root, marker_root)
    (marker_root / "reproduction.done").unlink()

    launches = []
    monkeypatch.setattr(
        pipeline, "_launch", lambda job_id, root: launches.append((job_id, root))
    )
    polled = pipeline.poll_benchmark_pipeline(
        started["job_id"], pipeline_root=pipeline_root
    )
    raw = pipeline._load_job(started["job_id"], pipeline_root)

    assert polled["status"] == "completed"
    assert polled["current_stage"] == ""
    assert raw["status"] == "completed"
    assert raw["completed_at"] is not None
    assert raw["stages"]["reproduction"]["status"] == "completed"
    assert launches == []


def test_concurrent_completed_invalid_polls_remain_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    pipeline_root = tmp_path / "pipeline"
    marker_root = tmp_path / "markers"
    _install_marker_stages(monkeypatch, marker_root)
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    started = pipeline.start_agent_build(
        _record("threejs:owner/concurrent-revalidate"),
        task_id="concurrent-revalidate-game",
        task_root=tmp_path / "tasks",
        run_root=tmp_path / "runs",
        pipeline_root=pipeline_root,
    )
    _mark_job_completed(started["job_id"], pipeline_root, marker_root)
    (marker_root / "reproduction.done").unlink()

    worker_calls: list[str] = []
    monkeypatch.setattr(
        pipeline, "_launch", lambda job_id, _root: worker_calls.append(job_id)
    )
    projections: list[dict] = []
    errors: list[BaseException] = []

    def poll() -> None:
        try:
            projections.append(
                pipeline.poll_benchmark_pipeline(
                    started["job_id"], pipeline_root=pipeline_root
                )
            )
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    first = threading.Thread(target=poll)
    second = threading.Thread(target=poll)
    first.start()
    second.start()
    first.join(timeout=2)
    second.join(timeout=2)

    raw = pipeline._load_job(started["job_id"], pipeline_root)
    assert errors == []
    assert len(projections) == 2
    assert all(view["status"] == "completed" for view in projections)
    assert all(view["current_stage"] == "" for view in projections)
    assert worker_calls == []
    assert raw["status"] == "completed"
    assert raw["current_stage"] == ""


def test_failed_job_retries_and_running_job_cancels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    _install_in_process_launcher(monkeypatch)
    pipeline_root = tmp_path / "pipeline"
    task_root = tmp_path / "tasks"
    run_root = tmp_path / "runs"
    attempts = 0
    marker_root = tmp_path / "retry-markers"
    _install_marker_stages(monkeypatch, marker_root)
    normal_first = pipeline._stage_reproduction

    def fail_once(context):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # Sandbox words ("private", "network", ...) would route a build failure to review.
            raise RuntimeError(r"boom at C:\builder\task_gt\secret.json")
        return normal_first(context)

    monkeypatch.setattr(pipeline, "_stage_reproduction", fail_once)
    started = pipeline.start_agent_build(
        _record("threejs:owner/retry"),
        task_id="retry-game",
        task_root=task_root,
        run_root=run_root,
        pipeline_root=pipeline_root,
    )
    failed = _wait(started["job_id"], pipeline_root, {"failed"})
    failed_session_id = failed["session_id"]
    assert "C:\\builder" not in repr(failed)
    assert "task_gt" not in repr(failed)

    retried = pipeline.retry_benchmark_pipeline(
        started["job_id"],
        pipeline_root=pipeline_root,
        task_root=task_root,
        run_root=run_root,
    )
    assert retried["attempt"] == 2
    assert retried["session_id"] != failed_session_id
    assert (
        pipeline._job_dir(started["job_id"], pipeline_root)
        / "sessions"
        / failed_session_id
        / "session.json"
    ).is_file()
    assert _wait(started["job_id"], pipeline_root, {"completed"})["status"] == "completed"

    cancel_root = tmp_path / "cancel-pipeline"
    entered = threading.Event()
    release = threading.Event()

    def slow_first(context):
        entered.set()
        release.wait(timeout=2)
        return pipeline.StageResult("late-artifact", artifacts={"late": True})

    monkeypatch.setattr(pipeline, "_stage_reproduction", slow_first)
    monkeypatch.setattr(pipeline, "_validate_agent_build_stage", lambda _context: True)
    cancel_job = pipeline.start_agent_build(
        _record("threejs:owner/cancel"),
        task_id="cancel-game",
        task_root=tmp_path / "cancel-tasks",
        run_root=tmp_path / "cancel-runs",
        pipeline_root=cancel_root,
    )
    assert entered.wait(timeout=2)
    requested = pipeline.cancel_benchmark_pipeline(
        cancel_job["job_id"], pipeline_root=cancel_root
    )
    assert requested["cancellation_requested"] is True
    release.set()
    cancelled = _wait(cancel_job["job_id"], cancel_root, {"cancelled"})
    assert cancelled["status"] == "cancelled"


def test_restarted_worker_honors_cancel_before_revalidating_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, pipeline_root = _create_unlaunched_job(
        tmp_path, monkeypatch, task_id="cancel-before-validation"
    )
    pipeline._cancel_path(job_id, pipeline_root).write_text(
        "cancel\n", encoding="utf-8"
    )

    def unexpected_validation(*_args, **_kwargs):
        raise AssertionError("cancelled jobs must not revalidate retained artifacts")

    monkeypatch.setattr(pipeline, "_stage_complete", unexpected_validation)

    pipeline._run_pipeline(job_id, pipeline_root)

    assert pipeline._load_job(job_id, pipeline_root)["status"] == "cancelled"


def test_new_pipeline_defaults_to_acpx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    pipeline_root = tmp_path / "pipeline"

    started = pipeline.start_agent_build(
        _record("threejs:owner/shell"),
        task_id="shell-game",
        task_root=tmp_path / "tasks",
        run_root=tmp_path / "runs",
        pipeline_root=pipeline_root,
    )
    job = pipeline._load_job(started["job_id"], pipeline_root)

    assert job["agent_backend"] == "acpx"
    assert job["harness_options"] == {"agent": "codex"}
    assert job["model"] == ""
    assert pipeline._context(job, pipeline_root).agent_backend == "acpx"
    with pytest.raises(pipeline.BenchmarkPipelineError, match="not supported"):
        pipeline._validated_agent_backend("wsl_container")


@pytest.mark.parametrize("plugin_id", ["acpx", "dsh"])
@pytest.mark.parametrize("model_id", [
    "provider/future-model@preview+fast[adaptive_v2]", "Future Model (Preview)",
])
def test_agent_build_preserves_dynamic_model_ids_for_every_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin_id: str, model_id: str
) -> None:
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)
    started = pipeline.start_agent_build(
        _record(), task_id="dynamic-model-game", agent_backend=plugin_id,
        model=model_id, task_root=tmp_path / "tasks", run_root=tmp_path / "runs",
        pipeline_root=tmp_path / "pipeline",
    )
    assert started["agent_backend"] == plugin_id
    assert started["model"] == model_id


def test_agent_build_persists_validated_acpx_plugin_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)
    pipeline_root = tmp_path / "pipeline"

    started = pipeline.start_agent_build(
        _record("threejs:owner/acpx"),
        task_id="acpx-game",
        task_root=tmp_path / "tasks",
        run_root=tmp_path / "runs",
        pipeline_root=pipeline_root,
        agent_backend="acpx",
        harness_options={"agent": "gemini"},
        goal_mode=False,
    )
    job = pipeline._load_job(started["job_id"], pipeline_root)
    context = pipeline._context(job, pipeline_root)

    assert started["agent_backend"] == "acpx"
    assert started["harness_options"] == {"agent": "gemini"}
    assert started["model"] == ""
    assert context.agent_backend == "acpx"
    assert context.harness_options == {"agent": "gemini"}
    assert context.model == ""


def test_acpx_plugin_goal_mode_accepts_codex_and_other_acp_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "_launch", lambda *_args, **_kwargs: None)
    _allow_missing_task_package(monkeypatch)

    started = pipeline.start_agent_build(
        _record("threejs:owner/acpx-goal"),
        task_id="acpx-goal-game",
        task_root=tmp_path / "tasks",
        run_root=tmp_path / "runs",
        pipeline_root=tmp_path / "pipeline",
        agent_backend="acpx",
        harness_options={"agent": "codex"},
    )
    assert started["goal_mode"] is True

    other = pipeline.start_agent_build(
        _record("threejs:owner/acpx-gemini-goal"),
        task_id="acpx-gemini-goal-game",
        task_root=tmp_path / "other-tasks",
        run_root=tmp_path / "other-runs",
        pipeline_root=tmp_path / "other-pipeline",
        agent_backend="acpx",
        harness_options={"agent": "gemini"},
    )
    assert other["goal_mode"] is True


def test_worker_lease_excludes_live_owner_and_recovers_dead_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "pipeline"
    job_id = "lease-game-benchmark"
    first = pipeline._acquire_worker_lease(job_id, root)

    assert first
    assert pipeline._acquire_worker_lease(job_id, root) is None
    lease = pipeline._read_worker_lease(job_id, root)
    assert lease is not None and lease["token"] == first

    pipeline._release_worker_lease(job_id, root, "wrong-token")
    assert pipeline._read_worker_lease(job_id, root)["token"] == first
    pipeline._release_worker_lease(job_id, root, first)
    assert pipeline._read_worker_lease(job_id, root) is None

    path = pipeline._lease_path(job_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    dead = {
        "schema_version": 1,
        "job_id": job_id,
        "pid": 99999999,
        "token": "dead-owner-token",
        "acquired_at": pipeline._now(),
    }
    path.write_text(json.dumps(dead), encoding="utf-8")
    monkeypatch.setattr(pipeline, "_process_alive", lambda _pid: False)

    recovered = pipeline._acquire_worker_lease(job_id, root)

    assert recovered and recovered != dead["token"]
    assert pipeline._read_worker_lease(job_id, root)["token"] == recovered
    pipeline._release_worker_lease(job_id, root, recovered)


def test_worker_lease_recovers_expired_owner_even_if_pid_looks_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone

    root = tmp_path / "pipeline"
    job_id = "expired-game-benchmark"
    path = pipeline._lease_path(job_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    expired = {
        "schema_version": 1,
        "job_id": job_id,
        "pid": 4242,
        "token": "expired-owner-token",
        "acquired_at": (
            datetime.now(timezone.utc)
            - timedelta(seconds=pipeline._WORKER_LEASE_TTL_SECONDS + 1)
        ).isoformat(),
    }
    path.write_text(json.dumps(expired), encoding="utf-8")
    monkeypatch.setattr(pipeline, "_process_alive", lambda _pid: True)
    monkeypatch.setattr(pipeline, "_expired_lease_owner_matches", lambda _lease: False)

    recovered = pipeline._acquire_worker_lease(job_id, root)

    assert recovered and recovered != expired["token"]
    pipeline._release_worker_lease(job_id, root, recovered)


@pytest.mark.skipif(pipeline.os.name == "nt", reason="POSIX process command identity")
def test_expired_lease_keeps_identified_long_running_worker(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    root = tmp_path / "pipeline"
    job_id = "long-running-game"
    lease = {"schema_version": 1, "job_id": job_id, "pid": 4242,
             "token": "original-owner", "acquired_at": (
                 datetime.now(timezone.utc) - timedelta(hours=15)).isoformat()}
    path = pipeline._lease_path(job_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lease))
    monkeypatch.setattr(pipeline, "_process_alive", lambda _pid: True)
    command = "python -m bench_builder.benchmark_pipeline _worker --job-id long-running-game --pipeline-root /tmp/pipeline"
    monkeypatch.setattr(pipeline.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout=command))
    assert pipeline._worker_is_active(job_id, root)
    assert pipeline._acquire_worker_lease(job_id, root) is None
    assert pipeline._read_worker_lease(job_id, root)["token"] == "original-owner"
    command = command.replace("long-running-game", "another-game")
    assert not pipeline._lease_is_live(lease)
    command = "python unrelated.py --job-id long-running-game"
    assert not pipeline._lease_is_live(lease)


def test_launch_is_detached_nonblocking_and_never_runs_stage_in_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    job_id, root = _create_unlaunched_job(
        tmp_path, monkeypatch, task_id="detached-game"
    )
    calls = []

    class FakeProcess:
        def __init__(self, command, **kwargs):
            calls.append((command, kwargs))
            self.pid = 1234

        def poll(self):
            return None

    def forbidden_stage(*_args, **_kwargs):
        raise AssertionError("the frontend process must not execute pipeline stages")

    monkeypatch.setattr(pipeline.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(pipeline, "_run_pipeline", forbidden_stage)
    with pipeline._WORKERS_LOCK:
        pipeline._WORKER_PROCESSES.pop(job_id, None)

    started_at = time.monotonic()
    pipeline._launch(job_id, root)
    elapsed = time.monotonic() - started_at

    assert elapsed < 1
    assert len(calls) == 1
    command, options = calls[0]
    assert command == pipeline._worker_command(job_id, root)
    assert command[0] == sys.executable
    assert command[1:4] == ("-m", "bench_builder.benchmark_pipeline", "_worker")
    assert options["cwd"] == pipeline.PROJECT_ROOT
    assert options["stdin"] is subprocess.DEVNULL
    assert options["stderr"] is subprocess.STDOUT
    assert options["shell"] is False
    projected = pipeline.poll_benchmark_pipeline(
        job_id, pipeline_root=root, verify_artifacts=False
    )
    assert str(root) not in repr(projected)
    assert pipeline._WORKER_LOG_NAME not in repr(projected)
    with pipeline._WORKERS_LOCK:
        pipeline._WORKER_PROCESSES.pop(job_id, None)


def test_two_concurrent_launches_spawn_only_one_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    job_id, root = _create_unlaunched_job(
        tmp_path, monkeypatch, task_id="concurrent-launch-game"
    )
    calls = []

    class FakeProcess:
        def __init__(self, command, **kwargs):
            time.sleep(0.05)
            calls.append((command, kwargs))

        def poll(self):
            return None

    monkeypatch.setattr(pipeline.subprocess, "Popen", FakeProcess)
    with pipeline._WORKERS_LOCK:
        pipeline._WORKER_PROCESSES.pop(job_id, None)
    first = threading.Thread(target=pipeline._launch, args=(job_id, root))
    second = threading.Thread(target=pipeline._launch, args=(job_id, root))
    first.start()
    second.start()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not first.is_alive() and not second.is_alive()
    assert len(calls) == 1
    with pipeline._WORKERS_LOCK:
        pipeline._WORKER_PROCESSES.pop(job_id, None)


def test_worker_lease_allows_only_one_run_and_releases_after_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    job_id, root = _create_unlaunched_job(
        tmp_path, monkeypatch, task_id="exclusive-worker-game"
    )
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def held_run(candidate_job_id, candidate_root):
        calls.append((candidate_job_id, candidate_root))
        entered.set()
        release.wait(timeout=2)

    monkeypatch.setattr(pipeline, "_run_pipeline", held_run)
    outcomes = []
    first = threading.Thread(
        target=lambda: outcomes.append(pipeline._worker_main(job_id, root))
    )
    first.start()
    assert entered.wait(timeout=2)
    outcomes.append(pipeline._worker_main(job_id, root))
    release.set()
    first.join(timeout=2)

    assert calls == [(job_id, root)]
    assert sorted(outcomes) == [False, True]
    assert pipeline._read_worker_lease(job_id, root) is None

    def failed_run(*_args):
        raise RuntimeError("worker failed")

    monkeypatch.setattr(pipeline, "_run_pipeline", failed_run)
    with pytest.raises(RuntimeError, match="worker failed"):
        pipeline._worker_main(job_id, root)
    assert pipeline._read_worker_lease(job_id, root) is None


def test_worker_main_recovers_dead_lease_and_validates_cli_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _allow_missing_task_package(monkeypatch)
    job_id, root = _create_unlaunched_job(
        tmp_path, monkeypatch, task_id="recover-worker-game"
    )
    lease_path = pipeline._lease_path(job_id, root)
    lease_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "job_id": job_id,
                "pid": 99999999,
                "token": "dead-worker-token",
                "acquired_at": pipeline._now(),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(pipeline, "_process_alive", lambda _pid: False)
    calls = []
    monkeypatch.setattr(
        pipeline,
        "_run_pipeline",
        lambda candidate_job_id, candidate_root: calls.append(
            (candidate_job_id, candidate_root)
        ),
    )

    assert pipeline._worker_main(job_id, root) is True
    assert calls == [(job_id, root)]
    assert pipeline._read_worker_lease(job_id, root) is None
    with pytest.raises(ValueError):
        pipeline._worker_main("../unsafe", root)
    with pytest.raises(pipeline.BenchmarkPipelineError, match="must be absolute"):
        pipeline._worker_main(job_id, Path("relative-root"))
    assert pipeline._cli_main(
        ["_worker", "--job-id", "../unsafe", "--pipeline-root", str(root)]
    ) == 2


def test_detached_worker_survives_launcher_process_exit_and_advances_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, root = _create_unlaunched_job(
        tmp_path, monkeypatch, task_id="parent-exit-game"
    )
    worker_script = tmp_path / "fixture_worker.py"
    launcher_script = tmp_path / "fixture_launcher.py"
    worker_script.write_text(
        "\n".join(
            (
                "import sys",
                "from pathlib import Path",
                "from bench_builder import benchmark_pipeline as pipeline",
                "def advance(job_id, root):",
                "    job = pipeline._load_job(job_id, root)",
                "    job.update(status='completed', current_stage='', progress=1.0, message='child advanced')",
                "    pipeline._save_job(job, root)",
                "pipeline._run_pipeline = advance",
                "pipeline._worker_main(sys.argv[1], Path(sys.argv[2]))",
            )
        ),
        encoding="utf-8",
    )
    launcher_script.write_text(
        "\n".join(
            (
                "import sys",
                "from pathlib import Path",
                "from bench_builder import benchmark_pipeline as pipeline",
                "worker = Path(sys.argv[1])",
                "pipeline._worker_command = lambda job_id, root: (sys.executable, str(worker), job_id, str(root))",
                "pipeline._launch(sys.argv[2], Path(sys.argv[3]))",
            )
        ),
        encoding="utf-8",
    )

    parent = subprocess.run(
        (sys.executable, str(launcher_script), str(worker_script), job_id, str(root)),
        cwd=pipeline.PROJECT_ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(pipeline.PROJECT_ROOT)},
        text=True,
        timeout=10,
        check=False,
    )
    assert parent.returncode == 0, parent.stderr
    deadline = time.monotonic() + 10
    raw = pipeline._load_job(job_id, root)
    while raw["message"] != "child advanced" and time.monotonic() < deadline:
        time.sleep(0.05)
        raw = pipeline._load_job(job_id, root)

    assert raw["status"] == "completed"
    assert raw["message"] == "child advanced"
    lease_deadline = time.monotonic() + 10
    lease = pipeline._read_worker_lease(job_id, root)
    while lease is not None and time.monotonic() < lease_deadline:
        time.sleep(0.05)
        lease = pipeline._read_worker_lease(job_id, root)
    assert lease is None


# A running build whose worker is gone ------------------------------------------------------------

def test_running_build_without_a_worker_is_reconciled_and_can_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, root = _create_unlaunched_job(tmp_path, monkeypatch, task_id="dead-worker")
    # Just saved as running: the worker may not hold its lease yet.
    assert pipeline.poll_benchmark_pipeline(job_id, pipeline_root=root)["status"] == "running"
    monkeypatch.setattr(pipeline, "_WORKER_START_GRACE_SECONDS", 0)
    monkeypatch.setitem(pipeline._WORKER_PROCESSES, job_id, SimpleNamespace(poll=lambda: None))
    assert pipeline.poll_benchmark_pipeline(job_id, pipeline_root=root)["status"] == "running"
    monkeypatch.delitem(pipeline._WORKER_PROCESSES, job_id)

    failed = pipeline.poll_benchmark_pipeline(job_id, pipeline_root=root)
    assert failed["status"] == "failed" and "worker exited" in failed["message"]
    assert pipeline._load_job(job_id, root)["stages"]["reproduction"]["status"] == "failed"

    launches: list[str] = []
    monkeypatch.setattr(pipeline, "_launch", lambda job, _root: launches.append(job))
    raw = pipeline._load_job(job_id, root)
    raw.update(status="running", message="Build game with isolated Agent")
    pipeline._save_job(raw, root)
    retried = pipeline.retry_benchmark_pipeline(
        job_id, pipeline_root=root, task_root=tmp_path / "dead-worker-tasks", run_root=tmp_path / "dead-worker-runs")
    assert retried["status"] == "running" and retried["attempt"] == 2 and launches == [job_id]


def test_cancelling_a_build_without_a_worker_ends_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "_WORKER_START_GRACE_SECONDS", 0)
    job_id, root = _create_unlaunched_job(tmp_path, monkeypatch, task_id="dead-cancel")
    assert pipeline.cancel_benchmark_pipeline(job_id, pipeline_root=root)["status"] == "cancelled"

    # The state an older service left behind: cancel requested, worker killed, job still running.
    stuck, stuck_root = _create_unlaunched_job(tmp_path, monkeypatch, task_id="stuck-cancel")
    raw = pipeline._load_job(stuck, stuck_root)
    raw.update(message="Cancellation requested", cancellation_requested=True)
    raw["stages"]["reproduction"]["private_artifacts"] = {"run_id": "run-1", "result_path": "run-1/result.json"}
    pipeline._save_job(raw, stuck_root)
    pipeline._cancel_path(stuck, stuck_root).write_text("cancel\n", encoding="utf-8")
    seen = pipeline.poll_benchmark_pipeline(stuck, pipeline_root=stuck_root)
    assert seen["status"] == "cancelled" and seen["worker_active"] is False
    kept = pipeline._load_job(stuck, stuck_root)["stages"]["reproduction"]
    assert kept["status"] == "cancelled" and kept["private_artifacts"]["run_id"] == "run-1"


def test_search_gpu_draws_the_round_on_the_card_found_and_names_it(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from bench_builder import gl_backend, program_bench

    job_id, root = _create_unlaunched_job(tmp_path, monkeypatch, task_id="search-gpu")
    job = pipeline._load_job(job_id, root)
    job["harness_options"] = {**(job.get("harness_options") or {}), "search_gpu": "on"}
    pipeline._save_job(job, root)
    monkeypatch.setattr(program_bench, "load_task", lambda _path: SimpleNamespace(engine="webgame"))
    monkeypatch.setattr(pipeline, "_pipeline_agent_profile", lambda *_args: SimpleNamespace(profile_id="codex-shell"))
    monkeypatch.setattr(gl_backend, "search_gpu", lambda: {"backend": "gpu", "renderer": "NVIDIA GeForce RTX 4060"})
    monkeypatch.delenv("GBB_GL_BACKEND", raising=False)
    during: list[str | None] = []

    def fake_run_agent_build(_task: object, **_kwargs: object) -> program_bench.ProgramBenchRun:
        during.append(os.environ.get("GBB_GL_BACKEND"))
        result = {"task_id": "search-gpu", "run_id": "run-1", "status": "agent_complete"}
        (tmp_path / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return program_bench.ProgramBenchRun(tmp_path / "result.json", result)

    monkeypatch.setattr(program_bench, "run_agent_build", fake_run_agent_build)
    pipeline._stage_reproduction(pipeline._context(pipeline._load_job(job_id, root), root))
    # Every Chromium of the round reads the found backend; the worker's own choice comes back after.
    assert during == ["gpu"] and "GBB_GL_BACKEND" not in os.environ
    job = pipeline._load_job(job_id, root)
    events = (pipeline._session_dir(job_id, job["session_id"], root) / "events.jsonl").read_text(encoding="utf-8")
    assert "Search GPU: replays draw on NVIDIA GeForce RTX 4060" in events


def test_failed_round_message_names_what_the_run_evidence_says(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_id, root = _create_unlaunched_job(tmp_path, monkeypatch, task_id="why-failed")
    result_path = tmp_path / "why-failed-runs" / "why-failed" / "run-1" / "result.json"
    result_path.parent.mkdir(parents=True)
    job = pipeline._load_job(job_id, root)
    job["stages"]["reproduction"]["private_artifacts"] = {"run_id": "run-1", "result_path": str(result_path)}
    job["timeout_seconds"] = 3600
    context = pipeline._context(job, root)

    def reason(process: dict) -> str | None:
        result_path.write_text(json.dumps({"diagnostics": ["Agent process did not exit successfully"],
                                           "agent": {"process": process}}), encoding="utf-8")
        return pipeline._run_diagnostic(context)

    assert reason({"container_evidence": {"goal_status": "blocked", "blocked_reason": "the trace never opens the door"}}) \
        == "the builder reported it cannot continue: the trace never opens the door"
    assert reason({"container_evidence": {"goal_status": "blocked"}}) == "the builder reported it cannot continue"
    assert reason({"timed_out": True, "container_evidence": {}}) == "no agent activity for 3600 seconds (inactivity timeout)"
    assert "all 100 goal turns" in reason({"stderr": "\nacpx Goal mode exceeded its automatic turn limit.",
                                           "container_evidence": {"goal_turn_count": 100}})
    assert reason({"container_evidence": {}}) == "Agent process did not exit successfully"
    assert pipeline._usage_limit_reason(context) is None
    # The round's own optional limits (acpx time_limit_minutes / token_limit): the job message is
    # "Build stopped: " + this, and it is not the provider's usage limit.
    timed = {"goal_status": "roundLimited", "limit_reached": {"kind": "time", "limit": 120, "used": 131.5}}
    assert reason({"container_evidence": timed}) == (
        "it reached its time limit of 120 minutes (the work so far is kept; continue the build for another "
        "round, raising the limit first if it needs more)")
    assert pipeline._usage_limit_reason(context) is None
    spent = {"goal_status": "roundLimited", "limit_reached": {"kind": "tokens", "limit": 5_000_000, "used": 5_200_000}}
    assert reason({"container_evidence": spent}).startswith(
        "it reached its token limit of 5,000,000 tokens (5,200,000 used) (the work so far is kept;")
    # Tripo refused a task for credits on every attempt: named before whatever the builder said last.
    refused = "Tripo error 2010 You don't have enough credit to create this task"
    assert reason({"container_evidence": {"tripo_credits_exhausted": refused, "goal_status": "blocked"}}) == (
        f"Tripo ran out of credits ({refused}); the work so far is kept: top up the Tripo account, "
        "then continue the build")
    assert pipeline._usage_limit_reason(context) is None
    reason({"container_evidence": {"goal_status": "usageLimited"}})
    assert pipeline._usage_limit_reason(context) == "the provider reported a usage limit"


def test_only_governed_checks_route_a_failure_to_review() -> None:
    from bench_builder.program_bench import ProgramBenchError

    review = pipeline._review_for_failure
    assert review("reproduction", ProgramBenchError("sandbox policy failed: writable root")).kind == "sandbox"
    assert review("reproduction", ProgramBenchError("Lite Agent isolation attestation is missing")).kind == "sandbox"
    assert review("reproduction", ProgramBenchError("Repository license is not approved")).kind == "license"
    # Paths, provider output and the builder's own words are not isolation evidence.
    assert review("reproduction", OSError("No space left on device: '/private/var/folders/x'")) is None
    assert review("reproduction", RuntimeError("network unreachable")) is None
    assert review("reproduction", pipeline.BenchmarkPipelineError(
        "Build stopped: the builder reported it cannot continue: the sandbox has no license for this network")) is None
    assert review("reproduction", ProgramBenchError("an obstacle blocks the private network")) is None


def test_a_worker_that_cannot_record_its_end_leaves_a_job_the_next_poll_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    job_id, root = _create_unlaunched_job(tmp_path, monkeypatch, task_id="unrecorded")
    real_context = pipeline._context
    calls = 0

    def context(job, pipeline_root):
        nonlocal calls
        calls += 1
        if calls > 1:  # the stage fails, then recording that failure fails too
            raise pipeline.BenchmarkPipelineError("benchmark pipeline harness options are invalid")
        return real_context(job, pipeline_root)

    monkeypatch.setattr(pipeline, "_context", context)
    pipeline._run_pipeline(job_id, root)
    assert pipeline._load_job(job_id, root)["status"] == "running"
    assert "pipeline_state_not_recorded" in capsys.readouterr().out
    monkeypatch.setattr(pipeline, "_WORKER_START_GRACE_SECONDS", 0)
    assert pipeline.poll_benchmark_pipeline(job_id, pipeline_root=root)["status"] == "failed"
