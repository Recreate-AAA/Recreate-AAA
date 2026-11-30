"""Inputs read from the footage, for gameplay footage that comes without a recorded input trace.

Every build replays its inputs against the footage and is checked the same way: a cinematic source with an
empty trace, gameplay with its recorded trace, and gameplay without one with the trace this module writes.
Only the source of the inputs differs; the session, the replay, the review and the delivery are the same.

The Video Agent reads the player's inputs from the frames into ``input_timeline`` in ``game_design.json``:

``controls``          action -> the game's default binding: a ``KeyboardEvent.code`` (``KeyW``, ``Space``,
                      ``ShiftLeft``) or a mouse button (``Mouse0`` left, ``Mouse1`` middle, ``Mouse2`` right).
``mouse_deg_per_px``  look sensitivity: degrees the camera turns per pixel of mouse motion. The builder uses
                      the same, so the inferred mouse motion turns its camera as the footage turns.
``control``           ``[{start, end, camera}]``: when the player steers. ``camera`` is ``mouse`` when the player
                      turns the camera (its turning comes from ``motion_track.json`` as mouse motion), ``auto``
                      when the game turns it (lock-on, a scripted camera) and ``none``.
``actions``           ``[{t, action, hold}]``: each press read from the frames, ``hold`` seconds for held
                      buttons and movement.

``write_session`` turns that into ``recordings/inferred/`` (the clip, ``input.jsonl`` in the recording
format, ``session_metadata.json`` saying where the inputs came from), which ``prepare_gameplay_task``
selects like any recorded session. A replay of inferred inputs drifts where the game does not answer
exactly as the source did (a boss that attacks a moment later); the trace is still the best reading of
what the player did, and every check reads it the same way.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

FOLDER = "inferred"
RECORDING_ID = f"imported-{FOLDER}"
CAMERA_MODES = ("mouse", "auto", "none")
BINDING = re.compile(r"(?:Key[A-Z]|Digit\d|Space|Enter|Escape|Tab|Backspace|(?:Shift|Control|Alt)(?:Left|Right)"
                     r"|Arrow(?:Up|Down|Left|Right)|F(?:[1-9]|1[0-2])|Mouse[0-2])$")
TAP_SECONDS = 0.1                   # a press without a hold
MIN_CONFIDENCE = 0.3                # motion-track rows below this share of matched blocks are not turned into mouse motion
SECONDS_PER_ACTION = 10.0           # fewer actions than one per this many seconds of control is too sparse a reading
_BUTTON_MASK = {0: 1, 1: 4, 2: 2}   # DOM MouseEvent.button -> MouseEvent.buttons bit


# What the Video Agent owes --------------------------------------------------------------------

def recorded_folder(task_dir: Path) -> str | None:
    """The task's recorded session with an input trace (not one this module wrote), or None."""
    root = Path(task_dir) / "recordings"
    if not root.is_dir():
        return None
    for folder in sorted(root.iterdir()):
        trace = folder / "input.jsonl"
        if folder.name != FOLDER and trace.is_file() and trace.stat().st_size > 0:
            return folder.name
    return None


def required(package: Path, design: Mapping[str, Any]) -> bool:
    """Whether the Video Agent owes ``input_timeline``: gameplay footage whose task has no recorded trace."""
    if str(design.get("source_mode") or "gameplay") == "cinematic":
        return False
    package = Path(package)
    task_dir = package.parent if (package.parent / "recordings").is_dir() or package.name == "video_agent" else package
    return recorded_folder(task_dir) is None


def _duration(design: Mapping[str, Any]) -> float | None:
    seconds = [float(video.get("duration_seconds")) for video in design.get("input_videos") or []
               if isinstance(video, dict) and isinstance(video.get("duration_seconds"), (int, float))]
    return max(seconds) if seconds else None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def pending(package: Path, design: Mapping[str, Any]) -> list[str]:
    """What ``input_timeline`` still lacks; ``[]`` when it is complete or not owed."""
    if not required(package, design):
        return []
    timeline = design.get("input_timeline")
    if not isinstance(timeline, dict):
        return ["input_timeline: missing. This gameplay footage has no recorded inputs, so the replay plays the "
                "inputs you read from it: {controls: {action: key code or Mouse0/1/2}, mouse_deg_per_px, control: "
                "[{start, end, camera: mouse | auto | none}], actions: [{t, action, hold}]} (see the skill)."]
    problems: list[str] = []
    duration = _duration(design)
    end_limit = (duration + 0.5) if duration else None
    controls = timeline.get("controls")
    if not isinstance(controls, dict) or not controls:
        problems.append("controls maps each action the player uses to its default binding")
        controls = {}
    bad = [f"{action}: {binding}" for action, binding in controls.items() if not BINDING.match(str(binding))]
    if bad:
        problems.append("controls bind KeyboardEvent.code values (KeyW, Space, ShiftLeft) or Mouse0/1/2, not "
                        + "; ".join(bad[:6]))
    sensitivity = timeline.get("mouse_deg_per_px")
    if not _number(sensitivity) or not 0.005 <= float(sensitivity) <= 2:
        problems.append("mouse_deg_per_px is the look sensitivity in degrees per pixel (0.1 when nothing says "
                        "otherwise)")
    intervals = timeline.get("control")
    spans: list[tuple[float, float]] = []
    if not isinstance(intervals, list) or not intervals:
        problems.append("control lists the intervals where the player steers ({start, end, camera})")
        intervals = []
    for index, item in enumerate(intervals):
        if not isinstance(item, dict) or not _number(item.get("start")) or not _number(item.get("end")) \
                or not 0 <= float(item["start"]) < float(item["end"]) \
                or (end_limit is not None and float(item["end"]) > end_limit):
            problems.append(f"control[{index}] needs 0 <= start < end within the video")
            continue
        if item.get("camera") not in CAMERA_MODES:
            problems.append(f"control[{index}].camera is one of {', '.join(CAMERA_MODES)}")
        spans.append((float(item["start"]), float(item["end"])))
    spans.sort()
    if any(spans[i][1] > spans[i + 1][0] for i in range(len(spans) - 1)):
        problems.append("control intervals overlap")
    actions = timeline.get("actions")
    if not isinstance(actions, list):
        problems.append("actions lists each press read from the frames ({t, action, hold})")
        actions = []
    unknown, outside, malformed = set(), 0, 0
    for item in actions:
        if not isinstance(item, dict) or not _number(item.get("t")) or float(item["t"]) < 0 \
                or (end_limit is not None and float(item["t"]) > end_limit) \
                or ("hold" in item and (not _number(item["hold"]) or not 0 <= float(item["hold"]) <= 30)):
            malformed += 1
            continue
        if item.get("action") not in controls:
            unknown.add(str(item.get("action")))
        if spans and not any(start - 0.5 <= float(item["t"]) <= end + 0.5 for start, end in spans):
            outside += 1
    if malformed:
        problems.append(f"{malformed} action(s) need a time t within the video and a hold of 0-30 s")
    if unknown:
        problems.append("actions name actions controls does not bind: " + ", ".join(sorted(unknown)[:8]))
    if outside:
        problems.append(f"{outside} action(s) fall outside every control interval")
    steered = sum(end - start for start, end in spans)
    if steered >= 2 * SECONDS_PER_ACTION and len(actions) < steered / SECONDS_PER_ACTION:
        problems.append(f"only {len(actions)} action(s) in {steered:.0f} s of control: read every press from the "
                        "frames (each attack, guard, dodge, jump, item and held movement); a fight has one every "
                        "second or two")
    return [f"input_timeline: {problem}" for problem in problems]


# The trace ------------------------------------------------------------------------------------

def _key_event(kind: str, code: str) -> dict[str, Any]:
    from bench_builder.rule_probes import _key_fields

    return {"event": kind, **_key_fields({"code": code})}


def _mouse_button(kind: str, button: int, held: int, size: tuple[int, int]) -> dict[str, Any]:
    width, height = size
    return {"event": kind, "button": button, "buttons": held, "button_mask": held, "pointer_locked": True,
            "canvas_x": width / 2, "canvas_y": height / 2, "normalized_x": 0.5, "normalized_y": 0.5,
            "client_x": width // 2, "client_y": height // 2}


def trace(timeline: Mapping[str, Any], motion: Mapping[str, Any] | None, hfov_deg: float,
          size: tuple[int, int] = (1920, 1080)) -> list[dict[str, Any]]:
    """The input events of ``timeline`` (and of the camera's turning in its ``mouse`` intervals, read from
    ``motion``) in the recording format, ordered by time."""
    controls = timeline["controls"]
    per_px = float(timeline["mouse_deg_per_px"])
    timed: list[tuple[float, int, dict[str, Any]]] = []
    presses: list[tuple[float, float, str]] = []
    for item in timeline.get("actions") or []:
        binding = str(controls[item["action"]])
        start = float(item["t"])
        presses.append((start, start + max(TAP_SECONDS, float(item.get("hold") or 0)), binding))
    # Button state over time, so every mouse event carries the buttons held at that moment.
    edges = sorted([(start, 1, binding) for start, _, binding in presses] + [(end, 0, binding) for _, end, binding in presses],
                   key=lambda edge: (edge[0], edge[1]))
    held_keys: dict[str, int] = {}
    held_buttons: dict[int, int] = {}
    for at, down, binding in edges:
        if binding.startswith("Mouse"):
            button = int(binding[5:])
            count = held_buttons.get(button, 0)
            if down:
                held_buttons[button] = count + 1
                if count:
                    continue   # already held by an overlapping press
            else:
                held_buttons[button] = max(0, count - 1)
                if held_buttons[button]:
                    continue
            mask = sum(_BUTTON_MASK[b] for b, n in held_buttons.items() if n)
            timed.append((at, 1, _mouse_button("mouse_press" if down else "mouse_release", button, mask, size)))
        else:
            count = held_keys.get(binding, 0)
            if down:
                held_keys[binding] = count + 1
                if count:
                    continue
            else:
                held_keys[binding] = max(0, count - 1)
                if held_keys[binding]:
                    continue
            timed.append((at, 1, _key_event("key_press" if down else "key_release", binding)))
    intervals = sorted((float(item["start"]), float(item["end"]), item.get("camera"))
                       for item in timeline.get("control") or [])
    looking = [(start, end) for start, end, camera in intervals if camera == "mouse"]
    if looking or any(binding.startswith("Mouse") for _, _, binding in presses):
        first = min([start for start, _ in looking] + [start for start, _, _ in presses])
        timed.append((first, 0, {"event": "pointer_lock", "locked": True}))
    if motion and looking:
        fps = float(motion.get("fps") or 6.0)
        carry_x = carry_y = 0.0
        for row in motion.get("rows") or []:
            t = float(row.get("t") or 0)
            if not any(start <= t < end for start, end in looking) or row.get("cut") \
                    or float(row.get("confidence") or 0) < MIN_CONFIDENCE:
                continue
            # pan and tilt are frame-widths per second: degrees = frame-widths * horizontal field of view.
            carry_x += float(row.get("pan") or 0) * hfov_deg / fps / per_px
            carry_y -= float(row.get("tilt") or 0) * hfov_deg / fps / per_px   # tilting up is moving the mouse up
            dx, dy = round(carry_x), round(carry_y)   # whole pixels; the rest carries over
            if dx or dy:
                carry_x -= dx
                carry_y -= dy
                timed.append((t, 2, {"event": "mouse_move", "dx": float(dx), "dy": float(dy), "pointer_locked": True}))
    timed.sort(key=lambda item: (item[0], item[1]))
    events = []
    for sequence, (at, _, event) in enumerate(timed):
        events.append({"time_ns": round(at * 1_000_000_000), "seq": sequence, **event})
    held = 0
    for event in events:   # mouse moves carry the buttons held when they happen
        if event["event"] in ("mouse_press", "mouse_release"):
            held = event["buttons"]
        elif event["event"] == "mouse_move":
            event["buttons"] = event["button_mask"] = held
    return events


def write_session(task_dir: Path) -> Path:
    """Write ``recordings/inferred/`` for gameplay task ``task_dir`` from its contract's ``input_timeline``
    and its motion track. Raises ``ValueError`` when the contract does not have a complete timeline."""
    from bench_builder.video_build_task import write_silent_session

    task_dir = Path(task_dir)
    analysis = task_dir / "video_agent" / "analysis"
    design = json.loads((analysis / "game_design.json").read_text(encoding="utf-8"))
    problems = pending(task_dir / "video_agent", design)
    if problems or not isinstance(design.get("input_timeline"), dict):
        raise ValueError("the contract has no complete input_timeline to replay (run the analysis again): "
                         + "; ".join(problems[:3] or ["input_timeline is not owed: the task has recorded inputs"]))
    try:
        motion = json.loads((analysis / "motion_track.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        motion = None
    camera = design.get("player_camera") if isinstance(design.get("player_camera"), dict) else {}
    hfov = float(camera["hfov_deg"]) if _number(camera.get("hfov_deg")) else 80.0
    clip = task_dir / "reference_video" / "clip.mp4"
    source_file = task_dir / "reference_video" / "video-source.json"
    source = json.loads(source_file.read_text(encoding="utf-8")) if source_file.is_file() else {}
    session = task_dir / "recordings" / FOLDER
    if session.exists():
        shutil.rmtree(session)
    session.parent.mkdir(parents=True, exist_ok=True)
    write_silent_session(clip, session, title=str(source.get("name") or task_dir.name),
                         url=str((source.get("input") or {}).get("url") or ""))
    metadata = json.loads((session / "session_metadata.json").read_text(encoding="utf-8"))
    size = (int(metadata["viewport"]["width"]), int(metadata["viewport"]["height"]))
    events = trace(design["input_timeline"], motion, hfov, size)
    (session / "input.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    counts: dict[str, int] = {}
    for event in events:
        counts[event["event"]] = counts.get(event["event"], 0) + 1
    metadata["source"]["kind"] = "gameplay"
    metadata["input"] = {
        "event_count": len(events), "event_counts": counts, "device": "keyboard_mouse", "inferred": True,
        "derived_from": "inferred from the footage: the Video Agent's input_timeline (presses read from the frames) "
                        "and motion_track.json (the camera's turning as mouse motion in its mouse intervals)",
        "mouse_deg_per_px": float(design["input_timeline"]["mouse_deg_per_px"]),
    }
    (session / "session_metadata.json").write_text(json.dumps(metadata, indent=1) + "\n", encoding="utf-8")
    return session
