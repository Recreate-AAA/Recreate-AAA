"""What this machine can do: which routes of the skill are open, and what each closed one is missing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from recreate.project import ROOT, emit


def _run(argv: list[str], timeout: int = 30) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _claude() -> dict:
    if not shutil.which("claude"):
        return {"ok": False, "why": "claude is not on PATH"}
    done = _run(["claude", "auth", "status"])
    try:
        signed_in = bool(json.loads(done.stdout).get("loggedIn")) if done else False
    except ValueError:
        signed_in = False
    signed_in = signed_in or bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
    return {"ok": signed_in, "why": "" if signed_in else "not signed in: run `claude auth login` in a terminal"}


def _codex() -> dict:
    if not shutil.which("codex"):
        return {"ok": False, "why": "codex is not on PATH"}
    done = _run(["codex", "login", "status"])
    text = ((done.stdout or "") + (done.stderr or "")) if done else ""
    signed_in = bool(done and done.returncode == 0 and "logged in" in text.casefold() and "not logged" not in text.casefold())
    return {"ok": signed_in, "why": "" if signed_in else "not signed in: run `codex login` in a terminal"}


def check(gpu: bool = True) -> dict:
    checks: dict[str, dict] = {}
    for tool in ("ffmpeg", "ffprobe"):
        checks[tool] = {"ok": bool(shutil.which(tool)), "why": "" if shutil.which(tool) else f"{tool} is not on PATH (install FFmpeg)"}
    for tool in ("node", "npx"):
        checks[tool] = {"ok": bool(shutil.which(tool)), "why": "" if shutil.which(tool) else
                        f"{tool} is not on PATH: Agent Build runs its agents through acpx (npx acpx) and gives builders a Node toolchain"}
    three = sorted(ROOT.glob("runs/agent-toolchain/*/node_modules/three/build/three.module.js"))
    checks["three.js"] = {"ok": bool(three), "why": "" if three else "run setup.sh / setup.ps1"}
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            pw.chromium.launch().close()
        browser_ok = True
    except Exception:  # noqa: BLE001 - any failure here means no browser
        browser_ok = False
    checks["browser"] = {"ok": browser_ok, "why": "" if browser_ok else "run `uv run playwright install chromium`"}
    if gpu and browser_ok:
        from bench_builder import gl_backend

        found = gl_backend.search_gpu()
        checks["graphics card for replays"] = {"ok": found["backend"] == "gpu", "renderer": found.get("renderer"),
                                               "why": "" if found["backend"] == "gpu" else "replays draw in software: a reconstructed place cannot be replayed"}
    cv = ROOT / "runs" / "cv-runtime" / "bin" / ("python.exe" if os.name == "nt" else "python")
    probe = _run([str(cv), "-c", "import cv2, scipy, numpy"], timeout=60) if cv.is_file() else None
    cv_ok = bool(probe and probe.returncode == 0)
    checks["CV runtime"] = {"ok": cv_ok, "why": "" if cv_ok else "run setup with --cv (-Cv on Windows)"}
    trainer = os.environ.get("GBB_SPLAT_TRAINER") or os.environ.get("GBB_SPLAT_REMOTE") or shutil.which("brush") or shutil.which("brush_app")
    checks["splat trainer"] = {"ok": bool(trainer), "why": "" if trainer else
                               "no trainer: install Brush, or set GBB_SPLAT_TRAINER / GBB_SPLAT_REMOTE (skills/recording-to-game/references/reconstruction-setup.md)"}
    checks["geometry model (videos without inputs)"] = {"ok": bool(os.environ.get("GBB_SPLAT_GEOMETRY")),
                                                        "why": "" if os.environ.get("GBB_SPLAT_GEOMETRY") else "GBB_SPLAT_GEOMETRY is not set: a video without inputs is built without a measured camera"}
    from bench_builder import tripo_tools

    tripo = tripo_tools.tripo_configured()
    checks["Tripo key"] = {"ok": tripo, "why": "" if tripo else "no Tripo key: figures stay flat pictures (TRIPO_API_KEY or ~/.config/gamedevbench/tripo.env)"}
    from recreate.pipeline import codex_home

    home = codex_home()
    os.environ["CODEX_HOME"] = str(home)              # the agents' own home: this repository's skills only
    checks["builder: claude"] = _claude()
    checks["builder: codex"] = _codex()
    checks["Codex home of its own"] = {"ok": (home / "auth.json").is_file(), "path": str(home),
                                       "why": "" if (home / "auth.json").is_file() else "no Codex sign-in to copy: run `codex login` first"}

    ok = lambda name: checks.get(name, {}).get("ok", False)
    base = all(ok(n) for n in ("ffmpeg", "ffprobe", "three.js", "browser"))
    routes = {
        "prepare and look at a video": base,
        "analyze (the Video Agent runs on Codex)": base and ok("builder: codex") and ok("Codex home of its own"),
        "build": base and ok("node") and ok("npx") and (ok("builder: claude") or ok("builder: codex")),
        "reconstruct the place (recording with inputs, 3D camera)": base and ok("CV runtime") and ok("splat trainer")
        and ok("graphics card for replays"),
        "measured camera for a video without inputs": ok("CV runtime") and ok("geometry model (videos without inputs)"),
        "figures with 3D bodies": ok("Tripo key"),
    }
    return {"routes": routes, "checks": checks}


def main(argv: list[str]) -> int:
    result = check(gpu="--no-gpu" not in argv)
    emit(result)
    return 0 if result["routes"]["prepare and look at a video"] else 1
