"""The channels still frames cannot show (motion, sound) and the replay's graphics backend."""

from __future__ import annotations

import json
import subprocess

import pytest

from bench_builder import audio_meter, gl_backend, independent_review


def test_the_graphics_backend_is_chosen_by_one_switch_and_software_stays_the_default():
    assert gl_backend.gl_backend_args({}) == ["--enable-unsafe-swiftshader"]
    assert gl_backend.gl_backend_args({"GBB_GL_BACKEND": "gpu"}, "Darwin") == [
        "--use-angle=metal", "--enable-gpu", "--force_high_performance_gpu", "--enable-unsafe-swiftshader"]
    assert gl_backend.gl_backend_args({"GBB_GL_BACKEND": "gpu"}, "Windows")[:3] == [
        "--use-angle=d3d11", "--enable-gpu", "--force_high_performance_gpu"]
    assert "--use-angle=vulkan" in gl_backend.gl_backend_args({"GBB_GL_BACKEND": "gpu"}, "Linux")
    # auto takes the GPU only where a headless one is known to work.
    assert gl_backend.gl_backend_args({"GBB_GL_BACKEND": "auto"}, "Linux") == ["--enable-unsafe-swiftshader"]
    assert "--use-angle=metal" in gl_backend.gl_backend_args({"GBB_GL_BACKEND": "auto"}, "Darwin")
    with pytest.raises(ValueError, match="software, gpu or auto"):
        gl_backend.gl_backend_args({"GBB_GL_BACKEND": "fast"})


def test_the_replay_browser_and_the_screenshot_broker_choose_the_same_backend():
    from bench_builder.gamegym_bridge import require_backend

    browser = require_backend("gamegym.browser")
    for choice in ("software", "gpu", "auto"):
        for system in ("Darwin", "Linux", "Windows"):
            environ = {"GBB_GL_BACKEND": choice}
            assert browser.gl_backend_args(environ, system) == gl_backend.gl_backend_args(environ, system)


def _probe(stdout: str, returncode: int = 0, calls: list | None = None):
    """A run_isolated stand-in for the GPU probe's child process."""
    def run(argv, timeout, **_kwargs):
        if calls is not None:
            calls.append(tuple(argv))
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="")
    return run


def test_search_gpu_takes_the_card_chromium_reports_and_otherwise_stays_in_software():
    nvidia = "ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU (0x000028E0) Direct3D11 vs_5_0 ps_5_0, D3D11)"
    calls: list = []
    assert gl_backend.search_gpu(_probe(json.dumps({"renderer": nvidia}) + "\n", calls=calls)) == {
        "backend": "gpu", "renderer": nvidia}
    assert calls[0][1:] == ("-m", "bench_builder.gl_backend", "--probe")
    swiftshader = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)"
    assert gl_backend.search_gpu(_probe(json.dumps({"renderer": swiftshader}))) == {
        "backend": "software", "renderer": swiftshader}
    # No WebGL, a probe that failed, and one that hung are all software.
    for probe in (_probe(json.dumps({"renderer": ""})), _probe("", returncode=1), _probe("not json")):
        assert gl_backend.search_gpu(probe) == {"backend": "software", "renderer": "no WebGL renderer answered"}

    def hangs(argv, timeout, **_kwargs):
        raise subprocess.TimeoutExpired(argv, timeout)
    assert gl_backend.search_gpu(hangs)["backend"] == "software"


def test_search_gpu_sets_the_backend_for_one_round_and_restores_it(monkeypatch):
    found = {"backend": "gpu", "renderer": "Apple M3 Max"}
    searches: list[int] = []
    monkeypatch.setattr(gl_backend, "search_gpu", lambda: searches.append(1) or found)
    environ = {"GBB_GL_BACKEND": "software"}
    with gl_backend.searched_gpu(True, environ) as gpu:
        assert gpu == found and environ["GBB_GL_BACKEND"] == "gpu"
    assert environ == {"GBB_GL_BACKEND": "software"}
    # A round that fails still gives the previous choice back.
    environ = {}
    with pytest.raises(RuntimeError), gl_backend.searched_gpu(True, environ):
        assert environ["GBB_GL_BACKEND"] == "gpu"
        raise RuntimeError("the round failed")
    assert environ == {}
    with gl_backend.searched_gpu(False, environ) as gpu:
        assert gpu is None and environ == {}
    assert len(searches) == 2


class _Page:
    def __init__(self, data):
        self.data = data

    def evaluate(self, _script):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


def test_the_pages_sound_is_saved_on_the_replay_clock(tmp_path):
    assert json.dumps(list(audio_meter.BAND_EDGES_HZ)) in audio_meter.AUDIO_METER_SCRIPT
    rows = [{"performance_ms": 1000 + 100 * i, "db": -30.0, "bands": [-40.0] * 8, "contexts": 1, "media": 0}
            for i in range(30)]
    path = tmp_path / "audio.json"
    audio_meter.write_audio_log(_Page({"start": 1500.0, "rows": rows}), path)
    log = audio_meter.load_audio_log(path)
    # Samples from before the replay started are dropped; the rest count from its first input.
    assert log["contexts"] == 1 and [row["t"] for row in log["rows"][:3]] == [0.0, 0.1, 0.2] and len(log["rows"]) == 25
    # A page that never started a replay, or broke, leaves a log nobody compares.
    audio_meter.write_audio_log(_Page({"start": None, "rows": rows}), path)
    assert audio_meter.load_audio_log(path) is None
    audio_meter.write_audio_log(_Page(RuntimeError("page closed")), path)
    assert audio_meter.load_audio_log(path) is None and "page closed" in path.read_text()


def test_the_review_reports_weak_motion_and_sound_and_stays_quiet_when_they_match(tmp_path):
    replay = {"replayed_seconds": 60,
              "motion_check": {"score": 0.41, "worst": [
                  {"start": 12, "end": 15, "reason": "reference turns right for 3 s here, the build keeps facing the same way"}]},
              "audio_check": {"score": 0.0, "silent_build": True, "reference": "Audio, 60 s: overall level -12 dB\nsecond line"}}
    (tmp_path / "replay.json").write_text(json.dumps(replay))
    channels = independent_review.replay_channels(tmp_path / "replay.json")
    assert set(channels) == {"motion", "audio"}
    text = "\n".join(independent_review.channel_feedback(channels))
    assert "12-15 s: reference turns right" in text and "The build is silent; the source is not" in text
    assert "Audio, 60 s" in text and "second line" not in text
    fine = {"motion": {"score": 0.9, "worst": []}, "audio": {"score": 0.85}}
    assert independent_review.channel_feedback(fine) == []
    unheard = {"audio": {"score": None, "reason": "the build plays <audio> elements straight to the speakers"}}
    assert "Not measured" in "\n".join(independent_review.channel_feedback(unheard))
    # Several recordings: the weakest one speaks for the build.
    (tmp_path / "replay.json").write_text(json.dumps({
        "a": {"motion_check": {"score": 0.8}}, "b": {"motion_check": {"score": 0.3}}}))
    assert independent_review.replay_channels(tmp_path / "replay.json")["motion"]["score"] == 0.3
    assert independent_review.replay_channels(tmp_path / "missing.json") == {}


def test_the_recorded_sticks_are_played_back_on_the_replay_clock(tmp_path, monkeypatch):
    from bench_builder import gamepad_replay

    session = tmp_path / "session"
    (session / "nitrogen").mkdir(parents=True)
    rows = [{"frame": i, "time_ns": round(i / 30 * 1e9), "buttons": ["south"] if i == 3 else [],
             "left_stick": [0.0, -0.4 if i < 30 else -1.0], "right_stick": [0.25, 0.0]} for i in range(90)]
    (session / "nitrogen" / "gamepad.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    path = gamepad_replay.session_gamepad(session)
    frames, fps = gamepad_replay.stick_frames(path)
    assert fps == pytest.approx(30, abs=0.01) and len(frames) == 90 and frames[0] == [0.0, -0.4, 0.25, 0.0]
    # A segment replay starts later in the recording: its first frame is the recording's frame at that time.
    late, _ = gamepad_replay.stick_frames(path, start=1.0)
    assert len(late) == 60 and late[0][1] == -1.0
    script = gamepad_replay.playback_script(path, start=1.0)
    assert "__gbbPad" in script and "[0.0,-1.0,0.25,0.0]" in script and "south" not in script   # sticks only
    assert gamepad_replay.playback_script(tmp_path / "session" / "nitrogen" / "gamepad.jsonl", start=99) is None
    monkeypatch.setenv("GBB_ANALOG_REPLAY", "off")
    assert gamepad_replay.session_gamepad(session) is None
    assert gamepad_replay.session_gamepad(tmp_path) is None


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="requires JavaScript")
def test_each_step_of_the_replay_clock_reads_its_own_stick_frame_whenever_the_page_loaded(tmp_path):
    """The clock steps at the sticks' rate, so each step lands on a frame's edge; which frame a step read
    used to follow the rounding of the moment the page loaded, and a turn came out a fraction of a degree
    different from one replay to the next (Sponza, 2026-11-24: one replay in nine, 0.03 of the scene score)."""
    from bench_builder import gamepad_replay

    pad = tmp_path / "gamepad.jsonl"
    pad.write_text("".join(json.dumps({"time_ns": round(i / 30 * 1e9), "left_stick": [0, 0], "right_stick": [i / 1000, 0]}) + "\n"
                           for i in range(900)))
    harness = """
const window = globalThis, listeners = [];
let now = 0;
Object.defineProperty(globalThis, 'navigator', {value: {}, configurable: true});
Object.defineProperty(globalThis, 'performance', {value: {now: () => now}, configurable: true});
globalThis.Event = class { constructor(type) { this.type = type; } };
window.dispatchEvent = () => true; globalThis.setInterval = () => 0;
SCRIPT
const wrong = [];
for (const base of [301.7, 1234.5678, 2931.123456789, 4000.000001, 77.7])
  for (const first of [5, 61, 233]) {
    const step = 1000 / 30; now = base + first * step; window.__gamegymReplayState = {start: now};
    for (let n = 1; n < 900; n++) {
      now = base + (first + n) * step;
      const read = navigator.getGamepads()[0].axes[2];
      if (read !== n / 1000) wrong.push([base, first, n, read]);
    }
  }
console.log(JSON.stringify(wrong.slice(0, 3)));
""".replace("SCRIPT", gamepad_replay.playback_script(pad))
    done = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == []
