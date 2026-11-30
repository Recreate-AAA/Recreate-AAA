"""Look parameters can be fitted to reference frames: the pieces, and a known-answer run on a GPU."""

from __future__ import annotations

import json
import math
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from bench_builder import look_fit as lf
from bench_builder import render_kit as rk

ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN_THREE = sorted(ROOT.glob("runs/agent-toolchain/*/node_modules/three"))


def test_probe_camera_becomes_a_capture_pose():
    pose = lf.probe_pose({"position": [1, 2, 3], "yaw_deg": 0, "pitch_deg": 0, "roll_deg": 0, "hfov_deg": 90})
    assert pose["position"] == [1.0, 2.0, 3.0] and pose["quaternion"] == [0.0, 0.0, 0.0, 1.0]
    assert pose["fov"] == pytest.approx(math.degrees(2 * math.atan(9 / 16)), abs=0.01)
    # yaw_deg is minus three.js's euler.y (YXZ): 90 degrees turns the camera about -Y
    turned = lf.probe_pose({"position": [0, 0, 0], "yaw_deg": 90, "pitch_deg": 0})
    assert turned["quaternion"] == pytest.approx([0, -math.sin(math.pi / 4), 0, math.cos(math.pi / 4)], abs=1e-6)
    assert "fov" not in turned
    down = lf.probe_pose({"position": [0, 0, 0], "yaw_deg": 0, "pitch_deg": -30})
    assert down["quaternion"] == pytest.approx([math.sin(math.radians(-15)), 0, 0, math.cos(math.radians(15))], abs=1e-6)


def test_shots_take_the_nearest_probe_sample_and_times_are_spread():
    samples = [{"t": t, "camera": {"position": [t, 0, 0], "yaw_deg": 0, "pitch_deg": 0}} for t in range(0, 61)]
    samples.append({"t": 70.0, "camera": None})
    times = lf.spread_times(samples, 4)
    assert times == [8.25, 22.75, 37.25, 51.75]
    assert lf.spread_times(samples, 4, end=20) == [3.25, 7.75, 12.25, 16.75] and lf.spread_times([]) == []
    shots = lf.shots_from_probe(samples, [10.2, 30.0, 65.0])
    assert [shot["t"] for shot in shots] == [10.2, 30.0]  # nothing within 0.4 s of 65
    assert shots[0]["pose"]["position"] == [10.0, 0.0, 0.0]


def test_fit_needs_a_shot():
    with pytest.raises(lf.LookFitError, match="no reference shot"):
        lf.fit_look(Path("."), [], Path("unused"))


def _site(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    (site / "lib").mkdir(parents=True)
    for name in ("three.module.js", "three.core.js"):
        shutil.copy2(TOOLCHAIN_THREE[-1] / "build" / name, site / "lib" / name)
    kit = site / "lib" / "render-kit"
    shutil.copytree(rk.WEB_ROOT, kit)
    rk._write_three_shim(kit, "../three.module.js")
    shutil.copytree(rk.PACKAGE_ROOT / "demo", site / "demo")
    return site


@pytest.mark.skipif(not TOOLCHAIN_THREE or shutil.which("node") is None, reason="needs the toolchain's three.js and node")
def test_the_frame_distance_is_zero_for_the_same_frame_and_grows_with_the_difference(tmp_path):
    site = _site(tmp_path)
    script = """
      const fit = await import('./lib/render-kit/look-fit.js');
      const look = await import('./lib/render-kit/look.js');
      const frame = (r, g, b) => { const p = new Uint8ClampedArray(160 * 90 * 4);
        for (let i = 0; i < p.length; i += 4) { const x = (i / 4) % 160; p[i] = r + x / 4; p[i + 1] = g; p[i + 2] = b; p[i + 3] = 255; } return p; };
      const a = fit.frameStats(frame(100, 120, 140), 160, 90), same = fit.frameStats(frame(100, 120, 140), 160, 90);
      const near = fit.frameStats(frame(108, 120, 140), 160, 90), far = fit.frameStats(frame(200, 60, 40), 160, 90);
      const masked = frame(100, 120, 140); for (let i = 0; i < masked.length / 2; i += 4) masked[i + 3] = 0;
      const sky = look.skyColors({ ...look.DEFAULT_LOOK.sky, sunElevation: 60 }), dusk = look.skyColors({ ...look.DEFAULT_LOOK.sky, sunElevation: 1 });
      console.log(JSON.stringify({ same: fit.statsDistance(a, same), near: fit.statsDistance(a, near), far: fit.statsDistance(a, far),
        halfMasked: fit.frameStats(masked, 160, 90).cells.filter((c) => c === null).length,
        types: look.SURFACE_TYPES.length, neutral: [look.DEFAULT_LOOK.fog.density, look.DEFAULT_LOOK.post.grain, look.DEFAULT_LOOK.post.vignette, look.DEFAULT_LOOK.sky.clouds],
        dayBrighter: sky.intensity > dusk.intensity, duskWarmer: dusk.sun[2] < sky.sun[2] }));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=site, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["same"] == 0 and 0 < out["near"] < out["far"]
    assert out["halfMasked"] > 0 and out["types"] == 13
    assert out["neutral"] == [0, 0, 0, 0]  # the defaults add nothing the reference does not show
    assert out["dayBrighter"] and out["duskWarmer"]


def _gpu_browser() -> bool:
    if platform.system() != "Darwin" or not TOOLCHAIN_THREE:
        return False  # the fit renders thousands of frames: only worth running where a headless GPU works
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
            return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _gpu_browser(), reason="needs a headless GPU browser (macOS) and the toolchain's three.js")
def test_the_fitter_recovers_a_hidden_look_from_its_pictures(tmp_path):
    """Known answer: the page renders a look it then forgets; only the pictures are left to fit to."""
    import functools
    import http.server
    import threading

    from playwright.sync_api import sync_playwright

    from bench_builder.gl_backend import gl_backend_args

    site = _site(tmp_path)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(lf._Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=gl_backend_args({"GBB_GL_BACKEND": "gpu"}))
            page = browser.new_page(viewport={"width": 640, "height": 360})
            page.goto(f"http://127.0.0.1:{server.server_port}/demo/fit.html?sweeps=3&budget=45000")
            page.wait_for_selector("body[data-ready='1']", timeout=180000)
            result = page.evaluate("(() => { const r = { ...window.__result }; delete r.images; return r; })()")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
    assert "error" not in result, result.get("error")
    assert result["after"] < result["before"] * 0.35
    assert all(after < before for before, after in zip(*result["perShot"]))
    turn = abs((result["fitted"]["sunAzimuth"] - result["truth"]["sunAzimuth"] + 180) % 360 - 180)
    assert turn < 45 and abs(result["fitted"]["clouds"] - result["truth"]["clouds"]) < 0.3
