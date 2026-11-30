"""Replay the recorded analog sticks, not only the keys made from them.

A NitroGen recording was played on a gamepad. Its ``input.jsonl`` replays that as key presses: a stick
becomes a key once it is pushed past 0.5, so a slow pan and a full flick are the same held key and a
light push is nothing at all. That is where "the camera turns four times slower than the source" comes
from, and no amount of tuning one key rate can fix it. ``nitrogen/gamepad.jsonl`` keeps the stick values
frame by frame; this module plays them back during a replay through the standard Gamepad API, on the
replay's clock, beside the key presses.

Only the sticks are played. Buttons stay key presses, so an action never fires twice. A build that reads
``navigator.getGamepads()`` and lets a deflected stick override that stick's keys gets the source's analog
input; a build that does not read gamepads replays exactly as before.

``GBB_ANALOG_REPLAY=off`` leaves the virtual gamepad out.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from bench_builder.controls_probe import VIRTUAL_GAMEPAD_SCRIPT

ANALOG_REPLAY_ENV = "GBB_ANALOG_REPLAY"
GAMEPAD_FILE = Path("nitrogen") / "gamepad.jsonl"

_PLAYBACK = r"""
(() => {
  if (window.__gbbPadPlayback) return;
  const frames = __FRAMES__, fps = __FPS__, pad = window.__gbbPad, read = navigator.getGamepads;
  const update = () => {
    const replay = window.__gamegymReplayState;
    if (!replay || typeof replay.start !== "number") return;
    window.__gbbPadConnect();
    // The replay clock steps at the sticks' own rate, so every step lands on a frame's edge: without the
    // thousandth of a frame, rounding (which follows the moment the page loaded) picks this frame or the one before.
    const index = Math.floor((performance.now() - replay.start) / 1000 * fps + 1e-3);
    const frame = index >= 0 && index < frames.length ? frames[index] : null;
    for (let axis = 0; axis < 4; axis++) pad.axes[axis] = frame ? frame[axis] : 0;
  };
  Object.defineProperty(window, "__gbbPadPlayback", {value: {frames: frames.length, fps}});
  navigator.getGamepads = () => { update(); return read(); };
  setInterval(update, 16);   // connects the pad for pages that wait for the gamepadconnected event
})();
"""


def enabled() -> bool:
    return os.environ.get(ANALOG_REPLAY_ENV, "on").casefold() != "off"


def session_gamepad(session: Path) -> Path | None:
    """The recorded gamepad of a recording session, when it has one and analog replay is on."""
    path = Path(session) / GAMEPAD_FILE
    return path if enabled() and path.is_file() else None


def stick_frames(path: Path, start: float = 0.0, end: float | None = None) -> tuple[list[list[float]], float]:
    """``[[left x, left y, right x, right y], ...]`` per recorded frame from ``start`` seconds, and the frame rate.

    Axes follow the Gamepad API: x right is positive, y down is positive (a stick pushed forward is -1)."""
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    if len(rows) < 2:
        return [], 30.0
    span = (rows[-1]["time_ns"] - rows[0]["time_ns"]) / 1e9
    fps = (len(rows) - 1) / span if span > 0 else 30.0
    frames = []
    for row in rows:
        t = row["time_ns"] / 1e9
        if t < start - 1e-6 or (end is not None and t > end):
            continue
        left, right = row.get("left_stick") or [0, 0], row.get("right_stick") or [0, 0]
        frames.append([round(float(v), 3) for v in (left[0], left[1], right[0], right[1])])
    return frames, round(fps, 3)


def playback_script(path: Path, start: float = 0.0, end: float | None = None) -> str | None:
    """The init script that plays ``path`` back from ``start`` seconds; None when there is nothing to play."""
    frames, fps = stick_frames(path, start, end)
    if not frames:
        return None
    return (VIRTUAL_GAMEPAD_SCRIPT + _PLAYBACK.replace("__FRAMES__", json.dumps(frames, separators=(",", ":")))
            .replace("__FPS__", str(fps)))
