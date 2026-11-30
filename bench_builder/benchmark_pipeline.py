"""Durable orchestration for isolated Agent builds.

Each job runs the reproduction stage in a detached worker and keeps its
session, logs and conversation for continuation. A completed stage is
revalidated before it is skipped, so a worker interrupted by a process restart
resumes from the first artifact that is absent or no longer valid.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Iterator, Mapping, Sequence
import uuid

from bench_builder.harness_plugins.models import is_harness_model_id
from bench_builder.program_bench import (
    PROJECT_ROOT,
    RUN_ROOT,
    TASK_ROOT,
    ProgramBenchError,
    ProgramBenchRun,
)


PIPELINE_ROOT = RUN_ROOT / "benchmark_pipeline"
EXPORT_ROOT = RUN_ROOT / "exports"
PIPELINE_SCHEMA_VERSION = 1
BENCHMARK_PIPELINE_API_VERSION = 10

# Builds run only the isolated Agent reproduction stage; task authoring and
# GameGym evaluation run outside this pipeline.
AGENT_BUILD_STAGES = ("reproduction",)
PIPELINE_STAGES = AGENT_BUILD_STAGES
_STAGE = "reproduction"

_STAGE_LABELS = {
    "reproduction": "Build game with isolated Agent",
}
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_WINDOWS_ABSOLUTE_PATH = re.compile(
    r"(?i)(?:[A-Z]:\\|\\\\)[^\r\n\t\"'<>|]*"
)
_UNIX_ABSOLUTE_PATH = re.compile(r"(?<![:A-Za-z0-9])/(?:[^\s/]+/)+[^\s]*")
_HIDDEN_NAMES = re.compile(
    r"(?i)(?:task_gt|reference_builds|evaluator|tracks)(?:[/\\][^\s]*)?"
)
_DEFAULT_AGENT_BACKEND = "acpx"

_WORKER_PROCESSES: dict[str, subprocess.Popen[Any]] = {}
_WORKERS_LOCK = threading.RLock()
_LEDGER_LOCKS: dict[str, threading.RLock] = {}
_WORKER_LEASE_NAME = "worker.lease.json"
_LEDGER_TRANSACTION_NAME = "job.lock"
_LEDGER_LOCK_TIMEOUT_SECONDS = 30.0
_WORKER_LEASE_TTL_SECONDS = 6 * 60 * 60
# A worker takes its lease a moment after the job is saved as running.
_WORKER_START_GRACE_SECONDS = 60
_WORKER_EXITED_MESSAGE = "Build worker exited before the round finished; the work so far is kept (continue or retry)"
_WORKER_LOG_NAME = "worker.log"
_SESSION_DIR_NAME = "sessions"
_SESSION_MANIFEST_NAME = "session.json"
_SESSION_LOG_NAME = "session.log"
_SESSION_EVENTS_NAME = "events.jsonl"
_SESSION_STAGE_DIR_NAME = "stages"
_SESSION_TEXT_SUFFIXES = frozenset(
    {".json", ".jsonl", ".log", ".txt", ".out", ".err"}
)


class BenchmarkPipelineError(ProgramBenchError):
    """A safe, actionable pipeline orchestration error."""


class _Cancelled(BenchmarkPipelineError):
    pass


class PipelineNeedsReview(BenchmarkPipelineError):
    """A fail-closed policy boundary that requires curator intervention."""

    def __init__(self, kind: str, message: str) -> None:
        if kind not in {"license", "curation", "calibration", "sandbox"}:
            raise ValueError("unsupported pipeline review kind")
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class StageResult:
    """Private result returned by one pipeline stage driver."""

    artifact_identity: str
    message: str = ""
    artifacts: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class PipelineContext:
    """Inputs available to stage drivers; never returned to the frontend."""

    job_id: str
    task_id: str
    mode: str
    model: str
    task_root: Path
    run_root: Path
    export_root: Path
    pipeline_root: Path
    record: Mapping[str, Any]
    job: Mapping[str, Any]
    agent_backend: str = _DEFAULT_AGENT_BACKEND
    harness_options: Mapping[str, str] = field(default_factory=dict)

    @property
    def task_path(self) -> Path:
        return self.task_root / self.task_id

    def cancelled(self) -> bool:
        return _cancel_requested(self.job_id, self.pipeline_root)

    def stage_artifacts(self, stage: str) -> Mapping[str, Any]:
        value = (self.job.get("stages") or {}).get(stage, {})
        artifacts = value.get("private_artifacts") if isinstance(value, Mapping) else None
        return dict(artifacts) if isinstance(artifacts, Mapping) else {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_id(value: str, label: str) -> str:
    normalized = str(value).strip()
    if not _SAFE_ID.fullmatch(normalized):
        raise ValueError(f"{label} must be one safe identifier")
    return normalized


def agent_build_job_id(task_id: str, build_id: str | None = None) -> str:
    """Return a durable job identifier for one independent Agent build project.

    Omitting ``build_id`` retains the historical identifier so existing builds
    remain discoverable after upgrading to multi-project builds.
    """

    identifier = _safe_id(task_id, "task_id")
    if build_id is None:
        return f"{identifier}-agent-build"
    project_id = _safe_id(build_id, "build_id")
    project_component = (
        project_id
        if len(project_id) <= 48
        else hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
    )
    suffix = f"-agent-build-{project_component}"
    if len(identifier) + len(suffix) <= 128:
        return f"{identifier}{suffix}"
    task_digest = hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:10]
    prefix_length = 128 - len(suffix) - len(task_digest) - 1
    return f"{identifier[:prefix_length]}-{task_digest}{suffix}"


def _new_agent_build_id() -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"b{timestamp}-{uuid.uuid4().hex[:8]}"


def _job_stage_names(job: Mapping[str, Any]) -> tuple[str, ...]:
    raw = job.get("stage_scope")
    if raw is not None and (
        not isinstance(raw, (list, tuple)) or tuple(str(stage) for stage in raw) != PIPELINE_STAGES
    ):
        raise BenchmarkPipelineError("benchmark pipeline stage scope is invalid")
    return PIPELINE_STAGES


def _completion_message(job: Mapping[str, Any]) -> str:
    build_round = max(1, int(job.get("build_round") or 1))
    if job.get("goal_mode"):
        return f"Goal-mode Agent build round {build_round} is ready"
    return f"Agent build round {build_round} is ready"


def _job_dir(job_id: str, root: Path) -> Path:
    return root.resolve() / _safe_id(job_id, "job_id")


def _job_path(job_id: str, root: Path) -> Path:
    return _job_dir(job_id, root) / "job.json"


def _new_session_id() -> str:
    return f"s{uuid.uuid4().hex[:16]}"


def _session_dir(job_id: str, session_id: str, root: Path) -> Path:
    job_dir = _job_dir(job_id, root)
    sessions = job_dir / _SESSION_DIR_NAME
    path = sessions / _safe_id(session_id, "session_id")
    if job_dir.is_symlink() or sessions.is_symlink() or path.is_symlink():
        raise BenchmarkPipelineError(
            "benchmark pipeline session is not a regular local directory"
        )
    return path


def _current_session_dir(job: Mapping[str, Any], root: Path) -> Path | None:
    session_id = str(job.get("session_id") or "").strip()
    if not session_id:
        return None
    return _session_dir(str(job["job_id"]), session_id, root)


def _session_stage_dir(job: Mapping[str, Any], root: Path, stage: str) -> Path:
    stages = _job_stage_names(job)
    if stage not in stages:
        raise ValueError("unknown benchmark pipeline stage")
    session = _current_session_dir(job, root)
    if session is None:
        raise BenchmarkPipelineError("benchmark pipeline session does not exist")
    index = stages.index(stage) + 1
    return session / _SESSION_STAGE_DIR_NAME / f"{index:02d}-{stage}"


def _cancel_path(job_id: str, root: Path) -> Path:
    return _job_dir(job_id, root) / "cancel.request"


def _lease_path(job_id: str, root: Path) -> Path:
    return _job_dir(job_id, root) / _WORKER_LEASE_NAME


def _ledger_lock(job_id: str) -> threading.RLock:
    with _WORKERS_LOCK:
        return _LEDGER_LOCKS.setdefault(job_id, threading.RLock())


@contextmanager
def _job_transaction(job_id: str, root: Path) -> Iterator[None]:
    """Serialize ledger read/modify/write transactions across processes."""

    with _ledger_lock(job_id):
        directory = _job_dir(job_id, root)
        if directory.is_symlink():
            raise BenchmarkPipelineError(
                "benchmark pipeline ledger is not a regular local record"
            )
        directory.mkdir(parents=True, exist_ok=True)
        lock_path = directory / _LEDGER_TRANSACTION_NAME
        if lock_path.is_symlink():
            raise BenchmarkPipelineError(
                "benchmark pipeline ledger lock is not a regular local record"
            )
        with lock_path.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            deadline = time.monotonic() + _LEDGER_LOCK_TIMEOUT_SECONDS
            locked = False
            while not locked:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise BenchmarkPipelineError(
                            "benchmark pipeline ledger transaction timed out"
                        ) from exc
                    time.sleep(0.01)
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{uuid.uuid4().hex[:8]}.tmp"
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        temporary.write_text(encoded, encoding="utf-8")
        last_error: OSError | None = None
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                return
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.02 * (attempt + 1))
        if last_error is not None:
            raise last_error
    finally:
        temporary.unlink(missing_ok=True)


def _write_session_manifest(job: Mapping[str, Any], root: Path) -> None:
    session = _current_session_dir(job, root)
    if session is None:
        return
    session.mkdir(parents=True, exist_ok=True)
    stages: dict[str, dict[str, Any]] = {}
    for stage in _job_stage_names(job):
        record = (job.get("stages") or {}).get(stage, {})
        stages[stage] = {
            "status": str(record.get("status") or "pending"),
            "message": str(record.get("message") or _STAGE_LABELS[stage]),
            "started_at": record.get("started_at"),
            "completed_at": record.get("completed_at"),
            "artifact_identity": str(record.get("artifact_identity") or ""),
        }
    payload = {
        "schema_version": 1,
        "pipeline_api_version": int(job.get("pipeline_api_version") or 0),
        "session_id": str(job["session_id"]),
        "job_id": str(job["job_id"]),
        "task_id": str(job["task_id"]),
        "attempt": int(job.get("attempt") or 1),
        "build_id": str(job.get("build_id") or "legacy"),
        "build_round": max(1, int(job.get("build_round") or 1)),
        "goal_mode": bool(job.get("goal_mode")),
        "completion_threshold_percent": int(job.get("completion_threshold_percent", 100)),
        "timeout_seconds": int(job.get("timeout_seconds") or (job.get("harness_config") or {}).get("timeout_seconds") or 1800),
        "autoplay_demo": bool(job.get("autoplay_demo")),
        "parent_run_id": str(job.get("parent_run_id") or ""),
        "mode": str(job.get("mode") or "lite"),
        "model": str(job.get("model") or ""),
        "agent_backend": str(job.get("agent_backend") or _DEFAULT_AGENT_BACKEND),
        "harness_options": dict(job.get("harness_options") or {}),
        "harness_config": dict(job.get("harness_config") or {}),
        "workflow_kind": str(job.get("workflow_kind") or "benchmark"),
        "stage_scope": list(_job_stage_names(job)),
        "status": str(job.get("status") or "failed"),
        "current_stage": str(job.get("current_stage") or ""),
        "progress": max(0.0, min(1.0, float(job.get("progress") or 0.0))),
        "message": str(job.get("message") or ""),
        "run_id": str(job.get("run_id") or ""),
        "started_at": job.get("session_started_at") or job.get("started_at"),
        "updated_at": job.get("updated_at"),
        "completed_at": job.get("completed_at"),
        "stages": stages,
    }
    _write_json_atomic(session / _SESSION_MANIFEST_NAME, payload)


def _session_message(job: Mapping[str, Any], value: Any) -> str:
    private = job.get("private") if isinstance(job.get("private"), Mapping) else {}
    roots = tuple(
        Path(str(private[name])).resolve()
        for name in ("task_root", "run_root", "export_root")
        if private.get(name)
    )
    return _public_message(value, roots=roots)


def _append_session_event(
    job: Mapping[str, Any],
    root: Path,
    event: str,
    *,
    stage: str = "",
    message: Any = "",
) -> None:
    session = _current_session_dir(job, root)
    if session is None:
        return
    session.mkdir(parents=True, exist_ok=True)
    safe_message = _session_message(job, message)
    payload = {
        "at": _now(),
        "event": str(event),
        "stage": str(stage),
        "status": str(job.get("status") or ""),
        "message": safe_message,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    with (session / _SESSION_EVENTS_NAME).open("a", encoding="utf-8") as stream:
        stream.write(encoded + "\n")
    line = (
        f"{payload['at']} [{str(event).upper()}]"
        f"{' ' + stage if stage else ''} - {safe_message}\n"
    )
    with (session / _SESSION_LOG_NAME).open("a", encoding="utf-8") as stream:
        stream.write(line)
    if stage in PIPELINE_STAGES:
        stage_dir = _session_stage_dir(job, root, stage)
        stage_dir.mkdir(parents=True, exist_ok=True)
        with (stage_dir / "stage.log").open("a", encoding="utf-8") as stream:
            stream.write(line)


def _is_within(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


def _copy_session_file(
    source: Path,
    destination: Path,
    *,
    allowed_roots: tuple[Path, ...],
) -> None:
    try:
        resolved = source.resolve(strict=True)
    except (OSError, RuntimeError):
        return
    if (
        source.is_symlink()
        or not resolved.is_file()
        or not _is_within(resolved, allowed_roots)
    ):
        return
    if destination.is_symlink():
        raise BenchmarkPipelineError(
            "benchmark pipeline session log target is not a regular local file"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(resolved, destination)
    except FileNotFoundError:
        return


def _copy_session_tree(
    source: Path,
    destination: Path,
    *,
    allowed_roots: tuple[Path, ...],
    excluded_dir_names: frozenset[str] = frozenset(),
) -> None:
    try:
        resolved = source.resolve(strict=True)
    except (OSError, RuntimeError):
        return
    if source.is_symlink() or not resolved.is_dir() or not _is_within(resolved, allowed_roots):
        return
    for child in sorted(resolved.rglob("*")):
        relative = child.relative_to(resolved)
        if any(part in excluded_dir_names for part in relative.parts[:-1]):
            continue
        if child.is_symlink() or not child.is_file():
            continue
        if child.suffix.casefold() not in _SESSION_TEXT_SUFFIXES:
            continue
        _copy_session_file(
            child,
            destination / relative,
            allowed_roots=allowed_roots,
        )


def _snapshot_session_stage(job: Mapping[str, Any], root: Path, stage: str) -> None:
    session = _current_session_dir(job, root)
    if session is None:
        return
    context = _context(job, root)
    stage_record = (job.get("stages") or {}).get(stage, {})
    artifacts = (
        dict(stage_record.get("private_artifacts") or {})
        if isinstance(stage_record, Mapping)
        else {}
    )
    stage_dir = _session_stage_dir(job, root, stage)
    stage_dir.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(
        stage_dir / "stage.json",
        {
            "stage": stage,
            "status": str(stage_record.get("status") or "pending"),
            "message": str(stage_record.get("message") or _STAGE_LABELS[stage]),
            "started_at": stage_record.get("started_at"),
            "completed_at": stage_record.get("completed_at"),
            "artifact_identity": str(stage_record.get("artifact_identity") or ""),
            "artifacts": artifacts,
        },
    )
    allowed_roots = (
        context.task_root.resolve(),
        context.run_root.resolve(),
        context.export_root.resolve(),
    )

    if stage == "reproduction":
        result_path = Path(str(artifacts.get("result_path") or ""))
        if not result_path.is_absolute():
            result_path = context.run_root / result_path
        _copy_session_file(
            result_path,
            stage_dir / "agent-build" / "result.json",
            allowed_roots=allowed_roots,
        )
        _copy_session_tree(
            result_path.parent / "agent",
            stage_dir / "agent-build",
            allowed_roots=allowed_roots,
            excluded_dir_names=frozenset({"public"}),
        )


def _backfill_session(job: Mapping[str, Any], root: Path) -> None:
    """Copy retained logs/evidence when a new session reuses earlier stages."""

    session = _current_session_dir(job, root)
    if session is None:
        return
    legacy_worker_log = _job_dir(str(job["job_id"]), root) / _WORKER_LOG_NAME
    session_worker_log = session / _WORKER_LOG_NAME
    if (
        legacy_worker_log.is_file()
        and not legacy_worker_log.is_symlink()
        and not session_worker_log.exists()
    ):
        session.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_worker_log, session_worker_log)
    for stage in _job_stage_names(job):
        record = (job.get("stages") or {}).get(stage, {})
        if str(record.get("status") or "pending") == "pending":
            continue
        _snapshot_session_stage(job, root, stage)
        if str(record.get("status") or "") == "completed":
            _append_session_event(
                job,
                root,
                "stage_reused",
                stage=stage,
                message="Reused validated evidence from an earlier build attempt",
            )


def _load_job_unlocked(job_id: str, root: Path) -> dict[str, Any]:
    path = _job_path(job_id, root)
    if path.parent.is_symlink() or path.is_symlink():
        raise BenchmarkPipelineError("benchmark pipeline ledger is not a regular local record")
    if not path.is_file():
        raise BenchmarkPipelineError("benchmark pipeline job does not exist")
    payload: Any = None
    last_error: OSError | json.JSONDecodeError | None = None
    for attempt in range(8):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            last_error = None
            break
        except (PermissionError, json.JSONDecodeError) as exc:
            last_error = exc
            time.sleep(0.01 * (attempt + 1))
        except OSError as exc:
            last_error = exc
            break
    if last_error is not None:
        raise BenchmarkPipelineError("benchmark pipeline ledger is unreadable") from last_error
    if not isinstance(payload, dict):
        raise BenchmarkPipelineError("benchmark pipeline ledger is invalid")
    if payload.get("job_id") != job_id or payload.get("schema_version") != PIPELINE_SCHEMA_VERSION:
        raise BenchmarkPipelineError("benchmark pipeline ledger identity is invalid")
    stages = payload.get("stages")
    if not isinstance(stages, dict):
        raise BenchmarkPipelineError("benchmark pipeline stage ledger is invalid")
    for stage in PIPELINE_STAGES:
        stages.setdefault(
            stage,
            {
                "status": "pending",
                "message": _STAGE_LABELS[stage],
                "started_at": None,
                "completed_at": None,
                "artifact_identity": "",
                "private_artifacts": {},
            },
        )
    return payload


def _load_job(job_id: str, root: Path) -> dict[str, Any]:
    with _job_transaction(job_id, root):
        return _load_job_unlocked(job_id, root)


def _save_job_unlocked(job: dict[str, Any], root: Path) -> dict[str, Any]:
    job["updated_at"] = _now()
    _write_json_atomic(_job_path(str(job["job_id"]), root), job)
    _write_session_manifest(job, root)
    return job


def _save_job(job: dict[str, Any], root: Path) -> dict[str, Any]:
    with _job_transaction(str(job["job_id"]), root):
        return _save_job_unlocked(job, root)


def _record_payload(record: Any) -> dict[str, Any]:
    if isinstance(record, Mapping):
        payload = dict(record)
    elif is_dataclass(record):
        payload = asdict(record)
    elif hasattr(record, "__dict__"):
        payload = dict(vars(record))
    else:
        fields = (
            "index_file",
            "record_id",
            "repository",
            "url",
            "source_kind",
            "task_id",
            "source_engine",
            "runtime_engine",
            "category",
            "recommendation",
            "license",
            "revision",
            "adapter_id",
            "ready",
            "blocked_reason",
        )
        payload = {name: getattr(record, name) for name in fields if hasattr(record, name)}
    try:
        json.dumps(payload)
    except (TypeError, ValueError) as exc:
        raise ValueError("repository record must be JSON serializable") from exc
    if not payload.get("record_id"):
        raise ValueError("source record must include record_id")
    if payload.get("source_kind") != "local" and not payload.get("url"):
        raise ValueError("repository record must include url")
    return payload


def _public_message(value: Any, *, roots: tuple[Path, ...] = ()) -> str:
    message = " ".join(str(value or "").split())
    for root in roots:
        text = str(root.resolve())
        if text:
            message = re.sub(re.escape(text), "[local workspace]", message, flags=re.IGNORECASE)
    message = _WINDOWS_ABSOLUTE_PATH.sub("[local path]", message)
    message = _UNIX_ABSOLUTE_PATH.sub("[local path]", message)
    message = _HIDDEN_NAMES.sub("[private benchmark artifact]", message)
    return message[:500] or "Pipeline stage failed"


def _safe_artifact_identity(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if _WINDOWS_ABSOLUTE_PATH.search(text) or _UNIX_ABSOLUTE_PATH.search(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    if _HIDDEN_NAMES.search(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text[:160]


def _safe_projection(job: Mapping[str, Any]) -> dict[str, Any]:
    safe_stages: dict[str, dict[str, Any]] = {}
    stage_scope = _job_stage_names(job)
    for name in stage_scope:
        stage = (job.get("stages") or {}).get(name, {})
        safe_stages[name] = {
            "status": str(stage.get("status") or "pending"),
            "message": str(stage.get("message") or _STAGE_LABELS[name]),
            "started_at": stage.get("started_at"),
            "completed_at": stage.get("completed_at"),
            "artifact_identity": str(stage.get("artifact_identity") or ""),
        }
    review = job.get("needs_review")
    safe_review = None
    if isinstance(review, Mapping):
        safe_review = {
            "kind": str(review.get("kind") or ""),
            "message": str(review.get("message") or "Review required"),
            "stage": str(review.get("stage") or ""),
        }
    return {
        "schema_version": PIPELINE_SCHEMA_VERSION,
        "pipeline_api_version": int(job.get("pipeline_api_version") or 0),
        "job_id": str(job["job_id"]),
        "session_id": str(job.get("session_id") or ""),
        "task_id": str(job["task_id"]),
        "status": str(job.get("status") or "failed"),
        "current_stage": str(job.get("current_stage") or ""),
        "progress": max(0.0, min(1.0, float(job.get("progress") or 0.0))),
        "message": str(job.get("message") or ""),
        "attempt": int(job.get("attempt") or 1),
        "build_id": str(job.get("build_id") or "legacy"),
        "display_name": str(job.get("display_name") or ""),
        "build_round": max(1, int(job.get("build_round") or 1)),
        "goal_mode": bool(job.get("goal_mode")),
        "completion_threshold_percent": int(job.get("completion_threshold_percent", 100)),
        "timeout_seconds": int(job.get("timeout_seconds") or (job.get("harness_config") or {}).get("timeout_seconds") or 1800),
        "autoplay_demo": bool(job.get("autoplay_demo")),
        "parent_run_id": str(job.get("parent_run_id") or ""),
        "mode": str(job.get("mode") or "lite"),
        "model": str(job.get("model") or ""),
        "agent_backend": str(job.get("agent_backend") or _DEFAULT_AGENT_BACKEND),
        "harness_options": dict(job.get("harness_options") or {}),
        "harness_config": dict(job.get("harness_config") or {}),
        "auto_continued_rounds": int(job.get("auto_continued_rounds") or 0),
        "workflow_kind": str(job.get("workflow_kind") or "benchmark"),
        "stage_scope": list(stage_scope),
        "run_id": str(job.get("run_id") or ""),
        "export_dir": str(job.get("export_dir") or ""),
        "stages": safe_stages,
        "needs_review": safe_review,
        "cancellation_requested": bool(job.get("cancellation_requested")),
        "started_at": job.get("started_at"),
        "updated_at": job.get("updated_at"),
        "completed_at": job.get("completed_at"),
        "error_history": [
            {
                "at": item.get("at"),
                "stage": str(item.get("stage") or ""),
                "message": str(item.get("message") or ""),
            }
            for item in job.get("error_history", [])[-10:]
            if isinstance(item, Mapping)
        ],
    }


def agent_build_log_paths(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
) -> dict[str, Path]:
    """Return validated local paths for the current Agent build and its logs."""

    identifier = _safe_id(job_id, "job_id")
    root = pipeline_root.resolve()
    job = _load_job(identifier, root)
    paths: dict[str, Path] = {}
    session = _current_session_dir(job, root)
    if session is not None:
        paths.update(
            session=session,
            session_log=session / _SESSION_LOG_NAME,
            worker_log=session / _WORKER_LOG_NAME,
        )
    reproduction = (job.get("stages") or {}).get("reproduction", {})
    artifacts = (
        reproduction.get("private_artifacts")
        if isinstance(reproduction, Mapping)
        else None
    )
    raw_result = str(artifacts.get("result_path") or "") if isinstance(
        artifacts, Mapping
    ) else ""
    if not raw_result:
        return paths
    context = _context(job, root)
    from bench_builder.harness_plugins import get_harness_plugin

    result_path = Path(raw_result)
    if not result_path.is_absolute():
        result_path = context.run_root / result_path
    result_path = result_path.resolve()
    if not _in_run_root(result_path, context):
        raise BenchmarkPipelineError("Agent build result is outside the governed run root")
    run_dir = result_path.parent
    try:
        result_payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        result_payload = {}
    retained_artifacts = (
        result_payload.get("artifacts") if isinstance(result_payload, Mapping) else None
    )

    def retained_path(key: str, default: str) -> Path:
        raw = str(retained_artifacts.get(key) or default) if isinstance(
            retained_artifacts, Mapping
        ) else default
        path = (run_dir / raw).resolve()
        if not path.is_relative_to(run_dir):
            raise BenchmarkPipelineError("Agent build artifact is outside the governed run")
        return path

    paths.update(
        run_dir=run_dir,
        workspace=run_dir / "candidate",
        prompt=run_dir / "prompt.md",
        result=result_path,
        events=retained_path(
            "agent_events",
            f"agent/{get_harness_plugin(context.agent_backend).descriptor.events_name}",
        ),
        metrics=retained_path("harness_metrics", "agent/build-metrics.json"),
        trajectory=retained_path("agent_trajectory", "agent/trajectory.log"),
        process=retained_path("agent_process", "agent/process.json"),
    )
    if isinstance(retained_artifacts, Mapping) and retained_artifacts.get(
        "harness_session"
    ):
        paths["harness_session"] = retained_path("harness_session", "")
    return paths


def read_agent_build_log(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
    limit: int = 100_000,
) -> str:
    """Return the bounded live harness event stream for one Agent-only build."""

    if limit < 1 or limit > 1_000_000:
        raise ValueError("Agent build log limit must be between 1 and 1000000")
    paths = agent_build_log_paths(job_id, pipeline_root=pipeline_root)
    for name in ("events", "trajectory"):
        path = paths.get(name)
        if path is None or path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - limit))
            output = stream.read(limit).decode("utf-8", errors="replace").strip()
        if output:
            prefix = "[Earlier Harness output omitted]\n" if size > limit else ""
            return prefix + output
    context = _context(_load_job(_safe_id(job_id, "job_id"), pipeline_root.resolve()), pipeline_root.resolve())
    from bench_builder.harness_plugins import get_harness_plugin

    label = get_harness_plugin(context.agent_backend).descriptor.display_name
    workspace_label = label
    if "run_dir" not in paths:
        return (
            f"Preparing the isolated {workspace_label} workspace, public references, and "
            f"offline toolchain. {workspace_label} output will appear automatically after launch..."
        )
    return f"Starting {label} inside the prepared workspace..."


def read_agent_build_conversation(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
) -> str:
    """Return recent public conversation entries, merged before truncation."""
    from bench_builder.harness_conversation import read_harness_conversation

    paths = agent_build_log_paths(job_id, pipeline_root=pipeline_root)
    for name in ("events", "trajectory"):
        path = paths.get(name)
        if path is not None:
            conversation = read_harness_conversation(path)
            if conversation:
                return conversation
    return ""


def read_agent_build_metrics(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
) -> str:
    """Return the live Markdown metrics table for one Agent-only build."""

    path = agent_build_log_paths(job_id, pipeline_root=pipeline_root).get("metrics")
    if path is None or path.is_symlink() or not path.is_file():
        return ""
    if path.suffix != ".json":  # builds recorded before build-metrics.json kept a Markdown table
        return path.read_text(encoding="utf-8", errors="replace")
    from bench_builder.metrics import ROUNDS_NAME, read_rounds, render_markdown
    from bench_builder.metrics.core import read_json, safely

    snapshot = read_json(path)
    return safely(render_markdown, snapshot, read_rounds(path.with_name(ROUNDS_NAME)), default="") if snapshot else ""


def _validated_agent_backend(value: Any) -> str:
    backend = str(value or _DEFAULT_AGENT_BACKEND)
    from bench_builder.harness_plugins import HarnessPluginError, get_harness_plugin

    try:
        return get_harness_plugin(backend).descriptor.plugin_id
    except HarnessPluginError as exc:
        raise BenchmarkPipelineError(
            "benchmark pipeline harness plugin is not supported"
        ) from exc


def _validated_harness_options(
    plugin_id: str, value: Any
) -> dict[str, str]:
    from bench_builder.harness_plugins import HarnessPluginError, get_harness_plugin

    if value is not None and not isinstance(value, Mapping):
        raise BenchmarkPipelineError("benchmark pipeline harness options are invalid")
    try:
        return get_harness_plugin(plugin_id).validate_options(value)
    except HarnessPluginError as exc:
        raise BenchmarkPipelineError(
            "benchmark pipeline harness options are invalid: " + str(exc)
        ) from exc


def _context(job: Mapping[str, Any], pipeline_root: Path) -> PipelineContext:
    private = job.get("private")
    if not isinstance(private, Mapping):
        raise BenchmarkPipelineError("benchmark pipeline private configuration is missing")
    agent_backend = _validated_agent_backend(job.get("agent_backend"))
    return PipelineContext(
        job_id=str(job["job_id"]),
        task_id=str(job["task_id"]),
        mode=str(job["mode"]),
        model=str(job["model"]),
        task_root=Path(str(private["task_root"])).resolve(),
        run_root=Path(str(private["run_root"])).resolve(),
        export_root=Path(str(private["export_root"])).resolve(),
        pipeline_root=pipeline_root.resolve(),
        record=dict(private["record"]),
        job=job,
        agent_backend=agent_backend,
        harness_options=_validated_harness_options(
            agent_backend, job.get("harness_options")
        ),
    )


def _cancel_requested(job_id: str, root: Path) -> bool:
    return _cancel_path(job_id, root).is_file()


def _process_alive(pid: int) -> bool:
    if pid < 1:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes

            process = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not process:
                return False
            ctypes.windll.kernel32.CloseHandle(process)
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


def _read_worker_lease(job_id: str, root: Path) -> dict[str, Any] | None:
    path = _lease_path(job_id, root)
    if path.is_symlink() or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        pid = int(payload.get("pid"))
        acquired_at = datetime.fromisoformat(
            str(payload.get("acquired_at") or "").replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return None
    token = str(payload.get("token") or "")
    if (
        not _SAFE_ID.fullmatch(token)
        or acquired_at.tzinfo is None
        or acquired_at.utcoffset() is None
    ):
        return None
    return {
        "schema_version": 1,
        "job_id": str(payload.get("job_id") or ""),
        "pid": pid,
        "token": token,
        "acquired_at": acquired_at.astimezone(timezone.utc).isoformat(),
    }


def _expired_lease_owner_matches(lease: Mapping[str, Any]) -> bool:
    """An elapsed lease is not a timeout for a still-running, identified worker."""
    try:
        result = subprocess.run(
            ["ps", "-p", str(int(lease["pid"])), "-o", "args="],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (KeyError, TypeError, ValueError):
        return False
    except (OSError, subprocess.TimeoutExpired):
        return True  # could not ask: a live pid keeps its build rather than being declared dead
    if result.returncode != 0:
        return False
    words = result.stdout.split()
    expected = ["-m", "bench_builder.benchmark_pipeline", "_worker", "--job-id",
                str(lease.get("job_id") or ""), "--pipeline-root"]
    return any(words[i:i + len(expected)] == expected
               for i in range(len(words) - len(expected) + 1))


def _lease_is_live(lease: Mapping[str, Any]) -> bool:
    try:
        acquired_at = datetime.fromisoformat(
            str(lease["acquired_at"]).replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        age = (datetime.now(timezone.utc) - acquired_at).total_seconds()
        pid = int(lease["pid"])
    except (KeyError, TypeError, ValueError):
        return False
    if not _process_alive(pid):
        return False
    if os.name == "nt":
        # PID reuse must not make an unrelated process own this Build. The
        # existing lease timestamp is enough; no extra persisted state needed.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
                return False
            created = ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) / 10_000_000 - 11_644_473_600
            return created <= acquired_at.timestamp()
        finally:
            kernel.CloseHandle(handle)
    if age > _WORKER_LEASE_TTL_SECONDS:
        return _expired_lease_owner_matches(lease)
    return True


def _worker_is_active(job_id: str, root: Path) -> bool:
    worker = _WORKER_PROCESSES.get(job_id)
    if worker is not None and worker.poll() is None:
        return True
    lease = _read_worker_lease(job_id, root)
    return lease is not None and _lease_is_live(lease)


def _acquire_worker_lease(job_id: str, root: Path) -> str | None:
    identifier = _safe_id(job_id, "job_id")
    resolved_root = root.resolve()
    path = _lease_path(identifier, resolved_root)
    with _job_transaction(identifier, resolved_root):
        existing = _read_worker_lease(identifier, resolved_root)
        if existing is not None and _lease_is_live(existing):
            return None
        token = uuid.uuid4().hex
        payload = {
            "schema_version": 1,
            "job_id": identifier,
            "pid": os.getpid(),
            "token": token,
            "acquired_at": _now(),
        }
        pending = path.parent / f".{_WORKER_LEASE_NAME}.pending-{token}"
        try:
            descriptor = os.open(
                pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, path)
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
        observed = _read_worker_lease(identifier, resolved_root)
        if observed is not None and observed.get("token") == token:
            return token
        return None


def _renew_worker_lease(job_id: str, root: Path, token: str) -> bool:
    """Restart the lease clock of the lease this worker holds (automatic rounds outlive its TTL)."""
    identifier = _safe_id(job_id, "job_id")
    resolved_root = root.resolve()
    with _job_transaction(identifier, resolved_root):
        lease = _read_worker_lease(identifier, resolved_root)
        if lease is None or lease.get("token") != token:
            return False
        _write_json_atomic(_lease_path(identifier, resolved_root), {**lease, "acquired_at": _now()})
        return True


def _release_worker_lease(job_id: str, root: Path, token: str) -> None:
    identifier = _safe_id(job_id, "job_id")
    resolved_root = root.resolve()
    path = _lease_path(identifier, resolved_root)
    with _job_transaction(identifier, resolved_root):
        lease = _read_worker_lease(identifier, resolved_root)
        if lease is None or lease.get("token") != token:
            return
        quarantine = path.parent / f".{_WORKER_LEASE_NAME}.release-{token}"
        try:
            os.replace(path, quarantine)
        except (FileNotFoundError, PermissionError):
            return
        try:
            moved = json.loads(quarantine.read_text(encoding="utf-8"))
            if not isinstance(moved, Mapping) or moved.get("token") != token:
                try:
                    os.replace(quarantine, path)
                except OSError:
                    pass
                return
        except (OSError, json.JSONDecodeError):
            return
        quarantine.unlink(missing_ok=True)


def _check_cancel(context: PipelineContext) -> None:
    if context.cancelled():
        raise _Cancelled("Benchmark build cancelled")


def _normalize_result(stage: str, value: StageResult | Mapping[str, Any] | None) -> StageResult:
    if isinstance(value, StageResult):
        result = value
    elif isinstance(value, Mapping):
        artifacts = value.get("artifacts")
        result = StageResult(
            artifact_identity=str(value.get("artifact_identity") or value.get("id") or ""),
            message=str(value.get("message") or ""),
            artifacts=dict(artifacts) if isinstance(artifacts, Mapping) else dict(value),
        )
    elif value is None:
        result = StageResult(artifact_identity="")
    else:
        raise BenchmarkPipelineError(f"{_STAGE_LABELS[stage]} returned an invalid result")
    artifacts = dict(result.artifacts or {})
    try:
        json.dumps(artifacts)
    except (TypeError, ValueError) as exc:
        raise BenchmarkPipelineError(
            f"{_STAGE_LABELS[stage]} returned non-serializable evidence"
        ) from exc
    return StageResult(
        artifact_identity=_safe_artifact_identity(result.artifact_identity),
        message=str(result.message or f"{_STAGE_LABELS[stage]} complete"),
        artifacts=artifacts,
    )


def _in_run_root(result_path: Path, context: PipelineContext) -> bool:
    """Whether a resolved result lies in the governed run root. A task's own run folder may be a symlink
    (run folders moved to another disk to make room): then inside that folder's target counts, and nowhere else."""
    return result_path.is_relative_to(context.run_root) or result_path.is_relative_to(
        (context.run_root / context.task_id).resolve())


def _load_bound_run(context: PipelineContext) -> ProgramBenchRun:
    artifacts = context.stage_artifacts("reproduction")
    result_path = Path(str(artifacts.get("result_path") or ""))
    if not result_path.is_absolute():
        result_path = context.run_root / result_path
    result_path = result_path.resolve()
    if not _in_run_root(result_path, context) or not result_path.is_file():
        raise BenchmarkPipelineError("Accepted reproduction result is unavailable")
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BenchmarkPipelineError("Accepted reproduction result is unreadable") from exc
    if not isinstance(result, dict):
        raise BenchmarkPipelineError("Accepted reproduction result is invalid")
    return ProgramBenchRun(result_path, result)


def _pipeline_agent_profile(context: PipelineContext, task: Any) -> Any:
    from bench_builder.harness_plugins import get_harness_plugin
    from bench_builder.program_bench import AgentProfile

    spec = get_harness_plugin(context.agent_backend).profile(
        runtime_engine=task.engine,
        model=context.model,
        options=context.harness_options,
    )
    return AgentProfile(
        profile_id=spec.profile_id,
        display_name=spec.display_name,
        image=spec.image,
        argv=spec.argv,
        enabled=True,
        runtime_engines=spec.runtime_engines,
    )


def _load_continuation_run(context: PipelineContext) -> ProgramBenchRun | None:
    job = _load_job(context.job_id, context.pipeline_root)
    if not str(job.get("parent_run_id") or ""):
        return None
    private = job.get("private")
    raw_path = str(private.get("continuation_result_path") or "") if isinstance(
        private, Mapping
    ) else ""
    if not raw_path:
        raise BenchmarkPipelineError("continued Agent build has no previous candidate")
    result_path = Path(raw_path)
    if not result_path.is_absolute():
        result_path = context.run_root / result_path
    result_path = result_path.resolve()
    governed_task_root = (context.run_root / context.task_id).resolve()
    if (
        not result_path.is_relative_to(governed_task_root)
        or result_path.name != "result.json"
        or result_path.is_symlink()
        or not result_path.is_file()
        or (result_path.parent / "candidate").is_symlink()
        or not (result_path.parent / "candidate").is_dir()
    ):
        raise BenchmarkPipelineError("continued Agent build source is unavailable")
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BenchmarkPipelineError("continued Agent build source is unreadable") from exc
    if (
        not isinstance(result, dict)
        or result.get("task_id") != context.task_id
        or str(result.get("run_id") or "") != str(job.get("parent_run_id") or "")
    ):
        raise BenchmarkPipelineError("continued Agent build source is invalid")
    return ProgramBenchRun(result_path, result)


def _stage_reproduction(context: PipelineContext) -> StageResult:
    from bench_builder.program_bench import load_task, run_agent_build

    task = load_task(context.task_path)
    profile = _pipeline_agent_profile(context, task)
    job = _load_job(context.job_id, context.pipeline_root)
    if job.get("development_inputs"):
        from dataclasses import replace
        from bench_builder.development_inputs import verify
        inputs = task.package_dir / "development" / "revisions" / _safe_id(job["development_inputs"], "development revision")
        verify(inputs)
        task = replace(task, development_inputs=inputs)
    build_round = max(1, int(job.get("build_round") or 1))
    goal_mode = bool(job.get("goal_mode"))
    autoplay_demo = bool(job.get("autoplay_demo"))
    previous_run = _load_continuation_run(context)

    def bind_started(run: ProgramBenchRun) -> None:
        job = _load_job(context.job_id, context.pipeline_root)
        record = job["stages"]["reproduction"]
        record["artifact_identity"] = run.run_id
        record["private_artifacts"] = {
            "run_id": run.run_id,
            "result_path": str(run.result_path),
        }
        job["run_id"] = run.run_id
        _save_job(job, context.pipeline_root)
        _emit_worker_event(
            "agent_build_started",
            stage="reproduction",
            message=f"Agent run {run.run_id} started",
        )

    from bench_builder.gl_backend import searched_gpu
    from bench_builder.workflow_features import option_on

    # Search GPU: the round's replays and screenshots draw on the graphics card found now, or in software.
    # (a reconstructed place is Gaussian splats, which the software renderer draws at a few frames a minute: its replays need the card too)
    with searched_gpu(option_on(context.harness_options, "search_gpu") or option_on(context.harness_options, "reconstruction")) as gpu:
        if gpu is not None:
            found = (f"Search GPU: replays draw on {gpu['renderer']}" if gpu["backend"] == "gpu"
                     else f"Search GPU: no usable GPU ({gpu['renderer']}); replays draw in software")
            _append_session_event(_load_job(context.job_id, context.pipeline_root), context.pipeline_root,
                                  "gpu_searched", stage="reproduction", message=found)
            _emit_worker_event("gpu_searched", stage="reproduction", message=found)
        run = run_agent_build(
            task,
            profile=profile,
            mode="lite",
            root=context.run_root,
            on_started=bind_started,
            previous_run=previous_run,
            build_round=build_round,
            goal_mode=goal_mode,
            autoplay_demo=autoplay_demo,
            harness_plugin_id=context.agent_backend,
            harness_options=context.harness_options,
            cancel_requested=context.cancelled,
            timeout_seconds=job.get("timeout_seconds") or (job.get("harness_config") or {}).get("timeout_seconds") or 1800,
            completion_threshold_percent=int(job.get("completion_threshold_percent", 100)),
            **({"display_name": job["display_name"]} if job.get("display_name") else {}),
        )
    return StageResult(
        artifact_identity=run.run_id,
        artifacts={
            "run_id": run.run_id,
            "result_path": str(run.result_path),
        },
    )


def _validate_agent_build_stage(context: PipelineContext) -> bool:
    from bench_builder.program_bench import load_task, validate_agent_build_artifacts

    try:
        run = _load_bound_run(context)
        task = load_task(context.task_path)
        job = _load_job(context.job_id, context.pipeline_root)
        validate_agent_build_artifacts(
            task, run.result, run_dir=run.run_dir
        )
        build = run.result.get("build")
    except (OSError, ProgramBenchError, ValueError):
        return False
    build_round = max(1, int(job.get("build_round") or 1))
    goal_mode = bool(job.get("goal_mode"))
    autoplay_demo = bool(job.get("autoplay_demo"))
    parent_run_id = str(job.get("parent_run_id") or "")
    build_valid = (
        int(build.get("round") or 0) == build_round
        and bool(build.get("goal_mode")) == goal_mode
        and int(build.get("completion_threshold_percent", 100)) == int(job.get("completion_threshold_percent", 100))
        and bool(build.get("autoplay_demo")) == autoplay_demo
        and str(build.get("parent_run_id") or "") == parent_run_id
        if isinstance(build, Mapping)
        else build_round == 1 and not goal_mode and not parent_run_id
    )
    return bool(
        run.task_id == context.task_id
        and build_valid
        and str(run.result.get("mode") or "") == "lite"
        and isinstance(build, Mapping)
        and _validated_agent_backend(
            build.get("harness_plugin") or _DEFAULT_AGENT_BACKEND
        )
        == context.agent_backend
        and dict(build.get("harness_options") or {}) == dict(context.harness_options)
    )


def _run_diagnostic(context: PipelineContext) -> str | None:
    """What the run itself says went wrong, so a failed build names its cause.

    The harness evidence tells Tripo running out of credits, a blocked goal, an inactivity timeout
    and the turn limit apart; otherwise the run's first diagnostic is the reason.
    """
    try:
        result = _load_bound_run(context).result
    except Exception:  # noqa: BLE001 - no readable run means no reason to give
        return None
    process = (result.get("agent") or {}).get("process") or {}
    evidence = process.get("container_evidence") or {}
    tripo = str(evidence.get("tripo_credits_exhausted") or "").strip()
    if tripo:
        # Asked tripo_tools.CREDIT_ATTEMPTS times before the round was ended (harness_plugins.acpx).
        return (f"Tripo ran out of credits ({tripo[:300]}); the work so far is kept: top up the Tripo "
                "account, then continue the build")
    limit = evidence.get("limit_reached")
    if isinstance(limit, Mapping) and limit.get("kind") in {"time", "tokens"}:
        # The round's own optional limit (acpx time_limit_minutes / token_limit), not a provider limit.
        top, used = (f"{value:,}" if isinstance(value, int) else str(value)
                     for value in (limit.get("limit"), limit.get("used")))
        what = (f"time limit of {top} minutes" if limit["kind"] == "time"
                else f"token limit of {top} tokens ({used} used)")
        return (f"it reached its {what} (the work so far is kept; continue the build for another round, "
                "raising the limit first if it needs more)")
    if evidence.get("goal_status") == "blocked":
        reason = str(evidence.get("blocked_reason") or "").strip()[:400]
        return "the builder reported it cannot continue" + (f": {reason}" if reason else "")
    if process.get("timed_out"):
        return (f"no agent activity for {context.job.get('timeout_seconds') or 'the configured'} seconds "
                "(inactivity timeout)")
    if "exceeded its automatic turn limit" in str(process.get("stderr") or ""):
        return f"the round used all {evidence.get('goal_turn_count') or 'of its'} goal turns without completing"
    diagnostics = result.get("diagnostics") or []
    first = str(diagnostics[0]).strip() if diagnostics else ""
    return first.removeprefix("Harness plugin execution failed: ")[:400] or None


def _usage_limit_reason(context: PipelineContext) -> str | None:
    """The provider's message when the round ended because the builder's account ran out of usage."""
    try:
        process = (_load_bound_run(context).result.get("agent") or {}).get("process") or {}
        evidence = process.get("container_evidence") or {}
    except Exception:  # noqa: BLE001 - no readable run means no reason to give
        return None
    if evidence.get("limit_message"):
        return str(evidence["limit_message"])
    if evidence.get("goal_status") in {"usageLimited", "budgetLimited", "limited"}:
        return "the provider reported a usage limit"
    return None


def _stage_valid(context: PipelineContext) -> bool:
    try:
        return bool(_validate_agent_build_stage(context))
    except Exception:
        return False


def _reset_stage(job: dict[str, Any]) -> None:
    """Make the build stage pending again; its artifacts stay so the next round can resume them."""
    retained = job["stages"][_STAGE]
    job["stages"][_STAGE] = {
        "status": "pending",
        "message": _STAGE_LABELS[_STAGE],
        "started_at": None,
        "completed_at": None,
        "artifact_identity": retained.get("artifact_identity", ""),
        "private_artifacts": retained.get("private_artifacts", {}),
    }


def _stage_complete(job: dict[str, Any], root: Path) -> bool:
    context = _context(job, root)
    return job["stages"][_STAGE].get("status") == "completed" and _stage_valid(context)


def _review_for_failure(stage: str, exc: BaseException) -> PipelineNeedsReview | None:
    if isinstance(exc, PipelineNeedsReview):
        return exc
    # Only what the governed checks raise themselves counts. A file path, provider output or the
    # builder's own words (the "stopped: ..." message) can contain any of these words.
    if not isinstance(exc, (ProgramBenchError, ValueError)) or isinstance(exc, (BenchmarkPipelineError, OSError)):
        return None
    text = str(exc).casefold()
    if re.search(r"\blicen[cs]e", text):
        return PipelineNeedsReview("license", "Repository license review is required")
    if stage == "reproduction" and re.search(r"\b(sandbox|isolation|isolated)\b", text):
        return PipelineNeedsReview("sandbox", "Isolation evidence requires review")
    return None


def _append_error(job: dict[str, Any], stage: str, message: str) -> None:
    history = list(job.get("error_history") or [])
    history.append({"at": _now(), "stage": stage, "message": message})
    job["error_history"] = history[-50:]


def _emit_worker_event(event: str, *, stage: str = "", message: str = "") -> None:
    """Write one public stage event to the worker's redirected stdout."""

    payload = {
        "at": _now(),
        "event": str(event),
        "stage": str(stage),
        "message": str(message)[:500],
    }
    try:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
    except (OSError, ValueError):
        pass


def _run_pipeline(job_id: str, root: Path) -> None:
    stage, label = _STAGE, _STAGE_LABELS[_STAGE]
    try:
        job = _load_job(job_id, root)
        _check_cancel(_context(job, root))
        if _stage_complete(job, root):
            job.update(
                status="completed",
                current_stage="",
                progress=1.0,
                message=_completion_message(job),
                completed_at=job.get("completed_at") or _now(),
                needs_review=None,
            )
            _save_job(job, root)
            _append_session_event(
                job, root, "pipeline_completed", message=job["message"]
            )
            _emit_worker_event("pipeline_completed", message=job["message"])
            return
        _reset_stage(job)
        job.update(
            status="running",
            current_stage=stage,
            progress=0.0,
            message=label,
            completed_at=None,
            needs_review=None,
        )
        _save_job(job, root)
        _append_session_event(job, root, "pipeline_started", stage=stage, message=label)
        _emit_worker_event("pipeline_started", stage=stage, message=label)

        job = _load_job(job_id, root)
        context = _context(job, root)
        _check_cancel(context)
        job["stages"][stage].update(
            status="running", message=label, started_at=_now(), completed_at=None
        )
        job.update(status="running", current_stage=stage, progress=0.0, message=label)
        _save_job(job, root)
        _append_session_event(job, root, "stage_started", stage=stage, message=label)
        _emit_worker_event("stage_started", stage=stage, message=label)
        try:
            result = _normalize_result(stage, _stage_reproduction(context))
            job = _load_job(job_id, root)
            stage_record = job["stages"][stage]
            stage_record["private_artifacts"] = dict(result.artifacts or {})
            stage_record["artifact_identity"] = result.artifact_identity
            stage_record["message"] = _public_message(
                result.message,
                roots=(context.task_root, context.run_root, context.export_root),
            )
            _save_job(job, root)
            context = _context(job, root)
            _check_cancel(context)
            if not _stage_valid(context):
                limit = _usage_limit_reason(context)
                reason = _run_diagnostic(context)
                raise BenchmarkPipelineError(
                    f"Build paused: the builder's account is out of usage ({limit}). The work so far "
                    "is kept; continue the build once usage is available."
                    if limit
                    else f"Build stopped: {reason}"
                    if reason
                    else f"{label} did not produce valid governed evidence"
                )
            job = _load_job(job_id, root)
            stage_record = job["stages"][stage]
            stage_record.update(status="completed", completed_at=_now())
            job["run_id"] = str(
                stage_record.get("private_artifacts", {}).get("run_id") or ""
            )
            job.update(current_stage="", progress=1.0, message=stage_record["message"])
            _save_job(job, root)
            _snapshot_session_stage(job, root, stage)
            _append_session_event(
                job, root, "stage_completed", stage=stage, message=stage_record["message"]
            )
            _emit_worker_event(
                "stage_completed", stage=stage, message=str(stage_record["message"])
            )
        except _Cancelled:
            raise
        except BaseException as exc:
            job = _load_job(job_id, root)
            safe = _public_message(
                exc,
                roots=(context.task_root, context.run_root, context.export_root),
            )
            review = _review_for_failure(stage, exc)
            stage_record = job["stages"][stage]
            _append_error(job, stage, safe)
            if review is not None:
                review_message = _public_message(
                    review,
                    roots=(context.task_root, context.run_root, context.export_root),
                )
                stage_record.update(status="needs_review", message=review_message)
                job.update(
                    status="needs_review",
                    current_stage=stage,
                    message=review_message,
                    needs_review={
                        "kind": review.kind,
                        "message": review_message,
                        "stage": stage,
                    },
                )
            else:
                stage_record.update(status="failed", message=safe)
                job.update(
                    status="failed",
                    current_stage=stage,
                    message=safe,
                    needs_review=None,
                )
            _save_job(job, root)
            _snapshot_session_stage(job, root, stage)
            _append_session_event(
                job,
                root,
                "stage_needs_review" if review is not None else "stage_failed",
                stage=stage,
                message=job["message"],
            )
            _emit_worker_event(
                "stage_needs_review" if review is not None else "stage_failed",
                stage=stage,
                message=str(job["message"]),
            )
            return

        job = _load_job(job_id, root)
        job.update(
            status="completed",
            current_stage="",
            progress=1.0,
            message=_completion_message(job),
            completed_at=_now(),
            needs_review=None,
            cancellation_requested=False,
        )
        _save_job(job, root)
        _append_session_event(
            job, root, "pipeline_completed", message=job["message"]
        )
        _emit_worker_event("pipeline_completed", message=str(job["message"]))
    except _Cancelled:
        try:
            job = _load_job(job_id, root)
            stage = str(job.get("current_stage") or "")
            if stage in job.get("stages", {}):
                job["stages"][stage].update(
                    status="cancelled", message="Benchmark build cancelled"
                )
            job.update(
                status="cancelled",
                message="Benchmark build cancelled",
                needs_review=None,
                cancellation_requested=True,
            )
            _save_job(job, root)
            if stage in job.get("stages", {}):
                _snapshot_session_stage(job, root, stage)
            _append_session_event(
                job,
                root,
                "pipeline_cancelled",
                stage=stage,
                message=job["message"],
            )
            _emit_worker_event(
                "pipeline_cancelled", stage=stage, message=str(job["message"])
            )
        except BenchmarkPipelineError as unrecorded:
            # The job stays "running" with no worker; the next poll ends it (_reconcile_dead_worker).
            _emit_worker_event("pipeline_state_not_recorded", message=f"cancelled: {unrecorded}")
    except BaseException as exc:
        try:
            job = _load_job(job_id, root)
            context = _context(job, root)
            stage = str(job.get("current_stage") or "")
            safe = _public_message(
                exc, roots=(context.task_root, context.run_root, context.export_root)
            )
            if stage in job.get("stages", {}):
                job["stages"][stage].update(status="failed", message=safe)
            _append_error(job, stage, safe)
            job.update(status="failed", message=safe, needs_review=None)
            _save_job(job, root)
            if stage in job.get("stages", {}):
                _snapshot_session_stage(job, root, stage)
            _append_session_event(
                job, root, "pipeline_failed", stage=stage, message=safe
            )
            _emit_worker_event("pipeline_failed", stage=stage, message=safe)
        except BenchmarkPipelineError as unrecorded:
            _emit_worker_event("pipeline_state_not_recorded",
                               message=f"failed ({type(exc).__name__}: {exc}): {unrecorded}")
def _validated_worker_root(job_id: str, root: str | Path) -> Path:
    identifier = _safe_id(job_id, "job_id")
    supplied = Path(root)
    if not supplied.is_absolute():
        raise BenchmarkPipelineError("benchmark worker root must be absolute")
    resolved = supplied.resolve()
    if not resolved.is_dir() or supplied.is_symlink():
        raise BenchmarkPipelineError(
            "benchmark worker root is not a regular local directory"
        )
    path = _job_path(identifier, resolved)
    if path.is_symlink() or not path.is_file():
        raise BenchmarkPipelineError(
            "benchmark worker job is not a regular local record"
        )
    return resolved


def _worker_command(job_id: str, root: Path) -> tuple[str, ...]:
    return (
        sys.executable,
        "-m",
        "bench_builder.benchmark_pipeline",
        "_worker",
        "--job-id",
        _safe_id(job_id, "job_id"),
        "--pipeline-root",
        str(root.resolve()),
    )


def _worker_main(job_id: str, root: str | Path) -> bool:
    identifier = _safe_id(job_id, "job_id")
    resolved_root = _validated_worker_root(identifier, root)
    lease_token = _acquire_worker_lease(identifier, resolved_root)
    if lease_token is None:
        return False
    try:
        _run_pipeline(identifier, resolved_root)
        # Opt-in auto_continue_rounds: the next round starts here, under the same lease.
        while _renew_worker_lease(identifier, resolved_root, lease_token) and _auto_continue(identifier, resolved_root):
            _run_pipeline(identifier, resolved_root)
    finally:
        _release_worker_lease(identifier, resolved_root, lease_token)
    return True


def _launch(job_id: str, root: Path) -> None:
    identifier = _safe_id(job_id, "job_id")
    resolved_root = _validated_worker_root(identifier, root.resolve())
    job = _load_job(identifier, resolved_root)
    session = _current_session_dir(job, resolved_root)
    if session is None:
        raise BenchmarkPipelineError("benchmark pipeline session does not exist")
    session.mkdir(parents=True, exist_ok=True)
    log_path = session / _WORKER_LOG_NAME
    if log_path.is_symlink():
        raise BenchmarkPipelineError(
            "benchmark worker log is not a regular local record"
        )
    with _WORKERS_LOCK:
        existing = _WORKER_PROCESSES.get(identifier)
        if existing is not None and existing.poll() is None:
            return
        _WORKER_PROCESSES.pop(identifier, None)
        process_options: dict[str, Any] = {}
        if os.name == "nt":
            process_options["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            process_options["start_new_session"] = True
        try:
            with log_path.open("ab") as log:
                process = subprocess.Popen(
                    _worker_command(identifier, resolved_root),
                    cwd=PROJECT_ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    shell=False,
                    **process_options,
                )
        except OSError as exc:
            raise BenchmarkPipelineError(
                f"could not start benchmark worker ({type(exc).__name__})"
            ) from None
        _WORKER_PROCESSES[identifier] = process


def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("command", choices=("_worker",))
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--pipeline-root", required=True)
    try:
        args = parser.parse_args(argv)
        _worker_main(args.job_id, args.pipeline_root)
    except (BenchmarkPipelineError, ValueError):
        return 2
    return 0


def _initialize_agent_build_evidence(
    *,
    job_id: str,
    task_id: str,
    build_id: str,
    task_root: Path,
    pipeline_root: Path,
    include_task_design: bool = True,
) -> None:
    from bench_builder.builder_evidence import (
        BUILDER_EVIDENCE_NAME,
        initialize_builder_evidence,
    )

    contract_path = (
        task_root.resolve()
        / task_id
        / "video_agent"
        / "analysis"
        / "game_design.json"
    )
    initialize_builder_evidence(
        _job_dir(job_id, pipeline_root) / BUILDER_EVIDENCE_NAME,
        task_id=task_id,
        build_id=build_id,
        game_design_path=contract_path if include_task_design and contract_path.is_file() else None,
    )


def _validate_build_limits(timeout_seconds: int | None, completion_threshold_percent: int | None) -> None:
    for label, value, maximum in (
        ("Build inactivity timeout (seconds without agent activity)", timeout_seconds, 86400),
        ("Build completion threshold", completion_threshold_percent, 100),
    ):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum):
            raise ValueError(f"{label} must be an integer between 1 and {maximum}")


def start_agent_build(
    record: Any,
    *,
    task_id: str,
    mode: str = "lite",
    model: str | None = None,
    task_root: Path = TASK_ROOT,
    run_root: Path = RUN_ROOT,
    pipeline_root: Path = PIPELINE_ROOT,
    build_id: str | None = None,
    goal_mode: bool = True,
    autoplay_demo: bool = False,
    agent_backend: str = _DEFAULT_AGENT_BACKEND,
    harness_options: Mapping[str, Any] | None = None,
    harness_config: Mapping[str, Any] | None = None,
    development_inputs: str | None = None,
    completion_threshold_percent: int = 100,
    timeout_seconds: int | None = None,
    display_name: str = "",
) -> dict[str, Any]:
    """Start one independent Agent build project without evaluation stages."""

    _validate_build_limits(timeout_seconds, completion_threshold_percent)
    if not isinstance(goal_mode, bool):
        raise ValueError("goal_mode must be a boolean")
    if not isinstance(autoplay_demo, bool):
        raise ValueError("autoplay_demo must be a boolean")
    identifier = _safe_id(task_id, "task_id")
    from bench_builder.program_bench import load_task

    task = load_task(task_root.resolve() / identifier)
    if development_inputs is None and task.manifest.get("requires_video_agent") is True:
        from bench_builder.video_agent import require_video_agent_complete

        require_video_agent_complete(task)
    build_id = _safe_id(build_id or _new_agent_build_id(), "build_id")
    job_id = agent_build_job_id(identifier, build_id)
    if mode != "lite":
        raise ValueError("one-click benchmark pipeline currently requires native Lite mode")
    agent_backend = _validated_agent_backend(agent_backend)
    normalized_harness_options = _validated_harness_options(
        agent_backend, harness_options
    )
    from bench_builder.harness_plugins import get_harness_plugin

    descriptor = get_harness_plugin(agent_backend).descriptor
    from bench_builder.harness_plugins.models import harness_default_model

    model_id = harness_default_model(descriptor, normalized_harness_options) if model is None else str(model).strip()
    model_id = str(model_id or "")
    if model_id and not is_harness_model_id(model_id):
        raise ValueError("model must be a safe model identifier")
    if not model_id and descriptor.default_model is not None:
        raise ValueError(f"model is required by the {descriptor.display_name} plugin")
    if goal_mode and not descriptor.supports_goal_mode:
        raise ValueError(
            f"goal mode is not supported by the {descriptor.display_name} plugin"
        )
    payload = _record_payload(record)
    root = pipeline_root.resolve()
    path = _job_path(job_id, root)
    if path.is_file():
        job = _load_job(job_id, root)
        existing = job.get("private", {}).get("record", {})
        if existing.get("record_id") != payload.get("record_id") or existing.get("url") != payload.get("url"):
            raise BenchmarkPipelineError(
                "task_id is already bound to a different repository record"
            )
        if str(job.get("workflow_kind") or "benchmark") != "agent_build":
            raise BenchmarkPipelineError("benchmark job is bound to a different workflow")
        if (
            _validated_agent_backend(job.get("agent_backend")) != agent_backend
            or _validated_harness_options(
                agent_backend, job.get("harness_options")
            )
            != normalized_harness_options
            or str(job.get("model") or "") != model_id
            or bool(job.get("autoplay_demo")) != autoplay_demo
        ):
            raise BenchmarkPipelineError(
                "benchmark job is bound to a different harness plugin configuration"
            )
        if not job.get("session_id"):
            job["session_id"] = _new_session_id()
            job["session_started_at"] = _now()
            _save_job(job, root)
            _append_session_event(
                job, root, "session_created", message="Benchmark session created"
            )
            _backfill_session(job, root)
        _initialize_agent_build_evidence(
            job_id=job_id,
            task_id=identifier,
            build_id=str(job.get("build_id") or build_id),
            task_root=task_root,
            pipeline_root=root,
            include_task_design=not bool(job.get("development_inputs")),
        )
        if job.get("status") == "running":
            _launch(job_id, root)
        return _safe_projection(job)
    now = _now()
    stages = {
        _STAGE: {
            "status": "pending",
            "message": _STAGE_LABELS[_STAGE],
            "started_at": None,
            "completed_at": None,
            "artifact_identity": "",
            "private_artifacts": {},
        }
    }
    job: dict[str, Any] = {
        "schema_version": PIPELINE_SCHEMA_VERSION,
        "pipeline_api_version": BENCHMARK_PIPELINE_API_VERSION,
        "job_id": job_id,
        "task_id": identifier,
        "workflow_kind": "agent_build",
        "stage_scope": list(AGENT_BUILD_STAGES),
        "status": "running",
        "current_stage": _STAGE,
        "progress": 0.0,
        "message": _STAGE_LABELS[_STAGE],
        "attempt": 1,
        "build_id": build_id,
        "build_round": 1,
        "display_name": display_name,
        "goal_mode": bool(goal_mode),
        "completion_threshold_percent": completion_threshold_percent,
        "timeout_seconds": timeout_seconds or (harness_config or {}).get("timeout_seconds") or 1800,
        "autoplay_demo": bool(autoplay_demo),
        "parent_run_id": "",
        "session_id": _new_session_id(),
        "session_started_at": now,
        "mode": mode,
        "model": model_id,
        "agent_backend": agent_backend,
        "harness_options": normalized_harness_options,
        "harness_config": json.loads(json.dumps(harness_config)) if harness_config is not None else None,
        "development_inputs": development_inputs,
        "run_id": "",
        "export_dir": "",
        "stages": stages,
        "needs_review": None,
        "cancellation_requested": False,
        "started_at": now,
        "updated_at": now,
        "completed_at": None,
        "error_history": [],
        "private": {
            "record": payload,
            "task_root": str(task_root.resolve()),
            "run_root": str(run_root.resolve()),
            "export_root": str((run_root.resolve() / EXPORT_ROOT.name)),
        },
    }
    _save_job(job, root)
    _initialize_agent_build_evidence(
        job_id=job_id,
        task_id=identifier,
        build_id=build_id,
        task_root=task_root,
        pipeline_root=root,
        include_task_design=development_inputs is None,
    )
    _append_session_event(
        job, root, "session_created", message="Benchmark session created"
    )
    _cancel_path(job_id, root).unlink(missing_ok=True)
    _launch(job_id, root)
    return _safe_projection(job)


def _continued_harness_options(
    agent_backend: str, job: Mapping[str, Any], overrides: Mapping[str, Any] | None
) -> dict[str, str]:
    from bench_builder.build_autopilot import merged_harness_options
    from bench_builder.harness_plugins import HarnessPluginError, get_harness_plugin

    current = _validated_harness_options(agent_backend, job.get("harness_options"))
    try:
        return merged_harness_options(get_harness_plugin(agent_backend).validate_options, current, overrides)
    except (HarnessPluginError, ValueError) as exc:
        raise BenchmarkPipelineError(f"harness option overrides are invalid: {exc}") from exc


def _begin_continuation(
    job: dict[str, Any],
    root: Path,
    *,
    result_path: Path,
    source_run_id: str,
    display_name: str,
    goal_mode: bool,
    harness_options: Mapping[str, str],
    completion_threshold_percent: int | None = None,
    timeout_seconds: int | None = None,
    automatic: str = "",
) -> None:
    """Turn a stopped Agent build into its next round (same session, same candidate) and save it."""
    from bench_builder.build_autopilot import changed_options

    identifier = str(job["job_id"])
    if completion_threshold_percent is not None:
        job["completion_threshold_percent"] = completion_threshold_percent
    if timeout_seconds is not None:
        job["timeout_seconds"] = timeout_seconds
        if job.get("harness_config"):
            job["harness_config"] = {**job["harness_config"], "timeout_seconds": timeout_seconds}
    # The worker reads only the top-level options; the configuration snapshot mirrors them.
    previous_options = dict(job.get("harness_options") or {})
    job["harness_options"] = dict(harness_options)
    if job.get("harness_config"):
        job["harness_config"] = {**job["harness_config"], "options": dict(harness_options)}
    _cancel_path(identifier, root).unlink(missing_ok=True)
    _reset_stage(job)
    build_round = max(1, int(job.get("build_round") or 1)) + 1
    job["private"]["continuation_result_path"] = str(result_path)
    job.update(
        pipeline_api_version=BENCHMARK_PIPELINE_API_VERSION,
        status="running",
        current_stage="reproduction",
        progress=0.0,
        message=(
            f"Agent build round {build_round} started automatically: {automatic}"
            if automatic
            else f"Continue Agent build round {build_round} with {display_name} goal mode"
            if goal_mode
            else f"Continue Agent build round {build_round} with one new {display_name} query"
        ),
        attempt=int(job.get("attempt") or 1) + 1,
        build_round=build_round,
        goal_mode=goal_mode,
        parent_run_id=source_run_id,
        run_id=source_run_id,
        cancellation_requested=False,
        needs_review=None,
        completed_at=None,
    )
    _save_job(job, root)
    changes = changed_options(previous_options, harness_options)
    _append_session_event(
        job,
        root,
        "session_resumed",
        stage="reproduction",
        message=(
            (f"Agent build round {build_round} started automatically in the same goal session ({automatic})"
             if automatic
             else f"Agent build round {build_round} resumed in the same goal session"
             if goal_mode
             else f"Agent build round {build_round} resumed in the same harness session")
            + (f"; harness options: {changes}" if changes else "")
        ),
    )
    _backfill_session(job, root)


def _auto_continue(job_id: str, root: Path) -> bool:
    """Start the next round inside this worker when the finished one qualifies (auto_continue_rounds)."""
    from bench_builder.build_autopilot import auto_continue_reason, bound_result
    from bench_builder.harness_plugins import get_harness_plugin
    from bench_builder.harness_plugins.acpx import DEFAULT_REVIEW_ROUNDS

    # This worker still holds the job's lease, so no Continue Build can start a round meanwhile.
    # (_save_job takes the ledger transaction itself; nesting it would wait on our own flock.)
    job = _load_job(job_id, root)
    if _cancel_requested(job_id, root):
        return False
    result = bound_result(job)
    reason = auto_continue_reason(job, result, DEFAULT_REVIEW_ROUNDS)
    if reason is None or not isinstance(result, Mapping) or not result.get("run_id"):
        return False
    stage = (job.get("stages") or {}).get("reproduction") or {}
    result_path = Path(str((stage.get("private_artifacts") or {}).get("result_path") or "")).resolve()
    agent_backend = _validated_agent_backend(job.get("agent_backend"))
    job["auto_continued_rounds"] = int(job.get("auto_continued_rounds") or 0) + 1
    _begin_continuation(
        job, root, result_path=result_path, source_run_id=str(result["run_id"]),
        display_name=get_harness_plugin(agent_backend).descriptor.display_name,
        goal_mode=bool(job.get("goal_mode")),
        harness_options=_validated_harness_options(agent_backend, job.get("harness_options")),
        automatic=reason,
    )
    _emit_worker_event("agent_build_auto_continued", stage="reproduction", message=reason)
    return True


def continue_agent_build(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
    task_root: Path = TASK_ROOT,
    run_root: Path = RUN_ROOT,
    goal_mode: bool = True,
    completion_threshold_percent: int | None = None,
    timeout_seconds: int | None = None,
    harness_options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one new harness query against the retained candidate workspace.

    ``harness_options`` overrides the build's harness options from this round on ("" restores a
    default); the job's top-level ``harness_options`` remains the only copy the worker reads.
    """

    _validate_build_limits(timeout_seconds, completion_threshold_percent)
    if not isinstance(goal_mode, bool):
        raise ValueError("goal_mode must be a boolean")
    identifier = _safe_id(job_id, "job_id")
    root = pipeline_root.resolve()
    job = _load_job(identifier, root)
    agent_backend = _validated_agent_backend(job.get("agent_backend"))
    from bench_builder.harness_plugins import get_harness_plugin

    descriptor = get_harness_plugin(agent_backend).descriptor
    effective_options = _continued_harness_options(agent_backend, job, harness_options)
    # Once a build owns a persistent Goal, later frontend continuations resume
    # it. A caller cannot accidentally downgrade the retained session to a
    # stateless one-query run.
    effective_goal_mode = bool(job.get("goal_mode")) or bool(goal_mode)
    if effective_goal_mode and not descriptor.supports_goal_mode:
        raise ValueError(
            f"goal mode is not supported by the {descriptor.display_name} plugin"
        )
    if str(job.get("workflow_kind") or "") != "agent_build":
        raise BenchmarkPipelineError("only an Agent build can continue")
    if str(job.get("status") or "") not in {
        "running",
        "completed",
        "failed",
        "cancelled",
        "needs_review",
    }:
        raise BenchmarkPipelineError("Agent build is not continuable in its current state")
    if _worker_is_active(identifier, root):
        # Continue is also available while the UI still shows running. An
        # already-owned turn is left alone; the user can Stop it first.
        return {**_safe_projection(job), "worker_active": True}
    private = job.get("private")
    if not isinstance(private, dict):
        raise BenchmarkPipelineError("Agent build private binding is missing")
    if Path(str(private.get("task_root") or "")).resolve() != task_root.resolve():
        raise BenchmarkPipelineError("Agent build task root does not match")
    governed_run_root = run_root.resolve()
    if Path(str(private.get("run_root") or "")).resolve() != governed_run_root:
        raise BenchmarkPipelineError("Agent build run root does not match")
    reproduction = (job.get("stages") or {}).get("reproduction")
    artifacts = reproduction.get("private_artifacts") if isinstance(
        reproduction, Mapping
    ) else None
    raw_result = str(artifacts.get("result_path") or "") if isinstance(
        artifacts, Mapping
    ) else ""
    if not raw_result:
        raise BenchmarkPipelineError(
            "Agent build has no retained candidate to continue; retry the initial build"
        )
    result_path = Path(raw_result)
    if not result_path.is_absolute():
        result_path = governed_run_root / result_path
    result_path = result_path.resolve()
    governed_task_root = (governed_run_root / str(job["task_id"])).resolve()
    if (
        not result_path.is_relative_to(governed_task_root)
        or result_path.name != "result.json"
        or result_path.is_symlink()
        or not result_path.is_file()
        or (result_path.parent / "candidate").is_symlink()
        or not (result_path.parent / "candidate").is_dir()
    ):
        raise BenchmarkPipelineError("Agent build candidate cannot be continued safely")
    try:
        source_result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BenchmarkPipelineError("Agent build candidate result is unreadable") from exc
    source_run_id = str(source_result.get("run_id") or "") if isinstance(
        source_result, Mapping
    ) else ""
    if (
        not isinstance(source_result, Mapping)
        or not source_run_id
        or source_result.get("task_id") != job.get("task_id")
        or not _SAFE_ID.fullmatch(source_run_id)
    ):
        raise BenchmarkPipelineError("Agent build candidate result is invalid")

    # auto_continue_rounds counts from each Continue: a build that used its rounds and is
    # continued with "6" gets six more, not none.
    job["auto_continued_rounds"] = 0
    _begin_continuation(
        job, root, result_path=result_path, source_run_id=source_run_id,
        display_name=descriptor.display_name, goal_mode=effective_goal_mode,
        harness_options=effective_options,
        completion_threshold_percent=completion_threshold_percent, timeout_seconds=timeout_seconds,
    )
    _launch(identifier, root)
    return _safe_projection(job)


def _reconcile_dead_worker(job: dict[str, Any], root: Path) -> bool:
    """End a running Agent build whose worker is gone; True when ``job`` changed (the caller saves).

    Cancelled when a cancel was requested, failed otherwise. The bound run stays, so Continue and
    Retry resume it. A job saved within the grace period is left alone: its worker may not hold
    the lease yet.
    """
    identifier = str(job.get("job_id") or "")
    if job.get("workflow_kind") != "agent_build" or job.get("status") not in ("running", "queued"):
        return False
    try:
        saved = datetime.fromisoformat(str(job.get("updated_at")).replace("Z", "+00:00"))
        starting = (datetime.now(timezone.utc) - saved).total_seconds() < _WORKER_START_GRACE_SECONDS
    except (TypeError, ValueError):
        starting = False
    if starting or _worker_is_active(identifier, root):
        return False
    cancelled = _cancel_requested(identifier, root)
    status = "cancelled" if cancelled else "failed"
    message = "Benchmark build cancelled" if cancelled else _WORKER_EXITED_MESSAGE
    stage = str(job.get("current_stage") or "")
    if stage in job.get("stages", {}):
        job["stages"][stage].update(status=status, message=message)
    if not cancelled:
        _append_error(job, stage, message)
    job.update(status=status, message=message, needs_review=None, cancellation_requested=cancelled)
    return True


def poll_benchmark_pipeline(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
    task_root: Path | None = None,
    verify_artifacts: bool = True,
) -> dict[str, Any]:
    """Return a frontend-safe job view; Agent builds resume only on Continue.

    Polling is intentionally read-only for terminal jobs. Artifact repair and
    new Agent queries require an explicit retry or continuation action; a page
    refresh must never reset completed evidence or launch another worker. A running
    build whose worker is gone is recorded as cancelled or failed (``_reconcile_dead_worker``).
    """

    identifier = _safe_id(job_id, "job_id")
    root = pipeline_root.resolve()
    if not _job_dir(identifier, root).is_dir():
        # The ledger lock below creates the job folder; a poll must not bring back a deleted build conversation's.
        raise BenchmarkPipelineError("benchmark pipeline job does not exist")
    created_session = False
    with _job_transaction(identifier, root):
        job = _load_job_unlocked(identifier, root)
        if not job.get("session_id"):
            job["session_id"] = _new_session_id()
            job["session_started_at"] = _now()
            _save_job_unlocked(job, root)
            created_session = True
        if task_root is not None:
            expected = Path(str(job["private"]["task_root"])).resolve()
            if expected != task_root.resolve():
                raise BenchmarkPipelineError("benchmark pipeline task root does not match")
        worker_exited = _reconcile_dead_worker(job, root)
        if worker_exited:
            _save_job_unlocked(job, root)
        projection = _safe_projection(job)
    if worker_exited:
        _append_session_event(job, root, "worker_exited", stage=str(job.get("current_stage") or ""),
                              message=job["message"])
    if job.get("workflow_kind") == "agent_build":
        projection["worker_active"] = _worker_is_active(identifier, root)
    if created_session:
        _append_session_event(
            job, root, "session_created", message="Benchmark session created"
        )
        _backfill_session(job, root)
    return projection


def cancel_benchmark_pipeline(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
) -> dict[str, Any]:
    """Request cooperative cancellation without deleting durable artifacts."""

    identifier = _safe_id(job_id, "job_id")
    root = pipeline_root.resolve()
    # One transaction: a worker saving its final state meanwhile is not overwritten by this request.
    with _job_transaction(identifier, root):
        job = _load_job_unlocked(identifier, root)
        if job.get("status") == "completed":
            return _safe_projection(job)
        _cancel_path(identifier, root).write_text("cancel\n", encoding="utf-8")
        job["cancellation_requested"] = True
        if _reconcile_dead_worker(job, root):
            pass  # no worker is left to honour the request: cancelled now
        elif job.get("status") != "running":
            stage = str(job.get("current_stage") or "")
            if stage in job.get("stages", {}):
                job["stages"][stage].update(
                    status="cancelled", message="Benchmark build cancelled"
                )
            job.update(
                status="cancelled",
                message="Benchmark build cancelled",
                needs_review=None,
            )
        else:
            job["message"] = "Cancellation requested"
        _save_job_unlocked(job, root)
    _append_session_event(
        job,
        root,
        "cancellation_requested",
        stage=str(job.get("current_stage") or ""),
        message=job["message"],
    )
    return _safe_projection(job)


def _pipeline_run_ids(job: Mapping[str, Any], job_dir: Path) -> tuple[str, ...]:
    """Collect candidate runs created by every retained attempt of one job."""

    values: set[str] = set()

    def add(value: object) -> None:
        run_id = str(value or "").strip()
        if run_id and _SAFE_ID.fullmatch(run_id):
            values.add(run_id)

    add(job.get("run_id"))
    reproduction = (job.get("stages") or {}).get("reproduction", {})
    if isinstance(reproduction, Mapping):
        add(reproduction.get("artifact_identity"))
        artifacts = reproduction.get("private_artifacts")
        if isinstance(artifacts, Mapping):
            add(artifacts.get("run_id"))
    for stage_path in job_dir.glob(
        f"{_SESSION_DIR_NAME}/*/{_SESSION_STAGE_DIR_NAME}/*-reproduction/stage.json"
    ):
        if stage_path.is_symlink() or not stage_path.is_file():
            continue
        try:
            retained = json.loads(stage_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(retained, Mapping):
            continue
        add(retained.get("artifact_identity"))
        artifacts = retained.get("artifacts")
        if isinstance(artifacts, Mapping):
            add(artifacts.get("run_id"))
    return tuple(sorted(values))


def list_agent_builds(
    task_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
    task_root: Path | None = None,
) -> tuple[dict[str, Any], ...]:
    """List every active Agent build project for a task, newest first."""

    identifier = _safe_id(task_id, "task_id")
    return list_agent_builds_by_task(
        (identifier,), pipeline_root=pipeline_root, task_root=task_root
    )[identifier]


def list_agent_builds_by_task(
    task_ids: Sequence[str],
    *,
    pipeline_root: Path = PIPELINE_ROOT,
    task_root: Path | None = None,
    latest_only: bool = False,
) -> dict[str, tuple[dict[str, Any], ...]]:
    """Scan jobs once, then poll selected tasks in their original order."""
    selected = dict.fromkeys(_safe_id(task_id, "task_id") for task_id in task_ids)
    pending: dict[str, list[str]] = {task_id: [] for task_id in selected}
    root = pipeline_root.resolve()
    if not selected or not root.is_dir() or root.is_symlink():
        return {task_id: () for task_id in selected}
    for directory in root.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            continue
        job_path = directory / "job.json"
        if job_path.is_symlink() or not job_path.is_file():
            continue
        try:
            job = _load_job(directory.name, root)
        except (BenchmarkPipelineError, OSError, ValueError):
            continue
        if (
            str(job.get("workflow_kind") or "") != "agent_build"
            or str(job.get("task_id") or "") not in selected
        ):
            continue
        if task_root is not None:
            private = job.get("private")
            if (
                not isinstance(private, Mapping)
                or Path(str(private.get("task_root") or "")).resolve()
                != task_root.resolve()
            ):
                continue
        pending[str(job["task_id"])].append(str(job["job_id"]))
    def newest(job):
        return str(job.get("started_at") or ""), str(job.get("job_id") or "")

    result = {}
    for task_id, job_ids in pending.items():
        builds = []
        for job_id in job_ids:
            try:
                build = poll_benchmark_pipeline(
                    job_id, pipeline_root=root, task_root=task_root, verify_artifacts=False,
                )
            except (BenchmarkPipelineError, OSError, ValueError):
                continue
            if not latest_only:
                builds.append(build)
            elif not builds or newest(build) > newest(builds[0]):
                builds[:] = [build]
        builds.sort(key=newest, reverse=True)
        result[task_id] = tuple(builds)
    return result


def _restart_job(
    job_id: str,
    *,
    pipeline_root: Path,
    task_root: Path | None,
    run_root: Path | None,
    allowed_statuses: set[str],
) -> dict[str, Any]:
    identifier = _safe_id(job_id, "job_id")
    root = pipeline_root.resolve()
    job = _load_job(identifier, root)
    _reconcile_dead_worker(job, root)  # saved below with the restart
    if str(job.get("status")) not in allowed_statuses:
        raise BenchmarkPipelineError("benchmark pipeline is not restartable in its current state")
    private = job["private"]
    if task_root is not None and Path(str(private["task_root"])).resolve() != task_root.resolve():
        raise BenchmarkPipelineError("benchmark pipeline task root does not match")
    if run_root is not None and Path(str(private["run_root"])).resolve() != run_root.resolve():
        raise BenchmarkPipelineError("benchmark pipeline run root does not match")
    _cancel_path(identifier, root).unlink(missing_ok=True)
    if _stage_complete(job, root):
        job.update(
            status="completed",
            current_stage="",
            progress=1.0,
            message=_completion_message(job),
            completed_at=job.get("completed_at") or _now(),
            cancellation_requested=False,
            needs_review=None,
        )
        _save_job(job, root)
        return _safe_projection(job)
    resume_goal_session = False
    if bool(job.get("goal_mode")):
        reproduction = (job.get("stages") or {}).get("reproduction")
        artifacts = reproduction.get("private_artifacts") if isinstance(
            reproduction, Mapping
        ) else None
        raw_result = str(artifacts.get("result_path") or "") if isinstance(
            artifacts, Mapping
        ) else ""
        if raw_result:
            retained_result = Path(raw_result)
            if not retained_result.is_absolute():
                retained_result = Path(str(private["run_root"])) / retained_result
            retained_result = retained_result.resolve()
            governed_runs = (
                Path(str(private["run_root"])).resolve() / str(job["task_id"])
            ).resolve()
            try:
                retained_payload = json.loads(retained_result.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                retained_payload = None
            retained_run_id = str(
                retained_payload.get("run_id") or ""
            ) if isinstance(retained_payload, Mapping) else ""
            if (
                retained_result.is_relative_to(governed_runs)
                and retained_result.name == "result.json"
                and retained_result.is_file()
                and not retained_result.is_symlink()
                and (retained_result.parent / "candidate").is_dir()
                and not (retained_result.parent / "candidate").is_symlink()
                and isinstance(retained_payload, Mapping)
                and retained_payload.get("task_id") == job.get("task_id")
                and retained_run_id
                and _SAFE_ID.fullmatch(retained_run_id)
            ):
                private["continuation_result_path"] = str(retained_result)
                job["parent_run_id"] = retained_run_id
                job["build_round"] = max(1, int(job.get("build_round") or 1)) + 1
                resume_goal_session = True
    _reset_stage(job)
    now = _now()
    job.update(
        status="running",
        current_stage=_STAGE,
        progress=0.0,
        message=_STAGE_LABELS[_STAGE],
        attempt=int(job.get("attempt") or 1) + 1,
        cancellation_requested=False,
        needs_review=None,
        completed_at=None,
    )
    if not resume_goal_session:
        job["session_id"] = _new_session_id()
        job["session_started_at"] = now
    _save_job(job, root)
    _append_session_event(
        job,
        root,
        "session_resumed" if resume_goal_session else "session_created",
        message=(
            "Agent build retry resumed in the same goal session"
            if resume_goal_session
            else "Benchmark retry session created"
        ),
    )
    _backfill_session(job, root)
    _launch(identifier, root)
    return _safe_projection(job)


def retry_benchmark_pipeline(
    job_id: str,
    *,
    pipeline_root: Path = PIPELINE_ROOT,
    task_root: Path = TASK_ROOT,
    run_root: Path = RUN_ROOT,
) -> dict[str, Any]:
    """Retry a failed, cancelled, or policy-blocked job from valid evidence."""

    return _restart_job(
        job_id,
        pipeline_root=pipeline_root,
        task_root=task_root,
        run_root=run_root,
        allowed_statuses={"failed", "cancelled", "needs_review"},
    )


__all__ = [
    "AGENT_BUILD_STAGES",
    "BENCHMARK_PIPELINE_API_VERSION",
    "BenchmarkPipelineError",
    "PIPELINE_ROOT",
    "PIPELINE_STAGES",
    "PipelineContext",
    "PipelineNeedsReview",
    "StageResult",
    "agent_build_job_id",
    "agent_build_log_paths",
    "cancel_benchmark_pipeline",
    "continue_agent_build",
    "list_agent_builds",
    "list_agent_builds_by_task",
    "poll_benchmark_pipeline",
    "read_agent_build_log",
    "read_agent_build_conversation",
    "read_agent_build_metrics",
    "retry_benchmark_pipeline",
    "start_agent_build",
]


if __name__ == "__main__":
    raise SystemExit(_cli_main())
