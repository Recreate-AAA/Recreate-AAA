"""The build pipeline, driven from the command line: a video project, the Video Agent's analysis, Agent Build.

    python -m recreate prepare SOURCE --name NAME [--start S] [--end E] [--brief TEXT|@FILE]
    python -m recreate analyze NAME [--wiki] [--game-name TEXT] [--tripo] [--audit] [--model M] [--minutes N]
    python -m recreate build NAME [--tripo] [--reconstruct first|third] [--review] [--no-render-kit] [--no-network]
                                  [--agent codex|claude] [--model M] [--target PERCENT] [--idle-minutes N]
    python -m recreate continue NAME [--target PERCENT] [--idle-minutes N]
    python -m recreate cancel NAME
    python -m recreate status NAME

This does what the benchmark's web interface does when its buttons are pressed (bench_builder/web/api.py and
experiments.start_build there), with the same functions, so a build made here is the build the pipeline makes. With
no options it is the pipeline's default: the Video Agent writes the contract (Codex goals, an hour), and Agent Build
builds from the task's inputs (acpx with Codex, goal mode, a 100% target, half an hour without activity ends a turn).
Three workflow features cost nothing and only help, so they are always on: replays against the reference
(``replay_tools``), replays aligned like evaluations (``align_videos``) and the graphics card for replays
(``search_gpu``). The render kit (``render_kit``) is on too unless ``--no-render-kit``: the benchmark's default
leaves it off, so a build made here with it differs from the pipeline's default there. Everything else is an option.

SOURCE may also be a recording folder: the video with what the player pressed (``input.jsonl``,
``session_metadata.json``, as GameGym records them). Its session then goes into the task and into every build, as the
benchmark's importer and recipe runner do it, so builds replay against it with its inputs and ``--reconstruct`` has
cameras to work from. A link or a bare video file has no inputs.

Analysis and build run in worker processes that outlive this command; ``analyze``, ``build`` and ``continue`` follow
them until they end (Ctrl-C only stops following) and keep them alive as the web interface's polling does.

Agents see only this repository's skills: Codex runs with its own home, ``runs/codex-home``, holding a copy of the
local Codex sign-in and a config that turns off the user's skills (``~/.agents/skills``, which Codex reads whatever
its home), Codex's bundled skills and the account's plugins. The Video Agent's own job homes do the same through
their command line.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from recreate.project import ROOT, emit, folder, load, save

POLL_SECONDS = 30
CORE_FEATURES = ("replay_tools", "align_videos", "search_gpu")
VIDEO_AGENT = {"id": "recreate-video", "name": "Video understanding", "plugin_id": "codex_goals", "options": {},
               "goal_mode": True, "timeout_seconds": 3600}
BUILDER = {"id": "recreate-builder", "name": "Builder", "plugin_id": "acpx", "options": {"agent": "codex"},
           "goal_mode": True, "timeout_seconds": 1800}


# ------------------------------------------------------------------ isolation

def codex_home() -> Path:
    """A Codex home with this machine's sign-in and nothing else: no skills, no prompts, no MCP servers of the user's."""
    home = ROOT / "runs" / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    source = Path(os.environ.get("RECREATE_CODEX_AUTH") or Path.home() / ".codex" / "auth.json")
    target = home / "auth.json"
    if source.is_file() and (not target.is_file() or source.stat().st_mtime > target.stat().st_mtime):
        shutil.copy2(source, target)
    (home / "config.toml").write_text(_isolated_config(), encoding="utf-8")
    return home


def _isolated_config() -> str:
    """Codex reads ~/.agents/skills whatever CODEX_HOME says, and syncs the account's plugins into any home.

    Turn those off, with Codex's bundled skills, so the agents see only the skills of this repository and of their
    own workspace. Rewritten on every start, so skills the user adds later are off too.
    """
    lines = ["# RecreateAAA's own Codex home, rewritten on every start: only this repository's skills and the job's own tools.",
             "[features]", "plugins = false", "remote_plugin = false", "apps = false", "memories = false", "",
             "[skills.bundled]", "enabled = false", ""]
    user_skills = Path.home() / ".agents" / "skills"
    for skill in sorted(user_skills.rglob("SKILL.md")) if user_skills.is_dir() else ():
        lines += ["[[skills.config]]", f"path = {json.dumps(skill.as_posix())}", "enabled = false", ""]
    return "\n".join(lines)


def isolate() -> None:
    """Every agent started from this process (and the workers it starts) uses the isolated Codex home."""
    os.environ["CODEX_HOME"] = str(codex_home())


# ------------------------------------------------------------------ helpers

def _task_root() -> Path:
    from bench_builder.program_bench import TASK_ROOT

    return TASK_ROOT


def _project(name: str):
    from bench_builder.video_recreation import load_video_project

    data = load(name)
    return data, load_video_project(_task_root() / data["task_id"])


def _package(project):
    from bench_builder.video_agent import prepare_video_agent_input

    return prepare_video_agent_input([project.clip.path], project.package_dir / "video_agent",
                                     source_binding={"source_kind": "gameplay_video", "task_id": project.task_id})


def _video_agent_job_id(task_id: str) -> str:
    return f"video-agent-{task_id}"[:128].rstrip("-_ .")


def _source_record(task):
    """experiments.task_source_record for a task made from a video: a local record."""
    from bench_builder.authoring_repository import RepositoryIndexRecord

    source = task.manifest.get("source") if isinstance(task.manifest.get("source"), dict) else {}
    return RepositoryIndexRecord(
        index_file="", record_id=str(source.get("record_id") or f"local:{task.task_id}"), repository=task.name, url="",
        source_engine=task.engine, runtime_engine=task.engine, category="local", recommendation="local", license=None,
        revision=str(source.get("tree_sha256") or "") or None, adapter_id=str(source.get("runtime_adapter") or task.engine),
        ready=True, blocked_reason=None, source_kind="local", task_id=task.task_id)


def _log(message: str) -> None:
    print(time.strftime("%H:%M:%S"), message, flush=True)


# ------------------------------------------------------------------ prepare

def prepare(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate prepare")
    parser.add_argument("source", help="a YouTube / Bilibili / direct video URL, or a video file")
    parser.add_argument("--name", required=True)
    parser.add_argument("--start", type=float)
    parser.add_argument("--end", type=float)
    parser.add_argument("--brief", help="what the person wants, for the Video Agent: text, or @FILE")
    args = parser.parse_args(argv)
    from bench_builder.video_recreation import create_video_project, materialize_video_clip, prepare_video_project, update_gameplay_brief

    base = folder(args.name)
    if (base / "project.json").is_file():
        raise SystemExit(f"{args.name} exists already: choose another --name")
    local = Path(args.source)
    session = local.resolve() if local.is_dir() else None       # a recording folder: the video with what the player pressed
    if session:
        local = _session_video(session, args)
    if local.is_file():
        project = create_video_project(task_root=_task_root(), name=args.name, engine="webgame", upload_name=local.name,
                                       upload_bytes=local.read_bytes(), plugin_id="upload_mp4", recording_footage=bool(session))
    elif args.source.startswith(("http://", "https://")):
        project = create_video_project(task_root=_task_root(), name=args.name, engine="webgame", source_url=args.source)
    else:
        raise SystemExit(f"{args.source} is neither a URL, a video file nor a recording folder")
    _log(f"video project {project.task_id}: {project.title} ({project.duration_seconds:.0f} s)")
    start = args.start or 0.0
    end = min(args.end or project.duration_seconds, project.duration_seconds)
    project = materialize_video_clip(project, start_seconds=start, end_seconds=end)
    _log(f"clip {start:g}-{end:g} s")
    project, _task, _artifacts = prepare_video_project(project, processor_id="ffmpeg_frames_v1", settings={})
    _log("reference frames prepared")
    if args.brief:
        text = Path(args.brief[1:]).read_text(encoding="utf-8") if args.brief.startswith("@") else args.brief
        project = update_gameplay_brief(project, text)
    _package(project)
    recording = _add_recording(project, session) if session else None
    save(args.name, {"name": args.name, "task_id": project.task_id, "title": project.title,
                     "source": {"value": args.source, "start": start, "end": end}, "status": "prepared",
                     **({"recording": recording} if recording else {})})
    emit({"name": args.name, "task_id": project.task_id, "title": project.title, "clip_seconds": round(end - start, 2),
          "task_folder": str(project.package_dir), "next": f"python -m recreate analyze {args.name}"})
    return 0


# ------------------------------------------------------------------ analyze

def _session_video(session: Path, args) -> Path:
    """The video of a recording folder, after checking the folder is a complete session with an input trace."""
    from bench_builder.evaluation.optional_backend import validate_browser_session
    from bench_builder.recording_media import session_video

    if args.start or args.end:
        raise SystemExit("a recording with its inputs is used whole: the input trace runs from its first frame")
    if not ((session / "input.jsonl").is_file() and (session / "session_metadata.json").is_file()):
        raise SystemExit(f"{session} has no input trace: a recording folder holds the video, input.jsonl and "
                         "session_metadata.json (give the video file itself to build from a video alone)")
    try:
        validate_browser_session(session)
        if json.loads((session / "session_metadata.json").read_text(encoding="utf-8")).get("status") != "complete":
            raise ValueError("session_metadata.json does not say the session is complete")
        return session_video(session)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{session} is not a recording the pipeline can replay: {exc}") from exc


def _add_recording(project, session: Path) -> str:
    """Copy a recording folder into the video project as the session its builds replay against (the benchmark's
    importer puts it in the same place). Returns the recording's id."""
    import shutil

    from bench_builder.development_inputs import recordings
    from bench_builder.program_bench import load_task

    shutil.copytree(session, project.package_dir / "recordings" / "session", symlinks=False, dirs_exist_ok=True)
    if "imported-session" not in recordings(load_task(project.package_dir)):
        raise SystemExit(f"{session} was copied into the task but is not listed as a playable recording")
    _log("recording with inputs added: builds replay against it")
    return "imported-session"


def _follow_analysis(job_id: str) -> Any:
    from bench_builder.video_agent import poll_video_agent_job

    last = None
    while True:
        job = poll_video_agent_job(job_id)                 # (also relaunches a worker that died, as the web page's polling does)
        line = f"Video Agent {job.status} (goal {job.goal_status}): {job.message[:200]}"
        if line != last:
            _log(line)
            last = line
        if job.status != "running":
            return job
        time.sleep(POLL_SECONDS)


def analyze(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate analyze")
    parser.add_argument("name")
    parser.add_argument("--wiki", action="store_true", help="Wiki research: the game's documented rules into the contract")
    parser.add_argument("--game-name", default="", help="the game's name, for Wiki research")
    parser.add_argument("--tripo", action="store_true", help="the Video Agent writes an asset manifest for Tripo (with build --tripo)")
    parser.add_argument("--audit", action="store_true", help="contract audit: reviewers mark what the footage cannot show")
    parser.add_argument("--model", default="")
    parser.add_argument("--minutes", type=int, default=VIDEO_AGENT["timeout_seconds"] // 60)
    args = parser.parse_args(argv)
    isolate()
    from bench_builder.harness_settings import HarnessConfiguration
    from bench_builder.video_agent import load_video_agent_job, start_video_agent_job

    data, project = _project(args.name)
    job_id = _video_agent_job_id(project.task_id)
    features = tuple(f for f, on in (("contract_audit", args.audit), ("tripo_assets", args.tripo)) if on)
    wiki = {"enabled": True, **({"game_name": args.game_name} if args.game_name else {})} if args.wiki else None
    configuration = HarnessConfiguration.model_validate({**VIDEO_AGENT, "model": args.model or None, "timeout_seconds": args.minutes * 60})
    try:
        existing = load_video_agent_job(job_id)
    except Exception:  # noqa: BLE001 - no job yet
        existing = None
    if existing is not None and existing.status != "running":
        start_video_agent_job(_package(project), job_id=job_id)          # reopen: a job keeps the options it was started with
    elif existing is None:
        start_video_agent_job(_package(project), job_id=job_id, model=configuration.model or "",
                              timeout_seconds=configuration.timeout_seconds, harness_config=configuration.model_dump(),
                              wiki=wiki, features=features)
    data.update(status="analyzing", analysis={"job_id": job_id, "wiki": wiki, "features": list(features)})
    save(args.name, data)
    _log(f"Video Agent {job_id} started: features {list(features) or 'none'}, wiki {'on' if wiki else 'off'}, {args.minutes} min")
    job = _follow_analysis(job_id)
    ready = job.status == "completed" and job.goal_status == "complete"
    data = load(args.name)
    data.update(status="analyzed" if ready else "analysis ended without a handoff")
    save(args.name, data)
    emit({"status": job.status, "goal": job.goal_status, "handoff": ready, "message": job.message,
          "documents": str(job.analysis_dir), "next": f"python -m recreate build {args.name}" if ready else "look at the message"})
    return 0 if ready else 1


# ------------------------------------------------------------------ build

def _summary(job: dict[str, Any]) -> dict[str, Any]:
    """The job with the builder's progress and the harness state, as experiments.build_summary adds them for the web page."""
    from bench_builder.build_progress import read_build_progress, read_harness_state
    from bench_builder.program_bench import RUN_ROOT

    task_id, run_id = str(job.get("task_id") or ""), str(job.get("run_id") or "")
    if job.get("workflow_kind") != "agent_build" or not run_id:
        return {**job, "requirement_progress": None, "harness_state": None}
    return {**job, "requirement_progress": read_build_progress(RUN_ROOT, task_id, run_id, int(job.get("completion_threshold_percent", 100))),
            "harness_state": read_harness_state(RUN_ROOT, task_id, run_id)}


def _build_line(job: dict[str, Any]) -> str:
    job = _summary(job)
    harness, progress = job.get("harness_state") or {}, job.get("requirement_progress") or {}
    last = harness.get("lastIndependentReview") or {}
    summary = last.get("summary") or {}
    own = ("" if progress.get("scoredBy") == "independent_review" else " | waiting for run" if progress.get("total") is None
           else f" | self {progress.get('passed')}/{progress.get('total')} ({progress.get('percentage')}%"
           + (f", weighted {progress.get('weightedPercentage')}%" if progress.get("weightedPercentage") is not None else "") + ")")
    review = (f" | review round {summary.get('round', last.get('round'))} weighted {summary.get('weighted_confirmed_percent')}%"
              if last and not last.get("error") else "")
    turn = f" | turn {harness.get('goalTurn')} ({harness.get('phase')})" if harness else ""
    return f"build {job.get('status')}{turn}{own}{review}" + (f" | {job.get('message')[:160]}" if job.get("message") else "")


def _follow_build(job_id: str) -> dict[str, Any]:
    from bench_builder.benchmark_pipeline import poll_benchmark_pipeline

    last = None
    while True:
        job = poll_benchmark_pipeline(job_id, verify_artifacts=False)      # (keeps the worker alive, as the web page does)
        line = _build_line(job)
        if line != last:
            _log(line)
            last = line
        if job.get("status") not in ("running", "queued", "pending"):
            return job
        time.sleep(POLL_SECONDS)


def _cinematic_draft(task_id: str) -> str | None:
    """A cinematic source (a trailer, edited footage) gets an empty-input recording, so its builds replay against the
    footage, as scripts/video2game.py's recording stage does. Returns the development draft to build from."""
    design = _task_root() / task_id / "video_agent" / "analysis" / "game_design.json"
    try:
        mode = json.loads(design.read_text(encoding="utf-8")).get("source_mode")
    except (OSError, ValueError):
        return None
    if mode != "cinematic":
        return None
    from bench_builder.video_build_task import prepare_cinematic_task

    if not (_task_root() / task_id / "recordings" / "trailer").is_dir():
        prepare_cinematic_task(_task_root() / task_id)
        _log("cinematic source: an empty-input recording and trailer-mode instruction are in the default draft")
    return "default"


def _recording_draft(task_id: str, recording: str | None) -> str | None:
    """A gameplay source prepared from a recording folder: its session, the contract, the measurements and the
    instruction go into the default draft, as scripts/video2game.py's recording stage does. Returns that draft."""
    if not recording:
        return None
    from bench_builder.video_build_task import VideoBuildTaskError, prepare_gameplay_task

    try:
        prepare_gameplay_task(_task_root() / task_id, recording)
    except VideoBuildTaskError as exc:
        raise SystemExit(f"the recording cannot be given to the build: {exc}") from exc
    _log(f"recording {recording}: the session, the contract and the measurements are in the default draft")
    return "default"


def build(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate build")
    parser.add_argument("name")
    parser.add_argument("--tripo", action="store_true", help="Tripo models: pre-generated from the asset manifest, and the Tripo tools")
    parser.add_argument("--reconstruct", choices=("first", "third"), help="Gaussian-splat reconstruction of the place (a recording with inputs)")
    parser.add_argument("--review", action="store_true", help="strict completion: fresh reviewers judge the requirements (costs their tokens)")
    parser.add_argument("--no-render-kit", action="store_true", help="leave out the physically based render kit and its look fitting (on by default)")
    parser.add_argument("--no-network", action="store_true", help="builders work without network access (Codex only)")
    parser.add_argument("--agent", default="codex", choices=("codex", "claude"))
    parser.add_argument("--model", default="")
    parser.add_argument("--target", type=int, default=100, help="the requirement pass target in percent (default 100)")
    parser.add_argument("--idle-minutes", type=int, default=BUILDER["timeout_seconds"] // 60,
                        help="minutes without agent activity before a turn is stopped")
    args = parser.parse_args(argv)
    isolate()
    from bench_builder.benchmark_pipeline import start_agent_build
    from bench_builder.harness_settings import HarnessConfiguration
    from bench_builder.program_bench import load_task
    from bench_builder.workflow_features import builder_options

    data, project = _project(args.name)
    task = load_task(_task_root() / project.task_id)
    features = [*CORE_FEATURES, *(f for f, on in (("tripo_assets", args.tripo), ("strict_completion", args.review),
                                                  ("render_kit", not args.no_render_kit), ("no_network", args.no_network),
                                                  ("reconstruction", bool(args.reconstruct))) if on)]
    options = builder_options({"agent": args.agent}, features)
    if args.reconstruct:
        options["reconstruction_view"] = args.reconstruct
    selection = {**BUILDER, "options": options, "model": args.model or None, "timeout_seconds": args.idle_minutes * 60}
    snapshot = HarnessConfiguration.model_validate(selection).model_dump()
    draft = _cinematic_draft(project.task_id) or _recording_draft(project.task_id, data.get("recording"))
    job = start_agent_build(_source_record(task), task_id=project.task_id, mode="lite", model=snapshot["model"],
                            goal_mode=True, autoplay_demo=False, completion_threshold_percent=args.target,
                            timeout_seconds=snapshot["timeout_seconds"], agent_backend="acpx", harness_options=options,
                            harness_config=snapshot, **({"development_inputs": _freeze(task, draft)} if draft else {}))
    data.update(status="building", build={"job_id": job["job_id"], "features": features, "target": args.target})
    save(args.name, data)
    _log(f"build {job['job_id']} started: features {features}, target {args.target}%")
    return _end_build(args.name, _follow_build(job["job_id"]))


def _freeze(task, draft: str) -> str:
    from bench_builder.development_inputs import freeze

    return freeze(task, draft).name


def _end_build(name: str, job: dict[str, Any]) -> int:
    data = load(name)
    data.update(status=f"build {job.get('status')}")
    from bench_builder.program_bench import RUN_ROOT

    if job.get("run_id"):
        data.setdefault("build", {})["run"] = str(RUN_ROOT / str(job.get("task_id")) / str(job["run_id"]))
    save(name, data)
    _log(f"build finished: {job.get('status')} {job.get('message') or ''}")
    for error in job.get("errors") or []:
        if error and error != job.get("message"):
            _log(f"  error: {error}")
    emit({"status": job.get("status"), "job": job.get("job_id"), "run": data.get("build", {}).get("run"),
          "next": f"python -m recreate deliver {name}"})
    return 0 if job.get("status") == "completed" else 1


def continue_build(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate continue")
    parser.add_argument("name")
    parser.add_argument("--target", type=int)
    parser.add_argument("--idle-minutes", type=int)
    args = parser.parse_args(argv)
    isolate()
    from bench_builder.benchmark_pipeline import continue_agent_build

    data = load(args.name)
    job_id = (data.get("build") or {}).get("job_id")
    if not job_id:
        raise SystemExit(f"{args.name} has no build yet")
    job = continue_agent_build(job_id, goal_mode=True, completion_threshold_percent=args.target,
                               timeout_seconds=args.idle_minutes * 60 if args.idle_minutes else None)
    _log(f"continuing build {job_id} as round {job.get('build_round')}")
    return _end_build(args.name, _follow_build(job_id))


def cancel(argv: list[str]) -> int:
    from bench_builder.benchmark_pipeline import cancel_benchmark_pipeline
    from bench_builder.video_agent import cancel_video_agent_job

    data = load(argv[0])
    if (data.get("build") or {}).get("job_id") and data.get("status") == "building":
        emit(cancel_benchmark_pipeline(data["build"]["job_id"]))
    elif (data.get("analysis") or {}).get("job_id"):
        cancel_video_agent_job(data["analysis"]["job_id"])
        emit({"cancelled": data["analysis"]["job_id"]})
    return 0


def status(argv: list[str]) -> int:
    from bench_builder.benchmark_pipeline import poll_benchmark_pipeline
    from bench_builder.video_agent import load_video_agent_job

    data = load(argv[0])
    out: dict[str, Any] = {"name": data["name"], "task_id": data["task_id"], "status": data.get("status")}
    if (data.get("analysis") or {}).get("job_id"):
        job = load_video_agent_job(data["analysis"]["job_id"])
        out["analysis"] = {"status": job.status, "goal": job.goal_status, "message": job.message[:300]}
    if (data.get("build") or {}).get("job_id"):
        job = poll_benchmark_pipeline(data["build"]["job_id"], verify_artifacts=False)
        out["build"] = _build_line(job)
    emit(out)
    return 0
