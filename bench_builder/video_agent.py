from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Mapping, Sequence
import uuid

from bench_builder import reference_frames
from bench_builder.asset_manifest import ASSET_MANIFEST_VERSION
from bench_builder.taxonomy import TAXONOMY_VERSION
from bench_builder.video_agent_inventory import WORKFLOW_MARKER, inventory_status
from bench_builder.video_agent_skill import SKILL_MARKER, snapshot_skill, task_prompt
from bench_builder.wiki_research import normalize_wiki_options, prepare_wiki_research
from bench_builder.workflow_features import normalize_features
from bench_builder.program_bench import ProgramBenchTask, load_task
from bench_builder.video_agent_goal_runner import (
    VideoAgentRunnerConfig,
    VideoAgentRunnerResult,
    run_video_agent_goal_loop,
)
from bench_builder.video_agent_harness_runner import (
    normalize_video_harness_config,
    run_video_agent_harness,
    video_harness_uses_native_goals,
)


VIDEO_AGENT_DOCUMENT_NAMES = (
    "GAMEPLAY.md",
    "MECHANICS.md",
    "ENTITIES.md",
    "WORLD.md",
    "PRESENTATION.md",
    "EVIDENCE.md",
    "game_design.json",
    # Measurements of the source the Builder reads beside the contract (each is optional).
    "space_track.json",
    "motion_track.json",
    "audio_track.json",
    "feel_track.json",
)

_INPUT_MANIFEST_SCHEMA_VERSION = 1
_GAME_DESIGN_SCHEMA_VERSION = 1
_ACCEPTED_VIDEO_SUFFIXES = {".mp4", ".webm", ".mkv", ".mov", ".m4v"}
_OVERVIEW_INTERVAL_SECONDS = 2.0
_OVERVIEW_MAX_FRAMES = 12
_SAFE_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_JOB_SCHEMA_VERSION = 1
_WORKER_LEASE_TTL_SECONDS = 6 * 60 * 60
VIDEO_AGENT_RUN_ROOT = Path(__file__).resolve().parents[1] / "runs" / "video_agent"
_JOB_LOCKS: dict[str, threading.RLock] = {}
_JOB_LOCKS_GUARD = threading.RLock()
_WORKER_PROCESSES: dict[str, subprocess.Popen[Any]] = {}
_WORKER_PROCESSES_LOCK = threading.RLock()


class VideoAgentError(RuntimeError):
    """Raised when a durable Video Agent input package cannot be prepared."""


@dataclass(frozen=True)
class VideoAgentInputPackage:
    package_dir: Path
    input_dir: Path
    overview_dir: Path
    samples_dir: Path
    analysis_dir: Path
    manifest_path: Path
    gameplay_path: Path
    game_design_path: Path
    source_binding: Mapping[str, str]
    input_videos: tuple[Mapping[str, object], ...]


@dataclass(frozen=True)
class VideoAgentJob:
    """Public disk-authoritative projection of one Video Agent execution."""

    job_id: str
    status: str
    goal_status: str | None
    thread_id: str | None
    input_package: Path
    analysis_dir: Path
    codex_home: Path
    source_binding: Mapping[str, str]
    started_at: str
    updated_at: str
    message: str
    errors: tuple[str, ...]
    attempt: int
    worker_pid: int | None
    model: str
    timeout_seconds: int
    run_dir: Path
    harness_config: Mapping[str, Any]
    wiki: Mapping[str, Any] = field(default_factory=lambda: normalize_wiki_options(None))
    # Optional workflow features (bench_builder.workflow_features): contract_audit, tripo_assets.
    features: tuple[str, ...] = ()

    @property
    def prompt_path(self) -> Path:
        return self.run_dir / "prompt.md"

    @property
    def events_path(self) -> Path:
        return self.run_dir / "events.jsonl"

    @property
    def terminal_log_path(self) -> Path:
        return self.run_dir / "terminal.log"

    @property
    def lease_path(self) -> Path:
        return self.run_dir / "worker.lease.json"

    @property
    def cancel_path(self) -> Path:
        return self.run_dir / "cancel.request"


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{uuid.uuid4().hex[:8]}.tmp"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> Path:
    return _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _package_path(package_dir: Path, value: object, *, label: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise VideoAgentError(f"existing {label} path is invalid")
    resolved = (package_dir / value).resolve()
    try:
        resolved.relative_to(package_dir)
    except ValueError as exc:
        raise VideoAgentError(f"existing {label} path escaped its package") from exc
    return resolved


def _load_existing_package(
    package_dir: Path, manifest_path: Path
) -> VideoAgentInputPackage:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise VideoAgentError(
            "existing Video Agent input manifest is unreadable"
        ) from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise VideoAgentError("existing Video Agent input manifest is unsupported")
    source_binding = payload.get("source_binding")
    input_videos = payload.get("input_videos")
    if not isinstance(source_binding, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in source_binding.items()
    ):
        raise VideoAgentError("existing Video Agent source binding is invalid")
    if not isinstance(input_videos, list) or not all(
        isinstance(video, dict) for video in input_videos
    ):
        raise VideoAgentError("existing Video Agent video index is invalid")
    input_dir = _package_path(package_dir, "input", label="input directory")
    overview_dir = _package_path(
        package_dir, payload.get("overview_dir"), label="overview directory"
    )
    samples_dir = _package_path(
        package_dir, payload.get("samples_dir"), label="samples directory"
    )
    analysis_dir = _package_path(
        package_dir, payload.get("analysis_dir"), label="analysis directory"
    )
    return VideoAgentInputPackage(
        package_dir=package_dir,
        input_dir=input_dir,
        overview_dir=overview_dir,
        samples_dir=samples_dir,
        analysis_dir=analysis_dir,
        manifest_path=manifest_path,
        gameplay_path=analysis_dir / "GAMEPLAY.md",
        game_design_path=analysis_dir / "game_design.json",
        source_binding=dict(source_binding),
        input_videos=tuple(dict(video) for video in input_videos),
    )


def _normalize_video(source: Path, destination: Path) -> None:
    temporary = destination.parent / f".{destination.stem}-{uuid.uuid4().hex[:8]}.mp4"
    try:
        if source.suffix.casefold() == ".mp4":
            shutil.copyfile(source, temporary)
        else:
            import imageio_ffmpeg

            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                completed = subprocess.run(
                    (
                        imageio_ffmpeg.get_ffmpeg_exe(),
                        "-nostdin",
                        "-v",
                        "error",
                        "-i",
                        str(source),
                        "-map",
                        "0:v:0",
                        # Keep the sound track when there is one: the source's sound is measured too.
                        "-map",
                        "0:a:0?",
                        "-c:a",
                        "aac",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        "-map_metadata",
                        "-1",
                        "-y",
                        str(temporary),
                    ),
                    capture_output=True,
                    timeout=600,
                    check=False,
                    creationflags=creationflags,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise VideoAgentError("video normalization failed") from exc
            if completed.returncode != 0:
                raise VideoAgentError("video normalization failed")
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise VideoAgentError("video normalization produced no MP4")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _seed_gameplay(input_videos: Sequence[Mapping[str, object]]) -> str:
    evidence: list[str] = []
    for video in input_videos:
        evidence.append(f"- `{video['id']}`: `{video['path']}`")
        for frame in video["overview_frames"]:  # type: ignore[union-attr]
            evidence.append(f"  - `{frame}`")
    return (
        "# Gameplay analysis\n\n"
        "This is the living entry point for the Video Agent's observations. "
        "Revise it continuously as the visual evidence becomes clear.\n\n"
        "## Game overview\n\n"
        "Describe the player-visible game, its objective, and its defining visual state here.\n\n"
        "### Initial overview evidence\n\n"
        + "\n".join(evidence)
        + "\n\n## Core loop\n\n"
        "Describe the repeated player actions, game responses, progression, and terminal states here.\n\n"
        "## Victory and failure conditions\n\n"
        "Always identify the victory condition and the failure condition. For each one, record "
        "its trigger, resulting state or feedback, and whether it is directly observed, inferred, "
        "or not observable in the supplied video. Never attach a timestamp to an inferred event.\n\n"
        "## Generated document index\n\n"
        "- `GAMEPLAY.md` — required overview, core loop, document index, and reading order.\n"
        "- `game_design.json` — canonical object, instance, requirement, and coverage records.\n"
        "- `EVIDENCE.md` — evidence IDs, video timestamps, image paths, and inspection notes; "
        "create during analysis.\n\n"
        "Use these three documents by default. Add optional topic documents only when they "
        "contain necessary material not already covered here, and list them once created.\n\n"
        "## Recommended reading order\n\n"
        "Read `GAMEPLAY.md` first, then `game_design.json`, and use `EVIDENCE.md` to trace "
        "claims once it exists. Read any generated topic documents listed above as needed.\n"
    )


def prepare_video_agent_input(
    source_videos: Sequence[Path],
    package_dir: Path,
    *,
    source_binding: Mapping[str, str],
) -> VideoAgentInputPackage:
    """Create or reopen one durable, source-agnostic MP4 evidence package."""

    raw_package_dir = Path(package_dir)
    if raw_package_dir.is_symlink():
        raise VideoAgentError("Video Agent package directory must not be a symlink")
    package_dir = raw_package_dir.resolve()
    manifest_path = package_dir / "input-manifest.json"
    if manifest_path.is_symlink():
        raise VideoAgentError("Video Agent input manifest must not be a symlink")
    if manifest_path.is_file():
        return _load_existing_package(package_dir, manifest_path)

    sources = tuple(Path(source) for source in source_videos)
    if not sources:
        raise VideoAgentError("at least one source video is required")
    resolved_sources: list[Path] = []
    for source in sources:
        if (
            source.is_symlink()
            or not source.is_file()
            or source.suffix.casefold() not in _ACCEPTED_VIDEO_SUFFIXES
        ):
            raise VideoAgentError(
                "source videos must be regular MP4, WebM, MKV, MOV, or M4V files"
            )
        resolved_sources.append(source.resolve())
    if not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in source_binding.items()
    ):
        raise VideoAgentError("source binding keys and values must be strings")

    input_dir = package_dir / "input"
    overview_dir = package_dir / "overview"
    samples_dir = package_dir / "samples"
    analysis_dir = package_dir / "analysis"
    for directory in (input_dir, overview_dir, samples_dir, analysis_dir):
        if directory.is_symlink():
            raise VideoAgentError(
                "Video Agent package directories must not be symlinks"
            )
        directory.mkdir(parents=True, exist_ok=True)

    input_videos: list[dict[str, object]] = []
    for index, source in enumerate(resolved_sources, start=1):
        video_id = f"video-{index:04d}"
        normalized = input_dir / f"{video_id}.mp4"
        _normalize_video(source, normalized)
        try:
            sequence = reference_frames.export_reference_frame_sequence(
                session_id=video_id,
                video_path=normalized,
                trajectory_path=None,
                metadata_path=None,
                output_dir=overview_dir / video_id,
                interval_seconds=_OVERVIEW_INTERVAL_SECONDS,
                max_frames=_OVERVIEW_MAX_FRAMES,
                width=640,
                height=360,
                overlay_inputs=False,
                trim_start_seconds=0.0,
                trim_end_seconds=0.0,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise VideoAgentError(f"overview generation failed for {video_id}") from exc
        input_videos.append(
            {
                "id": video_id,
                "path": normalized.relative_to(package_dir).as_posix(),
                "duration_seconds": round(sequence.duration_seconds, 6),
                "overview_frames": [
                    (sequence.output_dir / frame.name)
                    .relative_to(package_dir)
                    .as_posix()
                    for frame in sequence.frames
                ],
            }
        )

    gameplay_path = analysis_dir / "GAMEPLAY.md"
    game_design_path = analysis_dir / "game_design.json"
    _atomic_write_text(gameplay_path, _seed_gameplay(input_videos))
    _atomic_write_json(
        game_design_path,
        {
            "schema_version": _GAME_DESIGN_SCHEMA_VERSION,
            "taxonomy_version": TAXONOMY_VERSION,
            "input_videos": [video["id"] for video in input_videos],
            "game_identity": {"status": "awaiting_video_analysis"},
            "core_loop": {"status": "awaiting_video_analysis"},
            "documents": [{"path": "GAMEPLAY.md", "topics": []}],
            "mechanics": [],
            "observable_requirements": [],
            "object_catalog": [],
            "interval_inventory": [],
            "reference_instances": [],
            "coverage_matrix": [],
            "requirement_dependencies": [],
            "reference_checkpoints": [],
            "lifecycle": {
                "victory_conditions": [],
                "failure_conditions": [],
                "restart": {"status": "awaiting_video_analysis"},
            },
            "entities": [],
            "places": [],
            "evidence_path": "overview",
            "video_agent": {"status": "prepared"},
        },
    )
    _atomic_write_json(
        manifest_path,
        {
            "schema_version": _INPUT_MANIFEST_SCHEMA_VERSION,
            "taxonomy_version": TAXONOMY_VERSION,
            "source_binding": dict(source_binding),
            "input_videos": input_videos,
            "analysis_dir": "analysis",
            "overview_dir": "overview",
            "samples_dir": "samples",
        },
    )
    return _load_existing_package(package_dir, manifest_path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_job_id(value: str) -> str:
    identifier = str(value).strip()
    if not _SAFE_JOB_ID.fullmatch(identifier):
        raise VideoAgentError("job_id must be one safe identifier")
    return identifier


def _job_lock(job_id: str) -> threading.RLock:
    with _JOB_LOCKS_GUARD:
        return _JOB_LOCKS.setdefault(job_id, threading.RLock())


def _run_dir(job_id: str, run_root: Path) -> Path:
    root = Path(run_root)
    if root.is_symlink() and not root.is_dir():     # the root itself may be a folder moved to another disk; a job's own folder may not (below)
        raise VideoAgentError("Video Agent run root must not be a symlink")
    return root.resolve() / _safe_job_id(job_id)


def _job_path(job_id: str, run_root: Path) -> Path:
    return _run_dir(job_id, run_root) / "job.json"


def _job_payload(job: VideoAgentJob) -> dict[str, object]:
    return {
        "schema_version": _JOB_SCHEMA_VERSION,
        "job_id": job.job_id,
        "status": job.status,
        "goal_status": job.goal_status,
        "thread_id": job.thread_id,
        "input_package": str(job.input_package),
        "analysis_dir": str(job.analysis_dir),
        "codex_home": str(job.codex_home),
        "source_binding": dict(job.source_binding),
        "started_at": job.started_at,
        "updated_at": job.updated_at,
        "message": job.message,
        "errors": list(job.errors),
        "attempt": job.attempt,
        "worker_pid": job.worker_pid,
        "model": job.model,
        "timeout_seconds": job.timeout_seconds,
        "harness_config": dict(job.harness_config),
        "wiki": dict(job.wiki),
        **({"features": list(job.features)} if job.features else {}),
    }


def _save_video_agent_job(job: VideoAgentJob) -> None:
    _atomic_write_json(job.run_dir / "job.json", _job_payload(job))


def _job_from_payload(
    payload: Mapping[str, object], *, job_id: str, run_root: Path
) -> VideoAgentJob:
    run_dir = _run_dir(job_id, run_root)
    if payload.get("schema_version") != _JOB_SCHEMA_VERSION:
        raise VideoAgentError("Video Agent job schema is unsupported")
    if payload.get("job_id") != job_id:
        raise VideoAgentError("Video Agent job identity is invalid")
    status = str(payload.get("status") or "")
    if status not in {
        "running",
        "completed",
        "failed",
        "blocked",
        "timed_out",
        "cancelled",
    }:
        raise VideoAgentError("Video Agent job status is invalid")
    goal_status_value = payload.get("goal_status")
    goal_status = str(goal_status_value) if goal_status_value is not None else None
    if goal_status not in {None, "complete", "blocked"}:
        raise VideoAgentError("Video Agent goal status is invalid")
    thread_value = payload.get("thread_id")
    thread_id = str(thread_value) if thread_value is not None else None
    source_binding = payload.get("source_binding")
    errors = payload.get("errors")
    if not isinstance(source_binding, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in source_binding.items()
    ):
        raise VideoAgentError("Video Agent source binding is invalid")
    if not isinstance(errors, list) or not all(
        isinstance(value, str) for value in errors
    ):
        raise VideoAgentError("Video Agent errors are invalid")
    try:
        input_package = Path(str(payload["input_package"])).resolve(strict=True)
        analysis_dir = Path(str(payload["analysis_dir"])).resolve(strict=True)
        codex_home = Path(str(payload["codex_home"])).resolve(strict=False)
        attempt = int(payload.get("attempt") or 0)
        worker_value = payload.get("worker_pid")
        worker_pid = int(worker_value) if worker_value is not None else None
        timeout_seconds = int(payload.get("timeout_seconds") or 0)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise VideoAgentError(
            "Video Agent job paths or worker metadata are invalid"
        ) from exc
    if (
        input_package.is_symlink()
        or analysis_dir != input_package / "analysis"
        or not analysis_dir.is_dir()
        or codex_home != run_dir / "codex-home"
        or codex_home.is_symlink()
        or attempt < 0
        or not 1 <= timeout_seconds <= 86_400
    ):
        raise VideoAgentError("Video Agent job binding is invalid")
    try:
        harness_config = normalize_video_harness_config(
            payload.get("harness_config"),
            model=str(payload.get("model") or ""), timeout_seconds=timeout_seconds,
        )
        wiki = normalize_wiki_options(payload.get("wiki"))
        features = normalize_features(payload.get("features"), stage="video_agent")
    except (RuntimeError, TypeError, ValueError) as exc:
        raise VideoAgentError(f"Video Agent harness configuration is invalid: {exc}") from exc
    return VideoAgentJob(
        job_id=job_id,
        status=status,
        goal_status=goal_status,
        thread_id=thread_id,
        input_package=input_package,
        analysis_dir=analysis_dir,
        codex_home=codex_home,
        source_binding=dict(source_binding),
        started_at=str(payload.get("started_at") or ""),
        updated_at=str(payload.get("updated_at") or ""),
        message=str(payload.get("message") or ""),
        errors=tuple(errors),
        attempt=attempt,
        worker_pid=worker_pid,
        model=harness_config["model"] or "",
        timeout_seconds=harness_config["timeout_seconds"],
        run_dir=run_dir,
        harness_config=harness_config,
        wiki=wiki,
        features=features,
    )


def load_video_agent_job(
    job_id: str, *, run_root: Path = VIDEO_AGENT_RUN_ROOT
) -> VideoAgentJob:
    """Load one Video Agent job exclusively from its durable JSON projection."""

    identifier = _safe_job_id(job_id)
    path = _job_path(identifier, run_root)
    if path.is_symlink() or not path.is_file():
        raise VideoAgentError("Video Agent job does not exist")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise VideoAgentError("Video Agent job is unreadable") from exc
    if not isinstance(payload, dict):
        raise VideoAgentError("Video Agent job is malformed")
    return _job_from_payload(payload, job_id=identifier, run_root=run_root)


def _task_relative_path(task: ProgramBenchTask, path: Path, *, label: str) -> str:
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise VideoAgentError(f"Video Agent {label} does not exist") from exc
    package = task.package_dir.resolve()
    if resolved.is_symlink() or not resolved.is_relative_to(package):
        raise VideoAgentError(f"Video Agent {label} must stay inside the task package")
    return resolved.relative_to(package).as_posix()


def _existing_video_agent_documents(
    task: ProgramBenchTask, analysis_dir: Path
) -> list[str]:
    return [
        _task_relative_path(task, analysis_dir / name, label=f"document {name}")
        for name in VIDEO_AGENT_DOCUMENT_NAMES
        if (analysis_dir / name).is_file()
    ]


def bind_video_agent_to_task(
    task: ProgramBenchTask, job: VideoAgentJob
) -> ProgramBenchTask:
    """Persist the public, durable Video Agent handoff in ``benchmark.json``."""

    if not isinstance(task, ProgramBenchTask) or not isinstance(job, VideoAgentJob):
        raise VideoAgentError("Video Agent task binding is invalid")
    input_manifest = job.input_package / "input-manifest.json"
    documents = _existing_video_agent_documents(task, job.analysis_dir)
    manifest = dict(task.manifest)
    inputs = dict(manifest.get("inputs") or {})
    inputs["video_agent_documents"] = documents
    inputs["video_agent_evidence"] = [
        _task_relative_path(task, job.input_package / name, label=f"evidence {name}")
        for name in ("overview", "samples") if (job.input_package / name).is_dir()
    ]
    manifest["inputs"] = inputs
    manifest["requires_video_agent"] = True
    manifest["video_agent"] = {
        "job_id": job.job_id,
        "status": job.status,
        "goal_status": job.goal_status,
        "job_record": str((job.run_dir / "job.json").resolve()),
        "input_manifest": _task_relative_path(
            task, input_manifest, label="input manifest"
        ),
        "analysis_dir": _task_relative_path(
            task, job.analysis_dir, label="analysis directory"
        ),
        "documents": documents,
    }
    if manifest == task.manifest:
        return task
    _atomic_write_text(
        task.manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return load_task(task.package_dir)


def sync_video_agent_task_binding(job: VideoAgentJob) -> None:
    """Publish a completed task-owned handoff without requiring a web client."""

    if job.status != "completed" or job.goal_status != "complete":
        return
    task_id = job.source_binding.get("task_id")
    task_dir = job.input_package.parent
    if not task_id or not (task_dir / "benchmark.json").is_file():
        return  # Standalone analysis packages have no benchmark task to update.
    task = load_task(task_dir)
    if task.task_id != task_id:
        raise VideoAgentError("Video Agent source binding does not match its task")
    bind_video_agent_to_task(task, job)


def require_video_agent_complete(task: ProgramBenchTask) -> VideoAgentJob:
    """Return the bound job only after its persisted goal self-completes."""

    binding = task.manifest.get("video_agent")
    if not isinstance(binding, Mapping):
        raise VideoAgentError("Video Agent binding is missing; analysis must complete first")
    job_id = str(binding.get("job_id") or "")
    job_record_value = str(binding.get("job_record") or "")
    if not job_id or not job_record_value:
        raise VideoAgentError("Video Agent binding is missing; analysis must complete first")
    job_record = Path(job_record_value)
    expected = job_record.parent / "job.json"
    if (
        not job_record.is_absolute()
        or job_record.resolve() != expected.resolve()
        or job_record.parent.name != job_id
    ):
        raise VideoAgentError("Video Agent binding is invalid")
    job = load_video_agent_job(job_id, run_root=job_record.parent.parent)
    expected_manifest = _task_relative_path(
        task, job.input_package / "input-manifest.json", label="input manifest"
    )
    expected_analysis = _task_relative_path(
        task, job.analysis_dir, label="analysis directory"
    )
    if (
        binding.get("input_manifest") != expected_manifest
        or binding.get("analysis_dir") != expected_analysis
    ):
        raise VideoAgentError("Video Agent binding does not match its persisted job")
    if job.status != "completed" or job.goal_status != "complete":
        raise VideoAgentError("Video Agent must complete its goal before Builder starts")
    return job


def _replace_job(job: VideoAgentJob, **changes: object) -> VideoAgentJob:
    values = {name: getattr(job, name) for name in VideoAgentJob.__dataclass_fields__}
    values.update(changes)
    return VideoAgentJob(**values)


def _video_agent_prompt(package: VideoAgentInputPackage, skill_path: Path, timeout_seconds: int,
                        *, native_goals: bool = True, wiki: Mapping[str, Any] | None = None) -> str:
    return task_prompt(package, skill_path, timeout_seconds, native_goals=native_goals, wiki=wiki)


def _host_codex_auth_path() -> Path | None:
    configured = os.environ.get("CODEX_HOME")
    root = Path(configured) if configured else Path.home() / ".codex"
    auth = root.resolve() / "auth.json"
    if auth.is_file() and not auth.is_symlink():
        return auth
    return None


def _new_video_agent_job(
    package: VideoAgentInputPackage,
    *,
    job_id: str,
    run_root: Path,
    model: str,
    timeout_seconds: int,
    harness_config: Mapping[str, Any] | None = None,
    wiki: Mapping[str, Any] | None = None,
    features: Sequence[str] = (),
) -> VideoAgentJob:
    harness_config = normalize_video_harness_config(
        harness_config, model=model, timeout_seconds=timeout_seconds,
    )
    model = harness_config["model"] or ""
    timeout_seconds = harness_config["timeout_seconds"]
    wiki = normalize_wiki_options(wiki)
    prepare_wiki_research(package.package_dir, wiki)
    features = normalize_features(features, stage="video_agent")
    _bind_asset_manifest(package, "tripo_assets" in features)
    _bind_wiki_systems(package, bool(wiki["enabled"]))
    run_dir = _run_dir(job_id, run_root)
    if run_dir.is_symlink():
        raise VideoAgentError("Video Agent job directory must not be a symlink")
    run_dir.mkdir(parents=True, exist_ok=True)
    codex_home = run_dir / "codex-home"
    codex_home.mkdir(parents=True, exist_ok=True)
    started_at = _now()
    job = VideoAgentJob(
        job_id=job_id,
        status="running",
        goal_status=None,
        thread_id=None,
        input_package=package.package_dir.resolve(strict=True),
        analysis_dir=package.analysis_dir.resolve(strict=True),
        codex_home=codex_home.resolve(),
        source_binding=dict(package.source_binding),
        started_at=started_at,
        updated_at=started_at,
        message="Video Agent is starting",
        errors=(),
        attempt=0,
        worker_pid=None,
        model=model,
        timeout_seconds=timeout_seconds,
        run_dir=run_dir,
        harness_config=harness_config,
        wiki=wiki,
        features=features,
    )
    skill_path = snapshot_skill(package.analysis_dir, codex_home, run_dir,
                                native_codex=harness_config["plugin_id"] == "codex_goals")
    _atomic_write_text(job.prompt_path, _video_agent_prompt(
        package, skill_path, timeout_seconds,
        native_goals=video_harness_uses_native_goals(harness_config),
        wiki=wiki,
    ))
    _atomic_write_text(job.events_path, "")
    _atomic_write_text(job.terminal_log_path, "")
    job.cancel_path.unlink(missing_ok=True)
    _save_video_agent_job(job)
    return job


def start_video_agent_job(
    input_package: VideoAgentInputPackage,
    *,
    job_id: str,
    run_root: Path = VIDEO_AGENT_RUN_ROOT,
    model: str = "",
    timeout_seconds: int = 3_600,
    harness_config: Mapping[str, Any] | None = None,
    wiki: Mapping[str, Any] | None = None,
    features: Sequence[str] = (),
) -> VideoAgentJob:
    """Create or reopen one immutable Video Agent binding and ensure it is running."""

    identifier = _safe_job_id(job_id)
    if not isinstance(input_package, VideoAgentInputPackage):
        raise VideoAgentError("input_package must be a prepared Video Agent package")
    with _job_lock(identifier):
        path = _job_path(identifier, run_root)
        if path.is_file():
            job = load_video_agent_job(identifier, run_root=run_root)
            if job.input_package != input_package.package_dir.resolve() or dict(
                job.source_binding
            ) != dict(input_package.source_binding):
                raise VideoAgentError(
                    "Video Agent job is already bound to another input"
                )
            # A blocked goal is reopened like a failed one: asking again means the cause was dealt with
            # (a check was corrected, a tool repaired), and the agent re-reads its status first.
            if job.status in {"cancelled", "failed", "timed_out", "blocked"}:
                job.cancel_path.unlink(missing_ok=True)
                job = _replace_job(
                    job,
                    status="running",
                    goal_status=None,
                    worker_pid=None,
                    updated_at=_now(),
                    message="Video Agent is resuming its persisted goal",
                )
                _save_video_agent_job(job)
        else:
            try:
                selected = normalize_video_harness_config(
                    harness_config, model=model, timeout_seconds=timeout_seconds,
                )
                selected_wiki = normalize_wiki_options(wiki)
                selected_features = normalize_features(features, stage="video_agent")
            except (RuntimeError, TypeError, ValueError) as exc:
                raise VideoAgentError(str(exc)) from exc
            job = _new_video_agent_job(
                input_package,
                job_id=identifier,
                run_root=run_root,
                model=selected["model"] or "",
                timeout_seconds=selected["timeout_seconds"],
                harness_config=selected,
                wiki=selected_wiki,
                features=selected_features,
            )
    if job.status == "running":
        _launch_video_agent_worker(identifier, Path(run_root).resolve())
        return load_video_agent_job(identifier, run_root=run_root)
    sync_video_agent_task_binding(job)
    return job


def _append_line(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise VideoAgentError("Video Agent log must not be a symlink")
    with path.open("a", encoding="utf-8", newline="\n") as output:
        output.write(text.rstrip("\r\n") + "\n")
        output.flush()
        os.fsync(output.fileno())


def _bind_thread(job_id: str, run_root: Path, thread_id: str) -> None:
    with _job_lock(job_id):
        job = load_video_agent_job(job_id, run_root=run_root)
        if job.thread_id is not None and job.thread_id != thread_id:
            # The harness plugin replaces the conversation when its context passes the budget and counts it
            # in session-generation.json; the runner has already refused any change it cannot explain.
            from bench_builder.video_agent_harness_runner import _session_generation

            if _session_generation(Path(job.run_dir) / "harness" / "session-generation.json") < 1:
                raise VideoAgentError("Video Agent job cannot replace its persisted thread")
        if job.thread_id == thread_id:
            return
        _save_video_agent_job(
            _replace_job(
                job,
                thread_id=thread_id,
                updated_at=_now(),
                message="Video Agent session is bound",
            )
        )


def _process_alive(pid: int) -> bool:
    if pid < 1:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_worker_lease(job_id: str, run_root: Path) -> dict[str, object] | None:
    path = _run_dir(job_id, run_root) / "worker.lease.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        acquired = datetime.fromisoformat(
            str(payload["acquired_at"]).replace("Z", "+00:00")
        )
        pid = int(payload["pid"])
        token = str(payload["token"])
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if acquired.tzinfo is None or not _SAFE_JOB_ID.fullmatch(token):
        return None
    return {"pid": pid, "token": token, "acquired_at": acquired.isoformat()}


def _lease_is_live(lease: Mapping[str, object]) -> bool:
    try:
        acquired = datetime.fromisoformat(str(lease["acquired_at"]))
        age = (
            datetime.now(timezone.utc) - acquired.astimezone(timezone.utc)
        ).total_seconds()
        return age <= _WORKER_LEASE_TTL_SECONDS and _process_alive(int(lease["pid"]))
    except (KeyError, TypeError, ValueError):
        return False


def _acquire_worker_lease(job_id: str, run_root: Path) -> str | None:
    with _job_lock(job_id):
        existing = _read_worker_lease(job_id, run_root)
        if existing is not None and _lease_is_live(existing):
            return None
        token = uuid.uuid4().hex
        _atomic_write_json(
            _run_dir(job_id, run_root) / "worker.lease.json",
            {
                "schema_version": 1,
                "job_id": job_id,
                "pid": os.getpid(),
                "token": token,
                "acquired_at": _now(),
            },
        )
        return token


def _release_worker_lease(job_id: str, run_root: Path, token: str) -> None:
    with _job_lock(job_id):
        existing = _read_worker_lease(job_id, run_root)
        if existing is not None and existing.get("token") == token:
            (_run_dir(job_id, run_root) / "worker.lease.json").unlink(missing_ok=True)


def _video_agent_worker_main(job_id: str, run_root: Path) -> bool:
    """Run a lease-owned worker. A BaseException simulates abrupt process loss."""

    identifier = _safe_job_id(job_id)
    root = Path(run_root).resolve()
    token = _acquire_worker_lease(identifier, root)
    if token is None:
        return False
    try:
        with _job_lock(identifier):
            job = load_video_agent_job(identifier, run_root=root)
            if job.status != "running":
                return True
            job = _replace_job(
                job,
                attempt=job.attempt + 1,
                worker_pid=os.getpid(),
                updated_at=_now(),
                message="Video Agent is analyzing",
            )
            _save_video_agent_job(job)

        config = VideoAgentRunnerConfig(
            analysis_dir=job.analysis_dir,
            input_dir=job.input_package / "input",
            overview_dir=job.input_package / "overview",
            samples_dir=job.input_package / "samples",
            codex_home=job.codex_home,
            auth_path=_host_codex_auth_path(),
            model=job.model,
            timeout_seconds=job.timeout_seconds,
            started_at=job.started_at,
            wiki_enabled=bool(job.wiki.get("enabled")),
        )

        def on_event(event: Mapping[str, Any]) -> None:
            _append_line(job.events_path, json.dumps(event, ensure_ascii=False))
            if event.get("type") == "thread.started":
                thread_id = str(event.get("thread_id") or "")
                _bind_thread(identifier, root, thread_id)

        try:
            prompt = job.prompt_path.read_text(encoding="utf-8")
            runner = run_video_agent_goal_loop
            runner_options: dict[str, Any] = {}
            if job.harness_config["plugin_id"] != "codex_goals":
                runner = run_video_agent_harness
                runner_options = {"harness_config": job.harness_config,
                                  "run_dir": job.run_dir, "job_id": job.job_id}
            result = runner(
                config,
                prompt,
                thread_id=job.thread_id,
                event_callback=on_event,
                terminal_log_callback=lambda line: _append_line(
                    job.terminal_log_path, line
                ),
                thread_bound_callback=lambda thread_id: _bind_thread(
                    identifier, root, thread_id
                ),
                cancellation_requested=lambda: job.cancel_path.is_file(),
                completion_check=(
                    lambda: inventory_status(config.samples_dir, config.analysis_dir)["pending"]
                ) if any(marker in prompt
                         for marker in (WORKFLOW_MARKER, SKILL_MARKER)) else None,
                **runner_options,
            )
        except Exception as exc:
            result = VideoAgentRunnerResult(
                "failed", None, job.thread_id, 0, 1, False, str(exc)
            )
            _append_line(job.terminal_log_path, str(exc))
        if result.status == "completed" and result.goal_status == "complete" and "contract_audit" in job.features:
            _audit_contract(job, identifier, root)

        with _job_lock(identifier):
            current = load_video_agent_job(identifier, run_root=root)
            if current.status != "running":
                return True
            completed = (
                result.status == "completed" and result.goal_status == "complete"
            )
            status = (
                "completed"
                if completed
                else (
                    result.status
                    if result.status in {"blocked", "failed", "timed_out", "cancelled"}
                    else "failed"
                )
            )
            goal_status = (
                "complete"
                if completed
                else ("blocked" if result.goal_status == "blocked" else None)
            )
            errors = current.errors
            if status != "completed" and result.message:
                errors = (*errors, result.message)
            finished = _replace_job(
                current,
                status=status,
                goal_status=goal_status,
                thread_id=current.thread_id or result.thread_id,
                updated_at=_now(),
                message=result.message or f"Video Agent {status}",
                errors=errors,
                worker_pid=None,
            )
            _save_video_agent_job(finished)
        sync_video_agent_task_binding(finished)
        _record_metrics(finished)  # after the Builder handoff, which it must never delay
        return True
    finally:
        _release_worker_lease(identifier, root, token)


def _record_metrics(job: VideoAgentJob) -> None:
    """Write the job's tokens, turns and time to ``metrics.json``; metrics never fail a job."""
    from bench_builder.metrics import write_video_agent_metrics
    from bench_builder.metrics.core import safely

    if safely(write_video_agent_metrics, job.run_dir) is None:
        safely(_append_line, job.terminal_log_path, "Video Agent metrics were not recorded (see the worker log)")


def _bind_asset_manifest(package: VideoAgentInputPackage, enabled: bool) -> None:
    """Pin the asset manifest for a job with the tripo_assets feature, and unpin it otherwise."""
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    if ("asset_manifest_version" in manifest) == enabled:
        return
    if enabled:
        manifest["asset_manifest_version"] = ASSET_MANIFEST_VERSION
    else:
        manifest.pop("asset_manifest_version")
    _atomic_write_json(package.manifest_path, manifest)


def _bind_wiki_systems(package: VideoAgentInputPackage, enabled: bool) -> None:
    """Pin the Wiki systems table for a new job with Wiki research: its analysis then owes the table
    and the maps item (``bench_builder.wiki_systems``). Analyses made before the pin stay valid."""
    from bench_builder import wiki_systems

    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    if not enabled or manifest.get(wiki_systems.PIN) == wiki_systems.VERSION:
        return
    manifest[wiki_systems.PIN] = wiki_systems.VERSION
    _atomic_write_json(package.manifest_path, manifest)


def _audit_contract(job: VideoAgentJob, job_id: str, run_root: Path) -> None:
    """Audit the finished contract before Builder can use it; a failed audit never blocks the handoff."""
    from bench_builder.contract_audit import ContractAuditCancelled, audit_video_agent_job, summary_line

    def progress(message: str) -> None:
        with _job_lock(job_id):
            current = load_video_agent_job(job_id, run_root=run_root)
            if current.status == "running":
                _save_video_agent_job(_replace_job(current, message=message, updated_at=_now()))

    try:
        audit = audit_video_agent_job(job, progress=progress, cancelled=job.cancel_path.is_file)
    except ContractAuditCancelled:
        return
    except Exception as exc:  # noqa: BLE001 - the contract stays as the Video Agent wrote it
        _append_line(job.terminal_log_path, f"Contract audit failed: {type(exc).__name__}: {exc}")
        return
    if audit is not None:
        _append_line(job.terminal_log_path, summary_line(audit))


def _worker_command(job_id: str, run_root: Path) -> tuple[str, ...]:
    return (
        sys.executable,
        "-m",
        "bench_builder.video_agent",
        "_worker",
        "--job-id",
        job_id,
        "--run-root",
        str(run_root),
    )


def _launch_video_agent_worker(job_id: str, run_root: Path) -> None:
    identifier = _safe_job_id(job_id)
    root = Path(run_root).resolve()
    lease = _read_worker_lease(identifier, root)
    if lease is not None and _lease_is_live(lease):
        return
    with _WORKER_PROCESSES_LOCK:
        existing = _WORKER_PROCESSES.get(identifier)
        if existing is not None and existing.poll() is None:
            return
        terminal_path = _run_dir(identifier, root) / "terminal.log"
        terminal_path.parent.mkdir(parents=True, exist_ok=True)
        output = terminal_path.open("ab")
        try:
            kwargs: dict[str, object] = {
                "cwd": str(Path(__file__).resolve().parents[1]),
                "stdin": subprocess.DEVNULL,
                "stdout": output,
                "stderr": subprocess.STDOUT,
                "close_fds": True,
            }
            if os.name == "nt":
                kwargs["creationflags"] = (
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.DETACHED_PROCESS
                    | subprocess.CREATE_NO_WINDOW
                )
            else:
                kwargs["start_new_session"] = True
            _WORKER_PROCESSES[identifier] = subprocess.Popen(
                _worker_command(identifier, root), **kwargs
            )
        finally:
            output.close()


def poll_video_agent_job(
    job_id: str, *, run_root: Path = VIDEO_AGENT_RUN_ROOT
) -> VideoAgentJob:
    """Read current state and relaunch a missing or stale running worker."""

    identifier = _safe_job_id(job_id)
    job = load_video_agent_job(identifier, run_root=run_root)
    if job.status != "running":
        sync_video_agent_task_binding(job)
        return job
    lease = _read_worker_lease(identifier, Path(run_root).resolve())
    if lease is None or not _lease_is_live(lease):
        _launch_video_agent_worker(identifier, Path(run_root).resolve())
        return load_video_agent_job(identifier, run_root=run_root)
    return job


def cancel_video_agent_job(
    job_id: str, *, run_root: Path = VIDEO_AGENT_RUN_ROOT
) -> VideoAgentJob:
    """Request infrastructure cancellation without claiming semantic completion."""

    identifier = _safe_job_id(job_id)
    with _job_lock(identifier):
        job = load_video_agent_job(identifier, run_root=run_root)
        if job.status != "running":
            return job
        _atomic_write_text(job.cancel_path, "cancel requested\n")
        job = _replace_job(
            job,
            status="cancelled",
            goal_status=None,
            updated_at=_now(),
            message="Video Agent cancellation requested",
        )
        _save_video_agent_job(job)
        return job


def _cli_main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    worker = subparsers.add_parser("_worker")
    worker.add_argument("--job-id", required=True)
    worker.add_argument("--run-root", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "_worker":
        if not args.run_root.is_absolute():
            raise VideoAgentError("Video Agent worker run root must be absolute")
        _video_agent_worker_main(args.job_id, args.run_root)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_main())
