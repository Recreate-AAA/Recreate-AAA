"""The footage of one recreation: the pipeline's video project, and the Video Agent's package made from it.

    python -m recreate prepare NAME

``prepare`` makes the video project the way the benchmark's pages do (the same functions): it fetches or takes the
video, cuts the part, samples the reference frames and packages them for the analysis. The command takes the
footage from ``recreate.toml`` at the repository root once the user has answered its footage questions (``recreate/config.py``
turns them into this module's ``SOURCE --name NAME --start S --end E --brief TEXT``).
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from recreate.project import emit, folder, load, save


def task_root() -> Path:
    from bench_builder.program_bench import TASK_ROOT

    return TASK_ROOT


def video_project(name: str):
    """``(project.json's data, the pipeline's video project)`` of the recreation."""
    from bench_builder.video_recreation import load_video_project

    data = load(name)
    return data, load_video_project(task_root() / data["task_id"])


def package(project):
    """The Video Agent's package of the project (made on first use, the same one after)."""
    from bench_builder.video_agent import prepare_video_agent_input

    return prepare_video_agent_input([project.clip.path], project.package_dir / "video_agent",
                                     source_binding={"source_kind": "gameplay_video", "task_id": project.task_id})


def log(message: str) -> None:
    print(time.strftime("%H:%M:%S"), message, flush=True)


def prepare(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate prepare")
    parser.add_argument("source", help="a YouTube / Bilibili / direct video URL, or a video file")
    parser.add_argument("--name", required=True)
    parser.add_argument("--start", type=float)
    parser.add_argument("--end", type=float)
    parser.add_argument("--brief", help="what the person wants, for the analysis: text, or @FILE")
    args = parser.parse_args(argv)
    from bench_builder.video_recreation import create_video_project, materialize_video_clip, prepare_video_project, update_gameplay_brief

    base = folder(args.name)
    if (base / "project.json").is_file():
        raise SystemExit(f"{args.name} exists already: choose another --name")
    local = Path(args.source)
    if local.is_file():
        project = create_video_project(task_root=task_root(), name=args.name, engine="webgame", upload_name=local.name,
                                       upload_bytes=local.read_bytes(), plugin_id="upload_mp4")
    elif args.source.startswith(("http://", "https://")):
        project = create_video_project(task_root=task_root(), name=args.name, engine="webgame", source_url=args.source)
    else:
        raise SystemExit(f"{args.source} is neither a URL nor a video file")
    log(f"video project {project.task_id}: {project.title} ({project.duration_seconds:.0f} s)")
    start = args.start or 0.0
    end = min(args.end or project.duration_seconds, project.duration_seconds)
    project = materialize_video_clip(project, start_seconds=start, end_seconds=end)
    log(f"clip {start:g}-{end:g} s")
    project, _task, _artifacts = prepare_video_project(project, processor_id="ffmpeg_frames_v1", settings={})
    log("reference frames prepared")
    if args.brief:
        text = Path(args.brief[1:]).read_text(encoding="utf-8") if args.brief.startswith("@") else args.brief
        project = update_gameplay_brief(project, text)
    package(project)
    save(args.name, {"name": args.name, "task_id": project.task_id, "title": project.title,
                     "source": {"value": args.source, "start": start, "end": end}, "status": "prepared"})
    emit({"name": args.name, "task_id": project.task_id, "title": project.title, "clip_seconds": round(end - start, 2),
          "task_folder": str(project.package_dir), "next": f"python -m recreate analyze {args.name}"})
    return 0
