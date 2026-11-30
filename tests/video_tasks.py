"""A small video task for tests: a synthetic clip, prepared as the pipeline prepares a video project, with a
contract written where the analysis writes it.

Taken from the benchmark's tests/test_video_recreation.py and tests/test_video_build_task.py, which RecreateAAA no
longer carries (each also tests the harness); this file is RecreateAAA's own.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from bench_builder.video_recreation import (create_video_project, materialize_video_clip, prepare_video_project,
                                           update_gameplay_brief)

CONTRACT = {
    "source_mode": "cinematic",
    "shot_list": [{"id": "shot-01", "start_seconds": 0.0, "end_seconds": 1.4, "evidence_refs": ["ev.1"]},
                  {"id": "shot-02", "start_seconds": 1.4, "end_seconds": 3.0, "evidence_refs": ["ev.2"]}],
    "reference_checkpoints": [{"id": "shot-01", "description": "Causeway at dusk"},
                              {"id": "shot-02", "description": "Alley turn"}],
    "observable_requirements": [],
}
SETTINGS = {"recommended_clip_seconds": 30, "frame_interval_seconds": 1.0, "frame_width": 640, "frame_height": 360,
            "sampling_strategy": "uniform", "generate_gameplay_md": False, "gameplay_language": "english"}


def _synthetic_mp4(path: Path, *, seconds: int = 3) -> Path:
    import imageio_ffmpeg

    completed = subprocess.run(
        (imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         f"testsrc=size=320x180:rate=10:duration={seconds}", "-pix_fmt", "yuv420p", "-y", str(path)),
        capture_output=True, timeout=180, check=False,
    )
    if completed.returncode != 0 or not path.is_file():
        pytest.skip("the bundled FFmpeg build could not render a synthetic MP4")
    return path


def _video_task(tmp_path: Path, contract: dict, *, wiki: bool = True) -> Path:
    source = _synthetic_mp4(tmp_path / "source.mp4")
    project = create_video_project(task_root=tmp_path / "tasks", name="Night Chase", engine="webgame",
                                   upload_name="chase.mp4", upload_bytes=source.read_bytes())
    project = materialize_video_clip(project, start_seconds=0.0, end_seconds=3.0)
    project = update_gameplay_brief(project, "An original pursuit game: invent the crew and the city.")
    _project, task, _artifacts = prepare_video_project(project, processor_id="ffmpeg_frames_v1", settings=SETTINGS)
    package = task.package_dir
    analysis = package / "video_agent" / "analysis"
    analysis.mkdir(parents=True, exist_ok=True)
    (analysis / "game_design.json").write_text(json.dumps(contract))
    (analysis / "GAMEPLAY.md").write_text("# Chase\n")
    if wiki:
        pages = package / "video_agent" / "wiki" / "pages"
        pages.mkdir(parents=True)
        (pages.parent / "manifest.json").write_text("{}")
        (pages / "wiki-1.txt").write_text("Port Meridian")
    return package
