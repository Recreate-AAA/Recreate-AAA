"""The scripted hands-on test of a build's controls (bench_builder.controls_probe)."""

from __future__ import annotations

import pytest

from bench_builder import controls_probe

GOOD_PAGE = r"""<!doctype html><canvas id=c width=1280 height=720 style="width:1280px;height:720px;display:block"></canvas><script>
const q = new URLSearchParams(location.search), canvas = document.getElementById('c'), keys = new Set();
const s = {x: 0, y: 1.7, z: 0, yaw: 0, pitch: 0};
const mouse = q.get('mouse') !== 'off', sign = q.get('invert') ? -1 : 1, slide = q.get('slide') ? 1 : 0;
let vx = 0, vz = 0;
if (mouse) canvas.addEventListener('click', () => canvas.requestPointerLock());
addEventListener('mousemove', e => { if (!mouse || document.pointerLockElement !== canvas) return;
  s.yaw += sign * e.movementX * 0.12; s.pitch = Math.max(-85, Math.min(85, s.pitch - e.movementY * 0.12)); });
addEventListener('keydown', e => keys.add(e.code)); addEventListener('keyup', e => keys.delete(e.code));
let last = performance.now();
function frame(now) { const dt = Math.min(0.05, (now - last) / 1000); last = now;
  let f = (keys.has('KeyW') ? 1 : 0) - (keys.has('KeyS') ? 1 : 0), r = (keys.has('KeyD') ? 1 : 0) - (keys.has('KeyA') ? 1 : 0);
  const pad = navigator.getGamepads && navigator.getGamepads()[0];
  if (pad && !q.get('nopad')) { const dz = v => Math.abs(v) < 0.15 ? 0 : v; f -= dz(pad.axes[1]); r += dz(pad.axes[0]); s.yaw += dz(pad.axes[2]) * 120 * dt; }
  const n = Math.hypot(f, r); if (n > 1 && !q.get('fastdiagonal')) { f /= n; r /= n; }
  const yaw = s.yaw * Math.PI / 180, speed = 3.2;
  const wx = (f * Math.sin(yaw) + r * Math.cos(yaw)) * speed, wz = (-f * Math.cos(yaw) + r * Math.sin(yaw)) * speed;
  if (slide) { vx += (wx - vx) * dt * 0.8; vz += (wz - vz) * dt * 0.8; } else { vx = wx; vz = wz; }
  const step = q.get('perframe') ? 1 / 60 : dt;   // perframe: a constant per frame, whatever the frame rate
  s.x += vx * step; s.z += vz * step; requestAnimationFrame(frame); }
requestAnimationFrame(frame);
window.__gbbSceneProbe = () => ({camera: {position: [s.x, s.y, s.z], yaw_deg: ((s.yaw % 360) + 540) % 360 - 180, pitch_deg: s.pitch, roll_deg: 0}});
</script>"""


def test_turns_and_travel_are_read_relative_to_where_the_camera_faces():
    assert controls_probe._turn(170, -170) == pytest.approx(20) and controls_probe._turn(10, -10) == pytest.approx(-20)
    facing_east = {"x": 0, "z": 0, "yaw": 90}
    distance, forward, right = controls_probe._travel(facing_east, {"x": 2, "z": 1, "yaw": 90})
    assert distance == pytest.approx(5 ** 0.5) and forward == pytest.approx(2) and right == pytest.approx(1)
    assert controls_probe.camera_mode({"player_camera": {"mode": "first_person", "walk_speed_mps": 2.5}}) == ("first_person", 2.5)
    assert controls_probe.camera_mode({"player_camera": {"mode": "side_2d"}}) == (None, None)
    assert controls_probe.camera_mode({}) == (None, None)


def test_without_a_scene_probe_the_filmed_picture_says_which_gestures_did_anything():
    windows = [{"id": name, "start": 2.0 * i, "end": 2.0 * i + 1.0} for i, name in enumerate(
        ["idle", "mouse_right", "mouse_left", "mouse_up", "mouse_down", "w", "s", "a", "d",
         "pad_forward", "pad_right", "pad_right_half"])]

    def track(values):
        rows = []
        for window in windows:
            pan, tilt, expand, energy = values.get(window["id"], (0, 0, 0, 0))
            rows += [{"t": window["start"] + 0.1 * k, "pan": pan, "tilt": tilt, "expand": expand, "energy": energy,
                      "cut": False} for k in range(2, 10)]
        return {"rows": rows}

    keys_only = controls_probe.picture_checks(track({"w": (0, 0, 0.3, 0.07), "s": (0, 0, -0.3, 0.07),
                                                     "a": (-0.1, 0, 0, 0.15), "d": (0.1, 0, 0, 0.15)}),
                                              windows, captured=False)
    verdicts = {c["id"]: c["verdict"] for c in keys_only["checks"]}
    assert verdicts["mouse_capture"] == verdicts["mouse_look"] == verdicts["gamepad_move"] == verdicts["gamepad_look"] == "fail"
    assert verdicts["move_forward"] == verdicts["move_back"] == verdicts["strafe_left"] == verdicts["idle"] == "pass"
    assert keys_only["method"] == "picture" and keys_only["failed"] == 5
    text = "\n".join(controls_probe.controls_feedback(keys_only))
    assert "moving the mouse does not turn the view" in text and "5 failed" in text
    everything = controls_probe.picture_checks(track({
        "mouse_right": (0.3, 0, 0, 0.3), "mouse_left": (-0.3, 0, 0, 0.3), "mouse_up": (0, 0.2, 0, 0.2),
        "mouse_down": (0, -0.2, 0, 0.2), "w": (0, 0, 0.3, 0.07), "s": (0, 0, -0.3, 0.07), "a": (-0.1, 0, 0, 0.15),
        "d": (0.1, 0, 0, 0.15), "pad_forward": (0, 0, 0.3, 0.07), "pad_right": (0.3, 0, 0, 0.3),
        "pad_right_half": (0.15, 0, 0, 0.15)}), windows, captured=True)
    assert everything["failed"] == 0 and controls_probe.controls_feedback(everything) == []
    inverted = controls_probe.picture_checks(track({"mouse_right": (-0.3, 0, 0, 0.3), "mouse_left": (0.3, 0, 0, 0.3)}),
                                             windows, captured=True)
    assert "turns the view left" in next(c["note"] for c in inverted["checks"] if c["id"] == "mouse_look")
    assert controls_probe.controls_feedback({"status": "error"}) == [] and controls_probe.controls_feedback(None) == []


def test_a_build_that_moves_per_frame_is_named_whatever_the_replay_shows():
    same = controls_probe.frame_rate_checks({30: {"walk_mps": 3.2, "mouse_turn_deg": 14.4, "stick_turn_deg_per_s": 120},
                                             120: {"walk_mps": 3.25, "mouse_turn_deg": 14.4, "stick_turn_deg_per_s": 119}})
    assert [(c["id"], c["verdict"]) for c in same] == [("frame_rate_walk", "pass"), ("frame_rate_mouse", "pass"),
                                                       ("frame_rate_stick", "pass")]
    tied = controls_probe.frame_rate_checks({30: {"walk_mps": 1.6, "mouse_turn_deg": 14.4, "stick_turn_deg_per_s": 30},
                                             120: {"walk_mps": 6.4, "mouse_turn_deg": 3.6, "stick_turn_deg_per_s": 120}})
    assert [c["verdict"] for c in tied] == ["fail", "fail", "fail"]
    assert "1.6 m/s at 30 frames a second, 6.4 at 120" in tied[0]["note"] and tied[0]["ratio"] == 4
    assert "never scaled by the frame time" in tied[1]["note"]
    # Nothing to compare: one rate did not load, or the gesture does nothing at either rate.
    assert controls_probe.frame_rate_checks({30: {"walk_mps": 3.2}, 120: None}) == []
    assert controls_probe.frame_rate_checks({30: {"walk_mps": 0.0}, 120: {"walk_mps": 0.01}}) == []


class _SlowPage:
    """A page on the fixed-step clock that renders at a quarter of real time: W walks 1.4 m per game second."""

    def __init__(self, stuck: bool = False):
        self.clock, self.z, self.held, self.keyboard, self.stuck = 0.0, 0.0, set(), self, stuck

    def _advance(self, ms):
        self.z -= 1.4 * ms / 1000 if "w" in self.held else 0.0
        self.clock += ms

    def wait_for_timeout(self, ms):
        self._advance(0.0 if self.stuck else ms / 4)

    def wait_for_function(self, expression, arg, timeout):
        if self.stuck:
            raise TimeoutError("the page's clock stands still")
        self._advance(max(0.0, arg - self.clock))

    def evaluate(self, script, arg=None):
        if "__gbbSceneProbe" in script:
            return {"x": 0.0, "y": 1.7, "z": self.z, "yaw": 0.0, "pitch": 0.0, "roll": 0.0, "t": self.clock}
        return self.clock if "performance.now" in script else None

    def down(self, key):
        self.held.add(key)

    def up(self, key):
        self.held.discard(key)


def test_a_slow_render_holds_keys_for_game_time_and_unmeasured_checks_are_not_passes(monkeypatch):
    held = controls_probe._Driver(_SlowPage()).hold(["w"], 1.0)
    distance, forward, _ = controls_probe._travel(held["before"], held["released"])
    # A wall-clock second was a quarter of a game second here: 0.35 m, "holding W does not move the player".
    assert distance == pytest.approx(1.4, abs=0.05) and forward > 0 and held["seconds"] == pytest.approx(1.0, abs=0.03)
    assert held["stop_seconds"] == pytest.approx(0.0, abs=0.01)
    monkeypatch.setattr(controls_probe, "_SLOWEST", 0.05)       # a page whose clock stands still is not waited on forever
    stuck = controls_probe._Driver(_SlowPage(stuck=True))
    assert stuck.settle(1.0)["t"] == 0.0 and stuck.hold(["w"], 0.2)["seconds"] == 0.2
    checks = [controls_probe._check("mouse_capture", "pass", ""), controls_probe._check("mouse_look", "unmeasured", ""),
              controls_probe._check("move_forward", "fail", "")]
    assert controls_probe._passed(checks) == 1
    text = "\n".join(controls_probe.controls_feedback({"status": "error", "reason": "the browser did not finish"}))
    assert "could not finish: the browser did not finish" in text and "count as 0" in text


def _browser() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
            return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _browser(), reason="needs Playwright's Chromium")
def test_a_page_with_ordinary_controls_passes_and_broken_ones_are_named(tmp_path):
    from playwright.sync_api import sync_playwright

    (tmp_path / "index.html").write_text(GOOD_PAGE)
    server, port = controls_probe._serve(tmp_path)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)

            def run(query: str) -> dict:
                context = browser.new_context(viewport={"width": 1280, "height": 720})
                context.add_init_script(controls_probe.VIRTUAL_GAMEPAD_SCRIPT)
                context.add_init_script(controls_probe.POINTER_LOCK_SCRIPT)
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{port}/index.html{query}")
                result = controls_probe.probe_page(page, walk_speed_mps=3.2)
                context.close()
                return result

            good = run("")
            assert good["status"] == "measured" and good["failed"] == 0, good["checks"]
            assert good["feel"]["look_deg_per_px"] == pytest.approx(0.12, abs=0.02)
            assert good["feel"]["walk_speed_mps"] == pytest.approx(3.2, abs=0.4)
            assert good["feel"]["stick_turn_deg_per_s"] == pytest.approx(120, abs=20)
            failed = lambda result: {c["id"] for c in result["checks"] if c["verdict"] == "fail"}  # noqa: E731
            # The replay-only build: keys work, nothing a person holds does.
            assert failed(run("?mouse=off&nopad=1")) == {"mouse_capture", "mouse_look", "gamepad_move", "gamepad_look"}
            assert "mouse_look" in failed(run("?invert=1"))
            assert {"move_stops", "move_starts"} & failed(run("?slide=1"))
            assert "diagonal_speed" in failed(run("?fastdiagonal=1"))
            # The same page at 30 and at 120 steps a second: time-based movement agrees, per-frame does not.
            url = f"http://127.0.0.1:{port}/index.html"
            assert {c["id"]: c["verdict"] for c in controls_probe._frame_rates(browser, url)} == {
                "frame_rate_walk": "pass", "frame_rate_mouse": "pass", "frame_rate_stick": "pass"}
            per_frame = {c["id"]: c for c in controls_probe._frame_rates(browser, url + "?perframe=1")}
            assert per_frame["frame_rate_walk"]["verdict"] == "fail"
            assert per_frame["frame_rate_walk"]["ratio"] == pytest.approx(4, rel=0.15)
            assert per_frame["frame_rate_mouse"]["verdict"] == "pass"
            browser.close()
    finally:
        server.terminate()
