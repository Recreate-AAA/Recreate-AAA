from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from bench_builder.program_bench import validate_agent_build_inputs
from bench_builder.video_agent import VideoAgentError
from bench_builder.video_source_plugins import (
    ResolvedVideo,
    VideoClipSelection,
    VideoSourceInput,
)
from bench_builder.video_recreation import (
    create_video_project,
    load_video_project,
    discover_video_projects,
    estimated_frame_count,
    materialize_video_clip,
    prepare_video_project,
    update_gameplay_brief,
    video_task_id,
)


def _synthetic_mp4(path: Path, *, seconds: int = 3) -> Path:
    import imageio_ffmpeg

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
        pytest.skip("the bundled FFmpeg build could not render a synthetic MP4")
    return path


def test_video_project_upload_clip_prepare_and_reprepare(
    tmp_path: Path, monkeypatch
) -> None:
    source = _synthetic_mp4(tmp_path / "source.mp4")
    task_root = tmp_path / "dataset" / "task"
    project = create_video_project(
        task_root=task_root,
        name="Tiny Racer",
        engine="webgame",
        upload_name="racer.mp4",
        upload_bytes=source.read_bytes(),
    )

    assert project.task_id == "video-tiny-racer"
    assert project.plugin_id == "upload_mp4"
    assert project.duration_seconds == pytest.approx(3.0, abs=0.2)
    assert discover_video_projects(task_root) == (project,)

    project = materialize_video_clip(
        project, start_seconds=0.25, end_seconds=2.25
    )
    assert project.clip is not None
    assert project.clip.path.name == "clip.mp4"
    clip_digest = hashlib.sha256(project.clip.path.read_bytes()).hexdigest()

    settings = {
        "recommended_clip_seconds": 30,
        "frame_interval_seconds": 0.5,
        "frame_width": 640,
        "frame_height": 360,
        "sampling_strategy": "uniform",
        "generate_gameplay_md": True,
        "gameplay_language": "english",
    }
    project, task, artifacts = prepare_video_project(
        project,
        processor_id="ffmpeg_frames_v1",
        settings=settings,
    )

    assert project.prepared
    first_frame_count = artifacts.frame_count
    assert 3 <= first_frame_count <= 4
    assert validate_agent_build_inputs(task.package_dir, task.manifest) == ()
    assert task.manifest["source"]["origin"] == "gameplay_video"
    assert task.manifest["source"]["video_source_plugin"] == "upload_mp4"
    assert "reference_video/clip.mp4" in task.manifest["inputs"]["reference"]
    reference = json.loads(artifacts.reference_manifest_path.read_text(encoding="utf-8"))
    assert len(reference["sequences"][0]["frames"]) == first_frame_count

    from bench_builder import agent_toolchain, program_bench

    monkeypatch.setattr(
        agent_toolchain,
        "ensure_agent_toolchain",
        lambda **_kwargs: SimpleNamespace(
            node_version="24.0.0",
            chromium_revision="test",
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
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    program_bench._prepare_public_inputs(task, public_inputs)
    workspace = program_bench._prepare_shell_workspace(
        task,
        candidate=candidate,
        public_inputs=public_inputs,
        root=tmp_path / "runs",
    )
    assert (workspace.public / "source_clip.mp4").is_file()
    assert (candidate / "GAMEPLAY.md").read_bytes() == (
        project.package_dir / "video_agent" / "analysis" / "GAMEPLAY.md"
    ).read_bytes()
    assert (candidate / "game_design.json").read_bytes() == (
        project.package_dir / "video_agent" / "analysis" / "game_design.json"
    ).read_bytes()
    rendered_prompt = program_bench.agent_harness_prompt_text(
        task,
        mode="lite",
        shell_workspace=workspace,
    )
    assert "read it and every document in its generated document index" in rendered_prompt
    assert "`EVIDENCE.md` and `game_design.json`" in rendered_prompt
    assert "Do not invent controls (including generic keyboard shortcuts)" in rendered_prompt
    assert "failure states, restart/reset flows" in rendered_prompt

    from bench_builder import benchmark_pipeline

    launched: list[str] = []
    monkeypatch.setattr(
        benchmark_pipeline,
        "_launch",
        lambda job_id, _root: launched.append(job_id),
    )
    assert task.manifest["requires_video_agent"] is True
    assert task.manifest.get("agent_ready") is not True
    with pytest.raises(VideoAgentError, match="analysis must complete"):
        benchmark_pipeline.start_agent_build(
            {
                "record_id": f"video:{project.task_id}",
                "repository": project.name,
                "url": "",
                "source_kind": "local",
                "task_id": project.task_id,
                "source_engine": "webgame",
                "runtime_engine": "webgame",
                "ready": True,
            },
            task_id=project.task_id,
            task_root=task_root,
            run_root=tmp_path / "agent-runs",
            pipeline_root=tmp_path / "pipelines",
        )
    assert launched == []

    changed = {**settings, "frame_interval_seconds": 1.0}
    project, _task, artifacts = prepare_video_project(
        project,
        processor_id="ffmpeg_frames_v1",
        settings=changed,
    )
    assert 1 <= artifacts.frame_count < first_frame_count
    assert hashlib.sha256(project.clip.path.read_bytes()).hexdigest() == clip_digest

    project = update_gameplay_brief(project, "Accelerate with W and avoid barriers.")
    design = json.loads(
        (project.package_dir / "public" / "design.json").read_text(encoding="utf-8")
    )
    assert design["brief"] == "Accelerate with W and avoid barriers."


def test_video_task_id_and_frame_estimate_are_stable() -> None:
    assert video_task_id("  My Game!!! ") == "video-my-game"
    assert estimated_frame_count(30.0, 2.0) == 60
    assert estimated_frame_count(30.0, 0.5) == 15


def test_youtube_clip_materialization_uses_bundled_ffmpeg(
    tmp_path: Path, monkeypatch
) -> None:
    import yt_dlp

    from bench_builder.video_source_plugins import providers

    captured: dict[str, object] = {}

    class FakeYoutubeDL:
        def __init__(self, options):
            captured.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def download(self, _urls):
            Path(str(captured["outtmpl"]).replace("%(ext)s", "mp4")).write_bytes(
                b"mp4"
            )

    bundled = tmp_path / "bundled-ffmpeg.exe"
    bundled.write_bytes(b"ffmpeg")
    node = tmp_path / "node.exe"
    node.write_bytes(b"node")
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(providers, "_ffmpeg", lambda: str(bundled))
    monkeypatch.setattr(providers, "_duration", lambda _path: 83.0)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: str(node))
    plugin = providers.YtDlpVideoSourcePlugin(
        plugin_id="youtube",
        display_name="YouTube",
        host_suffixes=("youtube.com",),
        preview_page=True,
    )
    source = VideoSourceInput(
        kind="url", url="https://www.youtube.com/watch?v=X1vm6gm6txE"
    )
    video = ResolvedVideo(
        plugin_id="youtube",
        source=source,
        title="Plants vs Zombies - Level 1-1 Walkthrough (No Commentary)",
        duration_seconds=83.0,
        preview_source=source.url,
        metadata={},
    )

    clip = plugin.materialize_clip(
        video,
        VideoClipSelection(0.0, 83.0),
        tmp_path / "clip.mp4",
        {},
    )

    assert captured["ffmpeg_location"] == str(bundled)
    assert captured["extractor_args"] == {
        "youtube": {"player_client": ["default", "tv_simply"]}
    }
    assert captured["js_runtimes"] == {"node": {"path": str(node)}}
    assert captured["remote_components"] == {"ejs:github"}
    assert clip.path.is_file()


@pytest.mark.parametrize("suffix,codec", [(".webm", "libvpx-vp9"), (".mkv", "libx264")])
def test_uploaded_container_has_browser_preview_and_can_be_clipped(tmp_path, suffix, codec):
    import imageio_ffmpeg

    original = _synthetic_mp4(tmp_path / "input.mp4")
    source = tmp_path / f"input{suffix}"
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(original),
        "-c:v", codec, str(source),
    ], check=True, timeout=60)
    project = create_video_project(
        task_root=tmp_path / "tasks", name="Container test", engine="webgame",
        upload_name=f"capture{suffix.upper()}", upload_bytes=source.read_bytes(),
    )
    assert project.source.path.suffix == suffix
    assert project.source.path.read_bytes() == source.read_bytes()
    assert project.preview_source.name == "source-preview.mp4"
    assert project.preview_source.is_file()
    assert load_video_project(project.package_dir).preview_source == project.preview_source
    clipped = materialize_video_clip(project, start_seconds=0.25, end_seconds=1.25)
    assert clipped.clip.path.is_file()
