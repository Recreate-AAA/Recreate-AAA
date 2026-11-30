"""Compatibility facade for Builder's GameGym package integration."""

from __future__ import annotations

import importlib
import importlib.metadata
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from bench_builder.evaluation.jobs import (
    LLM_JUDGE_EVIDENCE_SCHEMA,
    IsolatedLlmJudgeCapability,
    LlmJudgeRequest,
    attach_llm_judge_output,
    attach_llm_judge_payload,
    build_llm_judge_request_bundle,
    cancel_judge_job,
    discover_isolated_candidate_recordings,
    discover_llm_judge_requests,
    execute_isolated_llm_judge,
    execute_lite_llm_judge,
    execute_llm_judge,
    isolated_llm_judge_capability,
    load_llm_judge_request,
    queue_llm_judge,
    replay_candidate_recording,
    start_judge_job,
    write_llm_judge_request_bundle,
)
from bench_builder.program_bench import ProgramBenchError
from bench_builder.evaluation.optional_backend import require_backend

GODOT_RUNTIME_VERSION = "4.7.1.stable"


@dataclass(frozen=True)
class GodotBrowserCapability:
    ready: bool
    version: str | None
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class GodotExportReport:
    runtime_dir: Path
    godot_version: str
    scene: str | None
    seed: int | None
    web_threads: bool


def inspect_godot_browser_runtime() -> GodotBrowserCapability:
    """Verify the exact trusted Godot/Web export runtime without exporting."""

    diagnostics: list[str] = []
    executable = shutil.which("godot") or shutil.which("godot-mono")
    version: str | None = None
    if executable is None:
        diagnostics.append("Godot 4.7.1 is not available on PATH.")
    else:
        try:
            completed = subprocess.run(
                (executable, "--version"),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            diagnostics.append(f"Godot version probe failed: {exc}")
        else:
            version = (completed.stdout or completed.stderr).strip()
            if completed.returncode or not version.startswith(GODOT_RUNTIME_VERSION):
                diagnostics.append(
                    f"Godot {GODOT_RUNTIME_VERSION} with matching official Web templates is required; "
                    f"found {version or 'unknown'}."
                )
    if not diagnostics:
        try:
            browser = importlib.import_module("gamegym.browser")
            if browser._find_web_template((4, 7, 1), False) is None:
                diagnostics.append(
                    "Matching Godot 4.7.1 single-threaded Web template is missing."
                )
            if importlib.metadata.version("playwright") != "1.62.0":
                diagnostics.append("Playwright 1.62.0 is required.")
            installed = subprocess.run(
                (sys.executable, "-m", "playwright", "install", "--list"),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if installed.returncode or "chromium-1234" not in (
                installed.stdout + installed.stderr
            ):
                diagnostics.append(
                    "Matching Playwright Chromium revision 1234 is missing."
                )
            import imageio_ffmpeg

            if not Path(imageio_ffmpeg.get_ffmpeg_exe()).is_file():
                diagnostics.append("Bundled FFmpeg is unavailable.")
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            diagnostics.append(f"Godot browser doctor failed: {exc}")
    return GodotBrowserCapability(not diagnostics, version, tuple(diagnostics))


def export_godot_web_runtime(
    project: str | Path,
    target: str | Path,
    *,
    scene: str | None = None,
    seed: int | None = None,
    milestone: str | None = None,
    viewport: tuple[int, int] = (1280, 720),
    web_threads: bool = False,
) -> GodotExportReport:
    """Export a disposable Godot copy into a governed browser-ready directory."""

    capability = inspect_godot_browser_runtime()
    if not capability.ready or capability.version is None:
        raise ProgramBenchError(
            "Godot browser runtime is unavailable: " + " ".join(capability.diagnostics)
        )
    destination = Path(target).resolve()
    if destination.exists():
        if (
            destination.is_symlink()
            or not destination.is_dir()
            or any(destination.iterdir())
        ):
            raise ProgramBenchError(
                "Godot Web export target must be an empty regular directory"
            )
    else:
        destination.mkdir(parents=True)
    browser = require_backend("gamegym.browser")
    try:
        with browser.GodotWebExporter(
            Path(project),
            scene=scene,
            seed=seed,
            milestone=milestone,
            viewport=viewport,
            web_threads=web_threads,
            godot_binary=shutil.which("godot") or shutil.which("godot-mono") or "godot",
        ) as build:
            shutil.copytree(
                build.web_root, destination, dirs_exist_ok=True, symlinks=False
            )
    except (OSError, RuntimeError, ValueError) as exc:
        raise ProgramBenchError(f"Godot Web export failed: {exc}") from exc
    if not (destination / "index.html").is_file():
        raise ProgramBenchError("Godot Web export produced no index.html")
    return GodotExportReport(
        destination,
        capability.version,
        scene,
        seed,
        web_threads,
    )


__all__ = [
    "LLM_JUDGE_EVIDENCE_SCHEMA",
    "IsolatedLlmJudgeCapability",
    "LlmJudgeRequest",
    "attach_llm_judge_output",
    "attach_llm_judge_payload",
    "build_llm_judge_request_bundle",
    "cancel_judge_job",
    "discover_isolated_candidate_recordings",
    "discover_llm_judge_requests",
    "execute_isolated_llm_judge",
    "execute_lite_llm_judge",
    "execute_llm_judge",
    "isolated_llm_judge_capability",
    "load_llm_judge_request",
    "queue_llm_judge",
    "replay_candidate_recording",
    "start_judge_job",
    "write_llm_judge_request_bundle",
]
