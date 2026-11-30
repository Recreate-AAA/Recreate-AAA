from types import SimpleNamespace

from bench_builder import benchmark_pipeline as pipeline
from bench_builder import video_agent


def test_a_tasks_own_moved_run_folder_is_inside_the_run_root(tmp_path):
    root, moved = tmp_path / "runs", tmp_path / "other-disk"
    (root / "kept" / "run").mkdir(parents=True)
    (moved / "task" / "run").mkdir(parents=True)
    (moved / "elsewhere").mkdir()
    (root / "task").symlink_to(moved / "task")
    context = SimpleNamespace(run_root=root.resolve(), task_id="task")
    inside = lambda path: pipeline._in_run_root(path.resolve(), context)
    assert inside(root / "kept" / "run" / "result.json")
    assert inside(root / "task" / "run" / "result.json")            # the task's folder is a symlink to another disk
    assert not inside(moved / "elsewhere" / "result.json")
    assert not inside(tmp_path / "result.json")
    (root / "other").symlink_to(moved / "elsewhere")                # another task's link does not widen this task's root
    assert not inside(root / "other" / "result.json")


def test_the_video_agents_run_root_may_itself_be_a_moved_folder(tmp_path):
    (tmp_path / "moved").mkdir()
    (tmp_path / "runs").symlink_to(tmp_path / "moved")
    assert video_agent._run_dir("job-1", tmp_path / "runs") == (tmp_path / "moved").resolve() / "job-1"
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
    try:
        video_agent._run_dir("job-1", tmp_path / "dangling")
    except video_agent.VideoAgentError:
        pass
    else:
        raise AssertionError("a dangling run root was accepted")
