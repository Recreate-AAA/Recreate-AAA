"""Which graphics backend headless Chromium draws WebGL with.

Replays and candidate screenshots used to run on SwiftShader (the CPU) only, which is identical
on every machine and slow: a 1.5M-triangle scene with shadows took 122 ms a frame on an
Apple-silicon Mac against 3.6 ms on its GPU (7.5 ms at 1080p with AO, bloom and MSAA). The
backend therefore decides how heavy a scene a build can show in review without dropping frames.

``GBB_GL_BACKEND`` chooses: ``software`` (default), ``gpu``, or ``auto`` (the GPU where a
headless one is known to work, which today means macOS; software elsewhere). The GPU flags ask
for the high-performance card: a dual-GPU laptop otherwise draws on its integrated one (an
RTX 4060 laptop reported Intel UHD without it). SwiftShader stays allowed as Chromium's fallback
in every mode. The replay browser in ``third_party/gamegym`` carries the same function, and a
test keeps the two in step.

The ``search_gpu`` build feature does not trust the choice: before each build round it launches
headless Chromium with the GPU flags, reads the WebGL renderer and sets the backend for that
round to ``gpu`` only when a real graphics card answered (``searched_gpu``).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

GL_BACKEND_ENV = "GBB_GL_BACKEND"
CHOICES = ("software", "gpu", "auto")
_ANGLE = {"Darwin": "metal", "Windows": "d3d11"}
# Chromium's own switch for dual-GPU machines (macOS and Windows): draw on the discrete card.
HIGH_PERFORMANCE_GPU = "--force_high_performance_gpu"
# Renderer names Chromium reports when WebGL runs on the CPU, not a graphics card.
_SOFTWARE_RENDERERS = ("swiftshader", "llvmpipe", "softpipe", "software", "basic render")
SEARCH_TIMEOUT_SECONDS = 90
_RENDERER = """() => {
  const canvas = document.createElement('canvas');
  const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
  if (!gl) return '';
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  return String(info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER));
}"""


def gl_backend(environ: Mapping[str, str] | None = None) -> str:
    choice = (os.environ if environ is None else environ).get(GL_BACKEND_ENV, "software").strip().lower()
    if choice not in CHOICES:
        raise ValueError(f"{GL_BACKEND_ENV} must be software, gpu or auto, not {choice!r}")
    return choice


def gl_backend_args(environ: Mapping[str, str] | None = None, system: str | None = None) -> list[str]:
    """Chromium flags for the chosen backend."""
    choice = gl_backend(environ)
    system = platform.system() if system is None else system
    if choice == "software" or (choice == "auto" and system != "Darwin"):
        return ["--enable-unsafe-swiftshader"]
    return [f"--use-angle={_ANGLE.get(system, 'vulkan')}", "--enable-gpu", HIGH_PERFORMANCE_GPU,
            "--enable-unsafe-swiftshader"]


def is_hardware_renderer(renderer: str) -> bool:
    """Whether a WebGL renderer string names a graphics card rather than a software rasterizer."""
    text = renderer.casefold()
    return bool(text.strip()) and not any(name in text for name in _SOFTWARE_RENDERERS)


def probe_renderer() -> str:
    """The WebGL renderer headless Chromium reports with the GPU flags ("" without WebGL)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=gl_backend_args({GL_BACKEND_ENV: "gpu"}))
        try:
            return str(browser.new_page().evaluate(_RENDERER) or "")
        finally:
            browser.close()


def search_gpu(runner=None) -> dict[str, str]:
    """Whether headless Chromium draws WebGL on a graphics card here, and on which one.

    The probe runs in a child process, so a browser that hangs or crashes on a missing driver costs
    one timeout. Anything but a hardware renderer (a software one, no WebGL, a failed probe) is
    ``software``.
    """
    from bench_builder.util.process import run_isolated

    try:
        completed = (runner or run_isolated)(
            (sys.executable, "-m", "bench_builder.gl_backend", "--probe"), SEARCH_TIMEOUT_SECONDS,
            cwd=Path(__file__).resolve().parents[1], check=False)
        lines = (completed.stdout or "").strip().splitlines()
        renderer = str(json.loads(lines[-1]).get("renderer") or "") if completed.returncode == 0 and lines else ""
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        renderer = ""
    hardware = is_hardware_renderer(renderer)
    return {"backend": "gpu" if hardware else "software", "renderer": renderer or "no WebGL renderer answered"}


@contextmanager
def searched_gpu(enabled: bool, environ: MutableMapping[str, str] | None = None) -> Iterator[dict[str, str] | None]:
    """For one build round, draw its replays and screenshots on the graphics card this host really has.

    Every Chromium of the round (replay_compare, the completion review, the screenshot broker) starts
    in this process or a child of it and reads GBB_GL_BACKEND then. The previous value comes back after.
    """
    if not enabled:
        yield None
        return
    environ = os.environ if environ is None else environ
    found = search_gpu()
    previous = environ.get(GL_BACKEND_ENV)
    environ[GL_BACKEND_ENV] = found["backend"]
    try:
        yield found
    finally:
        if previous is None:
            environ.pop(GL_BACKEND_ENV, None)
        else:
            environ[GL_BACKEND_ENV] = previous


if __name__ == "__main__":
    if sys.argv[1:] != ["--probe"]:
        raise SystemExit("usage: python -m bench_builder.gl_backend --probe")
    print(json.dumps({"renderer": probe_renderer()}))
