"""The figures in a recording: which of the things that move are people, how each one moved, and the player's moves.

    python scripts/splat/actors.py BUILD

Run after moving.py --build. moving.json has every thing that moves as flat pictures, one a frame, with where it
stood. A flat picture cannot be walked around, cannot be driven by the player and has no back. A figure can be
given a body with a skeleton (scripts.splat_build has one made from its picture), and then what is wanted from
the recording is no longer its pixels but its motion.

The motion is read from the pictures: a pose model (RTMW3D, through rtmlib) gives each picture's joints in three
dimensions. A thing is a figure if the model sees a body in most of its pictures; anything else stays a flat
picture. Depth comes out of the model in a unit of its own, found here as the one that keeps each limb the same
length through the recording. What is kept is not joint angles but directions: where each limb points, in the
figure's own frame (x to its right, y up, z behind it). Directions go onto any skeleton whose limbs are named
(actors.js does it on the model's own bones), whatever its proportions or rest pose.

With controller.json's "view": "third", one figure is the player's own (moving.py marks it). Nothing it does is
bound to a key as a fixed move: beside every frame of its motion the situation of the inputs is kept (how long
ago each key the controller has no use for went down, whether it is still held, how the figure was going), and
the page plays on from the frame whose situation is most like the present one. With the recording's inputs that
is the recording's motion, however long or involved a move was.

Writes BUILD/actors.json: {"actors": [{"thing": index in moving.json, "role": "player" | "opponent" | "other", "height": metres,
"ref": its picture, "t": [seconds], "x": [...], "z": [...] (where it stood), "yaw": [...] (which way it faced:
radians, positive to the right, 0 along -z), "hip": [...] (the hips above the ground), "parts": {limb: [x, y, z,
x, y, z, ...]} (a direction a frame; 0 0 0 where the limb was not seen), "moves": [{"from", "to", "apart": metres to
the player as it began}], "evidence" (how much of the time it faces the player and the view is on it, how near it
comes, how much of its time its limbs are busy, how long it is there) and "engaged" (their sum: the higher, the
more it has to do with the player) for a figure that is not the player, which is an "opponent" where the view is
locked onto it, or it faces the player from within reach and either moves much or is much looked at; for the player "keys", "since" and "held" (per key, a
value a frame: seconds since it went down, whether it is down), "going" (metres a second along and across the
view), "turned" (which way it faced, from the view's heading) and "carried" (metres a second to the right of the
view and along it, beyond what the movement keys do, while a key's move is on)}]}, and
"lock": {"thing", "offset"} where the recording's view stayed turned toward one figure (radians from the line to it).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

FIGURE = 0.4                         # a body is seen: the pose model's mean confidence in shoulders to ankles
SHORTEST = 30                        # pictures a figure has to be on
SEEN = 0.2                           # a joint is used above this confidence
SMOOTH = 0.08                        # seconds: the joints are averaged over about this long (against a duel's true motion: 0.05 trembles, 0.12 slows the arms)
MOVE = (0.3, 3.0)                    # seconds a move of a figure that is not the player lasts, at least and at most
NOSE, EARS, SHOULDERS, ELBOWS, WRISTS, HIPS, KNEES, ANKLES = 0, (3, 4), (5, 6), (7, 8), (9, 10), (11, 12), (13, 14), (15, 16)
TOES, HEELS, KNUCKLES = (17, 20), (19, 22), ((96, 100, 104, 108), (117, 121, 125, 129))       # COCO-WholeBody: left, right
LIMBS = {"LeftArm": (5, 7), "LeftForeArm": (7, 9), "RightArm": (6, 8), "RightForeArm": (8, 10), "LeftUpLeg": (11, 13), "LeftLeg": (13, 15),
         "RightUpLeg": (12, 14), "RightLeg": (14, 16), "LeftFoot": (15, 17), "RightFoot": (16, 20)}
ROLES = {"forward": "KeyW", "back": "KeyS", "left": "KeyA", "right": "KeyD", "turn_left": "ArrowLeft", "turn_right": "ArrowRight",
         "look_up": "ArrowUp", "look_down": "ArrowDown", "sprint": "ShiftLeft"}                 # as controller.js has them


def averaged(values, weights, t, over):
    """values (frames x joints x 3) with weights (frames x joints): each joint's weighted mean over the frames near in time."""
    total, norm, n = np.zeros_like(values), np.zeros(weights.shape), len(t)
    for shift in range(-int(3 * over * 30) - 2, int(3 * over * 30) + 3):
        to, of = slice(max(0, shift), n + min(0, shift)), slice(max(0, -shift), n + min(0, -shift))
        w = np.exp(-0.5 * ((t[to] - t[of]) / over) ** 2)[:, None] * weights[of]
        total[to] += w[..., None] * values[of]; norm[to] += w
    return total / np.maximum(norm, 1e-9)[..., None]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build", type=Path)
    args = parser.parse_args()
    listed = json.loads((args.build / "moving.json").read_text())["things"] if (args.build / "moving.json").is_file() else []
    numbers = json.loads((args.build / "controller.json").read_text())
    # What is decided here (what is a figure, which one is the player's, who the player is up against) is a first reading
    # by rule. BUILD/decisions.json overrules it, case by case: {"figures": {"3": true, "5": false}, "player": 1 (or
    # null: none), "roles": {"0": "opponent", "2": "other"}}. Whoever has looked at the footage knows better than a line.
    decided = json.loads((args.build / "decisions.json").read_text()) if (args.build / "decisions.json").is_file() else {}
    if not listed:
        print("no figures: nothing in the recording moves")
        return 0
    from rtmlib import RTMPose3d
    from rtmlib.tools.solution.wholebody3d import Wholebody3d

    model = RTMPose3d(Wholebody3d.MODE["balanced"]["pose"], model_input_size=(288, 384), backend="onnxruntime", device="cpu")
    actors, lock = [], None
    for number, thing in enumerate(listed):
        seen = thing["seen"]
        if len(seen) < SHORTEST:
            continue
        sheets = [cv2.imread(str(args.build / name), cv2.IMREAD_UNCHANGED) for name in thing["sheets"]]; side = sheets[0].shape[0]
        flat, deep, sure = [], [], []                        # each picture's joints: across and down it (metres from its middle), depth (the model's unit), confidence
        for row in seen:
            x, y, w, h = (round(v * side) for v in row["cell"]); cut = sheets[row["sheet"]][y:y + h, x:x + w]
            picture = cut[..., :3].copy(); picture[cut[..., 3] < 128] = 127
            joints, scores, _bins, across = model(picture, bboxes=[[0, 0, w, h]])
            flat.append((across[0] - (w / 2, h / 2)) * row["size"][1] / h); deep.append(joints[0][:, 2]); sure.append(scores[0])
        flat, deep, sure = np.array(flat), np.array(deep), np.array(sure); body = sure[:, 5:17].mean(1)
        said = (decided.get("figures") or {}).get(str(number))
        if said is False or (said is None and np.median(body) < FIGURE):
            print(f"thing {number}: on {len(seen)} pictures, a body seen at {np.median(body):.2f} -> not a figure, stays a flat picture{' (decided)' if said is False else ''}")
            continue
        t = np.array([row["t"] for row in seen]); ahead = np.array([row["from"] for row in seen]); up = np.array([row["up"] for row in seen])
        right = np.cross(ahead, up); at = np.array([row["at"] for row in seen])
        # The model's depth in metres: the unit that keeps the limbs their length. (Nearer is smaller, as the model has it.)
        good = body >= FIGURE; pairs = [LIMBS[name] for name in LIMBS if "Foot" not in name]

        def spread(unit):
            lengths = np.array([np.hypot(np.linalg.norm(flat[good, a] - flat[good, b], axis=1), unit * (deep[good, a] - deep[good, b])) for a, b in pairs])
            return (lengths.std(1) / lengths.mean(1)).sum()

        units = np.geomspace(0.1, 3.0, 60); unit = float(units[np.argmin([spread(u) for u in units])])
        deep = (deep - deep[:, HIPS].mean(1, keepdims=True)) * unit
        world = flat[:, :, :1] * right[:, None] - flat[:, :, 1:] * up[:, None] + deep[:, :, None] * ahead[:, None]      # from the picture's middle, the game's axes
        mid = lambda pair: world[:, pair].mean(1)
        # Which way it faces: across its shoulders and hips, level. A pose model takes left for right now and then, which
        # turns the figure round for a frame. The line across the body has no such doubt: it is followed through the
        # recording, each frame says which end of it is the right side, and the frames near in time decide together;
        # a frame that says otherwise is read with its sides exchanged.
        level = np.array([0.0, 1.0, 0.0]); swap = np.arange(133)
        for a, b in (EARS, SHOULDERS, ELBOWS, WRISTS, HIPS, KNEES, ANKLES, (1, 2), TOES, (18, 21), HEELS):
            swap[[a, b]] = b, a
        swap[91:112], swap[112:133] = np.arange(112, 133), np.arange(91, 112)
        across = (world[:, SHOULDERS[1]] - world[:, SHOULDERS[0]]) + (world[:, HIPS[1]] - world[:, HIPS[0]]); across[:, 1] = 0
        clear = np.linalg.norm(across, axis=1) >= 0.05      # not lying along the view, or rolled up
        if clear.sum() < 2:
            clear[:] = True
        raw = np.arctan2(across[:, 2], across[:, 0])                             # its right side is (cos, 0, sin) of the way it faces
        line = np.interp(t, t[clear], np.unwrap(2 * raw[clear]) / 2)
        said = np.where(clear, np.cos(raw - line), 0.0)
        # (seen from the side the two ends of that line differ only in depth, the pose model's weakest reading: there its
        # word counts for little, and a figure that is going somewhere is taken to face the way it goes)
        level_ = (flat[:, SHOULDERS[1], 0] - flat[:, SHOULDERS[0], 0]) + (flat[:, HIPS[1], 0] - flat[:, HIPS[0], 0])
        square = np.clip(np.abs(level_) / np.maximum(np.linalg.norm(across, axis=1), 1e-6), 0, 1)
        gone = averaged(at[:, None, :], np.ones((len(t), 1)), t, 0.3)[:, 0]; pace = np.gradient(gone, t, axis=0) if len(t) > 2 else np.zeros_like(gone)
        going = np.where(np.hypot(pace[:, 0], pace[:, 2]) > 0.7, np.cos(np.arctan2(pace[:, 0], -pace[:, 2]) - line), 0.0)
        agreed = averaged((said * square + 0.6 * going)[:, None, None] * np.ones(3), np.ones((len(t), 1)), t, 0.5)[:, 0, 0]
        turned = clear & (said * np.where(agreed >= 0, 1, -1) < 0)
        world[turned], sure[turned] = world[turned][:, swap], sure[turned][:, swap]
        world = averaged(world, np.maximum(sure, 1e-3) ** 2, t, SMOOTH)
        # How far off it stands is a single picture's guess at depth, and a figure put too near stands too low and too large.
        # Its feet are on the ground: the line from the camera through its lowest foot meets the floor at the right distance,
        # and everything about the figure grows or shrinks with that distance (a foot in the air says too far: the middle
        # of the second around each moment decides).
        eye = np.array([row.get("eye") or [np.nan] * 3 for row in seen]); soles = [*TOES, *HEELS, *ANKLES]
        lowest = np.where(sure[:, soles] >= SEEN, world[:, soles, 1], np.inf).argmin(1); foot = at + world[np.arange(len(t)), np.array(soles)[lowest]]
        fair = np.isfinite(eye[:, 1]) & (sure[np.arange(len(t)), np.array(soles)[lowest]] >= SEEN) & (foot[:, 1] < eye[:, 1] - 0.3)
        # (a cut-out much larger than this thing's others holds something else as well, another figure in front of it or
        # behind: its lowest foot may be that one's, and says nothing about where this one stands)
        area = np.array([row["size"][0] * row["size"][1] for row in seen]); fair &= area <= 2.5 * np.median(area)
        out = np.where(fair, eye[:, 1] / np.maximum(eye[:, 1] - foot[:, 1], 1e-6), np.nan)
        lift = np.zeros(len(t))
        if fair.sum() >= SHORTEST:
            each = out
            out = np.array([np.nanmedian(out[(np.abs(t - now) <= 0.5) & fair]) if ((np.abs(t - now) <= 0.5) & fair).any() else np.nan for now in t])
            out = np.interp(t, t[np.isfinite(out)], out[np.isfinite(out)]); grown = float(np.median(out))
            at, world = eye + out[:, None] * (at - eye), world * out[:, None, None]
            # (and a foot that, at that distance, is over the floor is in the air: how high, where it is more than a hand's breadth)
            lift = np.where(fair, eye[:, 1] * (1 - out / np.where(fair, each, 1.0)), 0.0); lift = np.where(lift > 0.1, lift, 0.0)
        else:
            grown = 1.0
        yaw = averaged((line + np.where(agreed >= 0, 0, np.pi))[:, None, None] * np.ones(3), np.ones((len(t), 1)), t, 3 * SMOOTH)[:, 0, 0]

        def own(v):                                          # a direction in the figure's own frame: x to its right, y up, z behind it
            return np.stack([v[:, 0] * np.cos(yaw) + v[:, 2] * np.sin(yaw), v[:, 1], -v[:, 0] * np.sin(yaw) + v[:, 2] * np.cos(yaw)], 1)

        parts = {}

        def part(name, vector, known):
            length = np.linalg.norm(vector, axis=1, keepdims=True)
            parts[name] = np.where(known[:, None] & (length > 1e-4), own(vector) / np.maximum(length, 1e-9), 0.0)

        known = lambda *joints: np.min([sure[:, j] for j in joints], 0) >= SEEN
        spine = mid(SHOULDERS) - mid(HIPS)
        part("HipsAcross", world[:, HIPS[1]] - world[:, HIPS[0]], known(*HIPS)); part("ChestAcross", world[:, SHOULDERS[1]] - world[:, SHOULDERS[0]], known(*SHOULDERS))
        part("Spine", spine, known(*HIPS, *SHOULDERS)); part("Head", mid(EARS) - mid(SHOULDERS), known(*EARS, *SHOULDERS))
        for name, (a, b) in LIMBS.items():
            part(name, world[:, b] - world[:, a], known(a, b))
        for name, wrist, fingers in (("LeftHand", WRISTS[0], KNUCKLES[0]), ("RightHand", WRISTS[1], KNUCKLES[1])):
            part(name, world[:, fingers].mean(1) - world[:, wrist], known(wrist, *fingers))
        feet = np.where((sure[:, [*ANKLES, *TOES, *HEELS]] >= SEEN), world[:, [*ANKLES, *TOES, *HEELS], 1], np.inf).min(1)
        hip = np.where(np.isfinite(feet), mid(HIPS)[:, 1] - feet, np.nan)
        hip = np.where(np.isfinite(hip), hip, np.nanmedian(hip) if np.isfinite(hip).any() else 0.9)
        hip, world = hip * grown / np.where(fair.sum() >= SHORTEST, out, 1.0), world * (grown / np.where(fair.sum() >= SHORTEST, out, 1.0))[:, None, None]      # one size for the figure, whatever each frame said
        bones = lambda a, b: float(np.median(np.linalg.norm(world[good, a] - world[good, b], axis=1)))
        height = (0.5 * (bones(11, 13) + bones(12, 14) + bones(13, 15) + bones(14, 16)) + float(np.median(np.linalg.norm(spine[good], axis=1)))
                  + float(np.median(np.linalg.norm((mid(EARS) - mid(SHOULDERS))[good], axis=1)))) / 0.85                  # thigh, shin, trunk and neck are that much of a standing body
        stood = averaged((at + mid(HIPS))[:, None], np.ones((len(t), 1)), t, 4 * SMOOTH)[:, 0]       # the hips, in the game's frame (depth from one picture wavers: steadied)
        actors.append({"thing": number, "role": "other", "height": round(height, 2), "ref": thing.get("ref"), "t": t.round(4).tolist(),
                       "x": stood[:, 0].round(3).tolist(), "z": stood[:, 2].round(3).tolist(), "yaw": yaw.round(3).tolist(), "hip": hip.round(3).tolist(), "lift": lift.round(2).tolist(),
                       "parts": {name: rows.round(3).ravel().tolist() for name, rows in parts.items()}, "moves": [],
                       "_there": float(len(seen))})
        print(f"thing {number}: on {len(seen)} pictures, a body seen at {np.median(body):.2f} -> a figure {height:.2f} m tall (depth unit {unit:.2f})")
    # What moves and is not a figure stays flat pictures (moving.js); here it is kept with where it was, because it can be
    # what the player is up against as much as a figure can: a beast, a machine, anything a pose model does not read.
    flats = []
    for number, thing in enumerate(listed):
        if number not in {actor["thing"] for actor in actors} and len(thing["seen"]) >= SHORTEST:
            seen = thing["seen"]; t = np.array([row["t"] for row in seen]); at = np.array([row["at"] for row in seen]); grown = 1.0
            if all(row.get("eye") for row in seen):
                # (as for a figure: how far off it stands is one picture's guess, and what stands on the ground is where the
                # line from the camera through its lowest point meets the floor. A thing in the air above eye height is left.)
                eye = np.array([row["eye"] for row in seen]); low = at - np.array([row["up"] for row in seen]) * np.array([[row["size"][1] / 2] for row in seen])
                fair = low[:, 1] < eye[:, 1] - 0.3
                if fair.sum() >= SHORTEST:
                    out = np.where(fair, eye[:, 1] / np.maximum(eye[:, 1] - low[:, 1], 1e-6), np.nan)
                    out = np.array([np.nanmedian(out[(np.abs(t - now) <= 0.5) & fair]) if ((np.abs(t - now) <= 0.5) & fair).any() else np.nan for now in t])
                    out = np.interp(t, t[np.isfinite(out)], out[np.isfinite(out)]); at = eye + out[:, None] * (at - eye); grown = float(np.median(out))
            at = averaged(at[:, None], np.ones((len(t), 1)), t, 4 * SMOOTH)[:, 0]
            flats.append({"thing": number, "role": "other", "flat": True, "grown": round(grown, 3), "t": t.round(4).tolist(), "x": at[:, 0].round(3).tolist(), "z": at[:, 2].round(3).tolist()})
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts import probe

    if numbers.get("view") == "third" and actors:
        # The player's own figure: the one moving.py marked (a person always at one place on the screen), or the figure there the longest.
        player = next((actor for actor in actors if listed[actor["thing"]].get("player")), max(actors, key=lambda actor: actor["_there"]))
        if "player" in decided:
            player = next((actor for actor in actors if actor["thing"] == decided["player"]), None)
    if numbers.get("view") == "third" and actors and player is not None:
        player["role"] = "player"
        # What the player's figure does is not a list of moves on keys. Its whole recorded motion is kept, and beside every
        # frame of it the situation the inputs were in: how long ago each key the controller has no use for (and each mouse
        # button) went down, whether it is still down, and how the figure was going, along and across the view. actors.js
        # plays, at every moment, on from the frame whose situation is most like the one the keys are in now: with the
        # recording's inputs that is the recording's motion, whatever it was; with others, whatever the recording did when
        # the keys were most like that.
        t = np.array(player["t"]); used = set((ROLES | (numbers.get("keys") or {})).values()); downs, ups = {}, {}
        for line in (args.build / "input.jsonl").read_text().splitlines() if (args.build / "input.jsonl").is_file() else []:
            event = json.loads(line); kind = event.get("event", "")
            key = event.get("code") if kind.startswith("key_") else f"mouse:{event.get('button', 0)}" if kind in ("mouse_press", "mouse_release") else None
            if key and key not in used:                       # (a gamepad's buttons reach a page as the keys they are bound to)
                (downs if kind.endswith("press") else ups).setdefault(key, []).append(event["time_ns"] / 1e9)
        since = {key: np.array([min(9.0, now - max([d for d in at if d <= now], default=-9e9)) for now in t]) for key, at in downs.items()}
        held = {key: np.array([float(any(d <= now and not any(d < u <= now for u in ups.get(key, [])) for d in at)) for now in t]) for key, at in downs.items()}
        rows = np.array(probe.poses(args.build, float(t[-1]) + 1.0, numbers)[1]); orbit, side = numbers.get("orbit_m", 0.0), numbers.get("shoulder_m", 0.0)
        cam = np.unwrap(rows[:, 4]); feet = np.stack([rows[:, 1] - side * np.cos(cam) + orbit * np.sin(cam) * np.cos(rows[:, 5]),
                                                      rows[:, 3] - side * np.sin(cam) - orbit * np.cos(cam) * np.cos(rows[:, 5])], 1)      # the character, under the camera's arm
        speed = np.gradient(feet, rows[:, 0], axis=0); along = speed[:, 0] * np.sin(cam) - speed[:, 1] * np.cos(cam); across = speed[:, 0] * np.cos(cam) + speed[:, 1] * np.sin(cam)
        at = lambda column: np.interp(t, rows[:, 0], column)
        # Where a move carries the player (a roll, a lunge): the controller walks by the movement keys alone, and
        # camera_residuals.json has how far the footage's camera was from where that puts it. Its rate of change, while a
        # key's move is on, is how fast the move carried the figure, to the right of the view and along it.
        busy = np.any([(since[key] < 1.5) | (held[key] > 0) for key in since], 0) if since else np.zeros(len(t), bool); carried = np.zeros((len(t), 2))
        off = args.build / "camera_residuals.json"
        if off.is_file() and busy.any():
            off = json.loads(off.read_text()); col = lambda name: np.array([row[off["columns"].index(name)] for row in off["rows"]]); when = col("t")
            if {"right_m", "ahead_m"} <= set(off["columns"]) and len(when) > 3:
                carried = np.stack([np.interp(t, when, np.gradient(col(name), when)) for name in ("right_m", "ahead_m")], 1) * busy[:, None]
        player.update({"keys": sorted(since), "since": {key: since[key].round(3).tolist() for key in since}, "held": {key: held[key].tolist() for key in since},
                       "going": np.stack([at(along), at(across)], 1).round(3).ravel().tolist(), "turned": ((np.array(player["yaw"]) - at(cam) + np.pi) % (2 * np.pi) - np.pi).round(3).tolist(),
                       "carried": carried.round(3).ravel().tolist()})
        print(f"the player is thing {player['thing']}; its motion is kept with the keys' situation frame by frame ({len(since)} keys beside the controller's: {' '.join(sorted(since)) or 'none'})")
        # A view locked onto another figure: the camera's heading (heading.json, where cameras.py found that the look inputs do
        # not explain the turning) stays at one angle from the line from the player to that figure.
        track = args.build / str(numbers.get("heading_track") or "none")
        if track.is_file():
            track = json.loads(track.read_text()); faced = np.interp(t, track["t"], np.unwrap(track["yaw"])); found = None
            for other in (actor for actor in actors + flats if actor is not player):
                both = (t >= other["t"][0]) & (t <= other["t"][-1])
                if both.sum() < SHORTEST:
                    continue
                toward = np.arctan2(np.interp(t, other["t"], other["x"]) - np.array(player["x"]), -(np.interp(t, other["t"], other["z"]) - np.array(player["z"])))
                off = np.exp(1j * (faced - toward)[both]); middle = float(np.angle(off.mean())); wide = float(np.degrees(np.sqrt(np.mean(np.angle(off * np.exp(-1j * middle)) ** 2))))
                if wide < 12 and (found is None or wide < found[0]):
                    found = (wide, other["thing"], middle)
            if found:
                lock = {"thing": found[1], "offset": round(found[2], 3)}
                print(f"the view is locked onto thing {found[1]}: it points {np.degrees(found[2]):+.0f} degrees from the line to it, within {found[0]:.0f}")
    for actor in actors:
        for name in [name for name in actor if name.startswith("_")]:
            del actor[name]
    others = [actor for actor in actors + flats if actor["role"] != "player" and not (listed[actor["thing"]].get("player") and "player" not in decided)]
    if others:
        # Where the player was, as the controller has it from the recording's inputs (the character in third person, the camera
        # in first): what a page will have too, so that what is read against it here holds there.
        rows = np.array(probe.poses(args.build, max(actor["t"][-1] for actor in actors + flats) + 1.0, numbers)[1]); orbit, side = numbers.get("orbit_m", 0.0), numbers.get("shoulder_m", 0.0)
        heading = np.unwrap(rows[:, 4]); third = numbers.get("view") == "third"
        stand = np.stack([rows[:, 1] - (side * np.cos(heading) - orbit * np.sin(heading) * np.cos(rows[:, 5])) * third,
                          rows[:, 3] - (side * np.sin(heading) + orbit * np.cos(heading) * np.cos(rows[:, 5])) * third], 1)
    for actor in others:
        t = np.array(actor["t"]); x, z = np.array(actor["x"]), np.array(actor["z"]); figure = not actor.get("flat")
        rx, rz, view = (np.interp(t, rows[:, 0], column) for column in (stand[:, 0], stand[:, 1], heading))
        apart = np.maximum(np.hypot(rx - x, rz - z), 1e-6); ux, uz = (rx - x) / apart, (rz - z) / apart             # toward the player
        pace = np.stack([np.gradient(x, t), np.gradient(z, t)], 1) if len(t) > 2 else np.zeros((len(t), 2))
        if figure:
            # Its moves, for a game that wants them one by one: the stretches in which its body changes fast, each with how
            # far the player stood from it when it began.
            limbs = np.array([np.array(v).reshape(-1, 3) for v in actor["parts"].values()]); limbs[np.linalg.norm(limbs, axis=2) < 0.5] = np.nan
            with np.errstate(all="ignore"):
                stir = np.r_[0.0, np.nan_to_num(np.nanmean(np.linalg.norm(np.diff(limbs, axis=1), axis=2), 0)) / np.maximum(np.diff(t), 1e-3)]
            quick = stir >= 2 * np.median(stir); begun = None
            for k in range(len(t) + 1):
                if k < len(t) and quick[k] and (k == 0 or t[k] - t[k - 1] < 0.2):
                    begun = k if begun is None else begun
                elif begun is not None and (k == len(t) or not quick[k:][t[k:] <= t[k] + 0.2].any()):
                    if t[k - 1] - t[begun] >= MOVE[0]:
                        actor["moves"].append({"from": round(float(t[begun]), 3), "to": round(float(t[k - 1]), 3), "apart": round(float(apart[begun]), 2)})
                    begun = None
        # Who it is to the player. A place can be full of things that move, and which of them the player is up against is
        # not "the other one" and need not be a person: it shows in what each does. How much of the time it faces the
        # player and how busy its limbs are (a figure: a flat picture has neither), how near it comes, how much of the time
        # the view is turned toward it, how long it is there and how large it is in the picture.
        turn = lambda a: np.abs((a + np.pi) % (2 * np.pi) - np.pi); faced = (np.array(actor["yaw"]) - np.arctan2(ux, -uz)) if figure else None
        sightings = listed[actor["thing"]]["seen"]; tall = np.median([row["size"][1] / row["far"] for row in sightings if row.get("far")] or [0.0])
        told = {"nearest": float(np.percentile(apart, 5)), "near": float(np.median(apart)), "watched": float((turn(view - np.arctan2(-ux, uz)) < np.radians(25)).mean()),
                "seen": float(len(t) / max(len(a["t"]) for a in actors + flats)), "large": float(tall / (2 * np.tan(np.radians(numbers["hfov_deg"]) / 2) * 9 / 16))}
        told |= {"faces": float((turn(faced) < np.radians(45)).mean()), "busy": float((stir >= 1.5).mean())} if figure else {}
        locked = bool(lock and lock["thing"] == actor["thing"]); named = bool(listed[actor["thing"]].get("opponent"))
        actor["engaged"] = round(2 * (locked or named) + told.get("faces", 0.5) + told["watched"] + told.get("busy", 0.5) + max(0.0, 1 - told["nearest"] / 8) + told["seen"], 2)
        actor["evidence"] = {name: round(value, 2) for name, value in told.items()} | {"locked": locked, "named": named}
        # (what is not a figure has no facing and no limbs to go by, and where it stood is one picture's guess at depth: it is an
        # opponent where the view is locked onto it, where the build was told so (--opponent), or where it is there half the
        # time, near, and a quarter of the picture tall)
        against = locked or named or (told["faces"] >= 0.5 and told["nearest"] <= 6 and (told["busy"] >= 0.15 or told["watched"] >= 0.5) if figure
                                      else told["seen"] >= 0.5 and told["near"] <= 10 and told["large"] >= 0.25)
        role = (decided.get("roles") or {}).get(str(actor["thing"]))
        if role is not None:
            against, actor["evidence"]["decided"] = role == "opponent", True
        if against:
            # An opponent is kept with how it stood to the player frame by frame: how far apart they were, how fast it came
            # at the player and went round, which way it faced from the line between them. A page goes by these once the
            # player is no longer where the recording had them (actors.js): the opponent then does what it did when the
            # player was as far off as now, toward wherever the player now is.
            actor["role"] = "opponent"
            actor.update({"apart": apart.round(2).tolist(), "toward": (pace[:, 0] * ux + pace[:, 1] * uz).round(2).tolist(), "aside": (-pace[:, 0] * uz + pace[:, 1] * ux).round(2).tolist()}
                         | ({"faced": ((faced + np.pi) % (2 * np.pi) - np.pi).round(3).tolist()} if figure else {}))
        print(f"thing {actor['thing']}: {'an opponent' if actor['role'] == 'opponent' else 'a bystander'} ({'a figure' if figure else 'not a figure'}; "
              + (f"faces the player {told['faces']:.0%} of the time, its limbs busy {told['busy']:.0%}, " if figure else "") + f"comes within {told['nearest']:.1f} m, the view is on it "
              f"{told['watched']:.0%}, there {told['seen']:.0%} of the time, {told['large']:.0%} of the picture tall{', the view is locked onto it' if locked else ''}{', named as one' if named else ''})")
    (args.build / "actors.json").write_text(json.dumps({"actors": actors + flats} | ({"lock": lock} if lock else {})) + "\n")
    print(f"{len(actors)} figures among {len(listed)} things that move; {sum(a['role'] == 'opponent' for a in actors + flats)} of them the player is up against")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
