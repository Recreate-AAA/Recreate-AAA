"""What each input does to a first-person camera, measured from a recording and its input trace.

Runs in the CV runtime (numpy, OpenCV). A game's camera is not free: the inputs drive it through a
controller with a handful of numbers (turn rate, walking speed, how fast it responds). So instead of
solving a pose per frame, thousands of frames vote for those few numbers:

1. corners are tracked between neighbouring frames (checked both ways); what never moves while the
   rest does is drawn on the screen (HUD, weapon) and is dropped;
2. far points move only when the camera turns, by the same angle wherever they are in the picture
   when the focal length is right: that fixes the field of view, then the turn and pitch per frame;
3. the pitch is then the controller's (inputs x gain), not a sum of noisy steps, and each ground point
   says how far the camera moved in eye heights: the one length a first-person view always has;
4. every rate is regressed on every input (and on pairs held together, so a sprint key shows as what
   it adds), with one response rate per kind of motion;
5. the clip's two halves are solved separately: a number is ``steady`` when they agree.

Output (JSON on stdout or ``--out``): ``hfov_deg``, per input what it does (``turn_deg_s``,
``pitch_deg_s``, ``forward_m_s``, ``right_m_s``), response rates, and ``steady`` per number.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

MIN_POINTS = 30
KINDS = ("turn", "pitch", "forward", "right")          # the four rates measured per frame
UNITS = {"turn": "turn_deg_s", "pitch": "pitch_deg_s", "forward": "forward_m_s", "right": "right_m_s"}
STEADY = {"turn": 0.08, "pitch": 0.12, "forward": 0.12, "right": 0.2, "hfov": 4.0}   # how far halves may differ


def tracks(video: Path, width: int = 640, lift: bool = False) -> tuple[list[np.ndarray], float, tuple[int, int]]:
    """Per frame pair: tracked corners as rows x, y, u, v in pixels from the image centre."""
    import cv2

    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    lk = dict(winSize=(21, 21), maxLevel=4, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)) if lift else None
    previous, out, size = None, [], (0, 0)
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        grey = cv2.cvtColor(cv2.resize(frame, (width, round(width * frame.shape[0] / frame.shape[1]))), cv2.COLOR_BGR2GRAY)
        if clahe is not None:
            grey = clahe.apply(grey)
        size = grey.shape
        if previous is not None:
            rows = np.zeros((0, 4), np.float32)
            points = cv2.goodFeaturesToTrack(previous, 1500, 0.005, 6)
            if points is not None and len(points) > 20:
                after, found, _ = cv2.calcOpticalFlowPyrLK(previous, grey, points, None, **lk)
                back, found_back, _ = cv2.calcOpticalFlowPyrLK(grey, previous, after, None, **lk)
                good = (found.ravel() == 1) & (found_back.ravel() == 1) & (np.linalg.norm(back - points, axis=2).ravel() < 0.7)
                a, b = points[good, 0], after[good, 0]
                rows = np.column_stack([a[:, 0] - (size[1] - 1) / 2, a[:, 1] - (size[0] - 1) / 2, b - a]).astype(np.float32)
            out.append(rows)
        previous = grey
    return out, fps, size


def drop_screen(F: list[np.ndarray], size: tuple[int, int], cell: int = 16) -> tuple[list[np.ndarray], float]:
    """Remove points in cells whose points almost never move: the screen, not the world."""
    h, w = size
    gh, gw = h // cell + 1, w // cell + 1
    still, total = np.zeros((gh, gw)), np.zeros((gh, gw))
    where = lambda P: (np.clip(((P[:, 1] + (h - 1) / 2) // cell).astype(int), 0, gh - 1),  # noqa: E731
                       np.clip(((P[:, 0] + (w - 1) / 2) // cell).astype(int), 0, gw - 1))
    for P in F:
        if len(P):
            np.add.at(total, where(P), 1)
            np.add.at(still, where(P), np.hypot(P[:, 2], P[:, 3]) < 0.2)
    screen = (total >= 40) & (still / np.maximum(total, 1) > 0.6)
    return [P[~screen[where(P)]] if len(P) else P for P in F], float(screen.mean())


def focal_from_turning(F: list[np.ndarray], turning: np.ndarray, size: tuple[int, int]) -> tuple[float | None, int]:
    """A turn shifts every far ray's bearing atan(x/f) by the same angle, so with the right f the shift does
    not depend on where in the picture the point is (walking adds a drift that grows evenly from the centre:
    a straight line in x, fitted away). A wrong f bends the shift with x^2."""
    h, w = size
    rows = []
    for index in np.where(turning)[0]:
        P = F[index]
        P = P[np.abs(P[:, 1]) < 0.13 * h]
        if len(P) >= 25 and np.ptp(P[:, 0]) > 0.6 * w:
            rows.append(P)
    if len(rows) < 15:
        return None, len(rows)
    best = None
    for hfov in np.arange(30.0, 131.0, 1.0):
        f = w / 2 / math.tan(math.radians(hfov) / 2)
        costs = []
        for P in rows:
            x = P[:, 0]
            shift = np.arctan2(x + P[:, 2], f) - np.arctan2(x, f)
            A = np.column_stack([np.ones(len(x)), x / w])
            c = np.linalg.lstsq(A, shift, rcond=None)[0]
            if abs(c[0]) > math.radians(0.4):
                costs.append(np.median(np.abs(shift - A @ c)) / abs(c[0]))
        if len(costs) < 15:
            return None, len(costs)
        cost = float(np.median(costs))
        if best is None or cost < best[0]:
            best = (cost, float(hfov), len(costs))
    # An answer at the edge of the search is no answer.
    return (best[1], best[2]) if 32 < best[1] < 129 else (None, best[2])


def _ground_shift(P: np.ndarray, f: float, pitch: float, dyaw: float, dpitch: float) -> np.ndarray:
    """How far the camera moved (right, ahead; eye heights) according to each point that lies on the ground."""
    def meet(x, y, p, a):
        X, Y, Z = x, y * math.cos(p) - f * math.sin(p), y * math.sin(p) + f * math.cos(p)
        return X * math.cos(a) + Z * math.sin(a), Y, -X * math.sin(a) + Z * math.cos(a)

    x, y, u, v = P.T
    X0, Y0, Z0 = meet(x, y, pitch, 0.0)
    X1, Y1, Z1 = meet(x + u, y + v, pitch + dpitch, dyaw)
    down = (Y0 > math.sin(math.radians(14)) * np.sqrt(X0 ** 2 + Y0 ** 2 + Z0 ** 2)) & (Y1 > 0)
    return np.column_stack([X0 / Y0 - X1 / Y1, Z0 / Y0 - Z1 / Y1])[down]


def rates(F: list[np.ndarray], f: float, known_pitch: np.ndarray | None = None,
          standing: np.ndarray | None = None) -> np.ndarray:
    """Per frame pair: turn right, pitch up (radians), forward, rightward (eye heights), and how much the
    ground points disagree about the forward movement; NaN where unmeasured. ``standing`` marks pairs with
    no movement input: there every point, near or far, shows the rotation."""
    out = np.full((len(F), 5), np.nan)
    pitch = 0.0
    for index, P in enumerate(F):
        if known_pitch is not None:
            pitch = float(known_pitch[index])
        if len(P) < MIN_POINTS:
            continue
        x, y, u, v = P.T
        below = np.arctan(y / f) - pitch                       # angle below the horizon
        if standing is not None and standing[index]:
            far = np.ones(len(P), bool)
        else:
            far = (below < math.radians(5)) & (below > -math.radians(25))
        if far.sum() < 8:
            continue
        dyaw = -float(np.median(np.arctan2(x[far] + u[far], f) - np.arctan2(x[far], f)))
        column = far & (np.abs(x) < 0.5 * np.abs(x).max())     # near the middle, where pitch moves points straight up
        if column.sum() < 6:
            column = far
        dpitch = float(np.median(np.arctan((y[column] + v[column]) / f) - np.arctan(y[column] / f)))
        step = dpitch if known_pitch is None else float(known_pitch[index + 1] - known_pitch[index])
        moved = _ground_shift(P, f, pitch, dyaw, step)
        pitch += dpitch
        out[index, :2] = dyaw, dpitch
        if len(moved) >= 10:
            out[index, 3], out[index, 2] = np.median(moved, axis=0)
            out[index, 4] = np.median(np.abs(moved[:, 1] - out[index, 2]))
    return out


def rates_by_inputs(F: list[np.ndarray], f: float, channels: dict[str, np.ndarray], fps: float, dt: np.ndarray,
                    standing: np.ndarray | None = None) -> np.ndarray:
    """``rates`` with the horizon where the inputs put it. A sum of measured pitch steps drifts (walking between
    near walls reads as a slow pitch), the band of far points slides off the picture and nothing is measured
    from then on. So: the pitch inputs' gains with the horizon taken at the centre, then the pitch they imply.
    Only inputs that pitch about as strongly as the strongest count: walking reads as a slight pitch too."""
    level = rates(F, f, known_pitch=np.zeros(len(F) + 1), standing=standing)
    gains, rate, _predicted = regress(level[:, 1], channels, fps, dt)
    strongest = max((abs(g) for g in gains.values()), default=0.0)
    steps = sum((g * lagged(channels[name], rate, fps) * dt for name, g in gains.items() if abs(g) >= 0.5 * strongest), np.zeros(len(F)))
    return rates(F, f, known_pitch=np.concatenate([[0.0], np.cumsum(steps)]), standing=standing)


def lagged(x: np.ndarray, rate: float, fps: float) -> np.ndarray:
    if not rate:
        return x
    y, a = np.zeros_like(x), min(1.0, rate / fps)
    for index in range(1, len(x)):
        y[index] = y[index - 1] + (x[index] - y[index - 1]) * a
    return y


def regress(measured: np.ndarray, channels: dict[str, np.ndarray], fps: float, dt: np.ndarray
            ) -> tuple[dict[str, float], float, np.ndarray]:
    """``measured`` per pair as a sum of gains x inputs (per second), with the response rate that fits best.
    Returns gains per channel, the rate, and the prediction per pair."""
    seen = np.isfinite(measured)
    # An input is fitted only where the rate could be measured for most of the time it was held.
    # (a mouse is in use wherever it moves at all: its largest push is one flick)
    used = {name: np.abs(values) > 0 if name.startswith("mouse_") else held(values) for name, values in channels.items()}
    names = [name for name in channels if used[name].sum() >= 0.5 * fps and seen[used[name]].mean() >= 0.5]
    if not names:
        return {}, 0.0, np.zeros(len(measured))
    # Fitted on fifths of a second, not on single frame pairs: a video whose frame rate is not the game's shows
    # one game step in most pairs and two in the rest, and a robust fit on pairs settles on the one-step pairs
    # (a turn of 80 degrees per second read as 64 at 24 frames per second). Summed over a window the steps add up.
    width = max(1, int(round(0.2 * fps))); whole = len(measured) // width * width
    window = lambda values: values[:whole].reshape(whole // width, width, *values.shape[1:]).sum(axis=1)
    m, span = window(measured), window(dt)                  # a window with a pair that could not be measured is not a number
    seen_w = np.isfinite(m)
    best = None
    for rate in (0.0, 30.0, 16.0, 10.0, 6.0, 3.5):
        A = np.column_stack([lagged(channels[name], rate, fps) * dt for name in names])
        Aw = window(A)
        weights = np.ones(int(seen_w.sum()))
        gains = np.zeros(len(names))
        top = max(float(np.abs(channels[name]).max()) for name in names)
        active = np.abs(Aw[seen_w]).sum(axis=1) > 0.2 * top * span[seen_w]   # windows where some input is held set the noise level:
        if active.sum() < 6:                                # idle ones fit perfectly and would silence the rest
            continue
        for _ in range(6):                                  # reweighted least squares: flow outliers do not vote
            gains = np.linalg.lstsq(Aw[seen_w] * weights[:, None], m[seen_w] * weights, rcond=None)[0]
            residual = np.abs(m[seen_w] - Aw[seen_w] @ gains)
            scale = 1.5 * np.median(residual[active]) + 1e-9
            weights = 1.0 / np.maximum(1.0, residual / scale)
        cost = float(np.median(np.abs(m[seen_w] - Aw[seen_w] @ gains)[active]))
        if best is None or cost < best[0]:
            best = (cost, gains, rate, A @ gains)
    if best is None:
        return {}, 0.0, np.zeros(len(measured))
    return dict(zip(names, best[1].tolist())), best[2], best[3]


def held(values: np.ndarray) -> np.ndarray:
    """Where an input is held: past half of its own largest push (a key is 0 or 1; a stick may never reach 1)."""
    return np.abs(values) > 0.5 * max(float(np.abs(values).max()), 1e-9)


def stick_curve(F: list[np.ndarray], channels: dict[str, np.ndarray], fps: float, size: tuple[int, int], dt: np.ndarray
                ) -> tuple[float, float]:
    """A stick's push is not its rate: nothing happens inside a dead zone, and past it the rate follows a curve.
    Returns the dead zone and the exponent under which turning and pitch are most nearly a gain times the
    shaped push (a rough lens is enough: a wrong one scales every rate alike)."""
    rough = rates(F, size[1] / 2 / math.tan(math.radians(40.0)), known_pitch=np.zeros(len(F) + 1))
    width = max(1, int(round(0.2 * fps))); whole = len(F) // width * width
    window = lambda values: values[:whole].reshape(whole // width, width).sum(axis=1)  # noqa: E731
    def misfit(dead: float, power: float) -> float:
        shaped, cost = shape(channels, dead, power), 0.0
        for column in (0, 1):
            _gains, _rate, predicted = regress(rough[:, column], shaped, fps, dt)
            left, size_w = window(rough[:, column] - predicted), np.abs(window(predicted))
            active = np.isfinite(left) & (size_w > 0.1 * size_w.max()) if size_w.max() > 0 else np.zeros(len(left), bool)
            if active.sum() >= 6:
                cost += float(np.mean(np.abs(left[active])))
        return cost or math.inf

    # The usual dead zone and a straight line stay unless something fits clearly better: sticks that were only
    # ever pushed all the way show neither.
    usual = (misfit(0.1, 1.0), 0.1, 1.0)
    best = min((misfit(dead, float(power)), dead, float(power)) for dead in (0.0, 0.05, 0.1, 0.15, 0.2, 0.25) for power in np.arange(0.6, 3.01, 0.2))
    best = best if best[0] < 0.98 * usual[0] else usual
    return best[1], round(best[2], 2)


def shape(channels: dict[str, np.ndarray], dead: float, power: float) -> dict[str, np.ndarray]:
    return {name: np.sign(v) * (np.clip(np.abs(v) - dead, 0, None) / (1 - dead)) ** power for name, v in channels.items()}


def input_channels(trace: Path, n: int, fps: float, start: float = 0.0) -> dict[str, np.ndarray]:
    """Per frame pair, each key as 0/1 (keyboard traces) and each stick axis as -1..1 (gamepad rows); a mouse that
    moved, as ``mouse_x`` and ``mouse_y``: thousands of counts a second to the right and down (a rate measured for
    them is then degrees per thousand counts)."""
    rows = [json.loads(line) for line in Path(trace).read_text(encoding="utf-8").splitlines() if line.strip()]
    channels: dict[str, np.ndarray] = {}
    if rows and "left_stick" in rows[0]:
        first = int(round(start * fps))
        for name, key, axis, sign in (("stick_look_x", "right_stick", 0, 1), ("stick_look_y", "right_stick", 1, -1),
                                      ("stick_move_y", "left_stick", 1, -1), ("stick_move_x", "left_stick", 0, 1)):
            values = np.array([sign * row[key][axis] for row in rows[first:first + n]], float)
            channels[name] = np.pad(values, (0, n - len(values)))
        return channels
    state: dict[str, int] = {}
    events = sorted((row for row in rows if row.get("event") in ("key_press", "key_release")), key=lambda e: e["time_ns"])
    cursor = 0
    for k in range(n):
        t = start + (k + 0.5) / fps
        while cursor < len(events) and events[cursor]["time_ns"] / 1e9 <= t:
            event = events[cursor]
            cursor += 1
            state[event["code"]] = 1 if event["event"] == "key_press" else 0
            channels.setdefault(event["code"], np.zeros(n))
        for code, down in state.items():
            channels[code][k] = down
    moved, was = np.zeros((n, 2)), None
    for row in sorted((row for row in rows if row.get("event") == "mouse_move"), key=lambda e: e["time_ns"]):
        here = (row["canvas_x"], row["canvas_y"]) if "canvas_x" in row and "canvas_y" in row else None
        counts = (row["dx"], row["dy"]) if "dx" in row and "dy" in row else (here[0] - was[0], here[1] - was[1]) if here and was else (0.0, 0.0)
        was = here; k = int((row["time_ns"] / 1e9 - start) * fps)
        if 0 <= k < n:
            moved[k] += counts
    for axis, name in enumerate(("mouse_x", "mouse_y")):
        if np.abs(moved[:, axis]).sum() > 0:
            channels[name] = moved[:, axis] * fps / 1000.0
    return channels


def with_pairs(channels: dict[str, np.ndarray], fps: float) -> dict[str, np.ndarray]:
    """Add what one input adds to another when both are held (a sprint key). A pair is added only where
    the data can tell it apart: one of the two is also held alone. An input never held alone exists only
    as that pair."""
    need = 0.5 * fps
    if any(name.startswith("stick_") for name in channels):       # a stick's axes each do their own thing
        return dict(channels)
    on = {name: held(values) for name, values in channels.items()}
    names, out = [name for name in channels if not name.startswith("mouse_")], dict(channels)       # (a mouse does its own thing too)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            both = on[a] & on[b]
            if both.sum() < need:
                continue
            alone_a, alone_b = (on[a] & ~on[b]).sum() >= need, (on[b] & ~on[a]).sum() >= need
            if not (alone_a or alone_b):
                continue                                    # always together: one input as far as the data goes
            out[f"{a}+{b}"] = channels[a] * channels[b]
            for name, alone in ((a, alone_a), (b, alone_b)):
                if not alone:
                    out.pop(name, None)
    return out


def solve(F: list[np.ndarray], channels: dict[str, np.ndarray], fps: float, size: tuple[int, int], dt: np.ndarray,
          eye_height: float, hfov: float | None = None) -> dict | None:
    """The controller's numbers for these frame pairs, or None when the field of view cannot be found."""
    w = size[1]
    focal = lambda degrees: w / 2 / math.tan(math.radians(degrees) / 2)  # noqa: E731
    if hfov is None:
        # Which inputs turn the camera is not known yet: a rough focal length is enough to find them.
        rough = rates_by_inputs(F, focal(80.0), channels, fps, dt)
        gains, _rate, predicted = regress(rough[:, 0], channels, fps, dt)
        pitching = np.abs(regress(rough[:, 1], channels, fps, dt)[2]) > math.radians(0.3)
        turning = (np.abs(predicted) > math.radians(1.0)) & ~pitching
        hfov, used = focal_from_turning(F, turning, size)
        if hfov is None:
            return None
    f = focal(hfov)
    first = rates_by_inputs(F, f, channels, fps, dt)
    # Movement inputs: those that change what the ground points say. Where none is held the camera only turns.
    moving = np.zeros(len(F), bool)
    for kind in (2, 3):
        gains, _rate, predicted = regress(first[:, kind], channels, fps, dt)
        moving |= np.abs(predicted) > 0.25 * np.nanpercentile(np.abs(first[:, kind]), 90)
    standing = ~moving & ~np.roll(moving, 3) & ~np.roll(moving, 6)
    second = rates_by_inputs(F, f, channels, fps, dt, standing)
    pairs = with_pairs(channels, fps)
    result: dict = {"hfov_deg": round(hfov, 1), "inputs": {}, "response_per_s": {}}
    fits = {}
    for kind, column in (("turn", 0), ("pitch", 1)):
        fits[kind] = regress(second[:, column], pairs, fps, dt)
    # The pitch the controller implies, for the ground geometry (a sum of flow steps drifts by degrees).
    pitch_steps = fits["pitch"][2]
    best = None
    for start in np.radians(np.arange(-8.0, 8.1, 2.0)):
        known = start + np.concatenate([[0.0], np.cumsum(pitch_steps)])
        third = rates(F, f, known_pitch=known, standing=standing)
        walking = moving & np.isfinite(third[:, 2]) & (np.abs(third[:, 2]) > 1e-4)
        if walking.sum() < 20:
            continue
        # walking over flat ground, near and far ground points agree only when the horizon is in the right place
        spread = float(np.nanmedian(third[walking, 4] / np.abs(third[walking, 2])))
        if best is None or spread < best[0]:
            best = (spread, third)
    third = best[1] if best else second
    for kind, column in (("forward", 2), ("right", 3)):
        fits[kind] = regress(third[:, column], pairs, fps, dt)
    for kind in KINDS:
        gains, rate, _predicted = fits[kind]
        scale = math.degrees(1.0) if kind in ("turn", "pitch") else eye_height
        strongest = max((abs(g) for g in gains.values()), default=0.0)
        for name, gain in gains.items():
            if name.startswith("mouse_"):                     # degrees a count, beside the inputs that are held
                if kind in ("turn", "pitch") and abs(gain) * scale > 3.0:
                    result.setdefault("mouse", {}).setdefault(name, {})[UNITS[kind]] = round(gain * scale / 1000.0, 6)
                continue
            if strongest and abs(gain) >= 0.15 * strongest and abs(gain) * scale > (3.0 if kind in ("turn", "pitch") else 0.15):
                result["inputs"].setdefault(name, {})[UNITS[kind]] = round(gain * scale, 2)
        result["response_per_s"][kind] = rate
    return result


def measure(video: Path, trace: Path, *, eye_height: float = 1.6, hfov: float | None = None,
            frame_ticks: Path | None = None, lift: bool = False) -> dict:
    F, fps, size = tracks(video, lift=lift)
    F, screen = drop_screen(F, size)
    n = len(F)
    channels = input_channels(trace, n, fps)
    dt = np.full(n, 1.0 / fps)
    curve = None
    if any(name.startswith("stick_") for name in channels):       # rates below are per shaped push: at full stick
        curve = stick_curve(F, channels, fps, size, dt)
        channels = shape(channels, *curve)
    if frame_ticks is not None:       # a film whose frames are an uneven number of game steps apart
        ticks = np.array([json.loads(line)["logical_replay_tick"] for line in Path(frame_ticks).read_text().splitlines()], float)
        dt = np.diff(ticks[:n + 1]) / 30.0
    report: dict = {"schema": "gamedevbench.controller-fit.v1", "frames": n, "fps": fps, "eye_height_m": eye_height,
                    "screen_fixed_share": round(screen, 3),
                    "tracked_points_median": int(np.median([len(P) for P in F])) if F else 0}
    whole = solve(F, channels, fps, size, dt, eye_height, hfov)
    if whole is None:
        return {**report, "status": "no_field_of_view", "reason": "too few frames where the camera turns across textured, far scenery"}
    half = n // 2
    parts = [solve(F[a:b], {k: v[a:b] for k, v in channels.items()}, fps, size, dt[a:b], eye_height, hfov)
             for a, b in ((0, half), (half, n))]
    steady: dict[str, bool] = {}
    if all(parts) and hfov is None:
        steady["hfov_deg"] = abs(parts[0]["hfov_deg"] - parts[1]["hfov_deg"]) <= STEADY["hfov"]
    for name, effects in whole["inputs"].items():
        for unit, value in effects.items():
            kind = next(k for k, u in UNITS.items() if u == unit)
            halves = [part["inputs"].get(name, {}).get(unit) for part in parts if part]
            halves = [v for v in halves if v is not None]
            # An input used in one half only cannot be cross-checked; it is reported as not steady.
            steady[f"{name}.{unit}"] = len(halves) == 2 and all(abs(v - value) <= STEADY[kind] * abs(value) for v in halves)
    if curve:
        report.update(stick_dead=curve[0], stick_power=curve[1])
    return {**report, "status": "measured", **whole, "steady": steady,
            "halves": [{"hfov_deg": part["hfov_deg"], "inputs": part["inputs"]} if part else None for part in parts],
            "how_to_read": "Each input's effect on the camera while held: turn and pitch in degrees per second (positive: "
                           "right, up), forward and rightward speed in metres per second for an eye height of "
                           "eye_height_m (speeds scale with it). 'A+B' is what holding B adds while A is held (a sprint "
                           "key). response_per_s is how fast each kind of motion reaches its speed (0 = at once; 10 = "
                           "most of it within a tenth of a second). steady is true where the clip's two halves, solved "
                           "separately, agree: trust those numbers; treat the others as rough."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--eye-height", type=float, default=1.6)
    parser.add_argument("--hfov", type=float, default=None, help="use this field of view instead of solving it")
    parser.add_argument("--frame-ticks", type=Path, default=None)
    parser.add_argument("--lift", action="store_true", help="raise local contrast first (dark footage)")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    report = measure(args.video, args.trace, eye_height=args.eye_height, hfov=args.hfov, frame_ticks=args.frame_ticks,
                     lift=args.lift)
    text = json.dumps(report, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report.get("status") == "measured" else 1


if __name__ == "__main__":
    sys.exit(main())
