from __future__ import annotations

import json
import math
import mimetypes
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from bisect import bisect_right
from collections import Counter
from contextlib import AbstractContextManager
from dataclasses import dataclass
from dataclasses import replace as dataclass_replace
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


GL_BACKEND_ENV = "GBB_GL_BACKEND"


def gl_backend_args(environ: dict[str, str] | None = None, system: str | None = None) -> list[str]:
    """Chromium flags that choose how WebGL is drawn in headless replays.

    ``GBB_GL_BACKEND`` is ``software`` (SwiftShader on the CPU: the same on every machine, and slow),
    ``gpu`` (the machine's graphics card) or ``auto`` (the graphics card where a headless one is known
    to work, software elsewhere). On an Apple-silicon Mac a 1.5M-triangle scene with shadows drew in
    3.6 ms on the GPU against 122 ms in software, so the backend decides how heavy a scene a replay
    can show without dropping frames. The GPU flags ask for the high-performance card, so a dual-GPU
    laptop draws on its discrete one. SwiftShader stays allowed as the fallback in every mode.
    """
    choice = (os.environ if environ is None else environ).get(GL_BACKEND_ENV, "software").strip().lower()
    system = platform.system() if system is None else system
    if choice not in {"software", "gpu", "auto"}:
        raise ValueError(f"{GL_BACKEND_ENV} must be software, gpu or auto, not {choice!r}")
    if choice == "software" or (choice == "auto" and system != "Darwin"):
        return ["--enable-unsafe-swiftshader"]
    angle = {"Darwin": "metal", "Windows": "d3d11"}.get(system, "vulkan")
    return [f"--use-angle={angle}", "--enable-gpu", "--force_high_performance_gpu", "--enable-unsafe-swiftshader"]


SESSION_SCHEMA = "gamegym.browser.session.v1"
MIN_GODOT_VERSION = (4, 7, 1)
MIN_PLAYWRIGHT_VERSION = (1, 59, 0)
DEFAULT_VIEWPORT = (1280, 720)
CAPTURE_DRAIN_INTERVAL_SECONDS = 0.05
GODOT_PHYSICS_TICKS_PER_SECOND = 60
LOGICAL_VIDEO_FPS = 25
# A web replay on the logical clock may run slower than real time (one fixed step per rendered frame),
# but never slower than this before it is cut short.
LOGICAL_CLOCK_MAX_SLOWDOWN = 4.0
# Frames the game draws between its canvas being ready and replay time zero, the same on every replay:
# enough for the opening picture to be on screen, too few for anything to have moved.
LOGICAL_CLOCK_SETTLE_FRAMES = 2
# A frame-stepped replay matches the frame rate of the reference video; this applies when it has none.
STEPPED_VIDEO_FPS = 30
STEPPED_VIDEO_BITRATE = "6M"


def _start_webm_encoder(path: Path, fps: float, bitrate: str) -> subprocess.Popen:
    """FFmpeg reading JPEG frames from stdin and writing a VP8 WebM at a constant frame rate."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("FFmpeg is required to encode a replay video")
    command = [
        ffmpeg, "-v", "error",
        "-f", "image2pipe", "-framerate", f"{fps:g}", "-vcodec", "mjpeg", "-i", "pipe:0",
        "-an", "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", bitrate,
        # A JPEG's values span the full range and VP8 cannot say so: unconverted, a decoder stretches them
        # (shadows to black, the mean down by a tenth; 30 dB against the frame instead of 44).
        "-vf", "scale=in_range=pc:out_range=tv,pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p",
        "-y", str(path),
    ]
    return subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )


def _finish_webm_encoder(process: subprocess.Popen, write_error: OSError | None, label: str) -> None:
    assert process.stdin is not None and process.stderr is not None
    try:
        process.stdin.close()
    except OSError as exc:
        write_error = write_error or exc
    error_output = process.stderr.read().decode("utf-8", errors="replace")
    if process.wait() != 0 or write_error is not None:
        raise RuntimeError(f"FFmpeg failed to encode {label}: " + (error_output.strip() or str(write_error)))


def _reference_video_timing(
    source_dir: Path, source_metadata: dict[str, Any], fallback_duration: float
) -> tuple[float, float]:
    """Frame rate and duration of the replay source's own video.

    A frame-stepped replay copies both, so its video starts at the trace's zero like the reference
    video does, lasts as long, and has one frame for each of the reference's frames. A source with
    no readable video falls back to STEPPED_VIDEO_FPS over the replayed duration.
    """
    video = source_dir / str((source_metadata.get("video") or {}).get("filename") or "recording.webm")
    ffprobe = shutil.which("ffprobe")
    if video.is_file() and ffprobe is not None:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=r_frame_rate:format=duration", "-of", "json", str(video)],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode == 0:
            probe = json.loads(result.stdout or "{}")
            numerator, _, denominator = str(
                ((probe.get("streams") or [{}])[0]).get("r_frame_rate") or "0/0"
            ).partition("/")
            try:
                fps = float(numerator) / float(denominator or 1)
                duration = float((probe.get("format") or {}).get("duration") or 0)
            except (ValueError, ZeroDivisionError):
                fps = duration = 0.0
            if 0 < fps <= 240 and duration > 0:
                return fps, duration
    return float(STEPPED_VIDEO_FPS), fallback_duration


def parse_viewport(value: str | tuple[int, int]) -> tuple[int, int]:
    if isinstance(value, tuple):
        width, height = value
    else:
        match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", value)
        if match is None:
            raise ValueError("viewport must use WIDTHxHEIGHT form")
        width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        raise ValueError("viewport dimensions must be positive")
    return int(width), int(height)


def _physics_tick_for_time_ns(
    time_ns: int,
    ticks_per_second: int = GODOT_PHYSICS_TICKS_PER_SECOND,
) -> int:
    """Map a trace timestamp to the first physics tick at or after it."""
    if time_ns < 0:
        raise ValueError("replay event timestamps must be non-negative")
    if ticks_per_second <= 0:
        raise ValueError("physics ticks per second must be positive")
    nanoseconds_per_second = 1_000_000_000
    return (
        time_ns * ticks_per_second + nanoseconds_per_second - 1
    ) // nanoseconds_per_second


def _physics_tick_events(
    events: Iterable[dict[str, Any]],
    ticks_per_second: int = GODOT_PHYSICS_TICKS_PER_SECOND,
) -> list[dict[str, Any]]:
    scheduled: list[dict[str, Any]] = []
    for event in events:
        item = dict(event)
        item["gamegym_tick"] = _physics_tick_for_time_ns(
            int(item["time_ns"]), ticks_per_second
        )
        scheduled.append(item)
    return scheduled


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(path: Path, payload: Any) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    temporary.replace(path)


def _jsonl_write(path: Path, values: Iterable[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n" for value in values),
        encoding="utf-8",
    )


def _safe_prefix(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip()).strip("._")
    return cleaned or "recording"


@dataclass(frozen=True)
class BrowserArtifacts:
    session_dir: Path
    video: Path
    input: Path
    metadata: Path
    frame_timestamps: Path
    browser_log: Path

    @classmethod
    def create(cls, sessions_path: Path, prefix: str) -> "BrowserArtifacts":
        sessions_path = sessions_path.expanduser()
        sessions_path.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = f"{_safe_prefix(prefix)}_{timestamp}"
        session_dir = sessions_path / base
        suffix = 1
        while session_dir.exists():
            session_dir = sessions_path / f"{base}-{suffix}"
            suffix += 1
        session_dir.mkdir()
        artifacts = cls(
            session_dir=session_dir.resolve(),
            video=session_dir / "recording.webm",
            input=session_dir / "input.jsonl",
            metadata=session_dir / "session_metadata.json",
            frame_timestamps=session_dir / "frame_timestamps.jsonl",
            browser_log=session_dir / "browser.log",
        )
        artifacts.input.touch()
        artifacts.frame_timestamps.touch()
        artifacts.browser_log.touch()
        _json_dump(
            artifacts.metadata,
            {
                "schema": SESSION_SCHEMA,
                "status": "initializing",
                "created_at_utc": _utc_now(),
                "session_path": str(artifacts.session_dir),
            },
        )
        return artifacts


class BrowserLog:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def write(self, source: str, message: str) -> None:
        line = json.dumps(
            {"time_utc": _utc_now(), "source": source, "message": str(message)},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        with self._lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")


def _set_project_setting(text: str, section: str, key: str, value: str) -> str:
    section_header = f"[{section}]"
    section_match = re.search(
        rf"(?ms)^\[{re.escape(section)}\]\s*\n(?P<body>.*?)(?=^\[|\Z)",
        text,
    )
    assignment = f"{key}={value}"
    if section_match is None:
        separator = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        return f"{text}{separator}{section_header}\n\n{assignment}\n"

    body = section_match.group("body")
    key_pattern = re.compile(rf"(?m)^{re.escape(key)}=.*$")
    if key_pattern.search(body):
        new_body = key_pattern.sub(assignment, body, count=1)
    else:
        new_body = body.rstrip() + f"\n{assignment}\n\n"
    return text[: section_match.start("body")] + new_body + text[section_match.end("body") :]


GODOT_REPLAY_BRIDGE = r'''extends Node

const REPLAY_PROCESS_PRIORITY := -1000000

var _window
var _requested_scene := ""
var _event_counts: Dictionary = {}
var _event_count := 0
var _trace_event_count := 0
var _sum_dx := 0.0
var _sum_dy := 0.0
var _held_keys: Dictionary = {}
var _held_buttons: Dictionary = {}
var _pointer_locked := false
var _trace_events: Array = []
var _trace_index := 0
var _replay_tick := -1
var _duration_tick := 0
var _physics_ticks_per_second := 60
var _replay_active := false
var _replay_complete := false
var _max_event_lateness_ticks := 0
var _event_tick_deliveries: Array = []
var _released_key_count := 0
var _released_button_count := 0
var _released_pointer_lock := false

func _enter_tree() -> void:
    process_physics_priority = REPLAY_PROCESS_PRIORITY

func _ready() -> void:
    if not OS.has_feature("web"):
        return
    # Replay input is injected explicitly at physics boundaries. Frame-based
    # input accumulation would reintroduce a dependency on rendering cadence.
    Input.use_accumulated_input = false
    _window = JavaScriptBridge.get_interface("window")
    for arg in OS.get_cmdline_user_args():
        if arg.begins_with("--gamegym-scene="):
            _requested_scene = arg.trim_prefix("--gamegym-scene=")
            if get_tree().current_scene == null or get_tree().current_scene.scene_file_path != _requested_scene:
                get_tree().call_deferred("change_scene_to_file", _requested_scene)
    _publish_state()

func _process(_delta: float) -> void:
    if _window == null:
        return
    _publish_state()

func _physics_process(_delta: float) -> void:
    if _window == null:
        return
    _load_replay_if_available()
    if bool(_window.__gamegymConsumeReplayStop.call()):
        _release_held_inputs()
        Input.flush_buffered_events()
        _replay_active = false
        _publish_replay_stats()
    if not _replay_active:
        return

    _replay_tick += 1
    while _trace_index < _trace_events.size():
        var data = _trace_events[_trace_index]
        var due_tick := int(data.get("gamegym_tick", 0))
        if due_tick > _replay_tick:
            break
        _max_event_lateness_ticks = max(
            _max_event_lateness_ticks, _replay_tick - due_tick
        )
        _dispatch(data, true)
        _trace_index += 1
    Input.flush_buffered_events()
    _window.__gamegymSetGodotReplayProgress.call(
        null, _replay_tick, _trace_event_count
    )

    if _replay_tick >= _duration_tick:
        # End held state at the deterministic recording boundary, before game
        # nodes run this physics tick. Waiting for the browser to request
        # cleanup would make the final state depend on Playwright latency.
        _release_held_inputs()
        Input.flush_buffered_events()
        _replay_active = false
        _replay_complete = true
        # Detailed delivery diagnostics are intentionally serialized once.
        # Publishing the growing delivery array every tick makes dense traces
        # increasingly expensive in single-threaded Web exports.
        _publish_replay_stats()
        _window.__gamegymSetGodotReplayDone.call(null, true, _replay_tick)

func _load_replay_if_available() -> void:
    if _replay_active or _replay_complete:
        return
    var raw = _window.__gamegymTakeReplayJson.call()
    if typeof(raw) != TYPE_STRING or raw == "":
        return
    var payload = JSON.parse_string(raw)
    if typeof(payload) != TYPE_DICTIONARY:
        return
    var events = payload.get("events", [])
    if typeof(events) != TYPE_ARRAY:
        return

    _event_counts.clear()
    _event_count = 0
    _trace_event_count = 0
    _sum_dx = 0.0
    _sum_dy = 0.0
    _held_keys.clear()
    _held_buttons.clear()
    _pointer_locked = false
    _trace_events = events
    _trace_index = 0
    _replay_tick = -1
    _duration_tick = max(0, int(payload.get("duration_tick", 0)))
    _physics_ticks_per_second = max(
        1, int(payload.get("physics_ticks_per_second", 60))
    )
    _max_event_lateness_ticks = 0
    _event_tick_deliveries.clear()
    _released_key_count = 0
    _released_button_count = 0
    _released_pointer_lock = false
    _replay_complete = false
    _replay_active = true
    _window.__gamegymSetGodotReplayProgress.call(null, -1, 0)
    _window.__gamegymSetGodotReplayDone.call(null, false, -1)

func _publish_state() -> void:
    var scene_path := ""
    if get_tree().current_scene != null:
        scene_path = get_tree().current_scene.scene_file_path
        # Exported/converted scenes can omit scene_file_path. Since the
        # disposable project also selects the requested scene as main, a
        # non-null current scene confirms the requested entry point is active.
        if scene_path.is_empty():
            scene_path = _requested_scene
    _window.__gamegymSetGodotState.call(null, scene_path)

func _position(data: Dictionary) -> Vector2:
    return Vector2(float(data.get("canvas_x", 0.0)), float(data.get("canvas_y", 0.0)))

func is_replay_pointer_locked() -> bool:
    # Headless Chromium cannot establish native pointer lock, but replayed
    # games still need to observe the trace's logical capture state. Projects
    # that gate relative mouse handling on Input.mouse_mode can use this
    # fallback without changing their behavior outside a GameGym replay.
    return _replay_active and _pointer_locked

func _godot_key_name(browser_name: String) -> String:
    match browser_name:
        "ArrowLeft":
            return "Left"
        "ArrowRight":
            return "Right"
        "ArrowUp":
            return "Up"
        "ArrowDown":
            return "Down"
        "Control":
            return "Ctrl"
        " ":
            return "Space"
        "OS":
            return "Meta"
        _:
            return browser_name

func _physical_key_name(data: Dictionary) -> String:
    var code := str(data.get("code", ""))
    if code.begins_with("Key") and code.length() == 4:
        return code.substr(3)
    if code.begins_with("Digit") and code.length() == 6:
        return code.substr(5)
    match code:
        "ShiftLeft", "ShiftRight":
            return "Shift"
        "ControlLeft", "ControlRight":
            return "Ctrl"
        "AltLeft", "AltRight":
            return "Alt"
        "MetaLeft", "MetaRight":
            return "Meta"
        _:
            return _godot_key_name(code if not code.is_empty() else str(data.get("key", "")))

func _keycode_from_name(value: String) -> int:
    if value == "Alt":
        return KEY_ALT
    if value == "Meta":
        return KEY_META
    return OS.find_keycode_from_string(value)

func _dispatch(data: Dictionary, trace_event: bool = false) -> void:
    var kind := str(data.get("event", ""))
    _track_event(data, kind, trace_event)
    if kind == "key_press" or kind == "key_release":
        var key_event := InputEventKey.new()
        key_event.pressed = kind == "key_press"
        key_event.echo = bool(data.get("repeat", false))
        # Browser KeyboardEvent.keyCode is not Godot's Key enum: Enter is 13
        # in the browser but KEY_ENTER is 4194309, for example. Translate the
        # semantic and physical names instead of copying that integer.
        key_event.keycode = int(data.get(
            "godot_keycode",
            _keycode_from_name(_godot_key_name(str(data.get("key", ""))))
        ))
        key_event.physical_keycode = int(data.get(
            "godot_physical_keycode",
            _keycode_from_name(_physical_key_name(data))
        ))
        key_event.unicode = int(data.get("unicode", 0))
        key_event.shift_pressed = bool(data.get("shift", false))
        key_event.alt_pressed = bool(data.get("alt", false))
        key_event.ctrl_pressed = bool(data.get("ctrl", false))
        key_event.meta_pressed = bool(data.get("meta", false))
        Input.parse_input_event(key_event)
    elif kind == "mouse_move":
        var motion := InputEventMouseMotion.new()
        motion.position = _position(data)
        motion.global_position = motion.position
        motion.relative = Vector2(float(data.get("dx", 0.0)), float(data.get("dy", 0.0)))
        motion.screen_relative = motion.relative
        motion.button_mask = int(data.get("button_mask", 0))
        Input.parse_input_event(motion)
    elif kind == "mouse_press" or kind == "mouse_release":
        var button := InputEventMouseButton.new()
        button.pressed = kind == "mouse_press"
        button.position = _position(data)
        button.global_position = button.position
        button.button_index = int(data.get("godot_button", 1))
        button.button_mask = int(data.get("button_mask", 0))
        button.factor = float(data.get("factor", 1.0))
        Input.parse_input_event(button)
    elif kind == "wheel":
        _wheel(data)
    elif kind == "focus":
        if bool(data.get("focused", true)):
            get_viewport().gui_get_focus_owner()
    elif kind == "pointer_lock":
        Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if bool(data.get("locked", false)) else Input.MOUSE_MODE_VISIBLE

func _track_event(data: Dictionary, kind: String, trace_event: bool) -> void:
    _event_count += 1
    _event_counts[kind] = int(_event_counts.get(kind, 0)) + 1
    if trace_event:
        _trace_event_count += 1
        _event_tick_deliveries.append({
            "seq": int(data.get("seq", -1)),
            "scheduled_tick": int(data.get("gamegym_tick", 0)),
            "delivered_tick": _replay_tick,
        })
    if kind == "key_press" or kind == "key_release":
        var key_id := str(data.get("code", data.get("key", "")))
        if kind == "key_press":
            _held_keys[key_id] = data.duplicate(true)
        else:
            _held_keys.erase(key_id)
    elif kind == "mouse_press" or kind == "mouse_release":
        var button_id := str(int(data.get("button", 0)))
        if kind == "mouse_press":
            _held_buttons[button_id] = data.duplicate(true)
        else:
            _held_buttons.erase(button_id)
    elif kind == "mouse_move":
        _sum_dx += float(data.get("dx", 0.0))
        _sum_dy += float(data.get("dy", 0.0))
    elif kind == "pointer_lock":
        _pointer_locked = bool(data.get("locked", false))

func _release_held_inputs() -> void:
    var pressed_keys := _held_keys.values()
    var pressed_buttons := _held_buttons.values()
    _released_key_count += pressed_keys.size()
    _released_button_count += pressed_buttons.size()
    _released_pointer_lock = _released_pointer_lock or _pointer_locked
    for pressed in pressed_keys:
        var release: Dictionary = pressed.duplicate(true)
        release["event"] = "key_release"
        release["repeat"] = false
        _dispatch(release, false)
    for pressed in pressed_buttons:
        var release: Dictionary = pressed.duplicate(true)
        release["event"] = "mouse_release"
        release["buttons"] = 0
        release["button_mask"] = 0
        _dispatch(release, false)
    if _pointer_locked:
        _dispatch({"event": "pointer_lock", "locked": false}, false)

func _publish_replay_stats() -> void:
    var stats := {
        "event_count": _event_count,
        "trace_event_count": _trace_event_count,
        "scheduled_event_count": _trace_events.size(),
        "event_counts": _event_counts,
        "sum_dx": _sum_dx,
        "sum_dy": _sum_dy,
        "held_keys": _held_keys.keys(),
        "held_buttons": _held_buttons.keys(),
        "pointer_locked": _pointer_locked,
        "godot_mouse_captured": Input.mouse_mode == Input.MOUSE_MODE_CAPTURED,
        "replay_tick": _replay_tick,
        "duration_tick": _duration_tick,
        "physics_ticks_per_second": _physics_ticks_per_second,
        "replay_complete": _replay_complete,
        "max_event_lateness_ticks": _max_event_lateness_ticks,
        "event_tick_deliveries": _event_tick_deliveries,
        "released_key_count": _released_key_count,
        "released_button_count": _released_button_count,
        "released_pointer_lock": _released_pointer_lock,
    }
    _window.__gamegymSetGodotReplayStats.call(null, JSON.stringify(stats))

func _wheel(data: Dictionary) -> void:
    var dy := float(data.get("delta_y", 0.0))
    var dx := float(data.get("delta_x", 0.0))
    var indexes: Array[int] = []
    if dy < 0.0:
        indexes.append(MOUSE_BUTTON_WHEEL_UP)
    elif dy > 0.0:
        indexes.append(MOUSE_BUTTON_WHEEL_DOWN)
    if dx < 0.0:
        indexes.append(MOUSE_BUTTON_WHEEL_LEFT)
    elif dx > 0.0:
        indexes.append(MOUSE_BUTTON_WHEEL_RIGHT)
    for index in indexes:
        for pressed in [true, false]:
            var wheel_event := InputEventMouseButton.new()
            wheel_event.pressed = pressed
            wheel_event.position = _position(data)
            wheel_event.global_position = wheel_event.position
            wheel_event.button_index = index
            wheel_event.factor = float(data.get("factor", 1.0))
            Input.parse_input_event(wheel_event)
'''


def _godot_shell(args: list[str], viewport: tuple[int, int]) -> str:
    width, height = viewport
    serialized_args = json.dumps(args, ensure_ascii=False)
    expected_scene = next(
        (
            value.removeprefix("--gamegym-scene=")
            for value in args
            if value.startswith("--gamegym-scene=")
        ),
        "",
    )
    serialized_scene = json.dumps(expected_scene, ensure_ascii=False)
    return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>$GODOT_PROJECT_NAME</title>
  $GODOT_HEAD_INCLUDE
  <style>
    html,body {{ width:100%; height:100%; margin:0; overflow:hidden; background:#000; }}
    #canvas {{ display:block; width:100vw; height:100vh; outline:0; }}
    #gamegym-overlay {{ position:fixed; inset:0; z-index:2147483647; display:grid;
      place-items:center; color:#fff; background:#10141beF; font:600 24px system-ui,sans-serif; }}
  </style>
</head>
<body>
  <canvas id="canvas" width="{width}" height="{height}" tabindex="0"></canvas>
  <div id="gamegym-overlay">Loading Godot Web export…</div>
  <script src="$GODOT_URL"></script>
  <script>
    window.__gamegymEngineStarted = false;
    window.__gamegymEngineError = null;
    window.__gamegymGodotBridgeReady = false;
    window.__gamegymGodotScene = "";
    window.__gamegymGodotReplayStats = null;
    window.__gamegymExpectedScene = {serialized_scene};
    window.__gamegymReplayQueue = [];
    window.__gamegymDrainReplayJson = () => JSON.stringify(window.__gamegymReplayQueue.splice(0));
    window.__gamegymSetGodotState = scene => {{
      window.__gamegymGodotBridgeReady = true;
      window.__gamegymGodotScene = scene || window.__gamegymExpectedScene || "";
    }};
    window.__gamegymSetGodotReplayStats = raw => {{
      try {{ window.__gamegymGodotReplayStats = JSON.parse(raw); }}
      catch (error) {{ console.error("Invalid GameGym replay statistics", error); }}
    }};
    const config = $GODOT_CONFIG;
    const engine = new Engine(config);
    engine.startGame({{
      args: {serialized_args},
      canvas: document.getElementById("canvas"),
      canvasResizePolicy: 0,
    }}).then(() => {{
      window.__gamegymEngineStarted = true;
      let frames = 0;
      const rendered = () => {{
        window.__gamegymRenderedFrames = ++frames;
        if (frames < 3) requestAnimationFrame(rendered);
      }};
      requestAnimationFrame(rendered);
    }}).catch(error => {{
      window.__gamegymEngineError = String(error && (error.stack || error));
      document.getElementById("gamegym-overlay").textContent = "Godot failed to start";
      console.error(error);
    }});
  </script>
</body>
</html>
'''


def _export_preset(web_threads: bool, *, index: int = 0) -> str:
    return f'''[preset.{index}]

name="GameGym Web"
platform="Web"
runnable=true
advanced_options=false
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter=""
export_path=""
patches=PackedStringArray()
encryption_include_filters=""
encryption_exclude_filters=""
seed=0
encrypt_pck=false
encrypt_directory=false
script_export_mode=2

[preset.{index}.options]

custom_template/debug=""
custom_template/release=""
variant/extensions_support=false
variant/thread_support={'true' if web_threads else 'false'}
vram_texture_compression/for_desktop=true
vram_texture_compression/for_mobile=false
html/export_icon=false
html/custom_html_shell="res://gamegym_shell.html"
html/head_include=""
html/canvas_resize_policy=0
html/focus_canvas_on_start=true
html/experimental_virtual_keyboard=false
progressive_web_app/enabled=false
progressive_web_app/ensure_cross_origin_isolation_headers=false
'''


def _existing_web_export_preset(text: str) -> str | None:
    """Return the first Web preset name without normalizing the user's file."""
    current_index: int | None = None
    current: dict[str, str] = {}

    def web_name() -> str | None:
        if current.get("platform") != "Web":
            return None
        return current.get("name") or None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        header = re.fullmatch(r"\[preset\.(\d+)\]", line)
        if header:
            if current_index is not None:
                found = web_name()
                if found:
                    return found
            current_index = int(header.group(1))
            current = {}
            continue
        if line.startswith("["):
            if current_index is not None:
                found = web_name()
                if found:
                    return found
            current_index = None
            current = {}
            continue
        if current_index is None or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key in {"name", "platform"}:
            try:
                decoded = json.loads(value)
            except json.JSONDecodeError:
                decoded = value.strip('"')
            if isinstance(decoded, str):
                current[key] = decoded
    return web_name() if current_index is not None else None


def _next_export_preset_index(text: str) -> int:
    indices = [int(value) for value in re.findall(r"(?m)^\[preset\.(\d+)\]\s*$", text)]
    return max(indices, default=-1) + 1


@dataclass(frozen=True)
class GodotWebBuild:
    root: Path
    project_copy: Path
    web_root: Path
    url_path: str
    scene: str | None
    seed: int | None
    milestone: str | None
    web_threads: bool


class GodotWebExporter(AbstractContextManager[GodotWebBuild]):
    """Export a Godot project from an isolated, disposable copy."""

    def __init__(
        self,
        project: Path,
        *,
        scene: str | None,
        seed: int | None,
        milestone: str | None,
        viewport: tuple[int, int],
        web_threads: bool = False,
        verbose: bool = False,
        godot_binary: str = "godot",
        log: BrowserLog | None = None,
    ):
        self.project = project.expanduser().resolve()
        self.scene = scene
        self.seed = seed
        self.milestone = milestone
        self.viewport = parse_viewport(viewport)
        self.web_threads = web_threads
        self.verbose = verbose
        self.godot_binary = godot_binary
        self.log = log
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self.build: GodotWebBuild | None = None

    def __enter__(self) -> GodotWebBuild:
        try:
            return self._export()
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _export(self) -> GodotWebBuild:
        if not (self.project / "project.godot").is_file():
            raise FileNotFoundError(f"Godot project not found: {self.project}")
        if next(self.project.rglob("*.cs"), None) is not None or next(self.project.rglob("*.csproj"), None) is not None:
            raise ValueError("C# Godot projects are not supported by the browser recorder")
        if next(self.project.rglob("*.gdextension"), None) is not None:
            raise ValueError("Godot Web GDExtensions are not supported by the browser recorder")
        if self.scene is not None:
            if not self.scene.startswith("res://"):
                raise ValueError("scene must use a res:// path")
            if not (self.project / self.scene.removeprefix("res://")).is_file():
                raise FileNotFoundError(f"Godot scene not found: {self.scene}")

        self._temporary = tempfile.TemporaryDirectory(prefix="gamegym-web-export-")
        root = Path(self._temporary.name)
        project_copy = root / "project"
        shutil.copytree(
            self.project,
            project_copy,
            ignore=shutil.ignore_patterns(".git", ".godot", ".mono", "bin", "obj"),
        )
        web_root = root / "web"
        web_root.mkdir()
        args: list[str] = []
        custom_args = []
        if self.scene is not None:
            custom_args.append(f"--gamegym-scene={self.scene}")
        if self.seed is not None:
            custom_args.append(f"--seed={self.seed}")
        if self.milestone:
            custom_args.append(f"--milestone={self.milestone}")
        if custom_args:
            args.append("--")
            args.extend(custom_args)

        project_file = project_copy / "project.godot"
        project_text = project_file.read_text(encoding="utf-8")
        project_text = _set_project_setting(
            project_text, "rendering", "renderer/rendering_method", '"gl_compatibility"'
        )
        project_text = _set_project_setting(
            project_text, "rendering", "renderer/rendering_method.mobile", '"gl_compatibility"'
        )
        project_text = _set_project_setting(
            project_text, "display", "window/size/mode", "0"
        )
        project_text = _set_project_setting(
            project_text, "application", "run/max_fps", "60"
        )
        project_text = _set_project_setting(
            project_text,
            "physics",
            "common/physics_ticks_per_second",
            str(GODOT_PHYSICS_TICKS_PER_SECOND),
        )
        project_text = _set_project_setting(
            project_text, "physics", "common/physics_jitter_fix", "0.0"
        )
        project_text = _set_project_setting(
            project_text, "physics", "common/physics_interpolation", "false"
        )
        project_text = _set_project_setting(
            project_text,
            "autoload",
            "GameGymBrowserBridge",
            '"*res://gamegym_browser_bridge.gd"',
        )
        if self.scene is not None:
            # Official Web templates disable engine path overrides such as
            # `--scene`, so select the requested entry point only in the
            # disposable copy. The matching user argument remains available
            # to the bridge and project code through EngineConfig.args.
            project_text = _set_project_setting(
                project_text,
                "application",
                "run/main_scene",
                json.dumps(self.scene),
            )
        project_file.write_text(project_text, encoding="utf-8")
        (project_copy / "gamegym_browser_bridge.gd").write_text(GODOT_REPLAY_BRIDGE, encoding="utf-8")
        preset_file = project_copy / "export_presets.cfg"
        preset_text = preset_file.read_text(encoding="utf-8") if preset_file.is_file() else ""
        export_preset_name = _existing_web_export_preset(preset_text)
        if export_preset_name is None:
            shell_file = project_copy / "gamegym_shell.html"
            if not shell_file.exists():
                shell_file.write_text(_godot_shell(args, self.viewport), encoding="utf-8")
            generated = _export_preset(
                self.web_threads,
                index=_next_export_preset_index(preset_text),
            )
            separator = "" if not preset_text or preset_text.endswith("\n\n") else ("\n" if preset_text.endswith("\n") else "\n\n")
            preset_file.write_text(preset_text + separator + generated, encoding="utf-8")
            export_preset_name = "GameGym Web"
        elif self.log:
            self.log.write("export-preset", f"Using existing Web preset {export_preset_name!r}")

        # Import resources to completion before exporting. On a fresh copy,
        # projects with many first-run imports can otherwise leave the export
        # request waiting indefinitely for the editor filesystem scan.
        import_command = [
            self.godot_binary,
            "--headless",
            "--path",
            str(project_copy),
            "--import",
        ]
        self._run_godot(import_command, phase="import", timeout=120)

        command = [
            self.godot_binary,
            "--headless",
            "--path",
            str(project_copy),
            "--export-release",
            export_preset_name,
            str(web_root / "index.html"),
        ]
        self._run_godot(command, phase="export", timeout=300)
        if not (web_root / "index.html").is_file():
            self.__exit__(None, None, None)
            raise RuntimeError("Godot reported a successful Web export but index.html is missing")

        self.build = GodotWebBuild(
            root=root,
            project_copy=project_copy,
            web_root=web_root,
            url_path="/index.html",
            scene=self.scene,
            seed=self.seed,
            milestone=self.milestone,
            web_threads=self.web_threads,
        )
        return self.build

    def _run_godot(
        self,
        command: list[str],
        *,
        phase: str,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        if self.log:
            self.log.write(phase, " ".join(command))
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            if self.log:
                self.log.write(f"godot.{phase}", f"timed out after {timeout:g}s")
            raise TimeoutError(
                f"Godot Web {phase} timed out after {timeout:g}s"
            ) from exc
        if self.log:
            if result.stdout:
                self.log.write("godot.stdout", result.stdout)
            if result.stderr:
                self.log.write("godot.stderr", result.stderr)
        if self.verbose:
            if result.stdout:
                print(result.stdout, end="", flush=True)
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr, flush=True)
        if result.returncode:
            raise RuntimeError(
                f"Godot Web {phase} failed. Run `python cli.py browser-doctor` "
                "for setup details.\n"
                + (result.stderr or result.stdout).strip()
            )
        return result

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self._temporary is not None:
            self._temporary.cleanup()
        self._temporary = None
        self.build = None


class _GameGymRequestHandler(SimpleHTTPRequestHandler):
    server_version = "GameGymHTTP/1.0"

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        logger: Callable[[str], None] | None = getattr(self.server, "gamegym_logger", None)
        if logger is not None:
            logger(format % args)


mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/octet-stream", ".pck")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("video/webm", ".webm")


class BrowserHTTPServer(AbstractContextManager["BrowserHTTPServer"]):
    def __init__(self, root: Path, log: BrowserLog | None = None):
        self.root = root.resolve()
        self.log = log
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str | None = None

    def __enter__(self) -> "BrowserHTTPServer":
        try:
            handler = partial(_GameGymRequestHandler, directory=str(self.root))
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            self._server.daemon_threads = True
            self._server.gamegym_logger = (
                (lambda message: self.log.write("http", message)) if self.log else None
            )
            host, port = self._server.server_address[:2]
            self.url = f"http://{host}:{port}"
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._server = None
        self._thread = None


CAPTURE_SHIM = r'''
(() => {
  if (window.__gamegymCapture) return;
  const state = {
    armed: false, startPerf: 0, seq: 0, queue: [], lastX: 0, lastY: 0,
    keys: new Set(), buttons: new Set(), pointerLocked: false,
  };
  const canvas = () => document.querySelector("canvas");
  const coords = event => {
    const c = canvas();
    const rect = c ? c.getBoundingClientRect() : {left:0, top:0, width:innerWidth, height:innerHeight};
    let x = state.pointerLocked ? state.lastX : event.clientX - rect.left;
    let y = state.pointerLocked ? state.lastY : event.clientY - rect.top;
    x = Math.max(0, Math.min(rect.width || 1, Number.isFinite(x) ? x : state.lastX));
    y = Math.max(0, Math.min(rect.height || 1, Number.isFinite(y) ? y : state.lastY));
    state.lastX = x; state.lastY = y;
    return {
      canvas_x:x, canvas_y:y,
      normalized_x:x / Math.max(rect.width, 1),
      normalized_y:y / Math.max(rect.height, 1),
      client_x:event.clientX || 0, client_y:event.clientY || 0,
    };
  };
  const emit = payload => {
    if (!state.armed) return;
    state.queue.push(Object.assign({
      time_ns: Math.max(0, Math.round((performance.now() - state.startPerf) * 1e6)),
      seq: state.seq++,
    }, payload));
  };
  const modifiers = e => ({shift:!!e.shiftKey, alt:!!e.altKey, ctrl:!!e.ctrlKey, meta:!!e.metaKey});
  document.addEventListener("keydown", e => {
    state.keys.add(e.code || e.key);
    emit(Object.assign({event:"key_press", key:e.key, code:e.code, keycode:e.keyCode || 0,
      unicode:e.key && e.key.length === 1 ? e.key.codePointAt(0) : 0, repeat:e.repeat}, modifiers(e)));
  }, true);
  document.addEventListener("keyup", e => {
    state.keys.delete(e.code || e.key);
    emit(Object.assign({event:"key_release", key:e.key, code:e.code, keycode:e.keyCode || 0,
      unicode:e.key && e.key.length === 1 ? e.key.codePointAt(0) : 0, repeat:false}, modifiers(e)));
  }, true);
  document.addEventListener("mousemove", e => emit(Object.assign({event:"mouse_move",
    dx:e.movementX || 0, dy:e.movementY || 0, buttons:e.buttons || 0,
    button_mask:e.buttons || 0, pointer_locked:state.pointerLocked}, coords(e))), true);
  document.addEventListener("mousedown", e => {
    state.buttons.add(e.button);
    emit(Object.assign({event:"mouse_press", button:e.button, buttons:e.buttons || 0,
      button_mask:e.buttons || 0, godot_button:e.button === 0 ? 1 : (e.button === 1 ? 3 : 2),
      pointer_locked:state.pointerLocked}, coords(e)));
  }, true);
  document.addEventListener("mouseup", e => {
    state.buttons.delete(e.button);
    emit(Object.assign({event:"mouse_release", button:e.button, buttons:e.buttons || 0,
      button_mask:e.buttons || 0, godot_button:e.button === 0 ? 1 : (e.button === 1 ? 3 : 2),
      pointer_locked:state.pointerLocked}, coords(e)));
  }, true);
  document.addEventListener("wheel", e => emit(Object.assign({event:"wheel",
    delta_x:e.deltaX, delta_y:e.deltaY, delta_z:e.deltaZ, delta_mode:e.deltaMode,
    factor:1, pointer_locked:state.pointerLocked}, coords(e))), {capture:true, passive:true});
  window.addEventListener("focus", () => emit({event:"focus", focused:true}), true);
  window.addEventListener("blur", () => emit({event:"focus", focused:false}), true);
  document.addEventListener("pointerlockchange", () => {
    state.pointerLocked = !!document.pointerLockElement;
    emit({event:"pointer_lock", locked:state.pointerLocked});
  }, true);

  const ensureOverlay = () => {
    let overlay = document.getElementById("gamegym-overlay");
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.id = "gamegym-overlay";
      Object.assign(overlay.style, {position:"fixed", inset:"0", zIndex:"2147483647",
        display:"grid", placeItems:"center", color:"#fff", background:"#10141bef",
        font:"600 24px system-ui,sans-serif"});
      document.body.appendChild(overlay);
    }
    return overlay;
  };
  window.__gamegymShowOverlay = (text, clickable) => {
    const overlay = ensureOverlay();
    Object.assign(overlay.style, {position:"fixed", inset:"0", zIndex:"2147483647",
      display:"grid", placeItems:"center", pointerEvents:"auto", color:"#fff",
      background:"#10141bef", font:"600 24px system-ui,sans-serif"});
    const gameCanvas = canvas();
    if (gameCanvas) {
      gameCanvas.dataset.gamegymPointerEvents = gameCanvas.style.pointerEvents || "";
      gameCanvas.style.pointerEvents = "none";
    }
    overlay.replaceChildren();
    if (clickable) {
      const button = document.createElement("button");
      button.textContent = text;
      Object.assign(button.style, {font:"inherit", padding:"16px 28px", cursor:"pointer"});
      button.addEventListener("click", e => {
        e.preventDefault(); e.stopPropagation();
        window.__gamegymArmRequested = true;
      }, {once:true});
      overlay.appendChild(button);
    } else {
      overlay.textContent = text;
    }
    overlay.style.display = "grid";
  };
  window.__gamegymPrepareAutomaticActivation = () => {
    const overlay = ensureOverlay();
    Object.assign(overlay.style, {position:"fixed", inset:"0", zIndex:"2147483647",
      display:"block", pointerEvents:"auto", background:"transparent"});
    const gameCanvas = canvas();
    if (gameCanvas) {
      gameCanvas.dataset.gamegymPointerEvents = gameCanvas.style.pointerEvents || "";
      gameCanvas.style.pointerEvents = "none";
    }
    overlay.replaceChildren();
    const target = document.createElement("button");
    target.type = "button";
    target.setAttribute("aria-label", "GameGym browser activation");
    Object.assign(target.style, {position:"absolute", inset:"0", width:"100%", height:"100%",
      margin:"0", padding:"0", border:"0", opacity:"0", cursor:"default"});
    target.addEventListener("click", event => {
      event.preventDefault(); event.stopPropagation();
      window.__gamegymArmRequested = true;
    }, {once:true});
    overlay.appendChild(target);
  };
  window.__gamegymHideOverlay = () => {
    const overlay = document.getElementById("gamegym-overlay");
    if (overlay) overlay.remove();
    const gameCanvas = canvas();
    if (gameCanvas) {
      gameCanvas.style.pointerEvents = gameCanvas.dataset.gamegymPointerEvents || "";
      delete gameCanvas.dataset.gamegymPointerEvents;
    }
  };
  window.__gamegymArmCapture = () => {
    state.queue.length = 0; state.seq = 0; state.startPerf = performance.now(); state.armed = true;
    return {performance_time_origin_ms:performance.timeOrigin,
      capture_start_performance_ms:state.startPerf,
      capture_start_epoch_ms:performance.timeOrigin + state.startPerf};
  };
  window.__gamegymDrainCapture = () => state.queue.splice(0);
  window.__gamegymStopCapture = () => {
    state.armed = false;
    return {events:state.queue.splice(0), held_keys:Array.from(state.keys),
      held_buttons:Array.from(state.buttons), pointer_locked:state.pointerLocked,
      stop_performance_ms:performance.now()};
  };
  window.__gamegymRenderedFrames = window.__gamegymRenderedFrames || 0;
  const tick = () => { window.__gamegymRenderedFrames++; requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
  window.__gamegymCapture = state;
})();
'''


LOGICAL_CLOCK = r'''
(() => {
  // A fixed-step clock for web replays. From the first script on, the page's time moves one fixed step per
  // rendered frame: performance.now(), Date.now(), requestAnimationFrame timestamps and timers all follow
  // it, so the same inputs give the same game whatever the machine's frame rate is. It runs from page load,
  // not from the first input, so nothing the game read or scheduled earlier carries a real-time remainder.
  //
  // The harness needs a moment between "the canvas is ready" and "the replay starts", and that moment is
  // never the same length twice. So two steps after the canvas is ready the clock holds:
  // game time stops, the page's own frame callbacks and timers wait, and only callbacks registered during
  // the hold (the harness's) still run. begin() lets go, and every replay starts from the same game state.
  if (window.__gamegymClock) return;
  const perf = window.performance;
  const realNow = perf.now.bind(perf), realDateNow = Date.now.bind(Date);
  const realRaf = window.requestAnimationFrame.bind(window);
  const realSetTimeout = window.setTimeout.bind(window), realClearTimeout = window.clearTimeout.bind(window);
  const clock = {armed:false, hz:0, step:0, tick:0, base:0, dateBase:0, dueReal:0, lastFrame:0,
    armedReal:0, startTick:null, stopAt:0, beganReal:0, doneWallMs:null, timeline:[], realNow,
    autoHold:__AUTO_HOLD__, settleTicks:__SETTLE_TICKS__, readyTick:null, held:false};
  const realSetInterval = window.setInterval.bind(window);
  let frames = new Map(), frameId = 0, waiting = null;
  const timers = new Map();
  let timerId = 0x40000000;
  const now = () => clock.armed ? clock.base + clock.tick * clock.step : realNow();
  const run = (callback, ...args) => {
    try { callback(...args); }
    catch (error) { realSetTimeout(() => { throw error; }, 0); }   // report it like the browser would
  };
  const fire = (id, timer) => {
    if (timer.every == null) timers.delete(id);
    else { timer.due += Math.max(timer.every, 1); if (!clock.armed) timer.native = realSetTimeout(() => fire(id, timer), Math.max(timer.every, 1)); }
    run(timer.callback, ...timer.args);
  };
  const addTimer = (callback, delay, args, repeat) => {
    if (typeof callback !== "function") return realSetTimeout(callback, delay);
    // During a hold the page's own timers wait; a new one belongs to the harness and runs in real time.
    if (clock.held) return (repeat ? realSetInterval : realSetTimeout)(callback, delay, ...args);
    const wait = Math.max(0, Number(delay) || 0), id = ++timerId;
    const timer = {callback, args, every: repeat ? wait : null, due: now() + wait, native: null};
    timers.set(id, timer);
    if (!clock.armed) timer.native = realSetTimeout(() => fire(id, timer), wait);
    return id;
  };
  const dropTimer = id => {
    const timer = timers.get(id);
    if (!timer) return realClearTimeout(id);
    if (timer.native != null) realClearTimeout(timer.native);
    timers.delete(id);
  };
  const dueTimers = () => {
    // Timers that fall due this step, earliest first. A timer set for "now" by one of them runs in the
    // same step, up to a limit, so setTimeout(0) chains do not cost a frame each.
    for (let guard = 0; guard < 2000; guard++) {
      let next = null, nextId = 0;
      for (const [id, timer] of timers)
        if (timer.due <= now() && (!next || timer.due < next.due || (timer.due === next.due && id < nextId))) {
          next = timer; nextId = id;
        }
      if (!next) return;
      fire(nextId, next);
    }
  };
  const canvasReady = () => {
    const canvas = document.querySelector("canvas");
    if (!canvas || canvas.width <= 0 || canvas.height <= 0) return false;
    const rect = canvas.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && (window.__gamegymRenderedFrames || 0) >= 2;
  };
  clock.hold = () => {
    if (clock.held || clock.startTick != null) return clock;
    clock.held = true; waiting = frames; frames = new Map();
    return clock;
  };
  const pump = real => {
    realRaf(pump);
    if (clock.armed && clock.held) {
      const batch = frames; frames = new Map();
      for (const callback of batch.values()) run(callback, now());
      return;
    }
    if (clock.armed) {
      // Never faster than real time: a step waits for its turn, and a slow frame simply takes longer.
      if (clock.stopAt && clock.tick >= clock.stopAt) return;   // the replay is over: hold the last frame
      // Paced against an even timeline, not against the last step: a 50 Hz page still gets its 30 steps.
      if (real < clock.dueReal - 4) return;
      clock.dueReal = Math.max(clock.dueReal + clock.step, real);
      clock.tick++;
      if (clock.startTick != null)
        clock.timeline.push({replay_tick: clock.tick - clock.startTick, timestamp_ms: perf.timeOrigin + realNow()});
      if (clock.stopAt && clock.tick >= clock.stopAt) clock.doneWallMs = realNow() - clock.beganReal;
      dueTimers();
    } else clock.lastFrame = real;
    const batch = frames; frames = new Map();
    const stamp = clock.armed ? now() : real;
    for (const callback of batch.values()) run(callback, stamp);
    if (clock.armed && clock.autoHold && clock.startTick == null) {
      if (clock.readyTick == null && canvasReady()) clock.readyTick = clock.tick;
      if (clock.readyTick != null && clock.tick >= clock.readyTick + clock.settleTicks) clock.hold();
    }
  };
  realRaf(pump);
  window.requestAnimationFrame = callback => { frames.set(++frameId, callback); return frameId; };
  window.cancelAnimationFrame = id => { frames.delete(id); };
  window.setTimeout = (callback, delay, ...args) => addTimer(callback, delay, args, false);
  window.setInterval = (callback, delay, ...args) => addTimer(callback, delay, args, true);
  window.clearTimeout = window.clearInterval = dropTimer;
  Object.defineProperty(perf, "now", {value: now, configurable: true, writable: true});
  Date.now = () => clock.armed ? Math.round(clock.dateBase + now() - clock.base) : realDateNow();
  try { Object.defineProperty(document.timeline, "currentTime", {get: now, configurable: true}); } catch (error) {}
  clock.arm = hz => {
    if (clock.armed) return clock;
    clock.hz = Number(hz); clock.step = 1000 / clock.hz;
    clock.base = clock.lastFrame || realNow(); clock.dateBase = realDateNow();
    clock.armedReal = realNow(); clock.dueReal = clock.lastFrame || clock.armedReal; clock.tick = 0;
    for (const timer of timers.values()) {
      if (timer.native != null) realClearTimeout(timer.native);
      timer.native = null;
      timer.due = clock.base + Math.max(0, timer.due - clock.armedReal);
    }
    clock.armed = true;
    return clock;
  };
  // The replay covers the next `ticks` steps; the page then holds its last frame until release().
  clock.begin = ticks => {
    clock.dueReal = realNow();   // the hold is over: the next step is due now
    if (clock.held) {   // the page's waiting callbacks go first, in their old order
      clock.held = false;
      frames = new Map([...(waiting || new Map()), ...frames]); waiting = null;
    }
    clock.startTick = clock.tick; clock.stopAt = clock.tick + Number(ticks);
    clock.timeline = []; clock.beganReal = realNow(); clock.doneWallMs = null;
    return clock;
  };
  clock.replayTick = () => clock.startTick == null ? 0 : clock.tick - clock.startTick;
  clock.release = () => {
    // Back to real time (later timers start from here), so the page keeps running after the replay.
    if (!clock.armed) return;
    const virtual = now(), real = realNow();
    clock.armed = false; clock.stopAt = 0;
    for (const [id, timer] of timers) {
      timer.due = real + Math.max(0, timer.due - virtual);
      timer.native = realSetTimeout(() => fire(id, timer), Math.max(0, timer.due - real));
    }
  };
  window.__gamegymClock = clock;
  clock.arm(__HZ__);
})();
'''


def logical_clock_script(hz: int, *, auto_hold: bool = True) -> str:
    """The init script that puts a page on a fixed-step clock of ``hz`` steps a second.

    With ``auto_hold`` game time stops ``LOGICAL_CLOCK_SETTLE_FRAMES`` frames after the canvas is ready,
    until ``begin()``: that held frame is replay time zero."""
    return (
        LOGICAL_CLOCK.replace("__HZ__", str(int(hz)))
        .replace("__AUTO_HOLD__", "true" if auto_hold else "false")
        .replace("__SETTLE_TICKS__", str(LOGICAL_CLOCK_SETTLE_FRAMES))
    )


GODOT_BRIDGE_SHIM = r'''
(() => {
  // The project may use Godot's standard HTML shell or its own custom shell.
  // Keep the JS side of the autoload bridge independent of GameGym's optional
  // generated shell so preserving an existing Web export preset is safe.
  if (!Array.isArray(window.__gamegymReplayQueue)) window.__gamegymReplayQueue = [];
  if (typeof window.__gamegymDrainReplayJson !== "function") {
    window.__gamegymDrainReplayJson = () =>
      JSON.stringify(window.__gamegymReplayQueue.splice(0));
  }
  window.__gamegymReplayPayloadJson = "";
  window.__gamegymReplayStopRequested = false;
  window.__gamegymGodotReplayTimeline = [];
  window.__gamegymSetGodotReplayProgress = (tick, traceEventCount) => {
    const replayTick = Number(tick);
    const timeline = window.__gamegymGodotReplayTimeline;
    const previous = timeline[timeline.length - 1];
    if (!previous || previous.replay_tick !== replayTick) {
      timeline.push({
        replay_tick: replayTick,
        trace_event_count: Number(traceEventCount || 0),
        timestamp_ms: performance.timeOrigin + performance.now(),
      });
    }
  };
  window.__gamegymTakeReplayJson = () => {
    const raw = window.__gamegymReplayPayloadJson || "";
    window.__gamegymReplayPayloadJson = "";
    return raw;
  };
  window.__gamegymConsumeReplayStop = () => {
    const requested = !!window.__gamegymReplayStopRequested;
    window.__gamegymReplayStopRequested = false;
    return requested;
  };
  window.__gamegymSetGodotReplayDone = (done, tick) => {
    window.__gamegymReplayDone = !!done;
    window.__gamegymReplayDoneTick = Number(tick);
  };
  if (typeof window.__gamegymSetGodotState !== "function") {
    window.__gamegymSetGodotState = scene => {
      window.__gamegymEngineStarted = true;
      window.__gamegymGodotBridgeReady = true;
      window.__gamegymGodotScene = scene || window.__gamegymExpectedScene || "";
    };
  }
  if (typeof window.__gamegymSetGodotReplayStats !== "function") {
    window.__gamegymSetGodotReplayStats = raw => {
      try {
        window.__gamegymGodotReplayStats = JSON.parse(raw);
        const stats = window.__gamegymGodotReplayStats;
        window.__gamegymSetGodotReplayProgress(
          stats.replay_tick, stats.trace_event_count
        );
      }
      catch (error) { console.error("Invalid GameGym replay statistics", error); }
    };
  }
  if (window.__gamegymGodotBridgeReady == null) window.__gamegymGodotBridgeReady = false;
  if (window.__gamegymGodotScene == null) window.__gamegymGodotScene = "";
  if (window.__gamegymGodotReplayStats == null) window.__gamegymGodotReplayStats = null;
  if (window.__gamegymReplayDone == null) window.__gamegymReplayDone = false;
  if (window.__gamegymReplayDoneTick == null) window.__gamegymReplayDoneTick = -1;
})();
'''


REPLAY_SCHEDULER = r'''
(() => {
  if (window.__gamegymStartReplay) return;
  const canvas = () => document.querySelector("canvas");
  const keyTarget = () => canvas() || document.body || document;
  const mouseCoords = event => {
    const c = canvas();
    const rect = c ? c.getBoundingClientRect() : {left:0, top:0, width:innerWidth, height:innerHeight};
    const x = event.canvas_x != null ? event.canvas_x :
      (event.normalized_x != null ? event.normalized_x * rect.width : 0);
    const y = event.canvas_y != null ? event.canvas_y :
      (event.normalized_y != null ? event.normalized_y * rect.height : 0);
    return {clientX:rect.left + x, clientY:rect.top + y};
  };
  const domDispatch = (event, sourceTimeStamp) => {
    const target = keyTarget();
    const common = {bubbles:true, cancelable:true, composed:true};
    // Event time is when the recorded input occurred, not when a delayed rAF dispatches it.
    // Keep delivery lateness in the scheduler diagnostics; timestamp-aware applications must
    // receive the same input durations regardless of capture/render workload.
    const emit = input => {
      if (Number.isFinite(sourceTimeStamp))
        Object.defineProperty(input, "timeStamp", {value:sourceTimeStamp});
      target.dispatchEvent(input);
    };
    if (event.event === "key_press" || event.event === "key_release") {
      emit(new KeyboardEvent(event.event === "key_press" ? "keydown" : "keyup",
        Object.assign({}, common, {key:event.key || "", code:event.code || "", repeat:!!event.repeat,
          shiftKey:!!event.shift, altKey:!!event.alt, ctrlKey:!!event.ctrl, metaKey:!!event.meta})));
    } else if (event.event === "mouse_move") {
      emit(new MouseEvent("mousemove", Object.assign({}, common, mouseCoords(event),
        {movementX:event.dx || 0, movementY:event.dy || 0, buttons:event.buttons || 0})));
    } else if (event.event === "mouse_press" || event.event === "mouse_release") {
      emit(new MouseEvent(event.event === "mouse_press" ? "mousedown" : "mouseup",
        Object.assign({}, common, mouseCoords(event), {button:event.button || 0, buttons:event.buttons || 0})));
    } else if (event.event === "wheel") {
      emit(new WheelEvent("wheel", Object.assign({}, common, mouseCoords(event),
        {deltaX:event.delta_x || 0, deltaY:event.delta_y || 0, deltaZ:event.delta_z || 0,
          deltaMode:event.delta_mode || 0})));
    } else if (event.event === "focus") {
      if (event.focused === false) target.blur && target.blur(); else target.focus && target.focus();
    } else if (event.event === "pointer_lock") {
      if (event.locked && canvas()) canvas().requestPointerLock().catch(() => {});
      if (!event.locked && document.pointerLockElement) document.exitPointerLock();
    }
  };
  window.__gamegymStartReplay = (events, useGodotBridge, replayOptions) => {
    const options = replayOptions || {};
    const state = {events, index:0, start:performance.now(), done:false, stopped:false,
      heldKeys:new Map(), heldButtons:new Map(), pointerLocked:false,
      useGodotBridge:!!useGodotBridge, counts:{}, sum_dx:0, sum_dy:0,
      maxEventLatenessNs:0, worstEventTimeNs:null, eventsOver33Ms:0, maxFrameIntervalNs:0, lastFrameNow:null,
      physicsTicksPerSecond:Number(options.physicsTicksPerSecond || 60),
      durationTick:Number(options.durationTick || 0)};
    window.__gamegymReplayState = state;
    window.__gamegymReplayDone = false;
    window.__gamegymReplayDoneTick = -1;
    window.__gamegymGodotReplayTimeline = [];
    const dispatch = (event, elapsedNs) => {
      state.counts[event.event] = (state.counts[event.event] || 0) + 1;
      const scheduledNs = Number(event.time_ns || 0);
      const latenessNs = Math.max(0, elapsedNs - scheduledNs);
      if (latenessNs > 1e9 / 30) state.eventsOver33Ms++;
      if (latenessNs > state.maxEventLatenessNs) {
        state.maxEventLatenessNs = latenessNs;
        state.worstEventTimeNs = scheduledNs;
      }
      if (event.event === "key_press") state.heldKeys.set(event.code || event.key, event);
      if (event.event === "key_release") state.heldKeys.delete(event.code || event.key);
      if (event.event === "mouse_press") state.heldButtons.set(event.button || 0, event);
      if (event.event === "mouse_release") state.heldButtons.delete(event.button || 0);
      if (event.event === "mouse_move") { state.sum_dx += event.dx || 0; state.sum_dy += event.dy || 0; }
      if (event.event === "pointer_lock") state.pointerLocked = !!event.locked;
      domDispatch(event, state.start + scheduledNs / 1e6);
    };
    const frame = now => {
      if (state.stopped) return;
      if (state.lastFrameNow != null)
        state.maxFrameIntervalNs = Math.max(state.maxFrameIntervalNs,
          Math.round((now - state.lastFrameNow) * 1e6));
      state.lastFrameNow = now;
      const elapsedNs = Math.round((now - state.start) * 1e6);
      while (state.index < state.events.length && Number(state.events[state.index].time_ns || 0) <= elapsedNs) {
        dispatch(state.events[state.index], elapsedNs);
        state.index++;
      }
      if (state.index < state.events.length) requestAnimationFrame(frame);
      else { state.done = true; window.__gamegymReplayDone = true; }
    };
    const monitorFrame = now => {
      if (state.stopped) return;
      if (state.lastFrameNow != null)
        state.maxFrameIntervalNs = Math.max(state.maxFrameIntervalNs,
          Math.round((now - state.lastFrameNow) * 1e6));
      state.lastFrameNow = now;
      if (!window.__gamegymReplayDone) requestAnimationFrame(monitorFrame);
    };
    if (state.useGodotBridge) {
      window.__gamegymReplayStopRequested = false;
      window.__gamegymReplayPayloadJson = JSON.stringify({events:state.events,
        duration_tick:state.durationTick,
        physics_ticks_per_second:state.physicsTicksPerSecond});
      requestAnimationFrame(monitorFrame);
    } else {
      requestAnimationFrame(frame);
    }
    return {performance_time_origin_ms:performance.timeOrigin,
      capture_start_performance_ms:state.start,
      capture_start_epoch_ms:performance.timeOrigin + state.start,
      replay_timing_mode:state.useGodotBridge ? "physics_ticks" : "wall_clock",
      event_timestamp_mode:state.useGodotBridge ? "physics_ticks" : "recorded_source_time",
      physics_ticks_per_second:state.useGodotBridge ? state.physicsTicksPerSecond : null,
      duration_tick:state.useGodotBridge ? state.durationTick : null};
  };
  window.__gamegymStopReplay = () => {
    const state = window.__gamegymReplayState;
    if (!state) return {};
    state.stopped = true;
    if (state.useGodotBridge) {
      const stats = window.__gamegymGodotReplayStats || {};
      window.__gamegymReplayStopRequested = true;
      return {scheduled_event_count:state.events.length,
        dispatched_event_count:Number(stats.trace_event_count || 0),
        event_counts:stats.event_counts || {},
        sum_dx:Number(stats.sum_dx || 0), sum_dy:Number(stats.sum_dy || 0),
        released_key_count:Number(stats.released_key_count || 0),
        released_button_count:Number(stats.released_button_count || 0),
        released_pointer_lock:!!stats.released_pointer_lock,
        max_event_lateness_ns:Number(stats.max_event_lateness_ticks || 0) *
          (1e9 / state.physicsTicksPerSecond),
        max_event_lateness_ticks:Number(stats.max_event_lateness_ticks || 0),
        max_frame_interval_ns:state.maxFrameIntervalNs,
        replay_tick:Number(stats.replay_tick == null ? -1 : stats.replay_tick),
        duration_tick:Number(stats.duration_tick == null ? state.durationTick : stats.duration_tick),
        physics_ticks_per_second:state.physicsTicksPerSecond,
        event_tick_deliveries:stats.event_tick_deliveries || [],
        stop_performance_ms:performance.now()};
    }
    const c = canvas();
    for (const [key, pressed] of state.heldKeys) {
      const release = Object.assign({}, pressed, {event:"key_release", repeat:false, time_ns:0});
      domDispatch(release);
    }
    for (const [button, pressed] of state.heldButtons) {
      const release = Object.assign({}, pressed, {event:"mouse_release", buttons:0,
        button_mask:0, time_ns:0});
      domDispatch(release);
    }
    if (state.pointerLocked) {
      const release = {event:"pointer_lock", locked:false, time_ns:0};
      domDispatch(release);
    } else if (document.pointerLockElement) document.exitPointerLock();
    const result = {scheduled_event_count:state.events.length, dispatched_event_count:state.index,
      event_counts:state.counts, sum_dx:state.sum_dx, sum_dy:state.sum_dy,
      released_key_count:state.heldKeys.size, released_button_count:state.heldButtons.size,
      released_pointer_lock:state.pointerLocked,
      max_event_lateness_ns:state.maxEventLatenessNs,
      worst_event_time_ns:state.worstEventTimeNs, events_over_33ms:state.eventsOver33Ms,
      max_frame_interval_ns:state.maxFrameIntervalNs,
      stop_performance_ms:performance.now()};
    state.heldKeys.clear(); state.heldButtons.clear(); state.pointerLocked = false;
    return result;
  };
})();
'''


# A frame-stepped replay runs the page on Playwright's fake clock. Input events carry their own
# native timestamps, which would then disagree with performance.now(), so synthetic events are
# stamped with the fake clock when dispatched. Rendering is kept on the main thread (a game that
# renders through OffscreenCanvas in a worker falls back), so a frame is drawn by the time the
# clock step that produced it returns.
FRAME_STEP_SHIM = r'''
(() => {
  if (window.__gamegymFrameStepped) return;
  window.__gamegymFrameStepped = true;
  const stamps = new WeakMap();
  const dispatch = EventTarget.prototype.dispatchEvent;
  EventTarget.prototype.dispatchEvent = function (event) {
    if (!stamps.has(event)) stamps.set(event, performance.now());
    return dispatch.call(this, event);
  };
  Object.defineProperty(Event.prototype, "timeStamp", {configurable:true,
    get() { if (!stamps.has(this)) stamps.set(this, performance.now()); return stamps.get(this); }});
  try { delete HTMLCanvasElement.prototype.transferControlToOffscreen; } catch (error) {}
})();
'''


@dataclass(frozen=True)
class BrowserRunOptions:
    viewport: tuple[int, int] = DEFAULT_VIEWPORT
    headed: bool = False
    click_to_start: bool = False
    startup_timeout: float = 60.0
    browser: str = "chromium"
    # Web replays only: steps per second of the fixed-step replay clock (0 = replay on the wall clock).
    logical_clock_hz: int = 0
    # Hold game time two frames after the canvas is ready, until the replay starts. Off when the
    # harness itself waits a real-time while for the page (then the hold starts when that wait ends).
    logical_clock_auto_hold: bool = True
    # Integration hooks execute on the browser thread. They do not change the
    # session format or delegate input capture/replay to the caller.
    configure_context: Callable[[Any], None] | None = None
    on_ready: Callable[[Any], None] | None = None
    on_finished: Callable[[Any], None] | None = None
    stop_requested: Callable[[], bool] | None = None
    # False forces SwiftShader; True uses the GBB_GL_BACKEND choice (see gl_backend_args).
    gpu: bool = True
    # Replay a browser game on a fake clock, one video frame at a time, so the video has exactly
    # one frame per frame interval of the reference, whatever the machine's load (Godot replays
    # use their own physics-tick timeline instead).
    frame_stepped: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "viewport", parse_viewport(self.viewport))
        if self.startup_timeout <= 0:
            raise ValueError("startup timeout must be greater than zero")
        if self.browser != "chromium":
            raise ValueError("Only the chromium browser is currently supported")
        if self.click_to_start and not self.headed:
            raise ValueError("click-to-start requires headed mode")


def _logical_frame_indices(
    raw_frames: Sequence[dict[str, Any]],
    replay_timeline: Sequence[dict[str, Any]],
    *,
    duration_seconds: float,
    physics_ticks_per_second: int = GODOT_PHYSICS_TICKS_PER_SECOND,
    video_fps: int = LOGICAL_VIDEO_FPS,
) -> list[int]:
    """Select captured frames for a fixed logical-time replay video."""
    if not raw_frames:
        raise ValueError("Logical replay capture produced no browser frames")
    if not replay_timeline:
        raise ValueError("Godot replay produced no logical tick timeline")
    if duration_seconds <= 0 or physics_ticks_per_second <= 0 or video_fps <= 0:
        raise ValueError("Logical replay timing values must be positive")

    timeline = sorted(
        (
            float(item["timestamp_ms"]),
            int(item["replay_tick"]),
        )
        for item in replay_timeline
    )
    timeline_times = [item[0] for item in timeline]
    frame_ticks: list[int] = []
    for frame in raw_frames:
        position = bisect_right(timeline_times, float(frame["timestamp_ms"])) - 1
        replay_tick = timeline[position][1] if position >= 0 else -1
        frame_ticks.append(max(0, replay_tick))

    output_frame_count = max(1, round(duration_seconds * video_fps))
    selected: list[int] = []
    captured_index = 0
    for output_index in range(output_frame_count):
        target_tick = output_index * physics_ticks_per_second // video_fps
        while (
            captured_index + 1 < len(frame_ticks)
            and frame_ticks[captured_index + 1] <= target_tick
        ):
            captured_index += 1
        selected.append(captured_index)
    return selected


class BrowserSession(AbstractContextManager["BrowserSession"]):
    def __init__(
        self,
        *,
        url: str,
        artifacts: BrowserArtifacts,
        options: BrowserRunOptions,
        godot_scene: str | None = None,
        require_godot_bridge: bool = False,
    ):
        self.url = url
        self.artifacts = artifacts
        self.options = options
        self.godot_scene = godot_scene
        self.require_godot_bridge = require_godot_bridge
        self.log = BrowserLog(artifacts.browser_log)
        self._playwright = None
        self._browser = None
        self._context = None
        self.page = None
        self._screencast_started = False
        self._raw_frames: list[dict[str, Any]] = []
        self._retain_frame_data = False
        self._frame_spool: Any = None

    def __enter__(self) -> "BrowserSession":
        try:
            return self._open()
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _open(self) -> "BrowserSession":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright 1.59+ is required. Install dependencies and run "
                "`python -m playwright install chromium`."
            ) from exc
        self._playwright = sync_playwright().start()
        browser_type = getattr(self._playwright, self.options.browser)
        self._browser = browser_type.launch(
            headless=not self.options.headed,
            args=[
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
                *(gl_backend_args() if self.options.gpu else ["--enable-unsafe-swiftshader"]),
            ],
        )
        width, height = self.options.viewport
        self._context = self._browser.new_context(
            viewport={"width": width, "height": height},
            screen={"width": width, "height": height},
            device_scale_factor=1,
            service_workers="block",
        )
        if self.options.logical_clock_hz:
            # First of all scripts, so everything after it reads the same clock.
            self._context.add_init_script(
                logical_clock_script(
                    self.options.logical_clock_hz,
                    auto_hold=self.options.logical_clock_auto_hold,
                )
            )
        if self.options.configure_context is not None:
            self.options.configure_context(self._context)
        if self.options.frame_stepped:
            # The fake clock flows with real time until the replay pauses it.
            self._context.clock.install()
        self.page = self._context.new_page()
        if self.options.frame_stepped:
            self.page.add_init_script(FRAME_STEP_SHIM)
        self.page.add_init_script(CAPTURE_SHIM)
        self.page.add_init_script(GODOT_BRIDGE_SHIM + REPLAY_SCHEDULER)
        self.page.on("console", self._handle_console)
        self.page.on("pageerror", lambda error: self.log.write("pageerror", str(error)))
        self.page.on("requestfailed", lambda request: self.log.write("requestfailed", request.url))
        self.log.write("browser", f"navigating to {self.url}")
        self.page.goto(
            self.url,
            wait_until="domcontentloaded",
            timeout=round(self.options.startup_timeout * 1000),
        )
        self.wait_until_ready()
        if self.options.logical_clock_hz and self.options.logical_clock_auto_hold:
            self.wait_until_held()
        if self.options.on_ready is not None:
            self.options.on_ready(self.page)
        if self.options.logical_clock_hz:
            # Without the automatic hold (the caller waited in real time), game time stops here.
            self.page.evaluate("window.__gamegymClock.hold()")
        return self

    def wait_until_held(self) -> None:
        """Wait for the clock's hold, two frames of game time after the canvas became ready.

        Everything the harness does to the page from here on happens during the hold, where its own frame
        callbacks still run. A page-side wait that started before the hold would be held with the game, so
        this polls from outside."""
        assert self.page is not None
        deadline = time.monotonic() + 10
        while not self.page.evaluate("window.__gamegymClock.held === true"):
            if time.monotonic() >= deadline:
                self.page.evaluate("window.__gamegymClock.hold()")
                self.log.write("clock", "held late: the page drew no frame after its canvas was ready")
                return
            self.page.wait_for_timeout(20)

    def _handle_console(self, message: Any) -> None:
        text = message.text
        self.log.write(f"console.{message.type}", text)
        if (
            text.startswith(("GAMEGYM_MILESTONE_READY", "MILESTONE_READY"))
            and self.page is not None
        ):
            try:
                self.page.evaluate("window.__gamegymMilestoneReady = true")
            except Exception as exc:
                self.log.write("milestone-ready", str(exc))

    def wait_until_ready(self) -> None:
        assert self.page is not None
        condition = """params => {
          const canvas = document.querySelector('canvas');
          if (!canvas || canvas.width <= 0 || canvas.height <= 0) return false;
          const rect = canvas.getBoundingClientRect();
          if (rect.width <= 0 || rect.height <= 0 || (window.__gamegymRenderedFrames || 0) < 2) return false;
          if (!params.godot) return true;
          if (window.__gamegymEngineError) throw new Error(window.__gamegymEngineError);
          // A bridge callback proves both that Godot started and that its
          // autoload is processing frames. Standard/custom Godot shells do not
          // expose the generated shell's __gamegymEngineStarted promise.
          if (!window.__gamegymGodotBridgeReady) return false;
          if (params.scene && window.__gamegymGodotScene !== params.scene) return false;
          if (window.__gamegymMilestoneReadyRequired && !window.__gamegymMilestoneReady) return false;
          return true;
        }"""
        try:
            self.page.wait_for_function(
                condition,
                arg={
                    "godot": self.require_godot_bridge or self.godot_scene is not None,
                    "scene": self.godot_scene,
                },
                timeout=round(self.options.startup_timeout * 1000),
            )
        except Exception as exc:
            diagnostic = self.page.evaluate(
                """() => ({engine_started:window.__gamegymEngineStarted,
                  engine_error:window.__gamegymEngineError,
                  bridge_ready:window.__gamegymGodotBridgeReady,
                  scene:window.__gamegymGodotScene,
                  rendered_frames:window.__gamegymRenderedFrames,
                  canvas:!!document.querySelector('canvas')})"""
            )
            self.log.write("readiness", json.dumps(diagnostic))
            raise TimeoutError(
                f"Browser game did not satisfy the readiness contract within "
                f"{self.options.startup_timeout:g}s: {diagnostic}"
            ) from exc
        self.log.write("readiness", "ready")

    def arm_interaction(self) -> None:
        assert self.page is not None
        if self.options.click_to_start:
            self.page.evaluate("window.__gamegymShowOverlay('Click to begin recording', true)")
            self.page.wait_for_function(
                "() => window.__gamegymArmRequested === true",
                timeout=round(self.options.startup_timeout * 1000),
            )
        else:
            # Supply browser user activation without displaying a manual gate.
            # The transparent overlay consumes the trusted Playwright click, so
            # the game never receives an extra replay or recording input.
            self.page.evaluate("window.__gamegymPrepareAutomaticActivation()")
            self.page.locator("#gamegym-overlay button").click(
                timeout=round(self.options.startup_timeout * 1000)
            )
        self.page.evaluate(
            """() => {
              window.__gamegymHideOverlay();
              const canvas = document.querySelector('canvas');
              if (canvas) canvas.focus();
            }"""
        )
        self.page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    def canvas_metadata(self) -> dict[str, Any]:
        assert self.page is not None
        return self.page.evaluate(
            """() => {
              const canvas = document.querySelector('canvas');
              const rect = canvas.getBoundingClientRect();
              return {element_width:canvas.width, element_height:canvas.height,
                css_x:rect.x, css_y:rect.y, css_width:rect.width, css_height:rect.height,
                coordinate_space:'canvas-css-pixels-top-left',
                normalized_coordinate_space:'canvas-0-to-1-top-left'};
            }"""
        )

    def start_screencast(self, *, logical_replay: bool = False) -> None:
        assert self.page is not None
        width, height = self.options.viewport
        self._retain_frame_data = logical_replay

        def on_frame(frame: dict[str, Any]) -> None:
            item = {
                "sequence": len(self._raw_frames),
                "timestamp_ms": float(frame["timestamp"]),
                "viewport_width": int(frame["viewportWidth"]),
                "viewport_height": int(frame["viewportHeight"]),
            }
            if self._retain_frame_data:
                # A six-minute replay is about a gigabyte of JPEG frames: keep them on disk.
                data = bytes(frame["data"])
                if self._frame_spool is None:
                    self._frame_spool = tempfile.TemporaryFile(prefix="gamegym-frames-")
                self._frame_spool.seek(0, os.SEEK_END)
                item["span"] = (self._frame_spool.tell(), len(data))
                self._frame_spool.write(data)
            self._raw_frames.append(item)

        try:
            self.page.screencast.start(
                path=None if logical_replay else self.artifacts.video,
                size={"width": width, "height": height},
                on_frame=on_frame,
            )
        except AttributeError as exc:
            raise RuntimeError("Playwright 1.59+ is required for precise screencast capture") from exc
        self._screencast_started = True

    def stop_screencast(self) -> None:
        if self._screencast_started and self.page is not None:
            self.page.screencast.stop()
        self._screencast_started = False

    def write_frame_timestamps(self, capture_epoch_ms: float) -> None:
        frames = []
        for frame in self._raw_frames:
            item = {
                name: frame[name]
                for name in (
                    "sequence",
                    "timestamp_ms",
                    "viewport_width",
                    "viewport_height",
                )
            }
            item["time_ns"] = round((item["timestamp_ms"] - capture_epoch_ms) * 1_000_000)
            frames.append(item)
        _jsonl_write(self.artifacts.frame_timestamps, frames)

    def _frame_data(self, index: int) -> bytes:
        offset, size = self._raw_frames[index]["span"]
        self._frame_spool.seek(offset)
        return self._frame_spool.read(size)

    def webgl_renderer(self) -> str | None:
        """The WebGL renderer the page gets, which shows whether it renders on the GPU or the CPU."""
        assert self.page is not None
        try:
            return self.page.evaluate(
                """() => { const gl = document.createElement('canvas').getContext('webgl');
                  if (!gl) return null;
                  const info = gl.getExtension('WEBGL_debug_renderer_info');
                  return gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER); }"""
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            self.log.write("webgl-renderer", str(exc))
            return None

    def capture_stepped_video(self, *, fps: float, duration_seconds: float) -> dict[str, Any]:
        """Advance the paused page clock one frame interval at a time and capture each frame."""
        assert self.page is not None
        frame_count = max(1, round(duration_seconds * fps))
        process = _start_webm_encoder(self.artifacts.video, fps, STEPPED_VIDEO_BITRATE)
        assert process.stdin is not None
        frames: list[dict[str, Any]] = []
        clock_ms = 0
        write_error: OSError | None = None
        try:
            for index in range(frame_count):
                if self.options.stop_requested is not None and self.options.stop_requested():
                    raise InterruptedError("Replay cancelled")
                # Whole milliseconds per step, placed so the error never accumulates.
                target_ms = round(index * 1000 / fps)
                if target_ms > clock_ms:
                    self.page.clock.run_for(target_ms - clock_ms)
                    clock_ms = target_ms
                image = self.page.screenshot(type="jpeg", quality=90)
                try:
                    process.stdin.write(image)
                except OSError as exc:
                    write_error = exc
                    break
                frames.append(
                    {
                        "sequence": index,
                        "time_ns": round(index * 1_000_000_000 / fps),
                        "page_clock_ms": clock_ms,
                        "viewport_width": self.options.viewport[0],
                        "viewport_height": self.options.viewport[1],
                    }
                )
        except BaseException:
            process.kill()
            process.wait()
            raise
        _finish_webm_encoder(process, write_error, "frame-stepped replay video")
        _jsonl_write(self.artifacts.frame_timestamps, frames)
        return {
            "frame_count": len(frames),
            "duration_seconds": len(frames) / fps,
            "fps": fps,
            "capture": "frame-stepped",
        }

    def write_logical_replay_video(
        self,
        replay_timeline: Sequence[dict[str, Any]],
        *,
        duration_seconds: float,
        physics_ticks_per_second: int,
    ) -> dict[str, Any]:
        selected = _logical_frame_indices(
            self._raw_frames,
            replay_timeline,
            duration_seconds=duration_seconds,
            physics_ticks_per_second=physics_ticks_per_second,
        )
        # At 1 Mbit/s the encoder starves colour in dark pictures: a faithful build is filmed as grey blocks.
        process = _start_webm_encoder(self.artifacts.video, LOGICAL_VIDEO_FPS, STEPPED_VIDEO_BITRATE)
        assert process.stdin is not None
        write_error: OSError | None = None
        try:
            for frame_index in selected:
                process.stdin.write(self._frame_data(frame_index))
        except OSError as exc:
            write_error = exc
        _finish_webm_encoder(process, write_error, "logical replay video")

        frames = [
            {
                "sequence": index,
                "time_ns": round(index * 1_000_000_000 / LOGICAL_VIDEO_FPS),
                "viewport_width": self.options.viewport[0],
                "viewport_height": self.options.viewport[1],
                "logical_replay_tick": (
                    index * physics_ticks_per_second // LOGICAL_VIDEO_FPS
                ),
                "captured_frame_sequence": self._raw_frames[frame_index]["sequence"],
            }
            for index, frame_index in enumerate(selected)
        ]
        _jsonl_write(self.artifacts.frame_timestamps, frames)
        return {
            "frame_count": len(selected),
            "captured_frame_count": len(self._raw_frames),
            "duration_seconds": len(selected) / LOGICAL_VIDEO_FPS,
            "fps": LOGICAL_VIDEO_FPS,
        }

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            if self.page is not None and self.options.on_finished is not None:
                self.options.on_finished(self.page)
        finally:
            self._close()

    def _close(self) -> None:
        try:
            self.stop_screencast()
        except Exception as cleanup_error:
            self.log.write("cleanup.screencast", str(cleanup_error))
        for name, resource in (
            ("page", self.page),
            ("context", self._context),
            ("browser", self._browser),
        ):
            if resource is not None:
                try:
                    resource.close()
                except Exception as cleanup_error:
                    self.log.write(f"cleanup.{name}", str(cleanup_error))
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception as cleanup_error:
                self.log.write("cleanup.playwright", str(cleanup_error))
        if self._frame_spool is not None:
            self._frame_spool.close()
            self._frame_spool = None
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None


def _event_summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(str(event.get("event", "unknown")) for event in events)
    held_keys: set[str] = set()
    held_buttons: set[int] = set()
    sum_dx = 0.0
    sum_dy = 0.0
    for event in events:
        event_type = event.get("event")
        key = str(event.get("code") or event.get("key") or "")
        if event_type == "key_press":
            held_keys.add(key)
        elif event_type == "key_release":
            held_keys.discard(key)
        elif event_type == "mouse_press":
            held_buttons.add(int(event.get("button", 0)))
        elif event_type == "mouse_release":
            held_buttons.discard(int(event.get("button", 0)))
        elif event_type == "mouse_move":
            sum_dx += float(event.get("dx", 0.0))
            sum_dy += float(event.get("dy", 0.0))
    return {
        "event_count": len(events),
        "event_counts": dict(sorted(counts.items())),
        "sum_dx": sum_dx,
        "sum_dy": sum_dy,
        "final_held_keys": sorted(held_keys),
        "final_held_buttons": sorted(held_buttons),
    }


def _base_metadata(
    artifacts: BrowserArtifacts,
    *,
    mode: str,
    source: dict[str, Any],
    options: BrowserRunOptions,
) -> dict[str, Any]:
    width, height = options.viewport
    return {
        "schema": SESSION_SCHEMA,
        "status": "initializing",
        "created_at_utc": _utc_now(),
        "session_path": str(artifacts.session_dir),
        "mode": mode,
        "source": source,
        "browser": {
            "name": options.browser,
            "headed": options.headed,
            "click_to_start": options.click_to_start,
            "device_scale_factor": 1,
        },
        "viewport": {"width": width, "height": height},
        "video": {
            "filename": artifacts.video.name,
            "format": "webm",
            "audio": False,
            "width": width,
            "height": height,
        },
        "artifacts": {
            "input": artifacts.input.name,
            "frame_timestamps": artifacts.frame_timestamps.name,
            "browser_log": artifacts.browser_log.name,
        },
    }


def record_browser_url(
    *,
    url: str,
    duration: float,
    sessions_path: Path,
    session_prefix: str,
    options: BrowserRunOptions,
    source: dict[str, Any] | None = None,
    godot_scene: str | None = None,
    require_godot_bridge: bool = False,
    artifacts: BrowserArtifacts | None = None,
) -> Path:
    if duration <= 0:
        raise ValueError("duration must be greater than zero")
    artifacts = artifacts or BrowserArtifacts.create(sessions_path, session_prefix)
    metadata = _base_metadata(
        artifacts,
        mode="record",
        source=source or {"kind": "url", "url": url},
        options=options,
    )
    _json_dump(artifacts.metadata, metadata)
    events: list[dict[str, Any]] = []
    capture_anchor: dict[str, Any] | None = None
    started_monotonic: float | None = None
    try:
        with BrowserSession(
            url=url,
            artifacts=artifacts,
            options=options,
            godot_scene=godot_scene,
            require_godot_bridge=require_godot_bridge,
        ) as browser:
            assert browser.page is not None
            browser.arm_interaction()
            canvas = browser.canvas_metadata()
            browser.start_screencast()
            capture_anchor = browser.page.evaluate("window.__gamegymArmCapture()")
            started_monotonic = time.monotonic()
            deadline = started_monotonic + duration
            while time.monotonic() < deadline:
                if options.stop_requested is not None and options.stop_requested():
                    break
                remaining = deadline - time.monotonic()
                browser.page.wait_for_timeout(min(CAPTURE_DRAIN_INTERVAL_SECONDS, remaining) * 1000)
                events.extend(browser.page.evaluate("window.__gamegymDrainCapture()"))
            stopped = browser.page.evaluate("window.__gamegymStopCapture()")
            events.extend(stopped.pop("events", []))
            browser.stop_screencast()
            browser.write_frame_timestamps(capture_anchor["capture_start_epoch_ms"])
            actual_duration = time.monotonic() - started_monotonic
            summary = _event_summary(events)
            _jsonl_write(artifacts.input, events)
            metadata.update(
                {
                    "status": "complete",
                    "completed_at_utc": _utc_now(),
                    "canvas": canvas,
                    "timing": {
                        **capture_anchor,
                        "stop_performance_ms": stopped.get("stop_performance_ms"),
                        "duration_seconds": actual_duration,
                    },
                    "input": {**summary, **stopped},
                }
            )
            metadata["video"]["duration_seconds"] = actual_duration
            metadata["video"]["frame_count"] = len(browser._raw_frames)
            _json_dump(artifacts.metadata, metadata)
    except BaseException as exc:
        _jsonl_write(artifacts.input, events)
        metadata["status"] = "failed"
        metadata["failed_at_utc"] = _utc_now()
        metadata["error"] = {"type": type(exc).__name__, "message": str(exc)}
        if started_monotonic is not None:
            metadata.setdefault("timing", {})["duration_seconds"] = time.monotonic() - started_monotonic
        _json_dump(artifacts.metadata, metadata)
        BrowserLog(artifacts.browser_log).write("failure", f"{type(exc).__name__}: {exc}")
        raise
    return artifacts.session_dir


def load_browser_session(source: str | Path) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
    path = Path(source).expanduser().resolve()
    if path.is_file():
        path = path.parent
    metadata_path = path / "session_metadata.json"
    input_path = path / "input.jsonl"
    if not metadata_path.is_file() or not input_path.is_file():
        raise ValueError(f"Replay source is not a complete browser session: {path}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata.get("schema") != SESSION_SCHEMA:
        raise ValueError(
            f"Unsupported replay session schema {metadata.get('schema')!r}; "
            f"expected {SESSION_SCHEMA!r}. Legacy native sessions are not supported."
        )
    if metadata.get("status") != "complete":
        raise ValueError(
            f"Replay source is not a completed browser session: "
            f"status={metadata.get('status')!r}"
        )
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(input_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid replay event at {input_path}:{line_number}") from exc
        if "time_ns" not in event or "seq" not in event or "event" not in event:
            raise ValueError(f"Replay event at {input_path}:{line_number} does not match {SESSION_SCHEMA}")
        events.append(event)
    events.sort(key=lambda event: (int(event["time_ns"]), int(event["seq"])))
    return path, metadata, events


def replay_browser_url(
    *,
    url: str,
    replay_source: str | Path,
    sessions_path: Path,
    session_prefix: str,
    options: BrowserRunOptions,
    source: dict[str, Any],
    godot_scene: str | None = None,
    use_godot_bridge: bool = False,
    artifacts: BrowserArtifacts | None = None,
) -> Path:
    source_dir, source_metadata, events = load_browser_session(replay_source)
    source_timing = source_metadata.get("timing", {})
    source_duration = float(
        # A replay recording is usually a little longer than its requested
        # horizon because browser capture is finalized after the final tick.
        # Replaying that measured duration would add ticks on every generation.
        source_timing.get("source_duration_seconds")
        or source_timing.get("duration_seconds")
        or source_metadata.get("video", {}).get("duration_seconds")
        or ((int(events[-1]["time_ns"]) / 1_000_000_000) if events else 0.0)
    )
    if source_duration <= 0:
        raise ValueError("Replay source has no positive duration")

    source_duration_ns = round(source_duration * 1_000_000_000)
    replayed_events = [
        dict(event)
        for event in events
        if int(event["time_ns"]) <= source_duration_ns
    ]
    physics_ticks_per_second = GODOT_PHYSICS_TICKS_PER_SECOND
    duration_tick = _physics_tick_for_time_ns(
        source_duration_ns, physics_ticks_per_second
    )
    scheduled_events = (
        _physics_tick_events(replayed_events, physics_ticks_per_second)
        if use_godot_bridge
        else replayed_events
    )
    if use_godot_bridge and options.frame_stepped:
        # Godot replays already follow the trace on their physics-tick timeline.
        options = dataclass_replace(options, frame_stepped=False)
    stepped = options.frame_stepped
    if stepped and options.logical_clock_hz:
        # A frame-stepped replay runs on Playwright's fake clock; the fixed-step clock would fight it.
        options = dataclass_replace(options, logical_clock_hz=0)
    logical_hz = 0 if use_godot_bridge else int(options.logical_clock_hz or 0)
    logical_ticks = math.ceil(source_duration * logical_hz - 1e-9) if logical_hz else 0
    if stepped:
        stepped_fps, stepped_duration = _reference_video_timing(
            source_dir, source_metadata, source_duration
        )
    artifacts = artifacts or BrowserArtifacts.create(sessions_path, session_prefix)
    metadata = _base_metadata(artifacts, mode="replay-record", source=source, options=options)
    metadata["replay"] = {
        "source_session": str(source_dir),
        "source_schema": source_metadata["schema"],
        # Report the canonical-horizon subset that this replay can actually
        # schedule. Replay-derived sessions can have a measured capture tail
        # beyond source_duration_seconds; events in that tail are not part of
        # the canonical trace for this generation.
        "source_event_summary": _event_summary(replayed_events),
    }
    # Preserve the exact public trace even when browser startup or bridge
    # verification fails. Internal physics tick annotations never enter the
    # session artifact.
    _jsonl_write(artifacts.input, replayed_events)
    _json_dump(artifacts.metadata, metadata)
    capture_anchor: dict[str, Any] | None = None
    started_monotonic: float | None = None
    try:
        with BrowserSession(
            url=url,
            artifacts=artifacts,
            options=options,
            godot_scene=godot_scene,
            require_godot_bridge=use_godot_bridge,
        ) as browser:
            assert browser.page is not None
            browser.arm_interaction()
            canvas = browser.canvas_metadata()
            metadata["browser"]["webgl_renderer"] = browser.webgl_renderer()
            if stepped:
                # Stop the page clock; from here it moves only one frame interval at a time.
                # Python Playwright reads a numeric time as seconds since the epoch.
                browser.page.clock.pause_at((browser.page.evaluate("Date.now()") + 50) / 1000)
            else:
                browser.start_screencast(logical_replay=use_godot_bridge or bool(logical_hz))
            capture_anchor = browser.page.evaluate(
                """payload => {
                  if (payload.clockHz) window.__gamegymClock.begin(payload.clockTicks);
                  return window.__gamegymStartReplay(payload.events, payload.bridge, payload.options);
                }""",
                {
                    "events": scheduled_events,
                    "bridge": use_godot_bridge,
                    "clockHz": logical_hz,
                    "clockTicks": logical_ticks,
                    "options": {
                        "physicsTicksPerSecond": physics_ticks_per_second,
                        "durationTick": duration_tick,
                    },
                },
            )
            started_monotonic = time.monotonic()
            logical_clock: dict[str, Any] = {}
            if use_godot_bridge:
                try:
                    deadline = time.monotonic() + source_duration + options.startup_timeout
                    while not browser.page.evaluate("window.__gamegymReplayDone === true"):
                        if options.stop_requested is not None and options.stop_requested():
                            raise InterruptedError("Replay cancelled")
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Godot replay did not finish")
                        browser.page.wait_for_timeout(200)
                except Exception as exc:
                    diagnostic = browser.page.evaluate(
                        """() => ({bridge_ready:window.__gamegymGodotBridgeReady,
                          scene:window.__gamegymGodotScene,
                          replay_done:window.__gamegymReplayDone,
                          replay_done_tick:window.__gamegymReplayDoneTick,
                          payload_pending:!!window.__gamegymReplayPayloadJson,
                          bridge_stats:window.__gamegymGodotReplayStats})"""
                    )
                    raise RuntimeError(
                        "Godot replay bridge did not reach its duration tick: "
                        f"expected tick {duration_tick}; diagnostic={diagnostic}"
                    ) from exc
            elif stepped:
                video_result = browser.capture_stepped_video(
                    fps=stepped_fps, duration_seconds=stepped_duration
                )
            elif logical_hz:
                # The page stops by itself on the last tick; a build too slow to get there in
                # LOGICAL_CLOCK_MAX_SLOWDOWN times the recording's length is cut short and says so.
                deadline = (
                    started_monotonic
                    + source_duration * LOGICAL_CLOCK_MAX_SLOWDOWN
                    + options.startup_timeout
                )
                while True:
                    if options.stop_requested is not None and options.stop_requested():
                        raise InterruptedError("Replay cancelled")
                    tick = int(browser.page.evaluate("window.__gamegymClock.replayTick()"))
                    if tick >= logical_ticks or time.monotonic() >= deadline:
                        break
                    browser.page.wait_for_timeout(
                        max(10.0, min(200.0, (logical_ticks - tick) * 1000 / logical_hz))
                    )
                logical_clock = browser.page.evaluate(
                    """() => { const clock = window.__gamegymClock;
                      return {tick: clock.replayTick(), wall_ms: clock.doneWallMs == null ?
                        clock.realNow() - clock.beganReal : clock.doneWallMs, timeline: clock.timeline.slice()}; }"""
                )
            else:
                deadline = started_monotonic + source_duration
                while time.monotonic() < deadline:
                    if options.stop_requested is not None and options.stop_requested():
                        raise InterruptedError("Replay cancelled")
                    browser.page.wait_for_timeout(
                        min(
                            CAPTURE_DRAIN_INTERVAL_SECONDS,
                            deadline - time.monotonic(),
                        )
                        * 1000
                    )
            replay_timeline = (
                browser.page.evaluate(
                    "window.__gamegymGodotReplayTimeline.slice()"
                )
                if use_godot_bridge
                else logical_clock.get("timeline", [])
            )
            replay_stats = browser.page.evaluate("window.__gamegymStopReplay()")
            # Finalize the recording before bridge verification. If delivery
            # verification fails, the failed session still contains the exact
            # replayed trace, video, and frame timestamps needed to diagnose it.
            browser.stop_screencast()
            actual_duration = time.monotonic() - started_monotonic
            if logical_hz:
                browser.page.evaluate("window.__gamegymClock.release()")
            if use_godot_bridge:
                video_result = browser.write_logical_replay_video(
                    replay_timeline,
                    duration_seconds=source_duration,
                    physics_ticks_per_second=physics_ticks_per_second,
                )
            elif logical_hz:
                reached = min(int(logical_clock.get("tick", 0)), logical_ticks)
                video_result = browser.write_logical_replay_video(
                    replay_timeline,
                    # A replay that was cut short gets a video of what it did play.
                    duration_seconds=max(reached / logical_hz, 1 / LOGICAL_VIDEO_FPS),
                    physics_ticks_per_second=logical_hz,
                )
            elif not stepped:
                browser.write_frame_timestamps(
                    capture_anchor["capture_start_epoch_ms"]
                )
                video_result = {
                    "frame_count": len(browser._raw_frames),
                    "duration_seconds": actual_duration,
                }
            reported_duration = (
                source_duration if use_godot_bridge
                else video_result["duration_seconds"] if (logical_hz or stepped)
                else actual_duration
            )
            metadata.update(
                {
                    "canvas": canvas,
                    "timing": {
                        **capture_anchor,
                        **({"replay_timing_mode": "frame_stepped", "video_fps": stepped_fps}
                           if stepped else {}),
                        "stop_performance_ms": replay_stats.get("stop_performance_ms"),
                        "duration_seconds": reported_duration,
                        "source_duration_seconds": source_duration,
                        "wall_duration_seconds": actual_duration,
                    },
                }
            )
            if logical_hz:
                reached = min(int(logical_clock.get("tick", 0)), logical_ticks)
                wall = max(float(logical_clock.get("wall_ms") or 0.0) / 1000, 1e-6)
                metadata["timing"].update(
                    {
                        "replay_timing_mode": "logical_clock",
                        "logical_clock_hz": logical_hz,
                        "logical_clock_ticks": reached,
                        "logical_clock_completed": reached >= logical_ticks,
                        # Game seconds played per real second: 1.0 is real time, 0.5 is half speed.
                        "replay_speed": round(min(1.0, reached / logical_hz / wall), 3),
                    }
                )
            metadata["replay"]["event_statistics"] = replay_stats
            metadata["video"].update(video_result)
            if use_godot_bridge:
                metadata["timing"]["logical_timeline_sample_count"] = len(
                    replay_timeline
                )
            if use_godot_bridge:
                minimum = len(replayed_events)
                try:
                    browser.page.wait_for_function(
                        """minimum => {
                          const stats = window.__gamegymGodotReplayStats;
                          return stats && stats.trace_event_count >= minimum &&
                            stats.held_keys.length === 0 && stats.held_buttons.length === 0 &&
                            !stats.pointer_locked && !stats.godot_mouse_captured;
                        }""",
                        arg=minimum,
                        timeout=min(round(options.startup_timeout * 1000), 5000),
                    )
                except Exception as exc:
                    diagnostic = browser.page.evaluate(
                        """() => ({bridge_ready:window.__gamegymGodotBridgeReady,
                          scene:window.__gamegymGodotScene,
                          replay_done:window.__gamegymReplayDone,
                          replay_done_tick:window.__gamegymReplayDoneTick,
                          payload_pending:!!window.__gamegymReplayPayloadJson,
                          bridge_stats:window.__gamegymGodotReplayStats})"""
                    )
                    raise RuntimeError(
                        "Godot replay bridge did not finish delivering input: "
                        f"expected at least {minimum} events; diagnostic={diagnostic}"
                    ) from exc
                bridge_stats = browser.page.evaluate("window.__gamegymGodotReplayStats")
                expected = _event_summary(replayed_events)
                bridge_counts = bridge_stats.get("event_counts", {})
                deliveries = bridge_stats.get("event_tick_deliveries", [])
                missing_counts = {
                    event_type: count - int(bridge_counts.get(event_type, 0))
                    for event_type, count in expected["event_counts"].items()
                    if int(bridge_counts.get(event_type, 0)) < count
                }
                invalid_deliveries = []
                for scheduled, delivery in zip(scheduled_events, deliveries):
                    expected_tick = int(scheduled["gamegym_tick"])
                    if (
                        int(delivery.get("seq", -1)) != int(scheduled["seq"])
                        or int(delivery.get("scheduled_tick", -1)) != expected_tick
                        or int(delivery.get("delivered_tick", -2)) != expected_tick
                    ):
                        invalid_deliveries.append(delivery)
                if (
                    int(bridge_stats.get("trace_event_count", -1))
                    != len(replayed_events)
                    or int(bridge_stats.get("scheduled_event_count", -1))
                    != len(replayed_events)
                    or len(deliveries) != len(replayed_events)
                    or invalid_deliveries
                    or int(bridge_stats.get("max_event_lateness_ticks", -1)) != 0
                    or missing_counts
                    or abs(float(bridge_stats.get("sum_dx", 0.0)) - expected["sum_dx"]) > 1e-6
                    or abs(float(bridge_stats.get("sum_dy", 0.0)) - expected["sum_dy"]) > 1e-6
                ):
                    raise RuntimeError(
                        "Godot replay bridge verification failed: "
                        f"expected={expected}, actual={bridge_stats}"
                    )
                replay_stats["godot_bridge"] = bridge_stats
            else:
                browser.page.wait_for_timeout(34)
            metadata.update(
                {
                    "status": "complete",
                    "completed_at_utc": _utc_now(),
                }
            )
            _json_dump(artifacts.metadata, metadata)
    except BaseException as exc:
        metadata["status"] = "failed"
        metadata["failed_at_utc"] = _utc_now()
        metadata["error"] = {"type": type(exc).__name__, "message": str(exc)}
        _json_dump(artifacts.metadata, metadata)
        BrowserLog(artifacts.browser_log).write("failure", f"{type(exc).__name__}: {exc}")
        raise
    return artifacts.session_dir


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str
    fix: str | None = None


def _version_tuple(value: str) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", value)
    if match is None:
        return (0, 0, 0)
    return tuple(int(part or 0) for part in match.groups())  # type: ignore[return-value]


def _godot_template_roots() -> list[Path]:
    system = platform.system()
    if system == "Darwin":
        return [Path.home() / "Library" / "Application Support" / "Godot" / "export_templates"]
    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        return [Path(appdata) / "Godot" / "export_templates"] if appdata else []
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return [data_home / "godot" / "export_templates"]


def _find_web_template(version: tuple[int, int, int], threaded: bool) -> Path | None:
    expected = "web_release.zip" if threaded else "web_nothreads_release.zip"
    prefix = ".".join(str(part) for part in version)
    for root in _godot_template_roots():
        if not root.is_dir():
            continue
        for version_dir in sorted(root.glob(f"{prefix}*")):
            candidate = version_dir / expected
            if candidate.is_file():
                return candidate
    return None


def _missing_macos_dylibs(executable: Path) -> list[Path]:
    if platform.system() != "Darwin" or shutil.which("otool") is None:
        return []
    try:
        result = subprocess.run(
            ["otool", "-L", str(executable)],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    missing = []
    for line in result.stdout.splitlines()[1:]:
        dependency = line.strip().split(" (", 1)[0]
        is_third_party = dependency.startswith(("/usr/local/", "/opt/"))
        if is_third_party and not Path(dependency).exists():
            missing.append(Path(dependency))
    return missing


def browser_doctor(*, web_threads: bool = False, raise_on_failure: bool = True) -> list[DoctorCheck]:
    checks: list[DoctorCheck] = []
    godot = shutil.which("godot")
    godot_version = (0, 0, 0)
    if godot is None:
        checks.append(DoctorCheck("Godot", False, "not found on PATH", "Install Godot 4.7.1 or newer."))
    else:
        try:
            result = subprocess.run(
                [godot, "--version"], capture_output=True, text=True, timeout=10
            )
            version_text = (result.stdout or result.stderr).strip()
            godot_version = _version_tuple(version_text)
            checks.append(
                DoctorCheck(
                    "Godot",
                    result.returncode == 0 and godot_version >= MIN_GODOT_VERSION,
                    version_text,
                    None if godot_version >= MIN_GODOT_VERSION else "Install Godot 4.7.1 or newer.",
                )
            )
        except subprocess.TimeoutExpired:
            checks.append(DoctorCheck("Godot", False, "version check timed out", "Repair the Godot installation."))

    template = _find_web_template(godot_version, web_threads) if godot_version != (0, 0, 0) else None
    checks.append(
        DoctorCheck(
            "Godot Web templates",
            template is not None,
            str(template) if template else f"missing for Godot {'.'.join(map(str, godot_version))}",
            None if template else "Install the matching official Web export templates in Godot.",
        )
    )

    try:
        playwright_version_text = importlib_metadata.version("playwright")
        playwright_version = _version_tuple(playwright_version_text)
        playwright_ok = playwright_version >= MIN_PLAYWRIGHT_VERSION
    except importlib_metadata.PackageNotFoundError:
        playwright_version_text = "not installed"
        playwright_ok = False
    checks.append(
        DoctorCheck(
            "Playwright",
            playwright_ok,
            playwright_version_text,
            None if playwright_ok else "Install project dependencies (Playwright 1.59+ is required).",
        )
    )

    chromium_detail = "unavailable because Playwright is not installed"
    chromium_ok = False
    if playwright_ok:
        try:
            from playwright.sync_api import sync_playwright

            playwright = sync_playwright().start()
            try:
                executable = Path(playwright.chromium.executable_path)
                chromium_detail = str(executable)
                chromium_ok = executable.is_file()
            finally:
                playwright.stop()
        except Exception as exc:
            chromium_detail = str(exc)
    checks.append(
        DoctorCheck(
            "Playwright Chromium",
            chromium_ok,
            chromium_detail,
            None if chromium_ok else "Run `python -m playwright install chromium`.",
        )
    )

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    ffmpeg_ok = False
    ffmpeg_detail = "ffmpeg and/or ffprobe not found on PATH"
    if ffmpeg and ffprobe:
        missing_libraries = (
            _missing_macos_dylibs(Path(ffmpeg))
            + _missing_macos_dylibs(Path(ffprobe))
        )
        if missing_libraries:
            ffmpeg_detail = "missing dynamic library: " + str(missing_libraries[0])
        else:
            try:
                versions = []
                returncodes = []
                for executable in (ffmpeg, ffprobe):
                    result = subprocess.run(
                        [executable, "-version"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    returncodes.append(result.returncode)
                    versions.append((result.stdout or result.stderr).splitlines()[0])
                ffmpeg_ok = all(code == 0 for code in returncodes)
                ffmpeg_detail = " / ".join(versions)
            except subprocess.TimeoutExpired:
                ffmpeg_detail = "version check timed out"
    checks.append(
        DoctorCheck(
            "FFmpeg/FFprobe",
            ffmpeg_ok,
            ffmpeg_detail,
            None
            if ffmpeg_ok
            else "Install FFmpeg and make `ffmpeg` and `ffprobe` available on PATH.",
        )
    )

    for check in checks:
        marker = "ok" if check.ok else "FAIL"
        print(f"[{marker:4}] {check.name}: {check.detail}")
        if not check.ok and check.fix:
            print(f"       {check.fix}")
    failures = [check for check in checks if not check.ok]
    if failures and raise_on_failure:
        raise RuntimeError(f"Browser doctor found {len(failures)} failing check(s)")
    return checks
