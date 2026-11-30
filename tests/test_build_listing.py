from pathlib import Path

import pytest

from bench_builder import benchmark_pipeline as pipeline


def test_bulk_build_listing_preserves_poll_order_filters_and_results(tmp_path, monkeypatch):
    root = tmp_path / "pipeline"
    task_root = tmp_path / "tasks"
    jobs = {}
    for name, task_id, started in [
        ("a-old", "a", "1"), ("b-new", "b", "3"), ("a-new", "a", "3"),
        ("a-other", "a", "2"), ("a-wrong-root", "a", "4"),
        ("bad-json", "a", "5"), ("bad-poll", "b", "6"),
    ]:
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "job.json").write_text("{}")
        jobs[name] = {"job_id": name, "task_id": task_id, "started_at": started,
                      "workflow_kind": "agent_build", "private": {"task_root": str(task_root)}}
    jobs["a-other"]["workflow_kind"] = "benchmark"
    jobs["a-wrong-root"]["private"]["task_root"] = str(tmp_path / "other")
    loads, polls = [], []

    def load(job_id, _root):
        loads.append(job_id)
        if job_id == "bad-json":
            raise ValueError("corrupt")
        return dict(jobs[job_id])

    def poll(job_id, **kwargs):
        polls.append(job_id)
        assert kwargs["verify_artifacts"] is False
        if job_id == "bad-poll":
            raise pipeline.BenchmarkPipelineError("unavailable")
        return {**jobs[job_id], "status": "polled"}

    monkeypatch.setattr(pipeline, "_load_job", load)
    monkeypatch.setattr(pipeline, "poll_benchmark_pipeline", poll)
    selection = ["b", "a", "missing"]
    expected = {task_id: pipeline.list_agent_builds(task_id, pipeline_root=root, task_root=task_root)
                for task_id in selection}
    baseline_polls = list(polls)
    assert len(loads) == len(jobs) * len(selection)
    loads.clear()
    polls.clear()
    result = pipeline.list_agent_builds_by_task(selection, pipeline_root=root, task_root=task_root)
    assert result == expected
    assert list(result) == selection
    assert len(loads) == len(jobs)
    assert polls == baseline_polls
    assert [job["job_id"] for job in result["a"]] == ["a-new", "a-old"]
    assert result["missing"] == ()

    polls.clear()
    latest = pipeline.list_agent_builds_by_task(selection, pipeline_root=root, task_root=task_root, latest_only=True)
    assert latest == {task_id: items[:1] for task_id, items in expected.items()}
    assert polls == baseline_polls  # Older jobs still refresh their state.
    jobs["a-old"]["started_at"] = "9"
    assert pipeline.list_agent_builds_by_task(["a"], pipeline_root=root, latest_only=True)["a"][0]["job_id"] == "a-old"


def test_bulk_build_listing_keeps_identifier_and_missing_root_behavior(tmp_path):
    assert pipeline.list_agent_builds_by_task([], pipeline_root=tmp_path) == {}
    assert pipeline.list_agent_builds_by_task([" a ", "a", "b"], pipeline_root=tmp_path / "missing") == {"a": (), "b": ()}
    assert pipeline.list_agent_builds(" a ", pipeline_root=tmp_path / "missing") == ()
    with pytest.raises(ValueError, match="safe identifier"):
        pipeline.list_agent_builds_by_task(["../bad"], pipeline_root=tmp_path)
