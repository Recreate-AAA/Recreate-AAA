from __future__ import annotations

import importlib.util
import importlib.metadata
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlencode, urlsplit, urlunsplit


@dataclass(frozen=True)
class RuntimeCapabilityRecord:
    adapter_id: str
    source_engines: tuple[str, ...]
    runtime_engine: str
    supports_scaffold: bool
    supports_launch: bool
    supports_record: bool
    supports_replay: bool
    supports_build: bool
    required_tools: tuple[str, ...]
    ready: bool
    blocked_reason: str | None = None


@dataclass(frozen=True)
class RuntimeOperation:
    """One typed, adapter-owned runtime operation.

    The operation deliberately contains argv rather than a shell command so a
    curator cannot smuggle shell syntax or reference paths into agent-visible
    configuration.
    """

    adapter_id: str
    operation: str
    argv: tuple[str, ...]
    timeout_seconds: int
    required_tools: tuple[str, ...]
    artifacts: tuple[str, ...]
    diagnostics: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "adapter_id": self.adapter_id,
            "operation": self.operation,
            "argv": list(self.argv),
            "timeout_seconds": self.timeout_seconds,
            "required_tools": list(self.required_tools),
            "artifacts": list(self.artifacts),
            "diagnostics": list(self.diagnostics),
        }


InteractiveRuntimeMode = Literal["play", "record", "replay"]
_INTERACTIVE_RUNTIME_MODES = frozenset({"play", "record", "replay"})
_IMMUTABLE_CONTAINER_IMAGE = re.compile(
    r"(?:sha256:[a-f0-9]{64}|[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[a-f0-9]{64})"
)
_REFERENCE_CONTAINER_NAME = re.compile(r"gbb-reference-[a-z0-9][a-z0-9_.-]{0,95}")
_NOVNC_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")


@dataclass(frozen=True)
class ImmutableContainerImage:
    """One caller-validated evaluator image identity, never a mutable tag."""

    value: str

    def __post_init__(self) -> None:
        if not _IMMUTABLE_CONTAINER_IMAGE.fullmatch(self.value):
            raise ValueError("interactive evaluator image must use an immutable digest")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class AllocatedLoopbackPort:
    """A non-privileged host port allocated for a loopback-only viewer."""

    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int):
            raise ValueError("interactive viewer requires an allocated loopback port")
        if not 1024 <= self.value <= 65535:
            raise ValueError("interactive viewer requires an allocated loopback port")

    def __int__(self) -> int:
        return self.value


@dataclass(frozen=True)
class NonRootContainerUser:
    """Host-mapped numeric UID/GID for the writable session mount."""

    value: str

    def __post_init__(self) -> None:
        match = re.fullmatch(r"([1-9][0-9]{0,9}):([1-9][0-9]{0,9})", self.value)
        if match is None or any(int(part) > 2_147_483_647 for part in match.groups()):
            raise ValueError("interactive container user must be a non-root numeric UID:GID")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class InteractiveRuntimeOperation:
    """Adapter-owned plan for one trusted, interactive reference container.

    The operation contains no viewer credential.  The host generates the token,
    writes it to the read-only control mount, and adds it to the viewer URL only
    as a fragment immediately before presenting the trusted noVNC client.
    """

    adapter_id: str
    operation: InteractiveRuntimeMode
    container_name: str
    network_name: str
    network_create_argv: tuple[str, ...]
    container_argv: tuple[str, ...]
    viewer_url: str
    host_port: int
    container_user: str
    session_dir: Path
    start_signal: Path | None
    stop_signal: Path | None
    artifacts: tuple[Path, ...]

    def to_dict(self) -> dict[str, object]:
        """Return persistable, credential-free orchestration evidence."""

        return {
            "adapter_id": self.adapter_id,
            "operation": self.operation,
            "container_name": self.container_name,
            "network_name": self.network_name,
            "network_create_argv": list(self.network_create_argv),
            "container_argv": list(self.container_argv),
            "viewer_url": self.viewer_url,
            "host_port": self.host_port,
            "container_user": self.container_user,
            "session_dir": str(self.session_dir),
            "start_signal": str(self.start_signal) if self.start_signal else None,
            "stop_signal": str(self.stop_signal) if self.stop_signal else None,
            "artifacts": [str(path) for path in self.artifacts],
        }


def _validated_novnc_token(token: str) -> str:
    if not isinstance(token, str) or not _NOVNC_TOKEN.fullmatch(token):
        raise ValueError("noVNC token must be 32-128 URL-safe characters")
    return token


def novnc_token_file_payload(token: str) -> str:
    """Build the host-owned TokenFile entry for the fixed loopback VNC target."""

    return f"{_validated_novnc_token(token)}: 127.0.0.1:5900\n"


def novnc_viewer_url(base_url: str, token: str) -> str:
    """Attach a noVNC token as a fragment so HTTP logs never receive it.

    Callers must treat the returned URL as an ephemeral secret and must not
    persist it.  ``base_url`` itself is safe to retain in operation evidence.
    """

    parsed = urlsplit(base_url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("trusted noVNC viewer URL is invalid") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or port is None
        or parsed.path != "/vnc.html"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("trusted noVNC viewer URL must be an exact loopback vnc.html URL")
    token = _validated_novnc_token(token)
    fragment = urlencode(
        {
            "autoconnect": "1",
            "resize": "scale",
            "path": f"websockify?token={token}",
        }
    )
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", fragment))


def _paths_overlap(left: Path, right: Path) -> bool:
    return (
        left == right
        or left.is_relative_to(right)
        or right.is_relative_to(left)
    )


@dataclass(frozen=True)
class RuntimePreflight:
    adapter_id: str
    ready: bool
    missing_tools: tuple[str, ...]
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class BrowserRuntimeInstallReport:
    """Frontend-safe result from an explicit Playwright Chromium install."""

    status: Literal["ready", "failed"]
    ready: bool
    message: str
    missing_tools: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "ready": self.ready,
            "message": self.message,
            "missing_tools": list(self.missing_tools),
        }


@dataclass(frozen=True)
class RuntimeBuildPlan:
    """Adapter-owned, shell-free plan for producing a private runtime artifact."""

    adapter_id: str
    strategy: str
    manifest_name: str | None
    lockfile_name: str | None
    dependency_argv: tuple[str, ...]
    build_argv: tuple[str, ...]
    output_directories: tuple[str, ...]
    timeout_seconds: int


class RuntimeAdapter(Protocol):
    capability: RuntimeCapabilityRecord

    def create_clean_scaffold(self, target: Path, *, task_id: str) -> None: ...

    def preflight(self, *, project: Path, artifacts: Path) -> RuntimePreflight: ...

    def plan_reference_build(self, *, project: Path) -> RuntimeBuildPlan | None: ...

    def validate_runtime_output(self, *, project: Path) -> Path | None: ...

    def launch_reference(self, *, project: Path, artifacts: Path) -> RuntimeOperation: ...

    def start_recording(self, *, project: Path, artifacts: Path) -> RuntimeOperation: ...

    def stop_recording(self, *, project: Path, artifacts: Path) -> RuntimeOperation: ...

    def replay_track(
        self, *, project: Path, track: Path, artifacts: Path
    ) -> RuntimeOperation: ...

    def interactive_operation(
        self,
        mode: InteractiveRuntimeMode,
        *,
        project: Path,
        session: Path,
        control: Path,
        track: Path | None,
        image: ImmutableContainerImage,
        port: AllocatedLoopbackPort,
        user: NonRootContainerUser,
        container_name: str,
    ) -> InteractiveRuntimeOperation: ...


def _preflight(capability: RuntimeCapabilityRecord, project: Path) -> RuntimePreflight:
    diagnostics: list[str] = []
    if not project.is_dir():
        diagnostics.append(f"project directory is missing: {project}")
    if capability.blocked_reason:
        diagnostics.append(capability.blocked_reason)
    return RuntimePreflight(
        capability.adapter_id,
        capability.ready and not diagnostics,
        (),
        tuple(diagnostics),
    )


def _operation(
    capability: RuntimeCapabilityRecord,
    operation: str,
    argv: tuple[str, ...],
    artifacts: Path,
) -> RuntimeOperation:
    return RuntimeOperation(
        capability.adapter_id,
        operation,
        argv,
        180,
        capability.required_tools,
        (artifacts.as_posix(),),
        (),
    )


_BUNDLER_SOURCE_SUFFIXES = {".ts", ".tsx", ".jsx", ".vue", ".svelte"}


def _webgame_runtime_root(project: Path) -> Path | None:
    """Return a browser-ready static root without executing repository code."""

    for candidate in (project / "dist", project / "build", project):
        index = candidate / "index.html"
        if not index.is_file():
            continue
        try:
            html = index.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        script_sources = re.findall(
            r"<script\b[^>]*\bsrc\s*=\s*['\"]([^'\"]+)['\"]",
            html,
            flags=re.IGNORECASE,
        )
        if any(
            Path(source.split("?", 1)[0]).suffix.casefold() in _BUNDLER_SOURCE_SUFFIXES
            for source in script_sources
        ):
            continue
        return candidate
    return None


def webgame_runtime_root(project: Path) -> Path | None:
    """Public read-only probe used by the isolated build service."""

    return _webgame_runtime_root(project)


def _playwright_browser_preflight() -> RuntimePreflight:
    missing: list[str] = []
    diagnostics: list[str] = []
    if importlib.util.find_spec("playwright") is None:
        missing.append("python-playwright")
        diagnostics.append("install the project dependency with uv sync")
    else:
        try:
            version = importlib.metadata.version("playwright")
            result = subprocess.run(
                (sys.executable, "-m", "playwright", "install", "--list"),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            output = result.stdout + result.stderr
            version_sections = output.split("Playwright version: ")[1:]
            current_install = next(
                (
                    section
                    for section in version_sections
                    if section.partition("\n")[0].strip() == version
                ),
                "",
            )
            if result.returncode or "chromium-" not in current_install.casefold():
                missing.append("chromium")
                diagnostics.append(
                    "install Chromium with python -m playwright install chromium"
                )
        except (OSError, subprocess.SubprocessError) as exc:
            missing.append("chromium")
            diagnostics.append(f"Playwright Chromium preflight failed: {exc}")
    return RuntimePreflight(
        "webgame-browser",
        not diagnostics and not missing,
        tuple(missing),
        tuple(diagnostics),
    )


def playwright_install_available() -> bool:
    """Return whether the project environment can run Playwright's installer."""

    return importlib.util.find_spec("playwright") is not None


def install_playwright_chromium(*, timeout_seconds: int = 900) -> BrowserRuntimeInstallReport:
    """Install Chromium only after an explicit frontend action, then verify it."""

    if not playwright_install_available():
        return BrowserRuntimeInstallReport(
            status="failed",
            ready=False,
            message="Playwright is not installed; install the project dependencies first.",
            missing_tools=("python-playwright",),
        )
    try:
        result = subprocess.run(
            (sys.executable, "-m", "playwright", "install", "chromium"),
            capture_output=True,
            text=True,
            timeout=max(60, int(timeout_seconds)),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return BrowserRuntimeInstallReport(
            status="failed",
            ready=False,
            message="Playwright Chromium installation timed out; retry from this page.",
            missing_tools=("chromium",),
        )
    except OSError as exc:
        return BrowserRuntimeInstallReport(
            status="failed",
            ready=False,
            message=f"Playwright Chromium installer could not start: {exc}",
            missing_tools=("chromium",),
        )
    if result.returncode:
        return BrowserRuntimeInstallReport(
            status="failed",
            ready=False,
            message=(
                "Playwright Chromium installation failed with exit code "
                f"{result.returncode}; retry after checking network access."
            ),
            missing_tools=("chromium",),
        )
    verified = _playwright_browser_preflight()
    if not verified.ready:
        return BrowserRuntimeInstallReport(
            status="failed",
            ready=False,
            message="Chromium installation finished but verification did not pass.",
            missing_tools=verified.missing_tools,
        )
    return BrowserRuntimeInstallReport(
        status="ready",
        ready=True,
        message="Playwright Chromium is installed and ready for curator play and recording.",
    )


class GodotRuntimeAdapter:
    capability = RuntimeCapabilityRecord(
        adapter_id="godot",
        source_engines=("godot",),
        runtime_engine="godot",
        supports_scaffold=True,
        supports_launch=True,
        supports_record=True,
        supports_replay=True,
        supports_build=True,
        required_tools=("godot", "python-playwright", "chromium"),
        ready=True,
    )

    def create_clean_scaffold(self, target: Path, *, task_id: str) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "project.godot").write_text(
            "; Clean GameDevBench starter\n"
            "config_version=5\n\n"
            "[application]\n"
            f"config/name=\"{task_id}\"\n"
            "run/main_scene=\"res://main.tscn\"\n",
            encoding="utf-8",
        )
        (target / "main.tscn").write_text(
            "[gd_scene format=3]\n\n[node name=\"Main\" type=\"Node\"]\n",
            encoding="utf-8",
        )

    def preflight(self, *, project: Path, artifacts: Path) -> RuntimePreflight:
        if _webgame_runtime_root(project) is not None:
            browser = _playwright_browser_preflight()
            return RuntimePreflight(
                self.capability.adapter_id,
                browser.ready,
                browser.missing_tools,
                browser.diagnostics,
            )
        diagnostics: list[str] = []
        missing: list[str] = []
        if not (project / "project.godot").is_file():
            missing.append("project.godot")
            diagnostics.append("Godot source must contain project.godot")
        try:
            from bench_builder.gamegym_bridge import inspect_godot_browser_runtime

            capability = inspect_godot_browser_runtime()
            if not capability.ready:
                missing.append("godot-browser-runtime")
                diagnostics.extend(capability.diagnostics)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            missing.append("godot-browser-runtime")
            diagnostics.append(str(exc))
        return RuntimePreflight(
            self.capability.adapter_id,
            not missing and not diagnostics,
            tuple(dict.fromkeys(missing)),
            tuple(dict.fromkeys(diagnostics)),
        )

    def plan_reference_build(self, *, project: Path) -> RuntimeBuildPlan | None:
        if not (project / "project.godot").is_file():
            return None
        return RuntimeBuildPlan(
            adapter_id=self.capability.adapter_id,
            strategy="godot-web-export",
            manifest_name="project.godot",
            lockfile_name=None,
            dependency_argv=(),
            build_argv=("godot", "--headless", "--export-release", "GameGym Web"),
            output_directories=("web",),
            timeout_seconds=420,
        )

    def validate_runtime_output(self, *, project: Path) -> Path | None:
        return _webgame_runtime_root(project)

    @staticmethod
    def _browser_adapter() -> "WebGameRuntimeAdapter":
        return WebGameRuntimeAdapter()

    def launch_reference(self, *, project: Path, artifacts: Path) -> RuntimeOperation:
        return self._browser_adapter().launch_reference(project=project, artifacts=artifacts)

    def start_recording(self, *, project: Path, artifacts: Path) -> RuntimeOperation:
        return self._browser_adapter().start_recording(project=project, artifacts=artifacts)

    def stop_recording(self, *, project: Path, artifacts: Path) -> RuntimeOperation:
        return self._browser_adapter().stop_recording(project=project, artifacts=artifacts)

    def replay_track(self, *, project: Path, track: Path, artifacts: Path) -> RuntimeOperation:
        artifacts.mkdir(parents=True, exist_ok=True)
        runtime_project = _webgame_runtime_root(project) or project
        return RuntimeOperation(
            "webgame",
            "replay_track",
            (
                sys.executable,
                "-m",
                "bench_builder.godot_playwright",
                "replay",
                "--project",
                str(runtime_project.resolve()),
                "--trajectory",
                str(track.resolve()),
                "--artifacts",
                str(artifacts.resolve()),
                "--timeout-seconds",
                "180",
            ),
            240,
            self.capability.required_tools,
            tuple(
                str(artifacts / name)
                for name in (
                    "recording.webm",
                    "input.jsonl",
                    "session_metadata.json",
                    "frame_timestamps.jsonl",
                    "browser.log",
                    "runtime.log",
                    "recording.png",
                )
            ),
            (),
        )

    def interactive_operation(
        self,
        mode: InteractiveRuntimeMode,
        *,
        project: Path,
        session: Path,
        control: Path,
        track: Path | None,
        image: ImmutableContainerImage,
        port: AllocatedLoopbackPort,
        user: NonRootContainerUser,
        container_name: str,
    ) -> InteractiveRuntimeOperation:
        return self._browser_adapter().interactive_operation(
            mode,
            project=project,
            session=session,
            control=control,
            track=track,
            image=image,
            port=port,
            user=user,
            container_name=container_name,
        )


class WebGameRuntimeAdapter:
    capability = RuntimeCapabilityRecord(
        adapter_id="webgame",
        source_engines=("threejs", "webgame"),
        runtime_engine="webgame",
        supports_scaffold=True,
        supports_launch=True,
        supports_record=True,
        supports_replay=True,
        supports_build=True,
        required_tools=("python-playwright", "chromium"),
        ready=True,
    )

    def create_clean_scaffold(self, target: Path, *, task_id: str) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "index.html").write_text(
            "<!doctype html>\n"
            "<html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{task_id}</title></head>"
            "<body><main id=\"game\" aria-label=\"Game starter\"></main>"
            "<script type=\"module\" src=\"./main.js\"></script></body></html>\n",
            encoding="utf-8",
        )
        (target / "main.js").write_text(
            "// Implement the public game brief in this clean starter.\n",
            encoding="utf-8",
        )

    def preflight(self, *, project: Path, artifacts: Path) -> RuntimePreflight:
        base = _preflight(self.capability, project)
        diagnostics = list(base.diagnostics)
        missing = list(base.missing_tools)
        if project.is_dir() and _webgame_runtime_root(project) is None:
            missing.append("browser-ready-webgame")
            diagnostics.append(
                "WebGame source is not browser-ready; build it in an isolated environment "
                "and provide dist/index.html before Playwright recording"
            )
        browser = _playwright_browser_preflight()
        missing.extend(browser.missing_tools)
        diagnostics.extend(browser.diagnostics)
        return RuntimePreflight(
            self.capability.adapter_id,
            not diagnostics and not missing,
            tuple(missing),
            tuple(diagnostics),
        )

    def plan_reference_build(self, *, project: Path) -> RuntimeBuildPlan | None:
        if _webgame_runtime_root(project) is not None:
            return RuntimeBuildPlan(
                adapter_id=self.capability.adapter_id,
                strategy="static-copy",
                manifest_name=None,
                lockfile_name=None,
                dependency_argv=(),
                build_argv=(),
                output_directories=(".",),
                timeout_seconds=60,
            )
        package_path = project / "package.json"
        lock_path = project / "package-lock.json"
        if not package_path.is_file() or not lock_path.is_file():
            return None
        try:
            package = json.loads(package_path.read_text(encoding="utf-8-sig"))
            lock = json.loads(lock_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        scripts = package.get("scripts") if isinstance(package, dict) else None
        if (
            not isinstance(scripts, dict)
            or not isinstance(scripts.get("build"), str)
            or not scripts["build"].strip()
            or not isinstance(lock, dict)
            or lock.get("lockfileVersion") not in {2, 3}
        ):
            return None
        return RuntimeBuildPlan(
            adapter_id=self.capability.adapter_id,
            strategy="npm-lock",
            manifest_name="package.json",
            lockfile_name="package-lock.json",
            dependency_argv=(
                "npm",
                "ci",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
            ),
            build_argv=("npm", "run", "--ignore-scripts", "build"),
            output_directories=("dist", "build"),
            timeout_seconds=900,
        )

    def validate_runtime_output(self, *, project: Path) -> Path | None:
        return _webgame_runtime_root(project)

    def _operation(
        self,
        operation: str,
        cli_command: str,
        project: Path,
        artifacts: Path,
        *extra: str,
        include_project: bool = True,
    ) -> RuntimeOperation:
        artifacts.mkdir(parents=True, exist_ok=True)
        prefix = (sys.executable, "-m", "bench_builder.webgame_playwright", cli_command)
        runtime_project = _webgame_runtime_root(project) or project
        project_args = ("--project", str(runtime_project.resolve())) if include_project else ()
        return RuntimeOperation(
            self.capability.adapter_id,
            operation,
            prefix + project_args + extra,
            900 if operation in {"start_recording", "replay_track"} else 300,
            self.capability.required_tools,
            tuple(
                str(path)
                for path in (
                    artifacts / "recording.jsonl",
                    artifacts / "recording.webm",
                    artifacts / "input.jsonl",
                    artifacts / "session_metadata.json",
                    artifacts / "recording.trace.zip",
                    artifacts / "recording.png",
                )
            ),
            (),
        )

    def launch_reference(self, *, project: Path, artifacts: Path) -> RuntimeOperation:
        return self._operation(
            "launch_reference",
            "launch",
            project,
            artifacts,
            "--timeout-seconds",
            "300",
        )

    def start_recording(self, *, project: Path, artifacts: Path) -> RuntimeOperation:
        return self._operation(
            "start_recording",
            "record",
            project,
            artifacts,
            "--trajectory",
            str((artifacts / "recording.jsonl").resolve()),
            "--trace",
            str((artifacts / "recording.trace.zip").resolve()),
            "--screenshot",
            str((artifacts / "recording.png").resolve()),
            "--video",
            str((artifacts / "recording.webm").resolve()),
            "--judge-trajectory",
            str((artifacts / "input.jsonl").resolve()),
            "--metadata",
            str((artifacts / "session_metadata.json").resolve()),
            "--diagnostics",
            str((artifacts / "recording.diagnostics.json").resolve()),
            "--stop-signal",
            str((artifacts / "stop-recording.json").resolve()),
            "--timeout-seconds",
            "900",
        )

    def stop_recording(self, *, project: Path, artifacts: Path) -> RuntimeOperation:
        return self._operation(
            "stop_recording",
            "stop",
            project,
            artifacts,
            "--stop-signal",
            str((artifacts / "stop-recording.json").resolve()),
            include_project=False,
        )

    def replay_track(self, *, project: Path, track: Path, artifacts: Path) -> RuntimeOperation:
        return self._operation(
            "replay_track",
            "replay",
            project,
            artifacts,
            "--trajectory",
            str(track.resolve()),
            "--trace",
            str((artifacts / "replay.trace.zip").resolve()),
            "--screenshot",
            str((artifacts / "replay.png").resolve()),
            "--timeout-seconds",
            "900",
        )

    def interactive_operation(
        self,
        mode: InteractiveRuntimeMode,
        *,
        project: Path,
        session: Path,
        control: Path,
        track: Path | None,
        image: ImmutableContainerImage,
        port: AllocatedLoopbackPort,
        user: NonRootContainerUser,
        container_name: str,
    ) -> InteractiveRuntimeOperation:
        """Return the fixed Docker-create plan for one trusted noVNC session."""

        if mode not in _INTERACTIVE_RUNTIME_MODES:
            raise ValueError("interactive mode must be play, record, or replay")
        if not isinstance(image, ImmutableContainerImage):
            raise TypeError("image must be an ImmutableContainerImage")
        if not isinstance(port, AllocatedLoopbackPort):
            raise TypeError("port must be an AllocatedLoopbackPort")
        if not isinstance(user, NonRootContainerUser):
            raise TypeError("user must be a NonRootContainerUser")
        if not _REFERENCE_CONTAINER_NAME.fullmatch(container_name):
            raise ValueError("interactive container name must be a fixed gbb-reference name")

        detected_runtime = _webgame_runtime_root(project)
        if detected_runtime is None:
            raise ValueError("interactive WebGame reference must be browser-ready")
        runtime_project = detected_runtime.resolve()
        session = session.resolve()
        control = control.resolve()
        if not session.is_dir():
            raise ValueError("interactive session directory is missing")
        if not control.is_dir() or not (control / "novnc.tokens").is_file():
            raise ValueError("interactive noVNC control token file is missing")
        if any(
            _paths_overlap(left, right)
            for left, right in (
                (runtime_project, session),
                (runtime_project, control),
                (session, control),
            )
        ):
            raise ValueError("interactive reference, session, and control mounts must be disjoint")

        if mode == "replay":
            if track is None or not track.is_file():
                raise ValueError("interactive replay requires one trajectory file")
            resolved_track = track.resolve()
            if _paths_overlap(resolved_track, session):
                raise ValueError("interactive replay track must be outside the writable session")
        else:
            if track is not None:
                raise ValueError("interactive trajectory mount is only valid for replay")
            resolved_track = None

        network_name = f"{container_name}-network"
        start_signal = session / "start.json" if mode == "replay" else None
        stop_signal = session / "stop.json" if mode in {"play", "record"} else None
        artifact_names = {
            "play": ("play.diagnostics.json",),
            "record": (
                "recording.jsonl",
                "recording.webm",
                "input.jsonl",
                "session_metadata.json",
                "recording.trace.zip",
                "recording.png",
                "recording.diagnostics.json",
            ),
            "replay": (
                "replay.trace.zip",
                "replay.png",
                "replay.diagnostics.json",
            ),
        }

        container_argv: list[str] = [
            "docker",
            "create",
            "--name",
            container_name,
            "--user",
            str(user),
            "--read-only",
            "--network",
            network_name,
            "--ipc",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--env",
            "HOME=/tmp",
            "--env",
            f"GBB_NOVNC_ORIGIN=http://127.0.0.1:{int(port)}",
            "--ulimit",
            "nofile=1024:1024",
            "--cpus",
            "2",
            "--memory",
            "2048m",
            "--pids-limit",
            "512",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=512m",
            "--tmpfs",
            "/dev/shm:rw,noexec,nosuid,size=256m",
            "--publish",
            f"127.0.0.1:{int(port)}:6080",
            "--volume",
            f"{runtime_project}:/reference:ro",
            "--volume",
            f"{session}:/session:rw",
            "--volume",
            f"{control}:/control:ro",
        ]
        if resolved_track is not None:
            container_argv.extend(
                ["--volume", f"{resolved_track}:/track/trajectory.jsonl:ro"]
            )
        container_argv.extend(
            [
                "--workdir",
                "/reference",
                str(image),
                "python",
                "-m",
                "bench_builder.reference_browser",
                mode,
            ]
        )
        return InteractiveRuntimeOperation(
            adapter_id=self.capability.adapter_id,
            operation=mode,
            container_name=container_name,
            network_name=network_name,
            network_create_argv=("docker", "network", "create", "--internal", network_name),
            container_argv=tuple(container_argv),
            viewer_url=f"http://127.0.0.1:{int(port)}/vnc.html",
            host_port=int(port),
            container_user=str(user),
            session_dir=session,
            start_signal=start_signal,
            stop_signal=stop_signal,
            artifacts=tuple(session / name for name in artifact_names[mode]),
        )


_ADAPTERS: tuple[RuntimeAdapter, ...] = (GodotRuntimeAdapter(), WebGameRuntimeAdapter())


def runtime_adapter_for_source(source_engine: str) -> RuntimeAdapter | None:
    normalized = source_engine.strip().casefold()
    return next(
        (adapter for adapter in _ADAPTERS if normalized in adapter.capability.source_engines),
        None,
    )
