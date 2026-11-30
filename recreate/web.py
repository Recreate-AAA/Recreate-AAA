"""The pipeline's pages for a video, its builds and the games they made, for the agent that runs the skill.

    python -m recreate serve [--port 8765] [--no-open]

The pages are the benchmark's own (``frontend/``, built into ``frontend/dist`` by setup) without evaluation,
NitroGen and agent settings. Nothing here starts an agent. A button that asks for work (analyze the footage, build,
continue, stop) writes a request into ``work/.inbox/`` (``recreate/inbox.py``), and the agent of the conversation that
opened the page takes it with ``python -m recreate wait`` and does it with the same commands it runs without the page.
What the page shows is read from the records those commands write: the video project, the Video Agent's job record
and contract, each build's run and its progress ledger, and the inbox for what the agent has in hand.

Handlers that only read follow the benchmark's ``bench_builder/web/api.py`` (named where they come from); the ones
that ask for work are this repository's own.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from bench_builder.program_bench import (
    RUN_ROOT,
    TASK_ROOT,
    ProgramBenchError,
    ProgramBenchRun,
    ProgramBenchTask,
    agent_harness_prompt_text,
    agent_prompt_text,
    current_candidate_play_session,
    discover_reference_recordings,
    discover_runs,
    discover_tasks,
    save_agent_prompt,
    start_candidate_play_session,
    stop_candidate_play_session,
)
from bench_builder.video_agent import VIDEO_AGENT_DOCUMENT_NAMES, VideoAgentError, load_video_agent_job
from bench_builder.video_recreation import (
    VideoProject,
    VideoRecreationError,
    create_video_project,
    discover_video_projects,
    materialize_video_clip,
    prepare_video_project,
    update_gameplay_brief,
)
from bench_builder.video_reference_processors import VideoReferenceProcessorError, video_reference_processors
from bench_builder.video_source_plugins import VideoSourcePluginError, video_source_plugins
from recreate import inbox
from recreate.project import ROOT, WORK, save

DIST = ROOT / "frontend" / "dist"
COMMAND = "uv run python -m recreate"
router = APIRouter(prefix="/api")


# ------------------------------------------------------------------ what the browser may see (api.py upstream)

@lru_cache(maxsize=1)
def _redaction_roots() -> tuple[tuple[str, str], ...]:
    workspace, user = ROOT.resolve(), Path.home().resolve()
    return ((str(workspace), "<workspace>"), (workspace.as_posix(), "<workspace>"),
            (str(user), "<user>"), (user.as_posix(), "<user>"))


def _safe_text(value: Any) -> str:
    """Diagnostics without host paths (api.py's _safe_text)."""
    text = str(value or "")
    for root, replacement in _redaction_roots():
        text = text.replace(root, replacement)
    text = re.sub(r"(?<![\w:/])/(?:Users|home|private|tmp|var)/[^\s\"<>]+", "<local path>", text)
    return re.sub(r"(?i)(?<![\w:/])[a-z]:[\\/][^\r\n]+", "<local path>", text)


def _safe_tree(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _safe_tree(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_tree(item) for item in value]
    return _safe_text(value) if isinstance(value, (str, Path)) else value


def _conflict(function):
    """A failure the user can act on is a 409 with its reason (api.py's _development_errors)."""
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError, ProgramBenchError, VideoRecreationError, VideoAgentError,
                VideoSourcePluginError, VideoReferenceProcessorError) as exc:
            raise HTTPException(status_code=409, detail=_safe_text(exc)) from exc
    return call


_LOCKS: dict[str, threading.RLock] = {}
_LOCK_GUARD = threading.Lock()


def _one_at_a_time(function):
    """One change to a project at a time (api.py's _video_project_operation)."""
    @wraps(function)
    def call(task_id: str, *args, **kwargs):
        with _LOCK_GUARD:
            lock = _LOCKS.setdefault(task_id, threading.RLock())
        if not lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Another operation is running for this project; try again when it finishes")
        try:
            return function(task_id, *args, **kwargs)
        finally:
            lock.release()
    return call


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _tail(path: Path, lines: int) -> list[str]:
    if not path.is_file() or path.is_symlink():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]


# ------------------------------------------------------------------ tasks, video projects and work/ folders

def _find_task(task_id: str) -> ProgramBenchTask:
    task = next((item for item in discover_tasks() if item.task_id == task_id), None)
    if task is None:
        raise HTTPException(status_code=404, detail="Task was not found")
    return task


def _find_video_project(task_id: str) -> VideoProject:
    project = next((item for item in discover_video_projects(TASK_ROOT) if item.task_id == task_id), None)
    if project is None:
        raise HTTPException(status_code=404, detail="Gameplay-video project was not found")
    return project


def _recreations() -> dict[str, dict[str, Any]]:
    """Task id -> ``project.json`` of the recreation in ``work/`` that holds it."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(WORK.glob("*/project.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("task_id"):
            found.setdefault(str(data["task_id"]), {**data, "name": data.get("name") or path.parent.name})
    return found


def _work_name(project: VideoProject) -> str:
    """The recreation in ``work/`` that the commands know this project by. A project opened on the page gets one,
    as ``recreate prepare`` writes it, so the agent runs the same commands for it."""
    record = _recreations().get(project.task_id)
    if record:
        return record["name"]
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", project.task_id).strip("-._")[:60] or "video"
    name, index = base, 2
    while (WORK / name).exists():
        name, index = f"{base}-{index}", index + 1
    clip, source = project.clip, project.source
    try:
        analyzed = load_video_agent_job(_video_agent_job_id(project)).status == "completed"
    except Exception:  # noqa: BLE001 - no analysis yet
        analyzed = False
    save(name, {"name": name, "task_id": project.task_id, "title": project.title,
                "source": {"value": source.url or str(source.path or project.preview_source),
                           "start": clip.start_seconds if clip else 0, "end": clip.end_seconds if clip else 0},
                "status": "analyzed" if analyzed else "prepared"})
    return name


def _file_adds(kind: str, name: str, flags: list[str]) -> str:
    """What ``work/NAME/recreate.toml`` turns on that the page did not choose: the file's settings come before what is
    typed (``recreate.config.expand``), and a switch it sets cannot be typed off."""
    from recreate import config

    if not config.path(name).is_file():
        return ""
    added = [arg for arg in config.expand(kind, [name, *flags])[1:]
             if arg.startswith("--") and arg not in flags and arg not in ("--target", "--game-name")]
    return (f" (work/{name}/recreate.toml also turns on {', '.join(added)}: tell the user, and change the file "
            f"if they want it off)") if added else ""


def _quote(value: str) -> str:
    return value if re.fullmatch(r"[A-Za-z0-9._/:=-]+", value) else json.dumps(value, ensure_ascii=False)


def _video_frames(project: VideoProject) -> list[dict[str, Any]]:
    """api.py's _representative_video_frames."""
    frame_dir = project.package_dir / "public" / "reference" / "frames"
    frames = sorted(frame_dir.glob("frame-*.png")) if frame_dir.is_dir() else []
    if len(frames) > 24:
        frames = [frames[i] for i in sorted({round(i * (len(frames) - 1) / 23) for i in range(24)})]
    return [{"name": frame.name, "url": f"/api/video-projects/{project.task_id}/frames/{frame.name}"} for frame in frames]


def _video_project_state(project: VideoProject) -> dict[str, Any]:
    """api.py's _video_project_state, with this repository's builds."""
    from bench_builder.task_workflow import task_footage

    builds = _builds(project.task_id) if project.prepared else []
    gameplay = project.package_dir / "reference_video" / "GAMEPLAY.md"
    local_preview = isinstance(project.preview_source, Path)
    remote_preview = "" if local_preview else str(project.preview_source)
    if remote_preview and not re.match(r"^https?://", remote_preview, re.IGNORECASE):
        remote_preview = ""
    return {
        "taskId": project.task_id, "name": project.name, "engine": project.engine, "pluginId": project.plugin_id,
        "sourceKind": project.source.kind, "footage": task_footage(project.package_dir, {"origin": "gameplay_video"}),
        "sourceUrl": project.source.url if project.source.kind == "url" else "", "title": project.title,
        "durationSeconds": round(project.duration_seconds, 3),
        "previewUrl": f"/api/video-projects/{project.task_id}/source" if local_preview else remote_preview,
        "clip": ({"startSeconds": project.clip.start_seconds, "endSeconds": project.clip.end_seconds,
                  "durationSeconds": project.clip.duration_seconds, "url": f"/api/video-projects/{project.task_id}/clip"}
                 if project.clip is not None else None),
        "prepared": project.prepared, "processorId": project.processor_id,
        "referenceSettings": dict(project.reference_settings or {}), "frameCount": project.frame_count,
        "frames": _video_frames(project), "brief": gameplay.read_text(encoding="utf-8") if gameplay.is_file() else "",
        "buildsExist": bool(builds), "latestBuild": builds[0] if builds else None,
    }


def _video_file(project: VideoProject, path: Path, *, label: str) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(project.package_dir.resolve()) or not resolved.is_file():
        raise HTTPException(status_code=404, detail=f"{label} is unavailable")
    return resolved


def _video_response(path: Path) -> FileResponse:
    """A recording as the browser can play it (api.py's _recording_video_response)."""
    import subprocess

    from bench_builder.recording_media import browser_video, media_type
    try:
        video = browser_video(path)
        return FileResponse(video, media_type=media_type(video))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise HTTPException(status_code=409, detail=_safe_text(exc)) from exc


# ------------------------------------------------------------------ the Video Agent's part

def _video_agent_job_id(project: VideoProject) -> str:
    return f"video-agent-{project.task_id}"[:128].rstrip("-_ .")


def _wiki_state(package: Path, options: dict[str, Any]) -> dict[str, Any]:
    """bench_builder/web/wiki_api.py's wiki_research_state, without links to the saved articles."""
    empty = {"enabled": bool(options.get("enabled")), "sources": [], "failures": [], "sourceCount": 0,
             "readCompleteCount": 0}
    if not empty["enabled"]:
        return {**empty, "status": "disabled"}
    try:
        from bench_builder.wiki_research import WikiResearchService
        from bench_builder.wiki_storage import package_file

        package_file(package, "wiki/config.json")
        return WikiResearchService(package).get_wiki_status()
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {**empty, "status": "error", "error": str(exc)}


def _documents(project: VideoProject, analysis_dir: Path) -> list[dict[str, Any]]:
    return [{"name": name, "sizeBytes": (analysis_dir / name).stat().st_size,
             "url": f"/api/video-projects/{project.task_id}/video-agent/documents/{name}"}
            for name in VIDEO_AGENT_DOCUMENT_NAMES
            if (analysis_dir / name).is_file() and not (analysis_dir / name).is_symlink()
            and (analysis_dir / name).resolve().is_relative_to(project.package_dir.resolve())]


def _video_agent_record(project: VideoProject) -> dict[str, Any]:
    """api.py's _video_agent_state without polling: the job record as ``recreate analyze`` and ``handoff`` keep it."""
    from bench_builder.contract_audit import video_agent_audit_summary
    from bench_builder.wiki_research import normalize_wiki_options

    job_id = _video_agent_job_id(project)
    try:
        job = load_video_agent_job(job_id)
    except VideoAgentError as exc:
        if "does not exist" not in str(exc).casefold():
            raise
        job = None
    if job is None:
        analysis_dir = project.package_dir / "video_agent" / "analysis"
        return {"jobId": job_id, "status": "not_started", "goalStatus": "",
                "message": "Analyze the prepared clip to write the contract the build starts from", "errors": [],
                "attempt": 0, "model": "", "wiki": normalize_wiki_options(None), "features": [],
                "wikiStatus": _safe_tree(_wiki_state(analysis_dir.parent, {})), "startedAt": "", "updatedAt": "",
                "builderReady": False, "documents": _documents(project, analysis_dir), "events": [], "terminal": ""}
    events = []
    for line in _tail(job.events_path, 100):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(_safe_tree(event))
    metrics = None
    try:
        metrics = _safe_tree(json.loads((Path(job.run_dir) / "metrics.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return {
        "jobId": job.job_id, "status": job.status, "goalStatus": job.goal_status or "",
        "message": _safe_text(job.message), "errors": [_safe_text(item) for item in job.errors[-10:]],
        "attempt": job.attempt, "model": job.model or "your agent", "wiki": dict(job.wiki),
        "features": list(getattr(job, "features", ())),
        "wikiStatus": _safe_tree(_wiki_state(job.input_package, job.wiki)),
        "startedAt": job.started_at, "updatedAt": job.updated_at,
        "builderReady": job.status == "completed" and job.goal_status == "complete",
        "documents": _documents(project, job.analysis_dir),
        "contractAudit": _safe_tree(video_agent_audit_summary(job.input_package, job.analysis_dir)),
        "metrics": metrics if isinstance(metrics, dict) else None, "events": events,
        "terminal": _safe_text("\n".join(_tail(job.terminal_log_path, 400))),
    }


def _video_agent_state(project: VideoProject) -> dict[str, Any]:
    """The record, and whether the agent has the analysis in hand: the record says what is written, the inbox says
    whether anyone is writing it."""
    state = _video_agent_record(project)
    if state["builderReady"]:
        return state
    request = inbox.latest("analyze", project.task_id)
    stop = inbox.latest("stop", project.task_id, "analysis")
    if request and request["status"] in ("queued", "taken"):
        queued = request["status"] == "queued"
        state.update(status="queued" if queued else "running",
                     message="Waiting for your agent: it takes the request with `python -m recreate wait`" if queued
                     else "Your agent is writing the contract")
        if stop and stop["status"] in ("queued", "taken"):
            state["message"] = "Asked your agent to stop"
    elif request and request["status"] == "failed" and state["status"] != "not_started":
        stopped = request["message"] == "stopped"
        state.update(status="cancelled" if stopped else "failed",
                     message="Stopped by your agent: resume to send it again" if stopped
                     else f"Your agent could not finish it: {_safe_text(request['message'])}")
    elif state["status"] in ("queued", "running"):        # unfinished, and no request for it is in hand
        state.update(status="paused", message="The contract is not finished and your agent has no request for it: "
                                               "resume to send it again")
    return state


class VideoAgentRequest(BaseModel):
    wiki: dict[str, Any] | None = None
    features: list[str] = Field(default_factory=list)


def _analyze_command(name: str, wiki: dict[str, Any] | None, features: list[str]) -> str:
    flags = []
    if wiki and wiki.get("enabled"):
        flags.append("--wiki")
        if str(wiki.get("game_name") or "").strip():
            flags += ["--game-name", _quote(str(wiki["game_name"]).strip())]
    flags += [flag for feature, flag in (("tripo_assets", "--tripo"), ("contract_audit", "--audit")) if feature in features]
    return " ".join([COMMAND, "analyze", name, *flags]) + _file_adds("analyze", name, flags)


# ------------------------------------------------------------------ builds: runs, and the requests for them

def _stamp(value: str) -> datetime | None:
    for text, form in ((value[:16], "%Y%m%dT%H%M%SZ"), (value, "%Y-%m-%dT%H:%M:%SZ")):
        try:
            return datetime.strptime(text, form).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _build_runs(task_id: str) -> list[ProgramBenchRun]:
    """The task's build runs, oldest first (a run's id starts with when it was made)."""
    root = RUN_ROOT / task_id
    runs = []
    for path in sorted(root.glob("*/result.json")) if root.is_dir() else ():
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(result.get("build"), dict):
            runs.append(ProgramBenchRun(path, result))
    return runs


def _progress(task_id: str, run_id: str, target: int) -> dict[str, Any] | None:
    from bench_builder.build_progress import read_build_progress

    try:
        return _safe_tree(read_build_progress(RUN_ROOT, task_id, run_id, target))
    except (OSError, ValueError):
        return None


def _build(task_id: str, *, run: ProgramBenchRun | None, request: dict[str, Any] | None,
           asks: list[dict[str, Any]]) -> dict[str, Any]:
    """One build as the Build page shows it (api.py's _pipeline_summary): ``request`` is the page's request that made
    it, ``asks`` the page's later requests for it (continue, stop)."""
    job_id = request["id"] if request else run.run_id
    mine = [r for r in asks if r.get("job_id") == job_id]
    work = [r for r in [request, *(r for r in mine if r["kind"] == "continue")] if r and r["status"] != "withdrawn"]
    active = next((r for r in reversed(work) if r["status"] in ("queued", "taken")), None)
    stop = next((r for r in reversed(mine) if r["kind"] == "stop" and r["status"] in ("queued", "taken")), None)
    built = (run.result.get("build") if run else None) or {}
    target = int((work[-1]["options"].get("completion_threshold_percent") if work else 0)
                 or built.get("completion_threshold_percent") or 100)
    progress = _progress(task_id, run.run_id, target) if run else None
    complete = bool(progress and progress.get("targetSatisfied") and progress.get("runtimeSatisfied"))
    last = work[-1] if work else None
    if active:
        state = "queued" if active["status"] == "queued" else "running"
        message = ("Waiting for your agent: it takes the request with `python -m recreate wait`" if state == "queued"
                   else "Your agent is preparing the build" if run is None else "Your agent is building")
    elif last and last["status"] == "failed":
        state = "cancelled" if last["message"] == "stopped" else "failed"
        message = "Stopped by your agent" if state == "cancelled" else _safe_text(last["message"])
    elif run is None:
        state, message = "failed", "Your agent finished the request without making a build"
    elif complete:
        state, message = "completed", f"The checked requirements reached {target}%"
    else:
        state = "incomplete"
        done = progress.get("percentage") if progress else None
        message = (f"{done}% of the checked requirements pass; the target is {target}%. " if done is not None
                   else "No requirement has been checked yet. ") + "Continue to send it to your agent again."
    if stop:
        message = "Asked your agent to stop"
    options = built.get("harness_options") or {f: "on" for f in (request or {}).get("options", {}).get("features", [])}
    started = (request or {}).get("created_at") or (run.result.get("timestamps") or {}).get("started_at") or ""
    finished = last.get("finished_at") if last and not active else None
    return {
        "jobId": job_id, "sessionId": "", "taskId": task_id, "status": state, "currentStage": "", "progress": 0.0,
        "message": message, "attempt": 1, "buildId": run.run_id if run else job_id, "displayName": "",
        "buildRound": 1 + sum(1 for r in work[1:] if r["status"] in ("taken", "done", "failed")),
        "requirementProgress": progress, "harnessState": None, "workerActive": None, "goalMode": True,
        "completionThresholdPercent": target, "timeoutSeconds": 1800,
        "autoplayDemo": bool(built.get("autoplay_demo") or (request or {}).get("options", {}).get("autoplay_demo")),
        "parentRunId": "", "mode": "lite", "model": "", "agentBackend": "your agent", "harnessConfiguration": {},
        "harnessOptions": dict(options), "autoContinuedRounds": 0, "runId": run.run_id if run else "",
        "needsReview": None, "cancellationRequested": bool(stop), "startedAt": started,
        "updatedAt": (active or last or {}).get("taken_at") or started, "completedAt": finished, "errors": [],
    }


def _builds(task_id: str) -> list[dict[str, Any]]:
    """The task's builds, newest first: every build run, and every build request no run has answered yet. A build
    request is answered by the first run made after the agent took it."""
    requests = [r for r in inbox.requests() if r["task_id"] == task_id]
    asked = [r for r in requests if r["kind"] == "build" and r["status"] != "withdrawn"]
    runs, made_by = _build_runs(task_id), {}
    free = list(runs)
    for request in asked:
        taken = _stamp(request.get("taken_at") or "")
        if taken is None:
            continue
        run = next((run for run in free if (_stamp(run.run_id) or taken) >= taken - timedelta(seconds=2)), None)
        if run is not None:
            made_by[run.run_id] = request
            free.remove(run)
    asks = [r for r in requests if r["kind"] in ("continue", "stop")]
    items = [_build(task_id, run=run, request=made_by.get(run.run_id), asks=asks) for run in runs]
    answered = {id(r) for r in made_by.values()}
    items += [_build(task_id, run=None, request=r, asks=asks) for r in asked
              if id(r) not in answered and r["status"] in ("queued", "taken", "failed", "done")]
    return sorted(items, key=lambda item: item["startedAt"] or "", reverse=True)


def _find_build(task_id: str, job_id: str) -> dict[str, Any]:
    build = next((item for item in _builds(task_id) if item["jobId"] == job_id), None)
    if build is None:
        raise HTTPException(status_code=404, detail="Build was not found")
    return build


def _build_command(name: str, features: list[str], target: int) -> str:
    flags = [*(["--tripo"] if "tripo_assets" in features else []),
             *(["--reconstruct", "VIEW"] if "reconstruction" in features else []),
             *([] if "render_kit" in features else ["--no-render-kit"]), "--target", str(target)]
    command = " ".join([COMMAND, "build", name, *flags])
    return (command + (" (VIEW: first or third, as the contract's camera is)" if "reconstruction" in features else "")
            + _file_adds("build", name, [flag for flag in flags if flag != "VIEW"]))


class BuildRequest(BaseModel):
    development_draft: str | None = None
    autoplay_demo: bool = False
    features: list[str] = Field(default_factory=list)
    completion_threshold_percent: int = Field(default=100, ge=1, le=100)
    timeout_seconds: int | None = None


class ContinueRequest(BaseModel):
    completion_threshold_percent: int = Field(default=100, ge=1, le=100)
    goal_mode: bool | None = None
    timeout_seconds: int | None = None
    harness_options: dict[str, str] | None = None


# ------------------------------------------------------------------ built games (api.py's runs)

def _run_summary(run: ProgramBenchRun) -> dict[str, Any]:
    stamps = run.result.get("timestamps") if isinstance(run.result.get("timestamps"), dict) else {}
    return {"taskId": run.task_id, "runId": run.run_id, "status": run.status, "agent": run.agent,
            "score": run.overall_score, "displayName": str(run.result.get("display_name") or ""),
            "notice": str(run.result.get("notice") or ""), "startedAt": str(stamps.get("started_at") or ""),
            "finishedAt": str(stamps.get("finished_at") or "")}


def _build_run(task_id: str, run_id: str) -> ProgramBenchRun:
    run = next((run for run in _build_runs(task_id) if run.run_id == run_id), None)
    if run is None:
        raise HTTPException(status_code=404, detail="Run was not found")
    return run


def _artifact_files(run: ProgramBenchRun) -> list[tuple[str, str, Path]]:
    """What a build leaves to read: its record, the builder's checks and notes, and the round's screenshots."""
    candidate = run.run_dir / "candidate"
    found = [("Run record", "text", run.result_path), ("Builder checks", "text", candidate / "builder_checks.json")]
    found += [(path.name, "text", path) for path in sorted(candidate.glob("*.md"))]
    shots = candidate / "verification" / "screenshots"
    found += [(path.name, "image", path) for path in sorted(shots.glob("*.png"))[-24:]] if shots.is_dir() else []
    root = run.run_dir.resolve()
    return [(label, kind, path) for label, kind, path in found
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root)]


def _token(run: ProgramBenchRun, label: str, path: Path) -> str:
    relative = path.resolve().relative_to(run.run_dir.resolve()).as_posix()
    return hashlib.sha256(f"{label}\0{relative}".encode()).hexdigest()[:20]


def _play_state(task: ProgramBenchTask, run: ProgramBenchRun) -> dict[str, Any]:
    """api.py's _candidate_play_state."""
    try:
        session = current_candidate_play_session(task, run)
    except (OSError, ProgramBenchError, ValueError) as exc:
        return {"status": "unavailable", "active": False, "viewerUrl": "", "error": _safe_text(exc)}
    if session is None:
        return {"status": "ready", "active": False, "viewerUrl": "", "error": ""}
    viewer = session.viewer_url if session.active and session.viewer_url.startswith("http://127.0.0.1:") else ""
    return {"status": session.status, "active": session.active, "viewerUrl": viewer, "error": _safe_text(session.error)}


def _run_detail(task: ProgramBenchTask, run: ProgramBenchRun) -> dict[str, Any]:
    """A built game: no evaluation is run here, so it has no scores, tests or trajectories of its own."""
    target = int((run.result.get("build") or {}).get("completion_threshold_percent") or 100)
    progress = _progress(task.task_id, run.run_id, target) or {}
    diagnostics = [_safe_text(item) for item in run.result.get("diagnostics") or []]
    if progress.get("percentage") is not None:
        diagnostics.insert(0, f"Builder's checked requirements: {progress['percentage']}% pass (target {target}%)")
    return {**_run_summary(run), "taskName": task.name, "mode": str(run.result.get("mode") or "lite"),
            "actionable": False, "finalized": run.status not in ("running", "queued"),
            "scores": {"overall": run.overall_score, "tests": 0, "trajectories": 0, "components": {}},
            "tests": [], "trajectories": [], "diagnostics": diagnostics, "play": _play_state(task, run),
            "artifacts": [{"artifactId": _token(run, label, path), "label": label, "kind": kind,
                           "sizeBytes": path.stat().st_size,
                           "url": f"/api/runs/{task.task_id}/{run.run_id}/artifacts/{_token(run, label, path)}"}
                          for label, kind, path in _artifact_files(run)]}


def _task_summary(task: ProgramBenchTask, runs: list[ProgramBenchRun]) -> dict[str, Any]:
    from bench_builder.task_workflow import task_footage

    source = task.manifest.get("source") or {}
    return {"taskId": task.task_id, "name": task.name, "engine": task.engine, "instruction": task.instruction,
            "isValid": not task.validation_errors, "validationErrorCount": len(task.validation_errors),
            "sourceKind": source.get("kind", ""), "sourceOrigin": source.get("origin", ""),
            "footage": task_footage(task.package_dir, source), "currentStep": "", "progressPercent": 0,
            "runCount": len(runs), "latestRun": _run_summary(runs[0]) if runs else None}


# ------------------------------------------------------------------ routes: the workspace

@router.get("/bootstrap")
def bootstrap() -> dict[str, Any]:
    tasks = discover_tasks()
    runs = [run for run in discover_runs() if isinstance(run.result.get("build"), dict)]
    by_task: dict[str, list[ProgramBenchRun]] = {}
    for run in runs:
        by_task.setdefault(run.task_id, []).append(run)
    return {"product": {"name": "RecreateAAA", "mode": "Your agent"},
            "counts": {"tasks": len(tasks), "validTasks": sum(not task.validation_errors for task in tasks),
                       "runs": len(runs), "repositories": 0, "videoProjects": len(discover_video_projects(TASK_ROOT))},
            "tasks": [_task_summary(task, by_task.get(task.task_id, [])) for task in tasks],
            "recentRuns": [_run_summary(run) for run in runs[:12]]}


@router.get("/task-workflows")
@_conflict
def task_workflows() -> dict[str, Any]:
    from bench_builder.task_workflow import catalog

    return catalog()


# ------------------------------------------------------------------ routes: video projects (api.py's)

class VideoProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    engine: str = Field(pattern=r"^webgame$")
    source_url: str = Field(min_length=1, max_length=4_000)
    plugin_id: str = Field(default="", pattern=r"^[a-z0-9_]*$", max_length=80)
    options: dict[str, Any] = Field(default_factory=dict)
    recording_footage: bool = False


class VideoClipRequest(BaseModel):
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)


class VideoReferenceRequest(BaseModel):
    processor_id: str = Field(pattern=r"^[a-z0-9_]+$", max_length=80)
    settings: dict[str, Any]


class VideoBriefRequest(BaseModel):
    brief: str = Field(default="", max_length=200_000)


def _option(spec: Any) -> dict[str, Any]:
    return {"key": str(spec.key), "label": str(spec.label), "widget": str(spec.widget), "default": spec.default,
            "choices": list(spec.choices), "minimum": spec.minimum, "maximum": spec.maximum, "step": spec.step,
            "help": str(spec.help or "")}


@router.get("/video-projects/catalog")
def video_project_catalog() -> dict[str, Any]:
    return {"sources": [{"pluginId": p.descriptor.plugin_id, "displayName": p.descriptor.display_name,
                         "inputKinds": list(p.descriptor.input_kinds), "options": [_option(s) for s in p.descriptor.options]}
                        for p in video_source_plugins()],
            "processors": [{"pluginId": p.descriptor.plugin_id, "displayName": p.descriptor.display_name,
                            "samplingStrategies": list(p.descriptor.sampling_strategies),
                            "options": [_option(s) for s in p.descriptor.options]}
                           for p in video_reference_processors()]}


@router.get("/video-projects")
@_conflict
def video_projects() -> list[dict[str, Any]]:
    return [_video_project_state(project) for project in discover_video_projects(TASK_ROOT)]


@router.post("/video-projects", status_code=status.HTTP_201_CREATED)
@_conflict
def open_video_project(request: VideoProjectRequest) -> dict[str, Any]:
    return _video_project_state(create_video_project(
        task_root=TASK_ROOT, name=request.name, engine=request.engine, source_url=request.source_url,
        plugin_id=request.plugin_id, plugin_options=request.options, recording_footage=request.recording_footage))


@router.post("/video-projects/upload", status_code=status.HTTP_201_CREATED)
async def upload_video_project(request: Request, name: str = Query(min_length=1, max_length=180),
                               engine: str = Query(pattern=r"^webgame$"), filename: str = Query(min_length=1, max_length=255),
                               recording_footage: bool = Query(False)) -> dict[str, Any]:
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > 512 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Gameplay video must be 512 MB or smaller")
    try:
        return _video_project_state(create_video_project(
            task_root=TASK_ROOT, name=name, engine=engine, upload_name=Path(filename).name, upload_bytes=bytes(payload),
            plugin_id="upload_mp4", recording_footage=recording_footage))
    except (OSError, VideoRecreationError, VideoSourcePluginError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=_safe_text(exc)) from exc


@router.delete("/video-projects/{task_id}")
def delete_video_project(task_id: str) -> dict[str, Any]:
    project = _find_video_project(task_id)
    raise HTTPException(status_code=409, detail=_safe_text(
        f"Projects are not deleted from this page. Remove {project.package_dir} and its work/ folder yourself, "
        "or ask your agent to."))


@router.post("/video-projects/{task_id}/clip")
@_one_at_a_time
@_conflict
def select_video_clip(task_id: str, request: VideoClipRequest) -> dict[str, Any]:
    project = _find_video_project(task_id)
    if project.prepared and _builds(task_id):
        raise HTTPException(status_code=409, detail="The source clip is fixed after the first build")
    return _video_project_state(materialize_video_clip(project, start_seconds=request.start_seconds,
                                                       end_seconds=request.end_seconds))


@router.post("/video-projects/{task_id}/prepare")
@_one_at_a_time
@_conflict
def prepare_video_reference(task_id: str, request: VideoReferenceRequest) -> dict[str, Any]:
    project = _find_video_project(task_id)
    if project.prepared and _builds(task_id):
        raise HTTPException(status_code=409, detail="Reference settings are fixed after the first build")
    updated, _, _ = prepare_video_project(project, processor_id=request.processor_id, settings=request.settings)
    return _video_project_state(updated)


@router.put("/video-projects/{task_id}/brief")
@_one_at_a_time
@_conflict
def save_video_brief(task_id: str, request: VideoBriefRequest) -> dict[str, Any]:
    project = _find_video_project(task_id)
    if not project.prepared:
        raise HTTPException(status_code=409, detail="Prepare the reference before editing its brief")
    return _video_project_state(update_gameplay_brief(project, request.brief))


@router.get("/video-projects/{task_id}/source")
def gameplay_video_source(task_id: str) -> FileResponse:
    project = _find_video_project(task_id)
    if not isinstance(project.preview_source, Path):
        raise HTTPException(status_code=404, detail="Local video source is unavailable")
    return FileResponse(_video_file(project, project.preview_source, label="Gameplay video source"), media_type="video/mp4")


@router.get("/video-projects/{task_id}/clip")
def gameplay_video_clip(task_id: str) -> FileResponse:
    project = _find_video_project(task_id)
    if project.clip is None:
        raise HTTPException(status_code=404, detail="Gameplay video clip is unavailable")
    return FileResponse(_video_file(project, project.clip.path, label="Gameplay video clip"), media_type="video/mp4")


@router.get("/video-projects/{task_id}/frames/{frame_name}")
def gameplay_video_frame(task_id: str, frame_name: str) -> FileResponse:
    if not re.fullmatch(r"frame-[A-Za-z0-9._-]+\.png", frame_name):
        raise HTTPException(status_code=404, detail="Reference frame was not found")
    project = _find_video_project(task_id)
    path = project.package_dir / "public" / "reference" / "frames" / frame_name
    return FileResponse(_video_file(project, path, label="Reference frame"), media_type="image/png")


# ------------------------------------------------------------------ routes: the analysis, sent to the agent

@router.get("/video-projects/{task_id}/video-agent")
@_conflict
def video_agent_state(task_id: str) -> dict[str, Any]:
    return _video_agent_state(_find_video_project(task_id))


@router.post("/video-projects/{task_id}/video-agent", status_code=status.HTTP_202_ACCEPTED)
@_one_at_a_time
@_conflict
def send_analysis(task_id: str, request: VideoAgentRequest | None = Body(default=None)) -> dict[str, Any]:
    """Send the analysis to the agent: ``recreate analyze`` with what was chosen here, then ANALYZE.md."""
    project = _find_video_project(task_id)
    if project.clip is None or not project.prepared:
        raise HTTPException(status_code=409, detail="Prepare reference inputs before the analysis")
    request = request or VideoAgentRequest()
    name = _work_name(project)
    inbox.send("analyze", task_id, name=name, command=_analyze_command(name, request.wiki, request.features),
               options={"wiki": request.wiki, "features": request.features})
    return _video_agent_state(project)


@router.delete("/video-projects/{task_id}/video-agent")
@_conflict
def cancel_video_agent(task_id: str) -> dict[str, Any]:
    """Take the request back while it waits; once the agent has it, ask the agent to stop."""
    project = _find_video_project(task_id)
    request = inbox.latest("analyze", task_id)
    if request and not inbox.withdraw(request["id"]) and request["status"] == "taken":
        inbox.send("stop", task_id, name=request["name"], job_id="analysis")
    return _video_agent_state(project)


@router.get("/video-projects/{task_id}/video-agent/documents/{document_name}")
def video_agent_document(task_id: str, document_name: str) -> FileResponse:
    project = _find_video_project(task_id)
    if document_name not in VIDEO_AGENT_DOCUMENT_NAMES:
        raise HTTPException(status_code=404, detail="Video Agent document was not found")
    resolved = (project.package_dir / "video_agent" / "analysis" / document_name).resolve()
    if not resolved.is_relative_to(project.package_dir.resolve()) or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Video Agent document was not found")
    kind = "application/json" if document_name.endswith(".json") else "text/markdown"
    return FileResponse(resolved, media_type=f"{kind}; charset=utf-8")


# ------------------------------------------------------------------ routes: builds, sent to the agent

@router.get("/tasks/{task_id}/agent-builds")
def agent_builds(task_id: str) -> list[dict[str, Any]]:
    return _builds(task_id)


@router.get("/tasks/{task_id}/agent-builds/{job_id}")
def agent_build(task_id: str, job_id: str) -> dict[str, Any]:
    return _find_build(task_id, job_id)


@router.post("/tasks/{task_id}/agent-builds", status_code=status.HTTP_202_ACCEPTED)
@_one_at_a_time
@_conflict
def send_build(task_id: str, request: BuildRequest) -> dict[str, Any]:
    """Send a new build to the agent: ``recreate build`` with what was chosen here, then BUILD.md."""
    project = next((item for item in discover_video_projects(TASK_ROOT) if item.task_id == task_id), None)
    if project is None:
        raise HTTPException(status_code=409, detail="RecreateAAA builds from a video project: start from a video "
                                                    "(its recorded inputs go in work/NAME/recreate.toml)")
    if not _video_agent_record(project)["builderReady"]:
        raise HTTPException(status_code=409, detail="The contract is not handed off yet: finish the analysis first")
    name = _work_name(project)
    options = request.model_dump(exclude_none=True)
    sent = inbox.send("build", task_id, name=name, options=options,
                      command=_build_command(name, request.features, request.completion_threshold_percent))
    return _find_build(task_id, sent["id"])


@router.post("/tasks/{task_id}/agent-builds/{job_id}/continue", status_code=status.HTTP_202_ACCEPTED)
@_one_at_a_time
@_conflict
def continue_agent_build(task_id: str, job_id: str, request: ContinueRequest) -> dict[str, Any]:
    build = _find_build(task_id, job_id)
    if not build["runId"] or build["status"] in ("queued", "running"):
        raise HTTPException(status_code=409, detail="Only a build that has a run and is not in your agent's hands "
                                                    "can be continued")
    name = _work_name(_find_video_project(task_id))
    inbox.send("continue", task_id, name=name, job_id=job_id,
               options={"completion_threshold_percent": request.completion_threshold_percent})
    return _find_build(task_id, job_id)


@router.delete("/tasks/{task_id}/agent-builds/{job_id}")
@_conflict
def cancel_agent_build(task_id: str, job_id: str) -> dict[str, Any]:
    """Take a waiting request back; once the agent has it, ask the agent to stop."""
    _find_build(task_id, job_id)
    mine = [r for r in inbox.requests() if r["task_id"] == task_id and r["kind"] in ("build", "continue")
            and (r["id"] == job_id or r.get("job_id") == job_id) and r["status"] in ("queued", "taken")]
    for request in mine:
        if not inbox.withdraw(request["id"]):
            inbox.send("stop", task_id, name=request["name"], job_id=job_id)
    return _find_build(task_id, job_id)


@router.get("/tasks/{task_id}/agent-builds/{job_id}/activity")
def agent_build_activity(task_id: str, job_id: str) -> dict[str, str]:
    """What the page knows of a build's work: the requests for it and the agent's answers. The agent's own
    conversation is in the agent's session, not here."""
    build = _find_build(task_id, job_id)
    lines = []
    for request in inbox.requests():
        if request["task_id"] == task_id and (request["id"] == job_id or request.get("job_id") == job_id):
            lines.append(f"{request['created_at']}  {request['kind']} sent: {request.get('command') or inbox.instruction(request)}")
            if request.get("taken_at"):
                lines.append(f"{request['taken_at']}  your agent took it")
            if request.get("finished_at"):
                lines.append(f"{request['finished_at']}  {request['status']}{': ' + request['message'] if request['message'] else ''}")
    record = _recreations().get(task_id)
    if build["runId"] and record:
        lines.append(f"Run {build['runId']}: the instructions your agent builds by are in work/{record['name']}/BUILD.md")
    return {"log": _safe_text("\n".join(lines)), "conversation": "", "metrics": ""}


def _progress_service(task_id: str, job_id: str):
    from bench_builder.builder_progress import BuilderProgressService

    build = _find_build(task_id, job_id)
    if not build["runId"]:
        raise HTTPException(status_code=404, detail="Build has no run yet")
    return BuilderProgressService(RUN_ROOT / task_id / build["runId"], build["completionThresholdPercent"])


@router.get("/tasks/{task_id}/agent-builds/{job_id}/progress")
def agent_build_progress(task_id: str, job_id: str) -> dict[str, Any]:
    """experiments.development_progress upstream: the builder's progress snapshots."""
    empty = {"snapshots": [], "current_version": None, "latest_snapshot_id": None, "requirements": [], "references": []}
    try:
        return _safe_tree(_progress_service(task_id, job_id).list_snapshots())
    except HTTPException:
        return empty
    except (OSError, ValueError) as exc:
        return {**empty, "error": _safe_text(exc)}


@router.get("/tasks/{task_id}/agent-builds/{job_id}/progress/media/{media_id}")
def agent_build_progress_media(task_id: str, job_id: str, media_id: str) -> FileResponse:
    try:
        path = _progress_service(task_id, job_id).media(media_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=_safe_text(exc)) from exc
    cache = "no-cache" if media_id.startswith("ref-") else "private, max-age=31536000, immutable"
    return FileResponse(path, headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"})


@router.get("/tasks/{task_id}/agent-builds/{job_id}/progress/{snapshot_id}")
def agent_build_progress_snapshot(task_id: str, job_id: str, snapshot_id: str) -> dict[str, Any]:
    try:
        return _safe_tree(_progress_service(task_id, job_id).snapshot(snapshot_id))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=_safe_text(exc)) from exc


class AgentPromptRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=200_000)


@router.get("/tasks/{task_id}/agent-prompt")
@_conflict
def get_agent_prompt(task_id: str) -> dict[str, str]:
    return {"prompt": agent_prompt_text(_find_task(task_id))}


@router.put("/tasks/{task_id}/agent-prompt")
@_conflict
def put_agent_prompt(task_id: str, request: AgentPromptRequest) -> dict[str, str]:
    task = _find_task(task_id)
    if any(build["status"] in ("queued", "running") for build in _builds(task_id)):
        raise HTTPException(status_code=409, detail="Wait until your agent has no build of this task in hand")
    return {"prompt": agent_prompt_text(save_agent_prompt(task, request.prompt))}


@router.get("/tasks/{task_id}/harness-prompt")
@_conflict
def get_harness_prompt(task_id: str, build_round: int = Query(default=1, ge=1, le=100),
                       goal_mode: bool = Query(default=True), autoplay_demo: bool = Query(default=False),
                       completion_threshold_percent: int = Query(default=100, ge=1, le=100),
                       mode: str = Query(default="lite", pattern=r"^lite$")) -> dict[str, str]:
    """The pipeline's build instructions as ``recreate build`` puts them under BUILD.md."""
    from bench_builder.lite_runtime import inspect_lite_runtime

    return {"prompt": agent_harness_prompt_text(
        _find_task(task_id), mode="lite", build_round=build_round, goal_mode=goal_mode, autoplay_demo=autoplay_demo,
        completion_threshold_percent=completion_threshold_percent,
        node_version=inspect_lite_runtime(ROOT).node_version or "")}


# ------------------------------------------------------------------ routes: development inputs and recordings (api.py's)

class DevelopmentSelectionRequest(BaseModel):
    recording_mode: Literal["video", "session"] = "video"
    instruction: str = Field(default="", max_length=1_000_000)
    recording_ids: list[str] = Field(default_factory=list, max_length=200)


class DevelopmentDraftRequest(BaseModel):
    source: str = "default"
    run_id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    build_options: BuildRequest | None = None


class DevelopmentFramesRequest(BaseModel):
    recording_id: str
    count: int = Field(default=12, ge=1, le=120)


class RecordingTaskRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    instruction: str = ""


@router.get("/tasks/{task_id}/development-drafts")
@_conflict
def development_drafts(task_id: str):
    from bench_builder.development_inputs import named_drafts

    return named_drafts(_find_task(task_id))


@router.get("/tasks/{task_id}/development-inputs/{draft}")
@_conflict
def development_input_state(task_id: str, draft: str):
    from bench_builder.development_inputs import read_state

    return read_state(_find_task(task_id), draft)


@router.put("/tasks/{task_id}/development-inputs/{draft}")
@_conflict
def save_development_inputs(task_id: str, draft: str, payload: DevelopmentSelectionRequest):
    from bench_builder.development_inputs import save as save_inputs

    return save_inputs(_find_task(task_id), draft, payload.instruction, payload.recording_ids, payload.recording_mode)


@router.post("/tasks/{task_id}/development-inputs")
@_conflict
def duplicate_development_inputs(task_id: str, payload: DevelopmentDraftRequest):
    from bench_builder.development_inputs import duplicate

    task = _find_task(task_id)
    revision = None
    if payload.run_id:
        revision = (_build_run(task_id, payload.run_id).result.get("development_inputs") or {}).get("revision")
        if not revision:
            raise ValueError("This run has no frozen development package; start from the task defaults")
    return duplicate(task, source=payload.source, revision=revision, name=payload.name,
                     build_options=payload.build_options.model_dump(exclude_unset=True) if payload.build_options else None)


@router.get("/tasks/{task_id}/development-inputs/{draft}/file")
@_conflict
def development_input_file(task_id: str, draft: str, path: str):
    from bench_builder.development_inputs import resolve_draft_file

    source = resolve_draft_file(_find_task(task_id), draft, path)
    return FileResponse(source, media_type=_text_type(source))


@router.put("/tasks/{task_id}/development-inputs/{draft}/file")
async def upload_development_input(task_id: str, draft: str, path: str, request: Request):
    from bench_builder.development_inputs import write_file

    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > 100 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Files must be at most 100 MiB")
    try:
        return write_file(_find_task(task_id), draft, path, bytes(content))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=_safe_text(exc)) from exc


@router.delete("/tasks/{task_id}/development-inputs/{draft}/file")
@_conflict
def delete_development_input(task_id: str, draft: str, path: str):
    from bench_builder.development_inputs import write_file

    return write_file(_find_task(task_id), draft, path, None)


@router.post("/tasks/{task_id}/development-inputs/{draft}/screenshots")
@_conflict
def extract_development_screenshots(task_id: str, draft: str, payload: DevelopmentFramesRequest):
    from bench_builder.development_inputs import extract_screenshots

    return extract_screenshots(_find_task(task_id), draft, payload.recording_id, payload.count)


@router.post("/tasks/{task_id}/development-inputs/{draft}/assets")
@_conflict
def import_development_assets(task_id: str, draft: str):
    from bench_builder.development_inputs import import_task_assets

    return import_task_assets(_find_task(task_id), draft)


@router.get("/tasks/{task_id}/checkpoints")
@_conflict
def task_checkpoints(task_id: str):
    from bench_builder.checkpoints import read

    return read(_find_task(task_id))


@router.put("/tasks/{task_id}/checkpoints")
@_conflict
def save_task_checkpoints(task_id: str, payload: dict):
    from bench_builder.checkpoints import save as save_checkpoints

    return save_checkpoints(_find_task(task_id), payload)


@router.post("/recording-tasks", status_code=201)
@_conflict
def create_recording_task(payload: RecordingTaskRequest):
    from bench_builder.recording_tasks import create_task

    return _task_summary(create_task(TASK_ROOT, payload.task_id, payload.name, payload.instruction), [])


@router.get("/tasks/{task_id}/recording-library")
@_conflict
def recording_library(task_id: str):
    from bench_builder.recording_tasks import imported_recordings, recording_folder

    task = _find_task(task_id)
    _, warnings = imported_recordings(task)
    return {"folder": str(recording_folder(task)), "warnings": warnings, "recordings": [
        {"sessionId": item.session_id, "label": item.track_id or item.session_id,
         "videoUrl": f"/api/tasks/{task.task_id}/reference-studio/recordings/{item.session_id}/video"}
        for item in discover_reference_recordings(task) if item.playable]}


@router.post("/tasks/{task_id}/recording-library/open-folder")
@_conflict
def open_recording_folder(task_id: str):
    import os
    import subprocess
    import sys

    from bench_builder.recording_tasks import recording_folder

    folder = recording_folder(_find_task(task_id))
    if sys.platform == "win32":
        os.startfile(str(folder))  # noqa: S606 - the user's own folder, from the user's own click
    else:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(folder)], check=True,
                       capture_output=True, timeout=10)
    return {"opened": True}


@router.get("/tasks/{task_id}/reference-studio/recordings/{session_id}/video")
def recording_video(task_id: str, session_id: str, source: str = Query(default="active", pattern=r"^(active|original)$")):
    task = _find_task(task_id)
    recording = next((item for item in discover_reference_recordings(task) if item.session_id == session_id), None)
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording was not found")
    path = recording.video_path if source == "original" else recording.effective_video_path
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Recording video is missing")
    return _video_response(path)


_TEXT = {".md", ".markdown", ".txt", ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".toml", ".log", ".py",
         ".js", ".mjs", ".ts", ".tsx", ".css", ".gd", ".tscn", ".tres", ".cfg", ".ini"}


def _text_type(path: Path) -> str | None:
    """bench_builder/task_package.py's media_type: readable text inline, everything else by its name."""
    suffix = path.suffix.lower()
    return "application/json" if suffix == ".json" else "text/plain; charset=utf-8" if suffix in _TEXT else None


@router.get("/tasks/{task_id}/package")
@_conflict
def task_package_files(task_id: str):
    """bench_builder/task_package.py's list_files: the task package's visible files."""
    import os

    root = _find_task(task_id).package_dir
    files, truncated = [], False
    for directory, folders, names in os.walk(root, followlinks=False):
        here = Path(directory)
        folders[:] = sorted(n for n in folders if not n.startswith(".") and n not in ("__pycache__", "node_modules")
                            and not (here / n).is_symlink())
        for name in sorted(names):
            path = here / name
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            if len(files) >= 20_000:
                truncated = True
                break
            files.append({"path": path.relative_to(root).as_posix(), "bytes": path.stat().st_size})
        if truncated:
            break
    return {"root": str(root), "files": files, "truncated": truncated}


@router.get("/tasks/{task_id}/package/file")
@_conflict
def task_package_file(task_id: str, path: str, playback: bool = False):
    from bench_builder.development_inputs import file_path

    source = file_path(_find_task(task_id).package_dir, path)
    if any(part.startswith(".") for part in Path(path).parts) or not source.is_file():
        raise ValueError("Task package file was not found")
    if playback and source.suffix.lower() in {".mkv", ".mov"}:
        return _video_response(source)
    return FileResponse(source, media_type=_text_type(source))


# ------------------------------------------------------------------ routes: built games

@router.get("/runs")
def runs() -> list[dict[str, Any]]:
    return [_run_summary(run) for run in discover_runs() if isinstance(run.result.get("build"), dict)]


@router.get("/build-history")
def build_history() -> list[dict[str, Any]]:
    return []


@router.get("/runs/{task_id}/{run_id}")
def run_detail(task_id: str, run_id: str) -> dict[str, Any]:
    return _run_detail(_find_task(task_id), _build_run(task_id, run_id))


@router.delete("/runs/{task_id}/{run_id}")
def delete_run(task_id: str, run_id: str) -> dict[str, Any]:
    run = _build_run(task_id, run_id)
    raise HTTPException(status_code=409, detail=_safe_text(
        f"Builds are not deleted from this page. Remove {run.run_dir} yourself, or ask your agent to."))


@router.post("/runs/{task_id}/{run_id}/play")
@_one_at_a_time
@_conflict
def start_run_play(task_id: str, run_id: str) -> dict[str, Any]:
    task, run = _find_task(task_id), _build_run(task_id, run_id)
    start_candidate_play_session(task, run)
    return _run_detail(task, run)


@router.delete("/runs/{task_id}/{run_id}/play")
@_conflict
def stop_run_play(task_id: str, run_id: str) -> dict[str, Any]:
    task, run = _find_task(task_id), _build_run(task_id, run_id)
    stop_candidate_play_session(task, run)
    return _run_detail(task, run)


@router.get("/runs/{task_id}/{run_id}/artifacts/{artifact_id}")
def run_artifact(task_id: str, run_id: str, artifact_id: str) -> FileResponse:
    run = _build_run(task_id, run_id)
    for label, kind, path in _artifact_files(run):
        if _token(run, label, path) == artifact_id:
            media = "image/png" if kind == "image" else _text_type(path) or "text/plain; charset=utf-8"
            return FileResponse(path, media_type=media)
    raise HTTPException(status_code=404, detail="Run artifact was not found")


# ------------------------------------------------------------------ the app

def app() -> FastAPI:
    application = FastAPI(title="RecreateAAA", docs_url=None, redoc_url=None, openapi_url=None)
    application.include_router(router)
    if DIST.is_dir():
        application.mount("/", StaticFiles(directory=DIST, html=True), name="pages")
    return application


def serve(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate serve",
                                     description="the pipeline's pages on this machine, for watching and for sending work to your agent")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    args = parser.parse_args(argv)
    if not (DIST / "index.html").is_file():
        raise SystemExit("the pages are not built: run setup again, or `npm ci && npm run build` in frontend/")
    import uvicorn

    url = f"http://127.0.0.1:{args.port}/"
    print(json.dumps({"url": url, "inbox": str(inbox.INBOX),
                      "next": "python -m recreate wait takes what the page sends"}, indent=1), flush=True)
    if not args.no_open:
        import webbrowser

        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(app(), host="127.0.0.1", port=args.port, log_level="warning")
    return 0
