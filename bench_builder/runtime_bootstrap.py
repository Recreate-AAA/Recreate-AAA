"""Build and verify the local ProgramBench runtime images.

This module is the trusted backend for the frontend's one-click runtime setup.
Mutable build tags are used only as temporary Docker handles.  The persisted
profiles always contain the content IDs returned by ``docker image inspect``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from bench_builder.program_bench import (
    AGENT_PROFILE_PATH,
    BUILDER_PROFILE_PATH,
    PROJECT_ROOT,
    AgentProfile,
    BuilderProfile,
    ProgramBenchError,
    ProgramBenchTask,
    offline_codex_agent_profile,
    save_builder_profile,
    save_runtime_bundle,
)
from bench_builder.runtime_adapter import runtime_adapter_for_source


_IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_CONTAINER_ID = re.compile(r"[a-f0-9]{12,64}")
_MODEL_NAME = re.compile(r"[A-Za-z0-9._:/-]+")
_LOCKED_AGENT_ARGV_PREFIX = ("gbb-agent", "run", "--model")
_LOCKED_JUDGE_ARGV_PREFIX = ("gbb-agent", "judge", "--model")
_JUDGE_FRAME_POLICY = {
    "schema": "gamegym.evaluation-buckets.v1",
    "provider": "gamegym",
    "expose_input_trace": False,
}

_JUDGE_INFERENCE = {
    "temperature": 0.0,
    "seed": 0,
    "num_predict": 2048,
}
_DOCTOR_USER = "65532:65532"
_DOCTOR_MEMORY_MB = 1024
_DOCTOR_CPUS = 1.0
_DOCTOR_PIDS = 128
_DOCTOR_TMPFS = "/tmp:rw,noexec,nosuid,size=512m"
RUNTIME_LOCK_PATH = PROJECT_ROOT / ".gamedevbench" / "runtime-lock.json"
MODEL_STORE_ROOT = PROJECT_ROOT / "containers" / "offline-agent" / "model-store"
_RUNTIME_LOCK_SCHEMA = "program-bench.runtime-lock.v1"
_REQUIRED_DOCKERIGNORE = {
    ".git",
    ".venv",
    "**/.venv",
    ".gamedevbench",
    "dataset",
    "raw-dataset",
    "reference_repo",
    "outputs",
    "logs",
    ".env",
    ".env.*",
}
_IGNORED_CONTEXT_DIRECTORY_NAMES = {
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}


@dataclass(frozen=True)
class RuntimeImageReport:
    """Frontend-safe result for one local runtime image."""

    role: Literal["builder", "evaluator", "agent"]
    status: Literal["verified", "skipped", "failed", "pending"]
    image_id: str | None = None
    platform: str | None = None
    recipe_sha256: str | None = None
    context_sha256: str | None = None
    doctor_evidence: Mapping[str, Any] | None = None
    message: str = ""

    @property
    def ready(self) -> bool:
        return self.status in {"verified", "skipped"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "status": self.status,
            "image_id": self.image_id,
            "platform": self.platform,
            "recipe_sha256": self.recipe_sha256,
            "context_sha256": self.context_sha256,
            "doctor_evidence": dict(self.doctor_evidence or {}),
            "message": self.message,
        }


@dataclass(frozen=True)
class RuntimeBootstrapReport:
    """Typed, display-safe report returned by :func:`bootstrap_runtime_bundle`."""

    status: Literal["ready", "failed"]
    saved: bool
    builder_required: bool
    images: tuple[RuntimeImageReport, ...]
    message: str

    @property
    def succeeded(self) -> bool:
        return self.status == "ready" and self.saved

    def image(self, role: Literal["builder", "evaluator", "agent"]) -> RuntimeImageReport:
        return next(item for item in self.images if item.role == role)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "saved": self.saved,
            "builder_required": self.builder_required,
            "images": [item.to_dict() for item in self.images],
            "message": self.message,
        }


@dataclass(frozen=True)
class ReferenceRuntimeBootstrapReport:
    """Result of preparing the trusted reference-game browser runtime."""

    status: Literal["ready", "failed"]
    saved: bool
    builder_required: bool
    images: tuple[RuntimeImageReport, ...]
    message: str

    @property
    def succeeded(self) -> bool:
        return self.status == "ready" and self.saved

    def image(
        self, role: Literal["builder", "evaluator"]
    ) -> RuntimeImageReport:
        return next(item for item in self.images if item.role == role)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "saved": self.saved,
            "builder_required": self.builder_required,
            "images": [item.to_dict() for item in self.images],
            "message": self.message,
        }


@dataclass(frozen=True)
class OfflineModelInfo:
    """One complete model already present in the ignored Ollama store."""

    name: str
    stored_bytes: int
    blob_count: int
    manifest_sha256: str = ""
    capabilities: tuple[str, ...] = ()

    @property
    def vision_capable(self) -> bool:
        return "vision" in self.capabilities

    @property
    def recommended_memory_mb(self) -> int:
        stored_mb = self.stored_bytes / (1024 * 1024)
        estimate = max(4096, int(stored_mb * 1.25) + 2048)
        return ((estimate + 511) // 512) * 512


def _is_link_or_reparse(path: Path) -> bool:
    try:
        metadata = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise ProgramBenchError(f"cannot inspect offline model store entry: {exc}") from exc
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return path.is_symlink() or bool(
        reparse_flag and getattr(metadata, "st_file_attributes", 0) & reparse_flag
    )


def _offline_model_name(relative_manifest: Path) -> str:
    parts = list(relative_manifest.parts)
    if len(parts) < 4:
        raise ProgramBenchError("offline model manifest path is invalid")
    registry = parts.pop(0)
    tag = parts.pop()
    if registry == "registry.ollama.ai" and parts and parts[0] == "library":
        parts.pop(0)
    elif registry != "registry.ollama.ai":
        parts.insert(0, registry)
    name = f"{'/'.join(parts)}:{tag}"
    if not parts or not _MODEL_NAME.fullmatch(name):
        raise ProgramBenchError("offline model manifest has an invalid model name")
    return name


def discover_offline_models(
    model_store: str | Path = MODEL_STORE_ROOT,
) -> tuple[OfflineModelInfo, ...]:
    """Return complete, link-free Ollama models available for an offline image build."""

    root = Path(model_store)
    manifests = root / "manifests"
    blobs = root / "blobs"
    if not manifests.exists():
        return ()
    if not manifests.is_dir() or not blobs.is_dir():
        raise ProgramBenchError("offline model store must contain manifests/ and blobs/")
    for checked in (root, manifests, blobs):
        if _is_link_or_reparse(checked):
            raise ProgramBenchError("offline model store cannot contain links or reparse points")

    discovered: dict[str, OfflineModelInfo] = {}
    for manifest_path in sorted(manifests.rglob("*")):
        if _is_link_or_reparse(manifest_path):
            raise ProgramBenchError("offline model store cannot contain links or reparse points")
        if not manifest_path.is_file():
            continue
        try:
            manifest_bytes = manifest_path.read_bytes()
            payload = json.loads(manifest_bytes.decode("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProgramBenchError("offline model manifest is unreadable or invalid") from exc
        if not isinstance(payload, Mapping):
            raise ProgramBenchError("offline model manifest must be a JSON object")
        layers = payload.get("layers")
        if not isinstance(layers, list):
            raise ProgramBenchError("offline model manifest has no complete blob inventory")
        records = [payload.get("config"), *layers]
        if not records or any(not isinstance(item, Mapping) for item in records):
            raise ProgramBenchError("offline model manifest has no complete blob inventory")
        referenced: dict[str, int] = {}
        for record in records:
            digest = str(record.get("digest") or "")
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
                raise ProgramBenchError("offline model manifest has an invalid blob digest")
            blob = blobs / digest.replace(":", "-")
            if not blob.is_file() or _is_link_or_reparse(blob):
                raise ProgramBenchError("offline model manifest references a missing or unsafe blob")
            actual_size = blob.stat().st_size
            declared_size = record.get("size")
            if declared_size is not None and (
                isinstance(declared_size, bool)
                or not isinstance(declared_size, int)
                or declared_size != actual_size
            ):
                raise ProgramBenchError("offline model blob size does not match its manifest")
            referenced[digest] = actual_size
        name = _offline_model_name(manifest_path.relative_to(manifests))
        if name in discovered:
            raise ProgramBenchError(f"offline model is declared more than once: {name}")
        manifest_capabilities = payload.get("capabilities")
        has_declared_vision = (
            isinstance(manifest_capabilities, list)
            and "vision" in {str(item).casefold() for item in manifest_capabilities}
        )
        has_projector = any(
            str(record.get("mediaType") or "").casefold()
            in {
                "application/vnd.ollama.image.projector",
                "application/vnd.ollama.image.projector+gguf",
            }
            for record in records
        )
        discovered[name] = OfflineModelInfo(
            name=name,
            stored_bytes=sum(referenced.values()),
            blob_count=len(referenced),
            manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            capabilities=(("vision",) if has_declared_vision or has_projector else ()),
        )
    return tuple(discovered[name] for name in sorted(discovered))


def discover_host_ollama_store() -> Path | None:
    """Locate an existing host Ollama store without starting Ollama or downloading data."""

    configured = str(os.environ.get("OLLAMA_MODELS") or "").strip()
    candidates = [Path(configured).expanduser()] if configured else []
    candidates.append(Path.home() / ".ollama" / "models")
    for candidate in candidates:
        if not candidate.exists():
            continue
        if not candidate.is_dir() or _is_link_or_reparse(candidate):
            raise ProgramBenchError("host Ollama model store must be a direct directory")
        if (candidate / "manifests").is_dir() and (candidate / "blobs").is_dir():
            return candidate.resolve()
    return None


def _copy_model_store_file(source: Path, destination: Path) -> None:
    digest = hashlib.sha256()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as input_file, destination.open("wb") as output_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            digest.update(chunk)
            output_file.write(chunk)
        output_file.flush()
        os.fsync(output_file.fileno())
    if source.parent.name == "blobs" and re.fullmatch(r"sha256-[a-f0-9]{64}", source.name):
        expected = source.name.removeprefix("sha256-")
        if digest.hexdigest() != expected:
            raise ProgramBenchError("host Ollama model blob content does not match its digest")


def provision_offline_model_store(
    *,
    source_store: str | Path | None = None,
    target_store: str | Path = MODEL_STORE_ROOT,
) -> tuple[OfflineModelInfo, ...]:
    """Copy a complete host Ollama store into the repository-owned ignored build context."""

    raw_source = (
        Path(source_store).expanduser()
        if source_store is not None
        else discover_host_ollama_store()
    )
    if raw_source is None:
        raise ProgramBenchError("no existing host Ollama model store was detected")
    if not raw_source.is_dir() or _is_link_or_reparse(raw_source):
        raise ProgramBenchError("host Ollama model store must be a direct directory")
    source = raw_source.resolve()
    models = discover_offline_models(source)
    if not models:
        raise ProgramBenchError("host Ollama model store contains no complete models")
    raw_target = Path(target_store)
    if raw_target.exists() and (
        not raw_target.is_dir() or _is_link_or_reparse(raw_target)
    ):
        raise ProgramBenchError("offline model target must be a direct directory")
    target = raw_target.resolve()
    if source == target:
        return models
    if target == PROJECT_ROOT.resolve() or not target.is_relative_to(PROJECT_ROOT.resolve()):
        raise ProgramBenchError("offline model target must stay inside the repository")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".model-store-", dir=target.parent))
    backup = target.parent / f".{target.name}.backup"
    try:
        referenced_blobs: set[str] = set()
        source_manifests = source / "manifests"
        for source_path in sorted(source_manifests.rglob("*")):
            if _is_link_or_reparse(source_path):
                raise ProgramBenchError(
                    "host Ollama model store cannot contain links or reparse points"
                )
            destination = staging / "manifests" / source_path.relative_to(
                source_manifests
            )
            if source_path.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            elif source_path.is_file():
                try:
                    payload = json.loads(source_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ProgramBenchError(
                        "host Ollama model manifest changed during provisioning"
                    ) from exc
                layers = payload.get("layers") if isinstance(payload, Mapping) else None
                records = [payload.get("config"), *layers] if isinstance(layers, list) else []
                digests = [
                    str(record.get("digest") or "")
                    for record in records
                    if isinstance(record, Mapping)
                ]
                if len(digests) != len(records) or any(
                    not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
                    for digest in digests
                ):
                    raise ProgramBenchError(
                        "host Ollama model manifest changed during provisioning"
                    )
                referenced_blobs.update(digest.replace(":", "-") for digest in digests)
                _copy_model_store_file(source_path, destination)
        for blob_name in sorted(referenced_blobs):
            source_blob = source / "blobs" / blob_name
            if not source_blob.is_file() or _is_link_or_reparse(source_blob):
                raise ProgramBenchError(
                    "host Ollama model blob changed during provisioning"
                )
            _copy_model_store_file(source_blob, staging / "blobs" / blob_name)
        if target.is_dir():
            for control_name in (".gitignore", "README.md"):
                control = target / control_name
                if control.is_file() and not _is_link_or_reparse(control):
                    _copy_model_store_file(control, staging / control_name)
        copied_models = discover_offline_models(staging)
        if copied_models != models:
            raise ProgramBenchError("copied offline model store failed integrity validation")
        if backup.exists() and (
            not backup.is_dir() or _is_link_or_reparse(backup)
        ):
            raise ProgramBenchError("offline model backup path is unsafe")
        if backup.exists():
            shutil.rmtree(backup)
        if target.exists():
            target.replace(backup)
        staging.replace(target)
        if backup.exists():
            shutil.rmtree(backup)
        return copied_models
    except BaseException:
        if not target.exists() and backup.exists():
            backup.replace(target)
        raise
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


@dataclass(frozen=True)
class _CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def succeeded(self) -> bool:
        return self.returncode == 0 and not self.timed_out


@dataclass(frozen=True)
class _ImageRecipe:
    role: Literal["builder", "evaluator", "agent"]
    tag: str
    dockerfile: str
    owned_files: tuple[str, ...]
    doctor: tuple[str, ...]


_RECIPES = (
    _ImageRecipe(
        role="builder",
        tag="gbb/webgame-builder:local",
        dockerfile="containers/webgame-builder/Dockerfile",
        owned_files=("containers/webgame-builder/gbb-builder-doctor",),
        doctor=("gbb-builder-doctor",),
    ),
    _ImageRecipe(
        role="evaluator",
        tag="gbb/webgame-evaluator:local",
        dockerfile="containers/webgame-evaluator/Dockerfile",
        owned_files=("containers/webgame-evaluator/gbb-evaluator-doctor",),
        doctor=("gbb-evaluator-doctor",),
    ),
    _ImageRecipe(
        role="agent",
        tag="gbb/offline-agent:local",
        dockerfile="containers/offline-agent/Dockerfile",
        owned_files=(
            "containers/offline-agent/gbb-agent",
        ),
        doctor=("gbb-agent", "doctor"),
    ),
)


class _BootstrapFailure(RuntimeError):
    def __init__(self, role: str | None, message: str):
        super().__init__(message)
        self.role = role


def _run_command(
    command: Sequence[str], *, cwd: Path, timeout: int
) -> _CommandResult:
    try:
        process = subprocess.run(
            tuple(command),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return _CommandResult(
            124,
            str(exc.stdout or ""),
            str(exc.stderr or "command timed out"),
            True,
        )
    except OSError:
        return _CommandResult(127, "", "Docker executable is unavailable")
    return _CommandResult(process.returncode, process.stdout, process.stderr)


def _safe_text(value: object, *, task: ProgramBenchTask, limit: int = 1000) -> str:
    text = str(value or "").strip()
    replacements = (
        (str(task.package_dir.resolve()), "<task>"),
        (task.package_dir.resolve().as_posix(), "<task>"),
        (str(PROJECT_ROOT.resolve()), "<workspace>"),
        (PROJECT_ROOT.resolve().as_posix(), "<workspace>"),
    )
    for source, replacement in replacements:
        if source:
            text = text.replace(source, replacement)
    return text[-limit:]


def _failure_detail(result: _CommandResult, *, task: ProgramBenchTask) -> str:
    detail = result.stderr or result.stdout or "Docker command failed"
    if result.timed_out:
        detail = "Docker command timed out: " + detail
    return _safe_text(detail, task=task)


def _docker_preflight(task: ProgramBenchTask) -> None:
    result = _run_command(
        ("docker", "version", "--format", "{{json .Server}}"),
        cwd=PROJECT_ROOT,
        timeout=20,
    )
    if not result.succeeded:
        raise _BootstrapFailure(None, _failure_detail(result, task=task))
    try:
        server = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise _BootstrapFailure(None, "Docker daemon returned invalid server metadata") from exc
    if not isinstance(server, Mapping):
        raise _BootstrapFailure(None, "Docker daemon server metadata is unavailable")


def _recipe_sha256(recipe: _ImageRecipe) -> str:
    digest = hashlib.sha256()
    for relative in (recipe.dockerfile, *recipe.owned_files):
        path = (PROJECT_ROOT / relative).resolve()
        if not path.is_relative_to(PROJECT_ROOT.resolve()) or not path.is_file():
            raise _BootstrapFailure(recipe.role, f"runtime recipe is missing: {relative}")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _validate_dockerignore() -> Path:
    dockerignore = PROJECT_ROOT / ".dockerignore"
    if not dockerignore.is_file():
        raise _BootstrapFailure(None, "root .dockerignore is required for trusted builds")
    lines = {
        line.strip().replace("\\", "/").rstrip("/")
        for line in dockerignore.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    missing = sorted(_REQUIRED_DOCKERIGNORE - lines)
    if missing:
        raise _BootstrapFailure(
            None,
            "root .dockerignore is missing private build-context exclusions: "
            + ", ".join(missing),
        )
    return dockerignore


def _context_inputs(recipe: _ImageRecipe) -> tuple[Path, ...]:
    dockerignore = _validate_dockerignore()
    paths = {dockerignore.resolve()}
    paths.update(
        (PROJECT_ROOT / relative).resolve()
        for relative in (recipe.dockerfile, *recipe.owned_files)
    )
    roots: tuple[Path, ...] = ()
    if recipe.role == "evaluator":
        roots = (PROJECT_ROOT / "bench_builder", PROJECT_ROOT / "third_party" / "gamegym" / "GameDevGym")
    elif recipe.role == "agent":
        roots = (PROJECT_ROOT / "containers" / "offline-agent" / "model-store",)
    for root in roots:
        if not root.is_dir():
            raise _BootstrapFailure(recipe.role, "runtime build context is incomplete")
        for current, directory_names, file_names in os.walk(
            root, topdown=True, followlinks=False
        ):
            current_path = Path(current)
            retained_directories: list[str] = []
            for name in sorted(directory_names):
                path = current_path / name
                if name in _IGNORED_CONTEXT_DIRECTORY_NAMES:
                    continue
                if _is_link_or_reparse(path):
                    raise _BootstrapFailure(
                        recipe.role, "runtime build context cannot contain links"
                    )
                retained_directories.append(name)
            directory_names[:] = retained_directories
            for name in sorted(file_names):
                path = current_path / name
                if path.suffix == ".pyc":
                    continue
                if _is_link_or_reparse(path):
                    raise _BootstrapFailure(
                        recipe.role, "runtime build context cannot contain links"
                    )
                paths.add(path.resolve())
    return tuple(sorted(paths, key=lambda item: item.relative_to(PROJECT_ROOT).as_posix()))


def _context_sha256(recipe: _ImageRecipe) -> str:
    digest = hashlib.sha256()
    for path in _context_inputs(recipe):
        if not path.is_relative_to(PROJECT_ROOT.resolve()) or not path.is_file():
            raise _BootstrapFailure(recipe.role, "runtime build context escaped the repository")
        relative = path.relative_to(PROJECT_ROOT).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _inspect_image(recipe: _ImageRecipe, *, task: ProgramBenchTask) -> tuple[str, str]:
    inspected = _run_command(
        ("docker", "image", "inspect", recipe.tag),
        cwd=PROJECT_ROOT,
        timeout=30,
    )
    if not inspected.succeeded:
        raise _BootstrapFailure(recipe.role, _failure_detail(inspected, task=task))
    try:
        payload = json.loads(inspected.stdout)
    except json.JSONDecodeError as exc:
        raise _BootstrapFailure(recipe.role, "Docker image inspect returned invalid JSON") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != 1
        or not isinstance(payload[0], Mapping)
    ):
        raise _BootstrapFailure(recipe.role, "Docker image inspect returned no unique image")
    image_id = str(payload[0].get("Id") or "")
    if not _IMAGE_ID.fullmatch(image_id):
        raise _BootstrapFailure(recipe.role, "Docker image inspect returned no content ID")
    os_name = str(payload[0].get("Os") or "").strip().casefold()
    architecture = str(payload[0].get("Architecture") or "").strip().casefold()
    variant = str(payload[0].get("Variant") or "").strip().casefold()
    if not os_name or not architecture:
        raise _BootstrapFailure(recipe.role, "Docker image inspect returned no platform")
    platform = "/".join(part for part in (os_name, architecture, variant) if part)
    return image_id, platform


def _inspect_container(container_id: str, *, task: ProgramBenchTask) -> Mapping[str, Any]:
    inspected = _run_command(
        ("docker", "inspect", container_id), cwd=PROJECT_ROOT, timeout=30
    )
    if not inspected.succeeded:
        raise _BootstrapFailure(None, _failure_detail(inspected, task=task))
    try:
        payload = json.loads(inspected.stdout)
    except json.JSONDecodeError as exc:
        raise _BootstrapFailure(None, "Docker container inspect returned invalid JSON") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != 1
        or not isinstance(payload[0], Mapping)
    ):
        raise _BootstrapFailure(None, "Docker container inspect returned no unique container")
    return payload[0]


def _validate_tmpfs(value: object) -> bool:
    if not isinstance(value, Mapping) or set(value) != {"/tmp"}:
        return False
    options = {part.strip().casefold() for part in str(value["/tmp"]).split(",")}
    return {"rw", "noexec", "nosuid"}.issubset(options) and bool(
        {"size=512m", "size=536870912"} & options
    )


def _validate_doctor_container(
    payload: Mapping[str, Any],
    *,
    image_id: str,
    doctor: tuple[str, ...],
    post_exit: bool,
) -> None:
    config = payload.get("Config") if isinstance(payload.get("Config"), Mapping) else {}
    host = (
        payload.get("HostConfig")
        if isinstance(payload.get("HostConfig"), Mapping)
        else {}
    )
    state = payload.get("State") if isinstance(payload.get("State"), Mapping) else {}
    mounts = payload.get("Mounts")
    cap_drop = {str(item).upper() for item in host.get("CapDrop", [])}
    security = {str(item).casefold() for item in host.get("SecurityOpt", [])}
    command = tuple(str(item) for item in config.get("Cmd", []))
    base_valid = (
        str(payload.get("Image") or "") == image_id
        and str(config.get("Image") or "") == image_id
        and str(config.get("User") or "") == _DOCTOR_USER
        and command == doctor
        and host.get("NetworkMode") == "none"
        and host.get("IpcMode") == "none"
        and host.get("ReadonlyRootfs") is True
        and "ALL" in cap_drop
        and any(item.startswith("no-new-privileges") for item in security)
        and int(host.get("Memory") or 0) >= _DOCTOR_MEMORY_MB * 1024 * 1024
        and int(host.get("NanoCpus") or 0) >= int(_DOCTOR_CPUS * 1_000_000_000)
        and int(host.get("PidsLimit") or 0) >= _DOCTOR_PIDS
        and _validate_tmpfs(host.get("Tmpfs"))
        and isinstance(mounts, list)
        and not mounts
    )
    if not base_valid:
        raise _BootstrapFailure(None, "doctor container did not match the hardened policy")
    if post_exit:
        if (
            state.get("Status") != "exited"
            or state.get("Running") is not False
            or state.get("OOMKilled") is not False
            or state.get("Dead") is not False
            or int(state.get("ExitCode") if state.get("ExitCode") is not None else -1)
            != 0
        ):
            raise _BootstrapFailure(None, "runtime doctor did not exit successfully")
    elif state.get("Status") != "created" or state.get("Running") is not False:
        raise _BootstrapFailure(None, "doctor container was not inspected before start")


def _doctor_attestation(
    payload: Mapping[str, Any],
    *,
    image_id: str,
    doctor: tuple[str, ...],
    output: str,
) -> dict[str, Any]:
    host = payload["HostConfig"]
    state = payload["State"]
    return {
        "schema": "program-bench.runtime-doctor.v1",
        "status": "verified",
        "image_id": image_id,
        "command": list(doctor),
        "policy": {
            "user": _DOCTOR_USER,
            "network": host.get("NetworkMode"),
            "ipc": host.get("IpcMode"),
            "read_only": host.get("ReadonlyRootfs"),
            "cap_drop": list(host.get("CapDrop", [])),
            "security_opt": list(host.get("SecurityOpt", [])),
            "memory": host.get("Memory"),
            "nano_cpus": host.get("NanoCpus"),
            "pids_limit": host.get("PidsLimit"),
            "tmpfs": dict(host.get("Tmpfs", {})),
            "mounts": [],
        },
        "result": {
            "exit_code": state.get("ExitCode"),
            "oom_killed": state.get("OOMKilled"),
            "dead": state.get("Dead"),
            "output_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
        },
        "cleanup_confirmed": True,
    }


def _doctor_image(
    recipe: _ImageRecipe,
    *,
    image_id: str,
    model: str,
    task: ProgramBenchTask,
) -> tuple[str, Mapping[str, Any]]:
    doctor = recipe.doctor + (("--model", model) if recipe.role == "agent" else ())
    name = f"gbb-bootstrap-{recipe.role}-{uuid.uuid4().hex[:12]}"
    create = _run_command(
        (
            "docker",
            "create",
            "--name",
            name,
            "--user",
            _DOCTOR_USER,
            "--network",
            "none",
            "--ipc",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            str(_DOCTOR_CPUS),
            "--memory",
            f"{_DOCTOR_MEMORY_MB}m",
            "--pids-limit",
            str(_DOCTOR_PIDS),
            "--tmpfs",
            _DOCTOR_TMPFS,
            image_id,
            *doctor,
        ),
        cwd=PROJECT_ROOT,
        timeout=30,
    )
    container_id = create.stdout.strip().splitlines()[-1] if create.stdout.strip() else ""
    if not create.succeeded or not _CONTAINER_ID.fullmatch(container_id):
        raise _BootstrapFailure(recipe.role, _failure_detail(create, task=task))

    failure: _BootstrapFailure | None = None
    output = ""
    post: Mapping[str, Any] | None = None
    try:
        pre = _inspect_container(container_id, task=task)
        _validate_doctor_container(pre, image_id=image_id, doctor=doctor, post_exit=False)
        started = _run_command(
            ("docker", "start", "--attach", container_id),
            cwd=PROJECT_ROOT,
            timeout=180,
        )
        output = _safe_text(started.stdout, task=task)
        if not started.succeeded:
            raise _BootstrapFailure(recipe.role, _failure_detail(started, task=task))
        post = _inspect_container(container_id, task=task)
        _validate_doctor_container(post, image_id=image_id, doctor=doctor, post_exit=True)
    except _BootstrapFailure as exc:
        failure = _BootstrapFailure(recipe.role, str(exc))
    finally:
        removed = _run_command(
            ("docker", "rm", "--force", container_id),
            cwd=PROJECT_ROOT,
            timeout=30,
        )
        after = _run_command(
            ("docker", "inspect", container_id), cwd=PROJECT_ROOT, timeout=30
        )
        after_diagnostic = f"{after.stdout}\n{after.stderr}".casefold()
        cleanup_confirmed = (
            removed.succeeded
            and after.returncode == 1
            and container_id[:12].casefold() in after_diagnostic
            and (
                "no such object" in after_diagnostic
                or "no such container" in after_diagnostic
            )
        )
        if not cleanup_confirmed:
            failure = _BootstrapFailure(
                recipe.role, "doctor container cleanup could not be confirmed"
            )
    if failure is not None:
        raise failure
    safe_output = output or "doctor passed"
    if post is None:
        raise _BootstrapFailure(recipe.role, "runtime doctor retained no exit evidence")
    return safe_output, _doctor_attestation(
        post, image_id=image_id, doctor=doctor, output=safe_output
    )


def _build_and_verify(
    recipe: _ImageRecipe, *, model: str, task: ProgramBenchTask
) -> RuntimeImageReport:
    recipe_hash = _recipe_sha256(recipe)
    context_hash = _context_sha256(recipe)
    built = _run_command(
        (
            "docker",
            "build",
            "--platform",
            "linux/amd64",
            "--file",
            recipe.dockerfile,
            "--tag",
            recipe.tag,
            ".",
        ),
        cwd=PROJECT_ROOT,
        timeout=1800,
    )
    if not built.succeeded:
        raise _BootstrapFailure(recipe.role, _failure_detail(built, task=task))
    image_id, platform = _inspect_image(recipe, task=task)
    if platform != "linux/amd64":
        raise _BootstrapFailure(
            recipe.role, f"runtime image platform must be linux/amd64, found {platform}"
        )
    doctor_output, doctor_evidence = _doctor_image(
        recipe, image_id=image_id, model=model, task=task
    )
    return RuntimeImageReport(
        role=recipe.role,
        status="verified",
        image_id=image_id,
        platform=platform,
        recipe_sha256=recipe_hash,
        context_sha256=context_hash,
        doctor_evidence=doctor_evidence,
        message=doctor_output,
    )


def _initial_reports(builder_required: bool) -> list[RuntimeImageReport]:
    return [
        RuntimeImageReport(
            role=recipe.role,
            status=("pending" if builder_required or recipe.role != "builder" else "skipped"),
            message=(
                "build pending"
                if builder_required or recipe.role != "builder"
                else "static reference does not require a builder image"
            ),
        )
        for recipe in _RECIPES
    ]


def _json_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _lock_doctor_valid(
    evidence: Mapping[str, Any],
    *,
    image_id: str,
    expected_command: tuple[str, ...],
) -> bool:
    policy = evidence.get("policy") if isinstance(evidence.get("policy"), Mapping) else {}
    result = evidence.get("result") if isinstance(evidence.get("result"), Mapping) else {}
    return (
        evidence.get("schema") == "program-bench.runtime-doctor.v1"
        and evidence.get("status") == "verified"
        and evidence.get("image_id") == image_id
        and tuple(str(item) for item in evidence.get("command", [])) == expected_command
        and evidence.get("cleanup_confirmed") is True
        and policy.get("user") == _DOCTOR_USER
        and policy.get("network") == "none"
        and policy.get("ipc") == "none"
        and policy.get("read_only") is True
        and "ALL" in {str(item).upper() for item in policy.get("cap_drop", [])}
        and any(
            str(item).casefold().startswith("no-new-privileges")
            for item in policy.get("security_opt", [])
        )
        and int(policy.get("memory") or 0) >= _DOCTOR_MEMORY_MB * 1024 * 1024
        and int(policy.get("nano_cpus") or 0) >= int(_DOCTOR_CPUS * 1_000_000_000)
        and int(policy.get("pids_limit") or 0) >= _DOCTOR_PIDS
        and _validate_tmpfs(policy.get("tmpfs"))
        and policy.get("mounts") == []
        and result.get("exit_code") == 0
        and result.get("oom_killed") is False
        and result.get("dead") is False
        and bool(re.fullmatch(r"[a-f0-9]{64}", str(result.get("output_sha256") or "")))
    )


def _runtime_lock_payload(
    task: ProgramBenchTask,
    *,
    model: str,
    reports: Sequence[RuntimeImageReport],
    model_info: OfflineModelInfo | None = None,
    judge_info: OfflineModelInfo | None = None,
    judge_doctor_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if (
        model_info is None
        or model_info.name != model
        or not _SHA256.fullmatch(model_info.manifest_sha256)
    ):
        raise _BootstrapFailure(
            "agent", "verified agent model evidence is required for the runtime lock"
        )
    locked_agent_argv = [*_LOCKED_AGENT_ARGV_PREFIX, model]
    recipes = {recipe.role: recipe for recipe in _RECIPES}
    images: dict[str, Any] = {}
    for report in reports:
        if report.status == "skipped":
            images[report.role] = {"status": "skipped", "reason": report.message}
            continue
        if (
            report.status != "verified"
            or not report.image_id
            or not _IMAGE_ID.fullmatch(report.image_id)
            or report.platform != "linux/amd64"
            or not re.fullmatch(r"[a-f0-9]{64}", report.recipe_sha256 or "")
            or not re.fullmatch(r"[a-f0-9]{64}", report.context_sha256 or "")
            or not isinstance(report.doctor_evidence, Mapping)
            or report.doctor_evidence.get("status") != "verified"
        ):
            raise _BootstrapFailure(report.role, "verified runtime trust evidence is incomplete")
        recipe = recipes[report.role]
        evidence = dict(report.doctor_evidence)
        expected_command = recipe.doctor + (
            ("--model", model) if report.role == "agent" else ()
        )
        if not _lock_doctor_valid(
            evidence,
            image_id=report.image_id,
            expected_command=expected_command,
        ):
            raise _BootstrapFailure(report.role, "runtime doctor trust evidence is invalid")
        images[report.role] = {
            "status": "verified",
            "trust_source": "repository_recipe",
            "dockerfile": recipe.dockerfile,
            "build_context": ".",
            "image_id": report.image_id,
            "platform": report.platform,
            "recipe_sha256": report.recipe_sha256,
            "context_sha256": report.context_sha256,
            "doctor": evidence,
            "doctor_evidence_sha256": _json_sha256(evidence),
        }
    payload: dict[str, Any] = {
        "schema": _RUNTIME_LOCK_SCHEMA,
        "status": "verified",
        "runtime_engine": task.engine.casefold(),
        "offline_model": model,
        "agent_argv": locked_agent_argv,
        "agent_argv_sha256": _json_sha256({"argv": locked_agent_argv}),
        "images": images,
        "agent_model": {
            "name": model_info.name,
            "manifest_sha256": model_info.manifest_sha256,
            "capabilities": list(model_info.capabilities),
        },
    }
    if judge_info is None:
        payload["judge"] = {"status": "unconfigured"}
    else:
        agent_image = images.get("agent")
        image_id = (
            str(agent_image.get("image_id") or "")
            if isinstance(agent_image, Mapping)
            else ""
        )
        expected = (*_LOCKED_JUDGE_ARGV_PREFIX, judge_info.name)
        if (
            not judge_info.vision_capable
            or not _SHA256.fullmatch(judge_info.manifest_sha256)
            or not isinstance(judge_doctor_evidence, Mapping)
            or not _lock_doctor_valid(
                judge_doctor_evidence,
                image_id=image_id,
                expected_command=("gbb-agent", "doctor", "--model", judge_info.name),
            )
        ):
            raise _BootstrapFailure("agent", "judge model trust evidence is incomplete")
        payload["judge"] = {
            "status": "verified",
            "model": judge_info.name,
            "capabilities": list(judge_info.capabilities),
            "model_manifest_sha256": judge_info.manifest_sha256,
            "image_role": "agent",
            "image_id": image_id,
            "argv": list(expected),
            "frame_policy": dict(_JUDGE_FRAME_POLICY),
            "frame_policy_sha256": _json_sha256(_JUDGE_FRAME_POLICY),
            "inference": dict(_JUDGE_INFERENCE),
            "inference_sha256": _json_sha256(_JUDGE_INFERENCE),
            "doctor": dict(judge_doctor_evidence),
            "doctor_evidence_sha256": _json_sha256(judge_doctor_evidence),
        }
    return payload


def _reference_runtime_lock_payload(
    task: ProgramBenchTask,
    builder: RuntimeImageReport,
    evaluator: RuntimeImageReport,
) -> dict[str, Any]:
    """Create a partial lock for repository-owned reference browser trust."""

    recipes = {recipe.role: recipe for recipe in _RECIPES}
    adapter = runtime_adapter_for_source(task.engine)
    planner = getattr(adapter, "plan_reference_build", None)
    plan = planner(project=task.reference_dir) if callable(planner) else None
    builder_required = plan is None or plan.strategy != "static-copy"
    if builder_required:
        builder_record = _verified_repository_image_record(
            builder, recipes["builder"]
        )
    else:
        if (
            builder.role != "builder"
            or builder.status != "skipped"
            or builder.image_id is not None
        ):
            raise _BootstrapFailure(
                "builder", "static reference builder trust evidence is invalid"
            )
        builder_record = {"status": "skipped", "reason": builder.message}

    if evaluator.role != "evaluator" or evaluator.status != "verified":
        raise _BootstrapFailure(
            "evaluator", "verified evaluator runtime trust evidence is incomplete"
        )
    evaluator_record = _verified_repository_image_record(
        evaluator, recipes["evaluator"]
    )
    return {
        "schema": _RUNTIME_LOCK_SCHEMA,
        "status": "reference_ready",
        "scope": "reference_builder_browser",
        "runtime_engine": task.engine.casefold(),
        "images": {
            "builder": builder_record,
            "evaluator": evaluator_record,
        },
    }


def _verified_repository_image_record(
    report: RuntimeImageReport,
    recipe: _ImageRecipe,
) -> dict[str, Any]:
    evidence = (
        dict(report.doctor_evidence)
        if isinstance(report.doctor_evidence, Mapping)
        else {}
    )
    if (
        report.role != recipe.role
        or report.status != "verified"
        or not report.image_id
        or not _IMAGE_ID.fullmatch(report.image_id)
        or report.platform != "linux/amd64"
        or not re.fullmatch(r"[a-f0-9]{64}", report.recipe_sha256 or "")
        or not re.fullmatch(r"[a-f0-9]{64}", report.context_sha256 or "")
        or not _lock_doctor_valid(
            evidence,
            image_id=report.image_id,
            expected_command=recipe.doctor,
        )
    ):
        raise _BootstrapFailure(
            recipe.role,
            f"verified {recipe.role} runtime trust evidence is incomplete",
        )
    return {
        "status": "verified",
        "trust_source": "repository_recipe",
        "dockerfile": recipe.dockerfile,
        "build_context": ".",
        "image_id": report.image_id,
        "platform": report.platform,
        "recipe_sha256": report.recipe_sha256,
        "context_sha256": report.context_sha256,
        "doctor": evidence,
        "doctor_evidence_sha256": _json_sha256(evidence),
    }


def _load_reference_compatible_lock(
    task: ProgramBenchTask,
    runtime_lock: str | Path,
) -> dict[str, Any]:
    lock_path = Path(runtime_lock)
    if not lock_path.is_file() or lock_path.is_symlink():
        raise ProgramBenchError("trusted reference runtime lock is missing")
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProgramBenchError(f"trusted reference runtime lock is invalid: {exc}") from exc
    status = payload.get("status") if isinstance(payload, Mapping) else None
    images = payload.get("images") if isinstance(payload, Mapping) else None
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema") != _RUNTIME_LOCK_SCHEMA
        or status not in {"reference_ready", "verified"}
        or payload.get("runtime_engine") != task.engine.casefold()
        or not isinstance(images, Mapping)
        or (
            status == "reference_ready"
            and (
                payload.get("scope") != "reference_builder_browser"
                or set(images) != {"builder", "evaluator"}
            )
        )
    ):
        raise ProgramBenchError("trusted reference runtime lock does not match this runtime")
    return dict(payload)


def _reusable_reference_runtime_reports(
    task: ProgramBenchTask,
    *,
    builder_required: bool,
    runtime_lock: str | Path,
) -> dict[Literal["builder", "evaluator"], RuntimeImageReport] | None:
    """Recover current builder/evaluator reports from a partial trusted lock.

    A partial reference lock is a cache of already completed repository-recipe
    builds and hardened doctors.  It is reusable only as an all-or-nothing pair:
    any missing, stale, or tampered evidence falls back to the normal rebuild
    path.  Expected cache misses deliberately do not surface as bootstrap errors.
    """

    try:
        payload = _load_reference_compatible_lock(task, runtime_lock)
        if payload.get("status") != "reference_ready":
            return None
        images = payload.get("images")
        if not isinstance(images, Mapping):
            return None

        recovered: dict[
            Literal["builder", "evaluator"], RuntimeImageReport
        ] = {}
        for role in ("builder", "evaluator"):
            record = images.get(role)
            if role == "builder" and not builder_required:
                if (
                    not isinstance(record, Mapping)
                    or set(record) != {"status", "reason"}
                    or record.get("status") != "skipped"
                    or not str(record.get("reason") or "").strip()
                ):
                    return None
                recovered[role] = RuntimeImageReport(
                    role=role,
                    status="skipped",
                    message=str(record["reason"]),
                )
                continue

            if not isinstance(record, Mapping):
                return None
            image_id = str(record.get("image_id") or "")
            _validate_locked_repository_image(
                payload,
                role=role,
                image_id=image_id,
            )
            evidence = record.get("doctor")
            if not isinstance(evidence, Mapping):
                return None
            recovered[role] = RuntimeImageReport(
                role=role,
                status="verified",
                image_id=image_id,
                platform=str(record.get("platform") or ""),
                recipe_sha256=str(record.get("recipe_sha256") or ""),
                context_sha256=str(record.get("context_sha256") or ""),
                doctor_evidence=dict(evidence),
                message="reused verified reference runtime evidence",
            )
        return recovered
    except (ProgramBenchError, _BootstrapFailure, OSError, ValueError, TypeError):
        return None


def _validate_locked_repository_image(
    payload: Mapping[str, Any],
    *,
    role: Literal["builder", "evaluator"],
    image_id: str,
) -> None:
    recipes = {recipe.role: recipe for recipe in _RECIPES}
    recipe = recipes[role]
    images = payload.get("images")
    record = images.get(role) if isinstance(images, Mapping) else None
    evidence = record.get("doctor") if isinstance(record, Mapping) else None
    try:
        recipe_sha256 = _recipe_sha256(recipe)
        context_sha256 = _context_sha256(recipe)
    except _BootstrapFailure as exc:
        raise ProgramBenchError(
            f"trusted {role} runtime evidence is stale or invalid: {exc}"
        ) from exc
    if (
        not _IMAGE_ID.fullmatch(str(image_id))
        or not isinstance(record, Mapping)
        or record.get("status") != "verified"
        or record.get("trust_source") != "repository_recipe"
        or record.get("dockerfile") != recipe.dockerfile
        or record.get("build_context") != "."
        or record.get("image_id") != image_id
        or record.get("platform") != "linux/amd64"
        or record.get("recipe_sha256") != recipe_sha256
        or record.get("context_sha256") != context_sha256
        or not isinstance(evidence, Mapping)
        or record.get("doctor_evidence_sha256") != _json_sha256(evidence)
        or not _lock_doctor_valid(
            evidence,
            image_id=image_id,
            expected_command=recipe.doctor,
        )
    ):
        raise ProgramBenchError(
            f"trusted {role} runtime evidence is stale or invalid"
        )


def validate_reference_runtime_lock(
    task: ProgramBenchTask,
    *,
    builder_image: str,
    runtime_lock: str | Path = RUNTIME_LOCK_PATH,
) -> dict[str, Any]:
    """Validate builder trust from either a partial or full runtime lock."""

    payload = _load_reference_compatible_lock(task, runtime_lock)
    _validate_locked_repository_image(
        payload,
        role="builder",
        image_id=builder_image,
    )
    return payload


def validate_reference_browser_runtime_lock(
    task: ProgramBenchTask,
    *,
    evaluator_image: str,
    builder_image: str | None = None,
    runtime_lock: str | Path = RUNTIME_LOCK_PATH,
) -> dict[str, Any]:
    """Validate the isolated reference browser from a partial or full lock."""

    payload = _load_reference_compatible_lock(task, runtime_lock)
    _validate_locked_repository_image(
        payload,
        role="evaluator",
        image_id=evaluator_image,
    )

    adapter = runtime_adapter_for_source(task.engine)
    planner = getattr(adapter, "plan_reference_build", None)
    plan = planner(project=task.reference_dir) if callable(planner) else None
    builder_required = plan is None or plan.strategy != "static-copy"
    if builder_required:
        if builder_image is None:
            raise ProgramBenchError("trusted builder runtime evidence is required")
        _validate_locked_repository_image(
            payload,
            role="builder",
            image_id=builder_image,
        )
    else:
        images = payload.get("images")
        builder = images.get("builder") if isinstance(images, Mapping) else None
        if builder_image is not None or not isinstance(builder, Mapping) or (
            builder.get("status") != "skipped"
            or not str(builder.get("reason") or "").strip()
        ):
            raise ProgramBenchError(
                "trusted static reference builder evidence is stale or invalid"
            )
    return payload


def validate_runtime_lock(
    task: ProgramBenchTask,
    *,
    agent_image: str | None = None,
    agent_argv: Sequence[str] | None = None,
    evaluator_image: str | None = None,
    builder_image: str | None = None,
    judge_model: str | None = None,
    judge_argv: Sequence[str] | None = None,
    require_judge: bool = False,
    runtime_lock: str | Path = RUNTIME_LOCK_PATH,
) -> dict[str, Any]:
    """Revalidate repository recipes, doctor evidence, and selected content IDs."""

    lock_path = Path(runtime_lock)
    if not lock_path.is_file() or lock_path.is_symlink():
        raise ProgramBenchError("trusted runtime lock is missing")
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProgramBenchError(f"trusted runtime lock is invalid: {exc}") from exc
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema") != _RUNTIME_LOCK_SCHEMA
        or payload.get("status") != "verified"
        or payload.get("runtime_engine") != task.engine.casefold()
        or not isinstance(payload.get("images"), Mapping)
    ):
        raise ProgramBenchError("trusted runtime lock does not match this runtime")
    model = str(payload.get("offline_model") or "")
    if not _MODEL_NAME.fullmatch(model):
        raise ProgramBenchError("trusted runtime lock has an invalid offline model")
    locked_agent_argv = (*_LOCKED_AGENT_ARGV_PREFIX, model)
    if tuple(str(item) for item in payload.get("agent_argv", ())) != locked_agent_argv:
        raise ProgramBenchError("trusted runtime lock has an invalid agent argv")
    if payload.get("agent_argv_sha256") != _json_sha256(
        {"argv": list(locked_agent_argv)}
    ):
        raise ProgramBenchError("trusted runtime lock has an invalid agent argv digest")
    if agent_argv is not None and tuple(str(item) for item in agent_argv) != locked_agent_argv:
        raise ProgramBenchError(
            "agent argv does not match the trusted runtime lock offline model"
        )
    agent_model = payload.get("agent_model")
    if (
        not isinstance(agent_model, Mapping)
        or agent_model.get("name") != model
        or not _SHA256.fullmatch(str(agent_model.get("manifest_sha256") or ""))
        or not isinstance(agent_model.get("capabilities"), list)
    ):
        raise ProgramBenchError("trusted runtime lock has invalid agent model evidence")
    expected_images = {
        "builder": builder_image,
        "evaluator": evaluator_image,
        "agent": agent_image,
    }
    recipes = {recipe.role: recipe for recipe in _RECIPES}
    for role, expected_image in expected_images.items():
        if expected_image is None:
            continue
        record = payload["images"].get(role)
        recipe = recipes[role]
        if not isinstance(record, Mapping):
            raise ProgramBenchError(f"trusted {role} runtime evidence is missing")
        evidence = record.get("doctor")
        expected_command = recipe.doctor + (("--model", model) if role == "agent" else ())
        if (
            record.get("status") != "verified"
            or record.get("trust_source") != "repository_recipe"
            or record.get("dockerfile") != recipe.dockerfile
            or record.get("build_context") != "."
            or record.get("image_id") != expected_image
            or record.get("platform") != "linux/amd64"
            or record.get("recipe_sha256") != _recipe_sha256(recipe)
            or record.get("context_sha256") != _context_sha256(recipe)
            or not isinstance(evidence, Mapping)
            or record.get("doctor_evidence_sha256") != _json_sha256(evidence)
            or not _lock_doctor_valid(
                evidence,
                image_id=expected_image,
                expected_command=expected_command,
            )
        ):
            raise ProgramBenchError(f"trusted {role} runtime evidence is stale or invalid")
    judge = payload.get("judge")
    if require_judge or judge_model is not None or judge_argv is not None:
        agent_record = payload["images"].get("agent")
        locked_agent_image = (
            str(agent_record.get("image_id") or "")
            if isinstance(agent_record, Mapping)
            else ""
        )
        if not isinstance(judge, Mapping) or judge.get("status") != "verified":
            raise ProgramBenchError("trusted runtime lock has no verified offline vision judge")
        locked_judge_model = str(judge.get("model") or "")
        locked_judge_argv = (*_LOCKED_JUDGE_ARGV_PREFIX, locked_judge_model)
        evidence = judge.get("doctor")
        if (
            not _MODEL_NAME.fullmatch(locked_judge_model)
            or "vision" not in {str(item) for item in judge.get("capabilities", [])}
            or not _SHA256.fullmatch(str(judge.get("model_manifest_sha256") or ""))
            or judge.get("image_role") != "agent"
            or judge.get("image_id") != locked_agent_image
            or tuple(str(item) for item in judge.get("argv", ())) != locked_judge_argv
            or judge.get("frame_policy") != _JUDGE_FRAME_POLICY
            or judge.get("frame_policy_sha256") != _json_sha256(_JUDGE_FRAME_POLICY)
            or judge.get("inference") != _JUDGE_INFERENCE
            or judge.get("inference_sha256") != _json_sha256(_JUDGE_INFERENCE)
            or not isinstance(evidence, Mapping)
            or judge.get("doctor_evidence_sha256") != _json_sha256(evidence)
            or not _lock_doctor_valid(
                evidence,
                image_id=locked_agent_image,
                expected_command=("gbb-agent", "doctor", "--model", locked_judge_model),
            )
        ):
            raise ProgramBenchError("trusted offline vision judge evidence is stale or invalid")
        if judge_model is not None and judge_model != locked_judge_model:
            raise ProgramBenchError("judge model does not match the trusted runtime lock")
        if judge_argv is not None and tuple(str(item) for item in judge_argv) != locked_judge_argv:
            raise ProgramBenchError("judge argv does not match the trusted runtime lock")
    return dict(payload)


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}-", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _restore_files(originals: Mapping[Path, bytes | None]) -> None:
    for path, content in originals.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            _atomic_write(path, content)


def _save_verified_bundle(
    task: ProgramBenchTask,
    *,
    builder_profile: BuilderProfile | None,
    evaluator_image: str,
    agent_profile: AgentProfile,
    builder_registry: Path,
    agent_registry: Path,
    runtime_lock: Path,
    lock_payload: Mapping[str, Any],
) -> None:
    targets = (builder_registry, agent_registry, task.manifest_path, runtime_lock)
    originals = {
        path: path.read_bytes() if path.is_file() else None for path in targets
    }
    try:
        _atomic_write(
            runtime_lock,
            (json.dumps(lock_payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        save_runtime_bundle(
            task,
            builder_profile=builder_profile,
            evaluator_image=evaluator_image,
            agent_profile=agent_profile,
            builder_registry=builder_registry,
            agent_registry=agent_registry,
        )
    except (OSError, ProgramBenchError, ValueError):
        _restore_files(originals)
        raise


def _save_verified_reference_runtime(
    task: ProgramBenchTask,
    *,
    builder_profile: BuilderProfile | None,
    evaluator_image: str,
    builder_registry: Path,
    runtime_lock: Path,
    lock_payload: Mapping[str, Any],
) -> None:
    targets = (builder_registry, task.manifest_path, runtime_lock)
    originals = {
        path: path.read_bytes() if path.is_file() else None for path in targets
    }
    try:
        _atomic_write(
            runtime_lock,
            (json.dumps(lock_payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        if builder_profile is not None:
            save_builder_profile(builder_profile, builder_registry)
        _save_reference_evaluator_image(task, evaluator_image)
    except (OSError, ProgramBenchError, ValueError):
        _restore_files(originals)
        raise


def _save_reference_evaluator_image(
    task: ProgramBenchTask,
    evaluator_image: str,
) -> None:
    image = str(evaluator_image).strip()
    if not _IMAGE_ID.fullmatch(image):
        raise ProgramBenchError("evaluator image must use an immutable digest")
    manifest = json.loads(json.dumps(task.manifest))
    evaluator = manifest.get("evaluator")
    if not isinstance(evaluator, dict):
        raise ProgramBenchError("task manifest evaluator must be an object")
    previous = evaluator.get("image")
    evaluator["image"] = image
    if previous != image:
        manifest.pop("calibration", None)
        manifest.pop("finalization", None)
        manifest["agent_ready"] = False
    _atomic_write(
        task.manifest_path,
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )


def bootstrap_reference_runtime(
    task: ProgramBenchTask,
    *,
    builder_registry: str | Path = BUILDER_PROFILE_PATH,
    runtime_lock: str | Path = RUNTIME_LOCK_PATH,
) -> ReferenceRuntimeBootstrapReport:
    """Prepare the reference browser without requiring an offline Agent model.

    The evaluator image is required for isolated browser playback.  The builder
    image is additionally required only for references with an npm build plan.
    A later full bootstrap replaces this partial lock after Agent verification.
    """

    reports = [
        RuntimeImageReport(
            role="builder",
            status="pending",
            message="reference builder verification pending",
        ),
        RuntimeImageReport(
            role="evaluator",
            status="pending",
            message="reference browser verification pending",
        ),
    ]
    if task.engine.casefold() != "webgame":
        return ReferenceRuntimeBootstrapReport(
            status="failed",
            saved=False,
            builder_required=True,
            images=tuple(reports),
            message="local reference runtime bootstrap currently supports WebGame tasks only",
        )

    adapter = runtime_adapter_for_source(task.engine)
    planner = getattr(adapter, "plan_reference_build", None)
    plan = planner(project=task.reference_dir) if callable(planner) else None
    builder_required = plan is None or plan.strategy != "static-copy"
    if not builder_required:
        reports[0] = RuntimeImageReport(
            role="builder",
            status="skipped",
            message="static reference does not require a builder image",
        )

    try:
        _docker_preflight(task)
        for recipe in _RECIPES:
            if recipe.role == "agent" or (
                recipe.role == "builder" and not builder_required
            ):
                continue
            verified = _build_and_verify(recipe, model="", task=task)
            index = next(
                i for i, item in enumerate(reports) if item.role == recipe.role
            )
            reports[index] = verified

        builder = next(item for item in reports if item.role == "builder")
        evaluator = next(item for item in reports if item.role == "evaluator")
        if (builder_required and not builder.image_id) or not evaluator.image_id:
            raise _BootstrapFailure(
                None, "reference runtime verification did not produce all image IDs"
            )
        profile = (
            BuilderProfile(
                profile_id="local-webgame-builder",
                display_name="Local WebGame builder",
                image=str(builder.image_id),
                enabled=True,
                runtime_engines=(task.engine.casefold(),),
                allowed_registries=("https://registry.npmjs.org/",),
            )
            if builder_required
            else None
        )
        lock_payload = _reference_runtime_lock_payload(task, builder, evaluator)
        _save_verified_reference_runtime(
            task,
            builder_profile=profile,
            evaluator_image=str(evaluator.image_id),
            builder_registry=Path(builder_registry),
            runtime_lock=Path(runtime_lock),
            lock_payload=lock_payload,
        )
    except (_BootstrapFailure, ProgramBenchError, OSError, ValueError) as exc:
        failed_role = exc.role if isinstance(exc, _BootstrapFailure) else None
        message = _safe_text(exc, task=task) or "reference runtime bootstrap failed"
        if failed_role in {"builder", "evaluator"}:
            index = next(
                i for i, item in enumerate(reports) if item.role == failed_role
            )
            prior = reports[index]
            reports[index] = RuntimeImageReport(
                role=prior.role,
                status="failed",
                image_id=prior.image_id,
                platform=prior.platform,
                recipe_sha256=prior.recipe_sha256,
                context_sha256=prior.context_sha256,
                doctor_evidence=prior.doctor_evidence,
                message=message,
            )
        return ReferenceRuntimeBootstrapReport(
            status="failed",
            saved=False,
            builder_required=builder_required,
            images=tuple(reports),
            message=message,
        )

    return ReferenceRuntimeBootstrapReport(
        status="ready",
        saved=True,
        builder_required=builder_required,
        images=tuple(reports),
        message="reference browser runtime verified and saved",
    )


def bootstrap_runtime_bundle(
    task: ProgramBenchTask,
    *,
    model: str,
    judge_model: str | None = None,
    require_judge: bool = False,
    builder_registry: str | Path = BUILDER_PROFILE_PATH,
    agent_registry: str | Path = AGENT_PROFILE_PATH,
    runtime_lock: str | Path = RUNTIME_LOCK_PATH,
) -> RuntimeBootstrapReport:
    """Build, attest, and atomically save the local runtime bundle.

    All expected operational failures are returned as a safe report so the
    frontend can display them directly.  No profile or task runtime setting is
    saved until every required image has passed its hardened doctor.
    """

    model_name = str(model).strip()
    judge_model_name = str(judge_model or "").strip()
    if not _MODEL_NAME.fullmatch(model_name):
        return RuntimeBootstrapReport(
            status="failed",
            saved=False,
            builder_required=True,
            images=tuple(_initial_reports(True)),
            message="offline model name contains unsupported characters",
        )
    if task.engine.casefold() != "webgame":
        return RuntimeBootstrapReport(
            status="failed",
            saved=False,
            builder_required=True,
            images=tuple(_initial_reports(True)),
            message="local runtime bootstrap currently supports WebGame tasks only",
        )

    adapter = runtime_adapter_for_source(task.engine)
    planner = getattr(adapter, "plan_reference_build", None)
    plan = planner(project=task.reference_dir) if callable(planner) else None
    builder_required = plan is None or plan.strategy != "static-copy"
    reports = _initial_reports(builder_required)
    try:
        available_models = {item.name: item for item in discover_offline_models()}
        model_info = available_models.get(model_name)
        if model_info is None:
            raise _BootstrapFailure(
                "agent",
                "requested model is absent from the offline model store; no download was attempted",
            )
        judge_info = available_models.get(judge_model_name) if judge_model_name else None
        if require_judge and not judge_model_name:
            raise _BootstrapFailure(
                "agent", "a vision-capable offline judge model is required"
            )
        if judge_model_name and judge_info is None:
            raise _BootstrapFailure(
                "agent",
                "requested judge model is absent from the offline model store; no download was attempted",
            )
        if judge_info is not None and not judge_info.vision_capable:
            raise _BootstrapFailure(
                "agent", "offline judge model must be conservatively verified as vision-capable"
            )
        _docker_preflight(task)
        reusable_reference = _reusable_reference_runtime_reports(
            task,
            builder_required=builder_required,
            runtime_lock=runtime_lock,
        )
        if reusable_reference is not None:
            for role, reused in reusable_reference.items():
                reports[
                    next(i for i, item in enumerate(reports) if item.role == role)
                ] = reused
        for recipe in _RECIPES:
            if recipe.role == "builder" and not builder_required:
                continue
            if reusable_reference is not None and recipe.role in reusable_reference:
                continue
            verified = _build_and_verify(recipe, model=model_name, task=task)
            reports[next(i for i, item in enumerate(reports) if item.role == recipe.role)] = verified

        builder_image = next(
            (item.image_id for item in reports if item.role == "builder"), None
        )
        evaluator_image = next(
            (item.image_id for item in reports if item.role == "evaluator"), None
        )
        agent_image = next(
            (item.image_id for item in reports if item.role == "agent"), None
        )
        if (builder_required and not builder_image) or not evaluator_image or not agent_image:
            raise _BootstrapFailure(None, "runtime verification did not produce all image IDs")
        builder_profile = (
            BuilderProfile(
                profile_id="local-webgame-builder",
                display_name="Local WebGame builder",
                image=builder_image,
                enabled=True,
                runtime_engines=(task.engine.casefold(),),
                allowed_registries=("https://registry.npmjs.org/",),
            )
            if builder_required
            else None
        )
        agent_profile: AgentProfile = offline_codex_agent_profile(
            profile_id="local-offline-agent",
            display_name=f"Local offline Agent ({model_name})",
            image=agent_image,
            runtime_engine=task.engine,
            model=model_name,
        )
        judge_doctor_evidence: Mapping[str, Any] | None = None
        if judge_info is not None:
            agent_report = next(item for item in reports if item.role == "agent")
            if judge_info.name == model_name:
                judge_doctor_evidence = agent_report.doctor_evidence
            else:
                agent_recipe = next(item for item in _RECIPES if item.role == "agent")
                _message, judge_doctor_evidence = _doctor_image(
                    agent_recipe,
                    image_id=str(agent_image),
                    model=judge_info.name,
                    task=task,
                )
        lock_payload = _runtime_lock_payload(
            task,
            model=model_name,
            reports=reports,
            model_info=model_info,
            judge_info=judge_info,
            judge_doctor_evidence=judge_doctor_evidence,
        )
        _save_verified_bundle(
            task,
            builder_profile=builder_profile,
            evaluator_image=evaluator_image,
            agent_profile=agent_profile,
            builder_registry=Path(builder_registry),
            agent_registry=Path(agent_registry),
            runtime_lock=Path(runtime_lock),
            lock_payload=lock_payload,
        )
    except (_BootstrapFailure, ProgramBenchError, OSError, ValueError) as exc:
        failed_role = exc.role if isinstance(exc, _BootstrapFailure) else None
        message = _safe_text(exc, task=task) or "runtime bootstrap failed"
        if failed_role:
            index = next(i for i, item in enumerate(reports) if item.role == failed_role)
            prior = reports[index]
            reports[index] = RuntimeImageReport(
                role=prior.role,
                status="failed",
                image_id=prior.image_id,
                platform=prior.platform,
                recipe_sha256=prior.recipe_sha256,
                message=message,
            )
        return RuntimeBootstrapReport(
            status="failed",
            saved=False,
            builder_required=builder_required,
            images=tuple(reports),
            message=message,
        )

    return RuntimeBootstrapReport(
        status="ready",
        saved=True,
        builder_required=builder_required,
        images=tuple(reports),
        message="local runtime bundle verified and saved",
    )
