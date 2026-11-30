"""The camera of every frame, starting from where the recorded inputs put it, and the points the frames agree on.

    runs/cv-runtime/bin/python scripts/splat/cameras.py BUILD DATA [--fps 10] [--view third|vehicle] [--cuts apart|join]

BUILD holds recording.mp4, input.jsonl and controller.json (what the inputs do to the camera, as first
measured), mouse_move events in input.jsonl where a mouse turned the camera (how many degrees a count turns it, on each
axis, is then tuned with the turn rates: ``mouse_yaw_deg`` and ``mouse_pitch_deg`` in controller.json),
gamepad.jsonl when the recording was played on a gamepad (its sticks frame by frame; the dead zone,
the curve from push to rate, how quickly turning builds up and which way each axis counts are then tuned
with the rest; where the recording had no inputs at all, the sticks are the camera's motion as a geometry
model found it (scripts/splat/ff_cameras.py), ``inferred`` in controller.json, and are written again from the
adjusted cameras, so that the trace replays the path the pictures agree on), and frame_timestamps.jsonl when the recording came with one (a replay harness writes it: which game
step each video frame shows; without it a frame shows the moment of its own time stamp). The camera is not
searched for: a search from the pictures alone loses it where the camera turns on the spot or the place
repeats itself (rows of desks), and the inputs already say where it was.

1. What stays fixed on the screen while the camera moves (a HUD, a crosshair, a cockpit frame) is found and
   kept out of everything after: an edge that sits on the same pixel in most frames taken from different
   places is not part of the place. DATA/mask.png is white where the place shows; BUILD/hud.png is what was
   masked, for whoever rebuilds the HUD. Then the frames are matched (COLMAP features).
2. The controller's numbers are tuned until the cameras they imply agree with the matched points: a point
   seen in two frames must lie, in the second, on the line the first frame's camera says it can be on. That
   pins the lens, the turn and pitch rates and how far the picture runs ahead of the keys (a frame's worth of
   lead is 2.7 degrees in a turn; adjustment alone does not recover from that).
3. Every camera is placed on that path, points are triangulated from there, and bundle adjustment settles
   what is left: first only where the cameras stand (the inputs give the turns well and the distances
   badly), then everything.
4. The adjusted cameras give what matching cannot: how quickly walking builds up, how fast a sprint is next
   to a walk, and the walking speed itself, which follows from where the floor turns up under the cameras
   (the reconstruction knows the eye height in its own units). When that changes the path much, 3 is done
   again from the better start.

Writes DATA/images, DATA/mask.png, DATA/sparse/0 (COLMAP model), DATA/poses.json (per frame: time, centre,
world-from-camera rotation), DATA/points.npz (points, colours, which image sees which), BUILD/controller.json
again, and BUILD/camera_residuals.json: per frame, where the pictures put the camera next to where the
controller alone puts it (metres right, up and ahead, degrees of yaw and pitch). What shows up there is what
the controller does not model: a jump, a head bob, a wall the player was stopped by.

``--view third``: the camera is not in the player's head but swings round the character on an arm (probe.arm:
``orbit_m`` behind a pivot ``pivot_m`` over the character's feet, ``shoulder_m`` to its right), and the inputs
move the character, relative to where the camera faces. The pivot's height is what the eye height is in first
person, the size everything else is measured by (the camera's height when it looks level); the arm is tuned
with the rest in 2 and then measured in 4: laid over the path the inputs give the character, the adjusted
cameras swing out from it by the arm as the view turns. Where the look inputs do not explain the turning
the pictures show (a view locked onto an enemy follows the enemy), the camera's heading is taken from the
pictures instead, pair by pair and then from the adjusted cameras, and kept in BUILD/heading.json
(``heading_track`` in controller.json; probe.poses() follows it). And what stays near its place on the screen
while the picture turns (the character in the middle, what the view is locked onto) is kept out of the
camera's evidence the way a banner is. Not yet for a recording without inputs.

``--view vehicle`` (or a ``drive`` block in controller.json): what the inputs move is a vehicle, the forward and
back keys its pedals and the turning keys its wheel (probe.poses says what the numbers of ``drive`` are), with
the third-person camera behind it. Nothing is known of the vehicle beforehand, so the first round's cameras
start facing as the pictures say, pair by pair, on a path a guessed vehicle drives; the adjusted cameras are
then the vehicle's path, and its numbers are fitted to them in 4 (how is said there). A second round starts
from those cameras. The camera's own height is ``eye_m`` here. Checked on one filmed drive with known numbers
(2026-11-15); not with a gamepad, and what a recording never does (reversing, braking) keeps the guess.

``--cuts``: a recording whose picture jumps (a trailer, a respawn) is done take by take, scripts/splat/cuts.py.
Only where asked for: finding the cuts is checked, what is put together from the takes is not yet (said there).

Checked on walks with known answers (2026-11-14): docs/direct-build.md. Third person: written 2026-11-15
without third-person footage to check it on."""
import argparse, json, math, re, shutil, subprocess, sys, time
from pathlib import Path

import cv2
import numpy as np
import pycolmap
from scipy.optimize import minimize

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import probe  # noqa: E402

parser = argparse.ArgumentParser(); parser.add_argument("build", type=Path); parser.add_argument("data", type=Path)
parser.add_argument("--fps", type=float, default=10.0); parser.add_argument("--view", choices=("first", "third", "vehicle"))
parser.add_argument("--frames", type=int, nargs=2, metavar=("FROM", "TO"))          # one take of a recording with cuts (scripts/splat/cuts.py): its video frames, to TO - 1
parser.add_argument("--cuts", choices=("apart", "join"))                             # the picture jumps: take by take (cuts.py); "join" also lays takes of one place together
args = parser.parse_args()
build, data = args.build, args.data
if args.cuts and not args.frames:
    from scripts.splat import cuts
    if cuts.takes(build, data, sys.argv[3:], args.cuts == "join"):       # every take by itself (this script again), put together there
        sys.exit(0)
c = json.loads((build / "controller.json").read_text())
# A key the first measurement named in two parts has one. Where one of them turns the camera, that one: a turn
# also carries the picture sideways (in third person the camera itself swings out round the character), so a
# turning key is easily seen moving as well, and matched points cannot tell the two apart afterwards (a step
# the other way does for a turn, every point being free to be as near as the step needs: read as steps, a
# third-person duel's lens came out at 33 degrees for 79 and its walk at 20 m/s). Between two parts of a kind
# the later one stays, and the matched points choose below.
if args.view == "vehicle" or "drive" in c:               # (a vehicle's keys are pedals and a wheel: none of them looks up or down)
    c["keys"] = {r: k for r, k in (c.get("keys") or {}).items() if r not in ("look_up", "look_down")}
looking = ("turn_left", "turn_right", "look_up", "look_down")
# (A part that turns the camera at under ten degrees a second is no control but the first measurement's noise: a
# walking key came named for looking down as well, at 3.7 degrees a second, and the walk was lost with it.)
turns = lambda part: part in looking and abs(c.get("turn_deg_s" if part.startswith("turn") else "pitch_deg_s") or 0.0) >= 10
part_of = {k: r for r, k in sorted((c.get("keys") or {}).items(), key=lambda named: 2 if turns(named[0]) else named[0] not in looking)}
if "keys" in c:
    c["keys"] = {r: k for r, k in c["keys"].items() if r == "sprint" or part_of[k] == r}
if args.view in ("third", "vehicle"):
    c["view"] = "third"
if args.view == "vehicle":
    c.setdefault("drive", {})
third = c.get("view") == "third"
driven = "drive" in c                                    # a vehicle: the inputs are pedals and a wheel (probe.poses)
heading = None                                           # third person, the view not the look inputs': yaw and pitch of every frame by the pictures
if third:                                                # (the arm to start from: a camera a few steps behind the character, the pivot at eye height)
    c = {**{k: v for k, v in c.items() if k != "heading_track"}, "orbit_m": c.get("orbit_m", 3.0), "shoulder_m": c.get("shoulder_m", 0.0), "pivot_m": c["eye_m"]}
if driven:
    # (To start from: as fast as the first measurement saw the picture travel, turning as tightly as it saw it turn
    # at that speed, the rest as a small car's might be. The camera's own height is the size everything is measured
    # by here: it looks down all the time, and a pivot's height would hang on the arm's length.)
    c = {**c, "shoulder_m": 0.0, "lead_frames": c.get("lead_frames") or 0.0,
         "drive": {"top_m_s": c["walk_m_s"], "reverse_m_s": 0.4 * c["walk_m_s"], "accel_per_s": 1.0, "brake_per_s": 2.0, "coast_per_s": 0.5,
                   "turn_radius_m": c["walk_m_s"] / max(math.radians(c["turn_deg_s"]), 0.2), "steer_per_s": 6.0, "follow_per_s": 6.0, **c["drive"]}}
clock = [time.time()]                                    # when each part ended: frames and matching, tuning, adjustment
inferred = bool(c.get("inferred"))                       # no input trace: gamepad.jsonl is the camera's motion as a geometry model found it

# ---- frames, features, matches ---------------------------------------------------------------------------
shutil.rmtree(data, ignore_errors=True); (data / "images").mkdir(parents=True)
rate = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0",
                       str(build / "recording.mp4")], capture_output=True, text=True).stdout.strip().split("/")
video_fps = float(rate[0]) / float(rate[1] if len(rate) > 1 else 1); every = max(1, round(video_fps / args.fps))
begins = args.frames[0] if args.frames else 0
taken = subprocess.run(["ffmpeg", "-hide_banner", "-y", "-i", str(build / "recording.mp4"), "-vf",
                        (f"select=between(n\\,{begins}\\,{args.frames[1] - 1})*not(mod(n-{begins}\\,{every})),showinfo" if args.frames else f"select=not(mod(n\\,{every})),showinfo"),
                        "-fps_mode", "vfr", "-q:v", "2", str(data / "images" / "%05d.jpg")], capture_output=True, text=True, check=True).stderr
stamps = [float(v) for v in re.findall(r"pts_time:\s*([0-9.]+)", taken)]         # each kept frame's own time: a capture need not be evenly spaced
names = sorted(p.name for p in (data / "images").glob("*.jpg"))
shown = [json.loads(line)["logical_replay_tick"] / 30 for line in (build / "frame_timestamps.jsonl").read_text().splitlines()] \
    if (build / "frame_timestamps.jsonl").is_file() else None
times = {}
for k, name in enumerate(names):                         # the game moment each kept frame shows
    index = begins + k * every
    times[name] = shown[index] if shown and index < len(shown) else begins / video_fps + stamps[k] - stamps[0] if len(stamps) == len(names) else index / video_fps
width, height = (int(v) for v in subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of",
                                                 "csv=p=0", str(data / "images" / names[0])], capture_output=True, text=True).stdout.strip().split(","))
focal = (width / 2) / math.tan(math.radians(c["hfov_deg"]) / 2)
# Frames from places at least a third of an eye height or ten degrees apart: between them the place moves on
# the screen and only what is drawn onto the screen stays put.
first_path = np.array(probe.poses(build, max(times.values()) + 1, c)[1]); chosen = []
for name in names:
    x, _y, z, yaw, pitch = (float(np.interp(times[name], first_path[:, 0], first_path[:, k])) for k in (1, 2, 3, 4, 5))
    if all(math.hypot(x - a, z - b) > 0.33 * c["eye_m"] or abs(yaw - e) > 0.17 or abs(pitch - f) > 0.17 for a, b, e, f in (q[1:] for q in chosen)):
        chosen.append((name, x, z, yaw, pitch))
mask = np.full((height, width), 255, np.uint8)
if len(chosen) >= 8:
    pictures = [cv2.imread(str(data / "images" / q[0])) for q in chosen]
    grey = [cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY).astype(np.float32) for picture in pictures]
    edge = np.mean([np.hypot(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)) > 40 for g in grey], 0)
    fixed = cv2.morphologyEx((edge > 0.7).astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    fixed = cv2.dilate(fixed, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
    # A panel has edges only round its rim: whatever the fixed edges enclose is fixed too.
    _count, region = cv2.connectedComponents((1 - fixed).astype(np.uint8), connectivity=4)
    open_to_the_frame = np.unique(np.concatenate([region[0], region[-1], region[:, 0], region[:, -1]]))
    fixed[(fixed == 0) & ~np.isin(region, open_to_the_frame)] = 1
    if 0 < fixed.mean() < 0.6:
        mask[fixed > 0] = 0
        still = np.median(np.array(pictures[:: max(1, len(pictures) // 25)]), 0).astype(np.uint8)
        cv2.imwrite(str(build / "hud.png"), np.dstack([still, fixed * 255]))
    print(f"fixed on the screen in {len(chosen)} frames from different places: {fixed.mean():.1%} of the picture", flush=True)
cv2.imwrite(str(data / "mask.png"), mask)
pycolmap.set_random_seed(0)
reader = pycolmap.ImageReaderOptions(); reader.camera_model = "SIMPLE_PINHOLE"; reader.camera_params = f"{focal},{width / 2},{height / 2}"
reader.camera_mask_path = str(data / "mask.png")
extraction = pycolmap.FeatureExtractionOptions(); extraction.sift.upright = True
pycolmap.extract_features(data / "database.db", data / "images", camera_mode=pycolmap.CameraMode.SINGLE, reader_options=reader, extraction_options=extraction)


def camera_turn(yaw, pitch):
    """World-from-camera rotation, columns right, down, ahead."""
    cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    return np.array([[cy, 0, sy], [sy * sp, -cp, -cy * sp], [sy * cp, sp, -cy * cp]]).T


def path(numbers):
    """x, y, z, yaw, pitch of every frame as the inputs drive the camera with these numbers."""
    sim = np.array(probe.poses(build, max(times.values()) + 1, numbers)[1])
    return np.stack([np.interp([times[n] for n in names], sim[:, 0], sim[:, k]) for k in (1, 2, 3, 4, 5)], 1)


def pure_turn(a, b):
    """The turn that takes the first frame's rays onto the second's, and how far it leaves the points (pixels: the
    median, and the tenth furthest): within a pixel or two the camera only turned or stood; further, there is
    parallax and it travelled."""
    A, B = (np.column_stack([(p[:, 0] - width / 2) / focal, (p[:, 1] - height / 2) / focal, np.ones(len(p))]) for p in (a, b))
    A /= np.linalg.norm(A, axis=1, keepdims=True); B /= np.linalg.norm(B, axis=1, keepdims=True); keep = np.ones(len(A), bool)
    for _ in range(4):                                    # (half the points at a time: what does not fit a turn is not asked)
        U, _S, Vt = np.linalg.svd(B[keep].T @ A[keep]); R = U @ np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))]) @ Vt
        moved = A @ R.T; left = np.linalg.norm(moved[:, :2] / moved[:, 2:3] - B[:, :2] / B[:, 2:3], axis=1) * focal
        keep = left <= np.median(left)
    return R, float(np.median(left)), float(np.percentile(left, 90))


gaps = (1, max(2, round(0.3 * video_fps / every)))
pairing = pycolmap.SequentialPairingOptions(); pairing.overlap = 10
pycolmap.match_sequential(data / "database.db", pairing_options=pairing)
db = pycolmap.Database.open(data / "database.db"); ids = {image.name: image.image_id for image in db.read_all_images()}
spots = {}; matched = []
for i in range(len(names)):
    for j in (i + gaps[0], i + gaps[1]):
        if j < len(names):
            both = np.asarray(db.read_two_view_geometry(ids[names[i]], ids[names[j]]).inlier_matches)
            if len(both) >= 30:
                for k in (i, j):
                    if k not in spots:
                        spots[k] = np.asarray(db.read_keypoints(ids[names[k]]))[:, :2]
                matched.append((i, j, spots[i][both[:, 0]], spots[j][both[:, 1]]))
db.close()
# What is drawn on the screen only part of the time (a banner that comes up near the end) is not in the mask
# above, and its points, matched from frame to frame without moving, say the camera stood still; where the
# place itself shows little (open sea, a dark wall) they are all a pair has, and a key that turns the camera
# then reads as one that does not. Nothing in the place stays on its pixel while the camera turns (straight
# ahead of a walk it does): a screen cell whose points stay put in pairs where the camera turns, by the first
# measurement, and the picture as a whole moves, is the screen. Cells that touch are one thing drawn there;
# in each frame it is taken to be there unless the turns before and after both show it gone. Its points are
# then left out of the camera's evidence and of triangulation, and DATA/ignore/NAME.png (black: not the
# place) keeps its pixels out of training in those frames only.
cell, slack = max(8, width // 40), 0.2 * width / 640
rows_of = lambda p: (np.clip((p[:, 1] // cell).astype(int), 0, height // cell), np.clip((p[:, 0] // cell).astype(int), 0, width // cell))
facing = np.array([[np.interp(times[n], first_path[:, 0], first_path[:, k]) for k in (4, 5)] for n in names])        # yaw, pitch by the first measurement
turned = lambda i, j: math.hypot((facing[j, 0] - facing[i, 0]) * math.cos(facing[i, 1]), facing[j, 1] - facing[i, 1])
seen_in, still_in, telling = np.zeros((height // cell + 1, width // cell + 1)), np.zeros((height // cell + 1, width // cell + 1)), []
for i, j, a, b in matched:
    shift = np.linalg.norm(b - a, axis=1); whole, still = np.median(shift), shift < slack
    if third:
        # The character in the middle of the picture and what the view is locked onto are not drawn on the screen
        # but nearly so: they shift a little (they move, the camera sways) while the place sweeps past. So here a
        # point is still when it moves under a quarter of what the picture does (its upper quarter: the still ones
        # may be half of all), and whether the camera turned is asked of the pair (the look inputs may not say).
        whole = np.percentile(shift, 75); still = shift < max(slack, 0.25 * whole)
        swept = pure_turn(a[~still], b[~still])[0] if (~still).sum() >= 30 else np.eye(3)
        turns = math.acos(float(np.clip((np.trace(swept) - 1) / 2, -1, 1)))
    else:
        turns = turned(i, j)
    if whole > 5 * slack and turns * focal > 10 * slack:
        np.add.at(seen_in, rows_of(a), 1); np.add.at(still_in, rows_of(a), still)
        telling.append((i, j, rows_of(a[still])))
drawn = (seen_in >= 40) & (still_in > 0.6 * seen_in)
overlay = {}                                             # frame number: the cells that show something drawn in that frame
if drawn.any():
    things, which = cv2.connectedComponents(cv2.dilate(drawn.astype(np.uint8), np.ones((3, 3), np.uint8)))
    there = np.zeros((things, len(names)), int)          # per thing and frame: 1 its points were there, -1 a turn showed none
    for i, j, cells in telling:
        found = np.bincount(which[cells], minlength=things) >= 3
        for k in (i, j):
            there[:, k] = np.where(found, 1, np.where(there[:, k] == 0, -1, there[:, k]))
    for thing in range(1, things):
        told = np.nonzero(there[thing])[0]
        for k in range(len(names)):
            before, after = told[told <= k], told[told >= k]
            if (len(before) and there[thing, before[-1]] > 0) or (len(after) and there[thing, after[0]] > 0):
                overlay[k] = overlay.get(k, np.zeros(drawn.shape, bool)) | (which == thing)
    on_screen = lambda k, p: overlay[k][rows_of(p)] if k in overlay else np.zeros(len(p), bool)
    matched = [(i, j, a[keep], b[keep]) for i, j, a, b, keep in ((i, j, a, b, ~(on_screen(i, a) | on_screen(j, b))) for i, j, a, b in matched)
               if keep.sum() >= 30]
    (data / "ignore").mkdir()
    for k, cells in overlay.items():
        cv2.imwrite(str(data / "ignore" / (Path(names[k]).stem + ".png")), 255 - 255 * np.kron(cells, np.ones((cell, cell), np.uint8))[:height, :width])
    print(f"also drawn on the screen, part of the time: {things - 1} thing(s) over {drawn.sum()} cells of {cell} px whose matched points do not move "
          f"when the camera turns; kept out of the camera's evidence and of training in {len(overlay)} of {len(names)} frames", flush=True)


def pair_motion(a, b):
    """What two neighbouring frames' matched points say the camera did between them: (turn to the right, turn
    up, the way it travelled as a unit vector in the first camera's axes right, down, ahead, or None, and
    whether it stood). A pure turn that leaves the points within a pixel or two: it stood (or only turned).
    Further out there is parallax: it travelled, and the essential matrix gives the turn and the way (kept if
    its turn is near the fitted one: with little travel it is not to be trusted). Where one plane fills the
    pair (walking up to a blackboard, along a wall) the essential matrix is not to be trusted either (a turn
    and a step sideways look alike there: a room walk came out turned by 37 degrees in half a second); the
    plane's homography is taken apart instead, readings that put points behind the camera are dropped, and of
    the rest the one that rolls the camera least is taken (a player's camera does not roll)."""
    R, left, furthest = pure_turn(a, b); angles = lambda R: (-math.atan2(R[0, 2], R[2, 2]), math.asin(float(np.clip(R[1, 2], -1, 1))))
    if left <= width / 640:
        # (It stood only if hardly any point shows parallax: walking a pier towards far hills, most points are the
        # hills and stay put; the boards at the camera's feet do not.)
        return (*angles(R), None, furthest <= width / 640)
    K = np.array([[focal, 0, width / 2], [0, focal, height / 2], [0, 0, 1.0]]); a, b = a.astype(np.float64), b.astype(np.float64)
    rays = lambda p: np.column_stack([(p[:, 0] - width / 2) / focal, (p[:, 1] - height / 2) / focal, np.ones(len(p))])
    E, inliers = cv2.findEssentialMat(a, b, K, method=cv2.RANSAC, prob=0.999, threshold=1.0)
    plane, on_plane = cv2.findHomography(a, b, cv2.RANSAC, 1.0)
    found = None
    if E is not None and E.shape == (3, 3) and plane is not None and on_plane.sum() >= 0.85 * inliers.sum():
        _count, turns, shifts, normals = cv2.decomposeHomographyMat(plane, K)
        A, B = rays(a[on_plane[:, 0] > 0]), rays(b[on_plane[:, 0] > 0])
        ahead_of = [(R2, shift) for R2, shift, normal in zip(turns, shifts, normals)
                    if np.mean(A @ normal[:, 0] > 0) > 0.98 and np.mean(B @ (R2 @ normal[:, 0]) > 0) > 0.98]
        found = min(ahead_of, key=lambda g: abs(math.atan2(g[0][1, 0], g[0][1, 1]))) if ahead_of else None
    elif E is not None and E.shape == (3, 3):
        _count, R2, shift, _mask = cv2.recoverPose(E, a, b, K, mask=inliers.copy())
        found = (R2, shift) if max(abs(u - v) for u, v in zip(angles(R2), angles(R))) < math.radians(10) else None
    if found is None:
        return (*angles(R), None, False)
    way = -found[0].T @ found[1][:, 0]
    return (*angles(found[0]), way / (np.linalg.norm(way) + 1e-12), False)


# Where the keys say one thing and the picture another, the picture is right: a player walks into a wall and
# stands, slides along it, is carried. So every pair of neighbouring frames is read by itself first.
motion = {i: pair_motion(a, b) for i, j, a, b in matched if j == i + 1}
# A pair with too few matched points to be read (open water, a blank wall) still says one thing: where the two
# frames are the same picture, the camera stood and did not turn (half a grey level in 255 at 160 pixels wide;
# the encoding alone changes a still picture by a fifth to a half, walking by five to ten).
smaller = lambda name: cv2.resize(cv2.cvtColor(cv2.imread(str(data / "images" / name)), cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA).astype(np.float32)
shown_ = cv2.resize(mask, (160, 90)) > 0
for k in range(len(names) - 1):
    if k not in motion and float(np.abs(smaller(names[k + 1]) - smaller(names[k]))[shown_].mean()) < 0.5:
        motion[k] = (0.0, 0.0, None, True)

if inferred:
    # No input trace: the path so far is a geometry model's. It gets through what shows almost nothing (open water,
    # the sky) but is a few degrees out here and there, and where the view is one wall the adjustment below cannot
    # mend that (a turn and a step sideways look alike on a plane: a walk came out bent by 7 degrees). Matched
    # points of neighbouring frames give each small turn to a few hundredths of a degree where there are any, so
    # the turns are taken from them and only the rest from the model, whose travel (which way in the camera's own
    # frame, and how fast) is kept as it is.
    at = np.array([times[n] for n in names]); step = {i: found[:2] for i, found in motion.items()}
    was = [json.loads(line) for line in (build / "gamepad.jsonl").read_text().splitlines() if line.strip()]
    facing_, tilt = np.zeros(len(names)), np.zeros(len(names))
    doubted = 0
    for k in range(len(names) - 1):
        turn, up = (float(np.interp(at[k + 1], first_path[:, 0], first_path[:, col]) - np.interp(at[k], first_path[:, 0], first_path[:, col])) for col in (4, 5))
        # The model is out by a fraction of a degree from one frame to the next, the points by hundredths: where the
        # two differ by over two degrees the points were misread (a blank door, a plane read the wrong way round:
        # one such pair bent a room walk by 35 degrees), and the model's turn stands.
        if k in step and abs(step[k][0] - turn) <= math.radians(2) and abs(step[k][1] - up) <= math.radians(2):
            turn, up = step[k]
        elif k in step:
            doubted += 1; del step[k]
        facing_[k + 1], tilt[k + 1] = facing_[k] + turn, tilt[k] + up
    grid = np.arange(len(was) + 1) / 30
    turn_rate, pitch_rate, speed = probe.write_trace(build, np.interp(grid, at, facing_), np.interp(grid, at, tilt),
                                                     [-row["left_stick"][1] * c["walk_m_s"] for row in was], [row["left_stick"][0] * c["walk_m_s"] for row in was])
    c.update(turn_deg_s=round(math.degrees(turn_rate), 3), pitch_deg_s=round(math.degrees(pitch_rate), 3), walk_m_s=round(speed, 3))
    blind = [k for k in range(len(names) - 1) if k not in step]
    print(f"no input trace: turns from the matched points of neighbouring frames in {len(step)} of {len(names) - 1} pairs ({doubted} more over two degrees from the model's and not used)"
          + (f"; {len(blind)} between {at[blind[0]]:.1f} and {at[blind[-1] + 1]:.1f} s show too little and keep the model's" if blind else ""), flush=True)


def miss(Pi, Pj, a, b, f, eye, seen=None):
    """Pixels by which the points of one matched pair miss. A point of the first frame can lie, in the second,
    anywhere on a half-line: it starts where the point would be if infinitely far and runs the way nearer
    points are displaced. Only the direction of the camera's travel enters, not how far it went, so a first
    speed that is several times out does not spoil the comparison.

    ``seen`` is what the pair itself says of the travel (pair_motion). Where the points agree clearly better
    (a pixel at 1280 wide) with that than with the inputs' way (the player slid along a wall, was carried),
    the pair is measured against what it saw: otherwise a walk into a wall bends the lens and the timing."""
    Rj = camera_turn(Pj[3], Pj[4]); R = Rj.T @ camera_turn(Pi[3], Pi[4])
    ray = np.column_stack([(a[:, 0] - width / 2) / f, (a[:, 1] - height / 2) / f, np.ones(len(a))]) @ R.T
    x, y = ray[:, 0] / ray[:, 2], ray[:, 1] / ray[:, 2]
    far = np.column_stack([x * f + width / 2, y * f + height / 2])

    def left(shift):
        way = np.column_stack([shift[0] - x * shift[2], shift[1] - y * shift[2]])
        along = np.clip(((b - far) * way).sum(1) / ((way ** 2).sum(1) + 1e-12), 0, None)
        return float(np.median(np.linalg.norm(b - far - way * along[:, None], axis=1)))

    given = left(Rj.T @ (Pi[:3] - Pj[:3]))
    if seen is None or not (seen[3] or seen[2] is not None):
        return given
    other = left(np.zeros(3) if seen[3] else -R @ seen[2])
    return other if given > other + width / 1280 else given


def misses(numbers, among=None, by_picture=True):
    """Per matched pair, how far its points miss where the implied cameras allow them (``by_picture``: with the
    pair's own way of travel where that is not the inputs')."""
    P = path(numbers); f = (width / 2) / math.tan(math.radians(numbers["hfov_deg"]) / 2)
    return np.array([miss(P[i], P[j], a, b, f, numbers["eye_m"], motion.get(i) if by_picture and j == i + 1 else None) for i, j, a, b in among or thin])


def disagreement(numbers, among=None, by_picture=True):
    return float(misses(numbers, among, by_picture).mean())


LIMITS = {"stick_dead": (0.0, 0.3), "stick_power": (0.6, 3.0), "look_response_per_s": (3.0, 30.0),       # what a gamepad can be
          "orbit_m": (0.0, 20.0), "shoulder_m": (-3.0, 3.0)}                                             # and a third-person camera's arm
STEP = {"lead_frames": 0.5, "hfov_deg": 1.0, "stick_power": 0.1, "stick_dead": 0.02, "orbit_m": 0.1, "shoulder_m": 0.05}       # a change that matters (else 2%)


def seated(numbers):
    """A vehicle's camera looks down all the time and stands ``eye_m`` high: the pivot is where its arm puts it."""
    return {**numbers, "pivot_m": numbers["eye_m"] + numbers["orbit_m"] * math.sin(math.radians(numbers["drive"].get("pitch_deg") or 0.0))} if driven else numbers


def put(numbers, key, value):
    """``numbers`` with one of them changed. Smoothing at k per second holds the camera back by (1 - a) / a frames
    (a = k / 30), and the lead says the same thing: tried one at a time neither moves. So a new smoothing rate
    takes its delay out of the lead, and what is compared is how turning builds up, not when."""
    low, high = LIMITS.get(key, (-math.inf, math.inf)); out = {**numbers, key: min(high, max(low, value))}
    if key == "look_response_per_s":
        held_back = lambda rate: 30 / min(30.0, rate) - 1
        out["lead_frames"] = numbers["lead_frames"] + held_back(out[key]) - held_back(numbers[key])
    return seated(out)


def pick(key, trials):
    """The controller with ``key`` at the trial the matched points agree with best (on a tie the first: put what it has first)."""
    return min((put(c, key, value) for value in trials), key=lambda n: disagreement(n, None if key in ("lead_frames", "look_response_per_s") else spaced))


def refine(numbers, keys):
    """All of ``keys`` at once. Numbers that trade off against each other (a dead zone against a rate, the lens
    against the rates) form a valley that steps along one number at a time only creep along, and they stop
    short of its floor; Powell's method steps along the valley itself."""
    def at(x):
        out = dict(numbers)
        for key, value in zip(keys, x):
            out = put(out, key, numbers[key] + value * STEP.get(key, (0.1 if key == "look_response_per_s" else 0.02) * numbers[key]))
        return out
    return at(minimize(lambda x: disagreement(at(x)), np.zeros(len(keys)), method="Powell", options={"xtol": 0.02, "ftol": 1e-3, "maxfev": 1500}).x)


def tune(keys):
    for span in (0.1, 0.03, 0.01, 0.003):
        for key in keys:
            c.update(pick(key, [c[key] + 5 * span * k if key == "lead_frames" else c[key] + span * k if key in ("stick_dead", "shoulder_m") else c[key] * (1 + span * k)
                                for k in (0, -1, -0.5, 0.5, 1)]))
    c.update(refine(c, keys))


# Rates and the lens are read from frames a third of a second apart: a video whose frame rate is not the
# game's shows each frame up to half a step off its time stamp, which between neighbours is a fifth of the
# turn and between these a twentieth. Timing needs the neighbours.
clock.append(time.time())
# The search asks the same question some thousands of times, and nearly all of its time went into the points (a pair
# has five or six thousand; a camera stage took half an hour of it). The miss of a pair is a median, so the search
# looks at a spaced 2000 of them and what is printed is measured on all. (600 were tried: with a figure walking
# through the picture the lens then wandered by half a degree from run to run.)
thin = [(i, j, a[::max(1, len(a) // 2000)], b[::max(1, len(a) // 2000)]) for i, j, a, b in matched]
spaced = [pair for pair in thin if pair[1] - pair[0] > 1] or thin
points_of = {i: (a, b) for i, j, a, b in thin if j == i + 1}
first = dict(c)
swing = ["orbit_m"] if driven else ["orbit_m", "shoulder_m"] if third else []
timing = [] if driven else ["lead_frames"]               # (a vehicle answers its pedals too slowly for matched points to time them: the path does that below)


def keep_heading():
    (build / "heading.json").write_text(json.dumps({"t": [round(float(times[n]), 4) for n in names], "yaw": np.round(heading[:, 0], 5).tolist(),
                                                    "pitch": np.round(heading[:, 1], 5).tolist()}) + "\n")


if len(matched) >= 20:
    # A mouse. Its counts turn the camera at once, so many degrees a count on each axis (signed: a game may
    # invert one), and those are numbers of the controller like the turn rates. To start from: pair by pair,
    # the turn the matched points saw beyond what the keys explain, against the counts between the two
    # frames (a line through nothing: no counts, no turn), with the lead that leaves least over, since a mouse
    # says when the picture follows the inputs better than a held key does. An axis is the mouse's when its
    # counts explain half of that turning; one hardly used takes the other's sensitivity, not inverted.
    mouse_at, mouse_by = (np.zeros(0), np.zeros((0, 2))) if inferred or driven else probe.mouse(build)
    looks = [k for k in ("mouse_yaw_deg", "mouse_pitch_deg") if c.get(k)]
    if len(mouse_at) and not looks and len(motion) >= 10:
        told = np.array(sorted(motion)); P = path(c); beyond = np.array([motion[k][:2] for k in told]) - (P[told + 1, 3:5] - P[told, 3:5])
        total = np.concatenate([np.zeros((1, 2)), np.cumsum(mouse_by, 0)]); stamps_ = np.array([times[n] for n in names])

        def by_counts(lead):
            upto = total[np.searchsorted(mouse_at, stamps_ + lead / 30, side="right")]; counts = (upto[1:] - upto[:-1])[told]
            gain = (beyond * counts).sum(0) / np.maximum((counts ** 2).sum(0), 1e-9)
            return gain, ((beyond - gain * counts) ** 2).sum(0)

        leads = [c["lead_frames"] + k for k in np.arange(-5, 5.01, 0.5)] if "lead_frames" in c else np.arange(-60, 60.01, 1.0).tolist()
        lead = min(leads, key=lambda lead: float(by_counts(lead)[1].sum())); gain, left = by_counts(lead)
        its = (left < 0.5 * (beyond ** 2).sum(0)) & (np.abs(beyond).sum(0) > math.radians(20))
        if its.any():
            c["lead_frames"] = float(lead)
            c["mouse_yaw_deg"], c["mouse_pitch_deg"] = (math.degrees(float(gain[k] if its[k] else -gain[1 - k])) for k in (0, 1))
            looks = [k for k, measured in zip(("mouse_yaw_deg", "mouse_pitch_deg"), its) if measured]
            print(f"a mouse turns the camera: to start from, {c['mouse_yaw_deg']:.5f} degrees a count to the right and {c['mouse_pitch_deg']:.5f} a count down"
                  + ("" if its.all() else f" ({'pitch' if its[0] else 'yaw'}: hardly used, taken as the other axis, not inverted)")
                  + f", the picture {lead:+.1f} frames ahead of the inputs", flush=True)
    P = path({**c, "mouse_yaw_deg": 0.0, "mouse_pitch_deg": 0.0} if looks else c)
    rates = [] if driven else [*(k for k, col in (("turn_deg_s", 3), ("pitch_deg_s", 4)) if np.ptp(P[:, col]) >= 0.2), *looks]
    # Wide first: the first measurement can be a fifth out, and a recording's video and inputs can be out of
    # step by a second or more (a capture started late).
    for key in [*timing, *rates, *timing]:
        around = c.get("lead_frames", 0.0)
        trials = ([around + k for k in np.arange(-5, 5.01, 0.5)] if "lead_frames" in c else np.arange(-60, 60.01, 1.0).tolist()) \
            if key == "lead_frames" else [c[key] * k for k in (np.arange(0.5, 2.01, 0.05) if key in looks else np.arange(0.7, 1.41, 0.05))]       # (a mouse's start came out a quarter low)
        c.update(pick(key, trials))
    if third and not inferred:
        # Does the camera turn as the look inputs say? Pair by pair, the turn the matched points saw next to the
        # inputs'. Where the inputs leave half of it unexplained the view follows something else (it is locked
        # onto an enemy, or turned by a mouse the trace does not hold): the heading is then the pictures', each
        # pair's turn added up (a pair out of line with both its neighbours by over two degrees was misread and
        # takes their middle; a pair that shows too little turns as the pairs round it do).
        P = path(c); told = np.array(sorted(motion)); saw = np.array([motion[k][:2] for k in told]); said = P[told + 1, 3:5] - P[told, 3:5]
        # (A vehicle's heading always: what its wheel does to it is not known yet, and is measured below from the
        # cameras this gives.)
        if len(told) >= 10 and (driven or (np.abs(saw).sum() > math.radians(20) and np.abs(saw - said).sum() > 0.5 * np.abs(saw).sum())):
            between = np.median(np.stack([saw[:-2], saw[1:-1], saw[2:]]), 0); out = np.abs(saw[1:-1] - between).max(1) > math.radians(2)
            saw[1:-1][out] = between[out]
            steps = np.stack([np.interp(np.arange(len(names) - 1), told, saw[:, k]) for k in (0, 1)], 1)
            heading = np.concatenate([np.zeros((1, 2)), np.cumsum(steps, 0)])
            ways = np.array([found[2] for found in motion.values() if found[2] is not None and found[2][2] > 0.7]) if driven else []
            if len(ways) >= 10:
                # (and how far down it looks: a vehicle travels level, and the pairs saw which way it travelled in
                # the camera's own axes)
                heading[:, 1] += float(np.median(np.arctan2(ways[:, 1], ways[:, 2])))
                c = seated({**c, "drive": {**c["drive"], "pitch_deg": round(math.degrees(float(heading[0, 1])), 2)}})
            keep_heading()
            print(("a vehicle: " if driven else f"third person: the look inputs leave {np.abs(saw - said).sum() / max(np.abs(saw).sum(), 1e-9):.0%} of the turning the pictures show unexplained "
                   f"({math.degrees(np.abs(saw).sum()):.0f} degrees over {len(told)} pairs): ") + "the camera's heading is taken from the pictures (heading.json)", flush=True)
            c["heading_track"] = "heading.json"; rates = []
            if not driven:
                c.update(pick("lead_frames", [c["lead_frames"] + k for k in np.arange(-5, 5.01, 0.5)]))
        for key, wide in (("orbit_m", (0.5, 1, 1.5, 2, 3, 4, 6, 8)), ("shoulder_m", np.arange(-1, 1.01, 0.25)))[:len(swing)]:
            c.update(pick(key, [c[key], *(float(v) for v in wide)]))
    analog = (build / "gamepad.jsonl").is_file()
    if analog and not inferred:
        # A gamepad: how big the sticks' dead zone is, how their push maps to rate (a curve), how quickly
        # turning reaches its rate, and which way each axis counts are numbers of the controller too.
        c.setdefault("look_response_per_s", 30)
        for key, wide in (("stick_power", np.arange(0.6, 3.01, 0.2)), ("stick_dead", np.arange(0.0, 0.31, 0.05)),
                          ("look_response_per_s", (3, 4, 6, 8, 10, 14, 20, 30)), ("lead_frames", [c["lead_frames"] + k for k in np.arange(-4, 4.01, 0.5)])):
            c.update(pick(key, [c[key], *(float(v) for v in wide)]))        # what cannot be seen (a stick only ever pushed all the way) stays as it is
        # Which way each axis counts. The looking stick, by the matched points (the inputs' way of travel alone:
        # with the picture's, a stick the wrong way round does as well), where the pairs it changes are clear
        # of chance. The moving stick, straight from where the pairs of frames saw the camera go while it was
        # pushed: an axis hardly used moves the points' mean by a twentieth of a pixel either way (that once
        # turned a stick round and once failed to turn one back), but the camera went right or it went left.
        signs = list(c.get("stick_signs") or [1, 1, 1, 1])
        pushed = [json.loads(line) for line in (build / "gamepad.jsonl").read_text().splitlines() if line.strip()]
        when = np.array([row["time_ns"] / 1e9 for row in pushed]); push = np.array([row["left_stick"] for row in pushed], float)
        moments_ = np.array([times[n] for n in names]) + (c.get("lead_frames") or 0.0) / 30          # (the sticks' moment each frame shows)
        votes = [[], []]
        for k, (_turn, _up, way, _stood) in motion.items():
            if way is not None:
                during = (when >= moments_[k]) & (when < moments_[k + 1])
                for axis, went in ((0, way[0]), (1, -way[2])):          # (pushed right it goes right; pushed up, which reads negative, ahead)
                    if during.any() and abs(push[during, axis].mean()) > 0.3 and abs(went) > 0.3:
                        votes[axis].append(np.sign(push[during, axis].mean() * went))
        for axis in (0, 1):
            if len(votes[axis]) >= 5 and abs(np.mean(votes[axis])) > 0.4:
                signs[axis] = int(np.sign(np.mean(votes[axis])))
        c["stick_signs"] = signs
        for axis in (2, 3):
            flipped = [-g if n == axis else g for n, g in enumerate(c["stick_signs"])]
            gain = misses(c, by_picture=False) - misses({**c, "stick_signs": flipped}, by_picture=False)
            if gain.mean() > 4 * gain.std() / math.sqrt(len(gain)):
                c["stick_signs"] = flipped
        rates = [*rates, *(["stick_power", "stick_dead", "look_response_per_s"] if heading is None else ["stick_power", "stick_dead"])]
    rates = [*rates, *swing]                               # (the arm is tuned wherever the rates are)
    tune([*timing, "hfov_deg", *rates])
    # Which key does what. The first measurement names the keys it could tell and W, A, S, D and the arrows
    # are assumed for the rest; a game bound otherwise (or a mirrored video) then drives the cameras the
    # wrong way, and the first measurement itself sometimes names a key wrongly. Every key held for half a
    # second or more (but the sprint key) is tried in every part (forward, back, left, right, turning either
    # way, looking up or down) and as nothing, and keeps the part under which the matched points agree best;
    # again until it settles, since one key's part shows only once another's is right.
    held, down = {}, {}
    for line in (build / "input.jsonl").read_text().splitlines():
        e = json.loads(line) if line.strip() else {}
        if e.get("event") == "key_press":
            down.setdefault(e["code"], e["time_ns"])
        elif e.get("event") == "key_release" and e.get("code") in down:
            held[e["code"]] = held.get(e["code"], 0.0) + (e["time_ns"] - down.pop(e["code"])) / 1e9
    named = c.get("keys") or {}
    assumed = {"forward": "KeyW", "back": "KeyS", "left": "KeyA", "right": "KeyD", "turn_left": "ArrowLeft", "turn_right": "ArrowRight",
               "look_up": "ArrowUp", "look_down": "ArrowDown"}
    parts = dict(assumed)
    for r, k in named.items():                             # a key has one part: a measured one takes the key from the assumed one
        if r != "sprint":
            parts = {**{q: ("" if v == k else v) for q, v in parts.items()}, r: k}
    sprint = named.get("sprint", "ShiftLeft")
    seen_as = {k: r in looking for r, k in named.items() if r != "sprint"}          # per key the first measurement named: does it turn the camera
    for _pass in range(0 if analog else 3):               # (a gamepad's keys only repeat its sticks)
        before = dict(parts)
        for code in sorted(held, key=held.get, reverse=True):
            if held[code] < 0.5 or code == sprint:
                continue
            without = {r: ("" if k == code else k) for r, k in parts.items()}
            now = next((r for r, k in parts.items() if k == code), None)
            # A key the first measurement saw turning the camera stays a turning key, and one it saw moving it a
            # moving key: matched points cannot tell a turn from a step sideways (every point is free to be as near
            # as the step needs), and with the timing a little out the step wins. (And here the way of travel is
            # the inputs' alone: with the picture's, standing still would do for a walking key.)
            fits = lambda part: code not in seen_as or part is None or (part in looking) == seen_as[code]
            trial = {part: disagreement({**c, "keys": {**named, **without, **({part: code} if part else {})}}, by_picture=False)
                     for part in (None, *parts) if fits(part) or part == now}
            best = min(trial, key=trial.get)
            if trial[best] < trial[now] - 0.05 or sum(k == code for k in parts.values()) > 1:
                parts = {**without, **({best: code} if best else {})}
        if parts == before:
            break
    for r, k in assumed.items():                           # a part left without a key gets the assumed one back if that key is free
        if not parts[r] and k not in parts.values():
            parts[r] = k
    c["keys"] = {**named, **parts}
    if not analog:
        print("keys by the matched points: " + ", ".join(f"{r} = {k or 'none'}" for r, k in parts.items()), flush=True)
    # Whether the speed built up so far keeps its direction in the world or turns with the camera (kept as forward
    # and sideways speed): games do either, and walking through a turn tells them apart. Each is tuned as well as
    # it can be before they are compared: numbers tuned under the wrong one bend to hide the difference (so
    # the mean changes little). The other is taken when the pairs it helps are clear of chance: the mean gain
    # per pair above four of its standard errors (not three: a frame is in two pairs).
    if not inferred and not driven:                        # (an inferred trace already holds how the speed turned; a vehicle's goes where it heads)
        # (Always tuned before it is judged: with the numbers as they stand the other model can look clearly the
        # worse and still be the right one. Skipping it on that cost a walk 10% of its speed.)
        other = refine({**c, "velocity_turns": not c.get("velocity_turns", False)}, ["lead_frames", "hfov_deg", *rates])
        gain = misses(c) - misses(other)
        if gain.mean() > 4 * gain.std() / math.sqrt(len(gain)):
            c.update(other)
    # Each frame's own moment. A video is not always a frame per game step: converted to another frame rate,
    # or captured with a hiccup, a frame shows the game up to a step away from its time stamp (at 24 frames a
    # second for 30 steps, 1.3 degrees of a turn, and triangulation falls apart). Every frame is moved in
    # time to where its matched points agree best with its neighbours, then the numbers are tuned again.
    sim = np.array(probe.poses(build, max(times.values()) + 2, c)[1]); f = (width / 2) / math.tan(math.radians(c["hfov_deg"]) / 2)
    at = lambda t: np.array([np.interp(t, sim[:, 0], sim[:, k]) for k in (1, 2, 3, 4, 5)])
    with_frame = {}
    for pair in thin:
        with_frame.setdefault(pair[0], []).append(pair); with_frame.setdefault(pair[1], []).append(pair)
    stamped = np.array([times[n] for n in names]); moment = stamped.copy(); moved = 0
    for _sweep in range(8):
        changed = 0
        for k, pairs_of in sorted(with_frame.items()):
            def left(t):
                return np.mean([miss(at(t) if i == k else at(moment[i]), at(t) if j == k else at(moment[j]), a, b, f, c["eye_m"]) for i, j, a, b in pairs_of])
            now = left(moment[k]); tried = {shift: left(moment[k] + shift / 30) for shift in (-1.0, -0.5, -0.25, 0.25, 0.5, 1.0)}
            best = min(tried, key=tried.get)
            if tried[best] < now - 0.3:                    # only where it clearly helps: a still camera fits any moment
                moment[k] += best / 30; moved += 1; changed += 1
        if not changed:
            break
    if moved:
        before = disagreement(c, matched)
        times.update({n: float(t) for n, t in zip(names, moment)})
        if heading is not None:
            keep_heading()                                 # (a frame faces as it did, at its new moment)
        print(f"{moved} frame moments moved (by a mean of {np.abs(moment - stamped).mean() * 30:.2f} steps): "
              f"matched points miss by {before:.2f} -> {disagreement(c, matched):.2f} px", flush=True)
        tune([*timing, "hfov_deg", *rates])
    if len(looks) == 1:                                    # (the axis hardly used: the other's sensitivity as tuned, not inverted)
        c[next(k for k in ("mouse_yaw_deg", "mouse_pitch_deg") if k not in looks)] = -c[looks[0]]
    c = {k: round(v, 7 if k.startswith("mouse_") else 4) if isinstance(v, float) else v for k, v in c.items()}       # (a mouse's degrees a count are hundredths)
    if disagreement(c, matched) > 8:
        print(f"WARNING: matched points still miss the implied cameras by {disagreement(c, matched):.1f} px (a few is healthy). The video and the inputs "
              "are not in step in a way this could not resolve (a frame rate that is not the game's, without frame_timestamps.jsonl?): "
              "expect a poor reconstruction.", flush=True)
    print(f"controller tuned to the matched points: they miss by {disagreement(first, matched):.2f} -> {disagreement(c, matched):.2f} px; field of view "
          f"{first['hfov_deg']} -> {c['hfov_deg']} deg, picture leads the keys by {c['lead_frames']} frames, turn {first['turn_deg_s']} -> "
          f"{c['turn_deg_s']} deg/s, pitch {first['pitch_deg_s']} -> {c['pitch_deg_s']}"
          + (f"; sticks: dead zone {c['stick_dead']}, curve exponent {c['stick_power']}, turning builds up at {c['look_response_per_s']} /s" if analog else "")
          + ("; speed turns with the camera" if c.get("velocity_turns") else "")
          + (f"; mouse {c['mouse_yaw_deg']} deg a count to the right, {c['mouse_pitch_deg']} a count down" if looks else "")
          + (f"; third person, the camera {c['orbit_m']} m behind and {c['shoulder_m']} m right of its pivot" if third else ""), flush=True)


def similarity(a, b):
    """Scale, rotation and shift taking points ``a`` onto ``b`` (Umeyama)."""
    ma, mb = a.mean(0), b.mean(0); A, B = a - ma, b - mb
    U, S, Vt = np.linalg.svd(B.T @ A / len(a)); E = np.diag([1.0, 1.0, np.sign(np.linalg.det(U @ Vt))])
    R = U @ E @ Vt; scale = float((S * np.diag(E)).sum() / (A ** 2).sum() * len(a))
    return scale, R, mb - scale * R @ ma


# Which keys are down at each frame, and for how long the same movement has been going on (speeds are read
# only where it has had time to build up).
role = {"forward": "KeyW", "back": "KeyS", "left": "KeyA", "right": "KeyD", "sprint": "ShiftLeft", **(c.get("keys") or {})}
events = sorted((json.loads(line) for line in (build / "input.jsonl").read_text().splitlines() if line.strip()), key=lambda e: e["time_ns"])


def movement(at):
    """Per time in ``at``: 0 standing, 1 walking at full rate, 2 sprinting, or -1 within 0.4 s of a change
    (or, on a gamepad, with the stick only part of the way)."""
    pad = build / "gamepad.jsonl"
    sticks = [json.loads(line) for line in pad.read_text().splitlines() if line.strip()] if pad.is_file() else []
    out, down, k, row, push, since, was = [], set(), 0, 0, 0.0, -1e9, 0
    for moment in np.arange(0, max(at) + 0.02, 1 / 60):
        while k < len(events) and events[k]["time_ns"] / 1e9 <= moment:
            e = events[k]; k += 1
            if "code" in e:
                (down.add if e["event"] == "key_press" else down.discard)(e["code"])
        while row < len(sticks) and sticks[row]["time_ns"] / 1e9 <= moment:
            push = math.hypot(*sticks[row]["left_stick"]); row += 1
        moving = any(role[r] in down for r in ("forward", "back", "left", "right"))
        now = 0 if not moving else 2 if role["sprint"] in down and role["forward"] in down else 1
        if (role["forward"] in down or role["back"] in down) and (role["left"] in down or role["right"] in down):
            now = 3                                       # two at right angles: faster than either, no speed to read
        if sticks:
            now = 0 if push < 0.05 else 1 if push > 0.95 else 3          # 3: part of the way, no speed to read
        if now != was:
            since, was = moment, now
        out.append(now if now != 3 and moment - since >= 0.4 else -1)
    return np.array(out)[np.clip(np.round(np.array(at) * 60).astype(int), 0, len(out) - 1)]


def retrace(numbers):
    """A recording without inputs: its trace again, from the adjusted cameras. The sticks of each thirtieth of
    a second are what takes the camera from where the pictures put it at the start of it to where they put it
    at the end: turn and pitch over the fastest there is, travel (forward and sideways, in metres now that
    the floor has set the size) over the fastest. Replayed, the trace then follows the adjusted cameras."""
    sim, _misfit, _off, (scale, R, shift) = fit(numbers)
    place, way = (scale * (R @ centres.T)).T + shift, ahead @ R.T
    turn = np.arctan2(way[:, 0], -way[:, 2]); turn = sim[:, 3] + (turn - sim[:, 3] + np.pi) % (2 * np.pi) - np.pi       # the same turn of the circle as the path so far
    # What the pictures changed in the path given: taken only from cameras that saw enough points to be placed by
    # them (over open water the adjustment leaves a camera anywhere), and one camera thrown out of line between its
    # neighbours is put back (the middle of three). The others follow the path given, moved as their neighbours were.
    placed = np.bincount(seen[:, 0], minlength=len(poses)) >= 30
    placed = placed if placed.sum() >= 3 else np.ones(len(poses), bool)
    mended = []
    for found, given in ((place[:, 0], sim[:, 0]), (place[:, 2], sim[:, 2]), (turn, sim[:, 3]), (np.arcsin(np.clip(way[:, 1], -1, 1)), sim[:, 4])):
        change = (found - given)[placed]; change[1:-1] = np.median(np.stack([change[:-2], change[1:-1], change[2:]]), 0)
        mended.append(given + np.interp(t, t[placed], change))
    grid = np.arange(int(float(t.max()) * 30) + 2) / 30
    x, z, facing_, tilt = (np.interp(grid, t, v) - np.interp(0.0, t, v) for v in mended)
    # (the trace starts facing along -z: where the adjusted first camera faces elsewhere, the whole path is turned with it,
    # or the camera would walk one way and look another)
    first_turn = float(np.interp(0.0, t, mended[2])); x, z = x * math.cos(first_turn) + z * math.sin(first_turn), z * math.cos(first_turn) - x * math.sin(first_turn)
    vx, vz = np.diff(x) * 30, np.diff(z) * 30
    turn_rate, pitch_rate, speed = probe.write_trace(build, facing_, tilt, vx * np.sin(facing_[1:]) - vz * np.cos(facing_[1:]), vx * np.cos(facing_[1:]) + vz * np.sin(facing_[1:]))
    return {**{k: v for k, v in numbers.items() if k != "sprint_m_s"}, "turn_deg_s": round(math.degrees(turn_rate), 3), "pitch_deg_s": round(math.degrees(pitch_rate), 3),
            "walk_m_s": round(speed, 3), "response_per_s": 30, "look_response_per_s": 30, "lead_frames": -1.0, "walk_from": {}}


clock.append(time.time())
work = data / "work"; work.mkdir()
cache = None                                             # the matches, read once
carried = None                                           # times and places of the last round's adjusted cameras, in the game's frame
matched_far = False
for attempt in range(3):
    focal = (width / 2) / math.tan(math.radians(c["hfov_deg"]) / 2)
    rows = np.array(probe.poses(build, max(times.values()) + 1, c)[1])

    # Where the cameras start: on the path the inputs imply, except where a pair of neighbouring frames saw the
    # camera stand or go another way (the inputs walk on through a wall there); from the second round on, where the last adjustment left them (what keeps a
    # player from where the inputs say, a wall slid along, a ledge, is in those and not in the inputs).
    moments = np.array([times[n] for n in names]); begun = np.stack([np.interp(moments, rows[:, 0], rows[:, k]) for k in (1, 3)], 1)
    travel = np.diff(begun, axis=0); posed = np.stack([np.interp(moments, rows[:, 0], rows[:, k]) for k in (1, 2, 3, 4, 5)], 1)
    # A pair that stood although the inputs travel, or whose points agree clearly better with its own way of travel
    # than with the inputs', says the player was held: taken at its word only with its neighbours (three pairs
    # running: a wall is met for a moment at least, one pair alone is a misreading). An inferred trace is already
    # what the pictures say.
    says = {k for k, (_turn, _up, way, stood) in ({} if inferred else motion).items() if np.linalg.norm(travel[k]) > 1e-6 and (stood or (
        way is not None and k in points_of
        and miss(posed[k], posed[k + 1], *points_of[k], focal, c["eye_m"]) > miss(posed[k], posed[k + 1], *points_of[k], focal, c["eye_m"], motion[k])))}
    for k in sorted(says):
        if not any({k + d, k + d + 1, k + d + 2} <= says for d in (-2, -1, 0)):
            continue
        way, stood = motion[k][2], motion[k][3]
        if stood:
            travel[k] = 0
        else:                                             # along a wall: it takes the part of the speed that runs into it and leaves the part along it
            went = camera_turn(posed[k, 3], posed[k, 4]) @ way
            went = went[[0, 2]] / (np.linalg.norm(went[[0, 2]]) + 1e-12); keen = travel[k] / np.linalg.norm(travel[k])
            travel[k] = np.linalg.norm(travel[k]) * max(0.0, keen @ went) * went
    begun = np.concatenate([begun[:1], begun[:1] + np.cumsum(travel, 0)])
    if carried is not None:
        begun = np.stack([np.interp(moments, carried[0], carried[k]) for k in (1, 2)], 1)

    def given(t):
        """Camera centre and world-from-camera rotation (columns right, down, ahead) the cameras start from at time t."""
        _x, y, _z, yaw, pitch = (float(np.interp(t, rows[:, 0], rows[:, k])) for k in (1, 2, 3, 4, 5))
        return np.array([float(np.interp(t, moments, begun[:, 0])), y, float(np.interp(t, moments, begun[:, 1]))]), camera_turn(yaw, pitch)

    if not matched_far:
        # Frames far apart in time that look at the same things are matched too: without them each stretch of
        # the walk settles on its own and the place comes out bent between them. The given poses say which
        # those are: near each other and facing alike.
        P = np.array([given(times[n])[0] for n in names]); A = np.array([given(times[n])[1][:, 2] for n in names])
        apart = np.linalg.norm(P[:, None] - P[None], axis=2) / (6 * c["eye_m"]) + np.degrees(np.arccos(np.clip(A @ A.T, -1, 1))) / 50
        pairs = {(min(i, j), max(i, j)) for i in range(len(names)) for j in np.argsort(apart[i])[1:41] if apart[i, j] < 1.5}
        (work / "pairs.txt").write_text("".join(f"{names[i]} {names[j]}\n" for i, j in sorted(pairs)))
        pairing = pycolmap.ImportedPairingOptions(); pairing.match_list_path = str(work / "pairs.txt")
        pycolmap.match_image_pairs(data / "database.db", pairing_options=pairing)
        matched_far = True
        if overlay:                                       # what is drawn on the screen is no point of the place
            db = pycolmap.Database.open(data / "database.db"); number = {ids[name]: k for k, name in enumerate(names)}
            spot = {image_id: np.asarray(db.read_keypoints(image_id))[:, :2] for image_id, k in number.items() if k in overlay}
            for pair, geometry in zip(*db.read_two_view_geometries()):
                one, two = divmod(pair, 2147483647)
                if one in spot or two in spot:
                    both = np.asarray(geometry.inlier_matches); keep = np.ones(len(both), bool)
                    for column, image_id in ((0, one), (1, two)):
                        if image_id in spot:
                            keep &= ~overlay[number[image_id]][rows_of(spot[image_id][both[:, column]])]
                    if not keep.all():
                        geometry.inlier_matches = both[keep]; db.update_two_view_geometry(one, two, geometry)
            db.close()

    if cache is None:
        cache = pycolmap.DatabaseCache.create(pycolmap.Database.open(data / "database.db"), pycolmap.DatabaseCacheOptions())

    # ---- a model with every camera where the inputs put it, then triangulation and adjustment --------------
    start = work / f"given-{attempt}"; start.mkdir()
    (start / "cameras.txt").write_text(f"1 SIMPLE_PINHOLE {width} {height} {focal} {width / 2} {height / 2}\n")
    lines = []
    for name in names:
        centre, turn = given(times[name]); R = turn.T; q = pycolmap.Rotation3d(R).quat; shift = -R @ centre      # quat is x, y, z, w
        lines.append(f"{ids[name]} {q[3]} {q[0]} {q[1]} {q[2]} {shift[0]} {shift[1]} {shift[2]} 1 {name}\n\n")
    (start / "images.txt").write_text("".join(lines)); (start / "points3D.txt").write_text("")
    wanted = {ids[name]: given(times[name])[0] for name in names}

    def solve(free_focal):
        rec = pycolmap.Reconstruction(start)
        options = pycolmap.IncrementalPipelineOptions(); options.ba_refine_principal_point = False; options.ba_refine_focal_length = False
        def triangulate(r, _clear):
            # (Not pycolmap.triangulate_points: each call of it reads the matches again, refines the points by itself
            # and looks every colour up in the frames; that was two thirds of this stage's time. The matches are
            # read once, the points are refined by the adjustment below, the colours are looked up at the end.)
            mapper = pycolmap.IncrementalMapper(cache); mapper.begin_reconstruction(r)
            for image_id in r.reg_image_ids():
                mapper.triangulate_image(options.get_triangulation(), image_id)
            mapper.complete_and_merge_tracks(options.get_triangulation()); mapper.end_reconstruction(False)
            return r

        rec = triangulate(rec, True)
        ba = pycolmap.BundleAdjustmentOptions(); ba.refine_focal_length = False; ba.refine_principal_point = False; ba.refine_extra_params = False
        ba.refine_rig_from_world = True
        # A handful of points triangulated from almost parallel rays sit near infinity. With a plain squared
        # loss they own the whole cost and the solver takes no step at all: they are dropped first and the
        # loss is robust.
        ba.ceres.loss_function_type = pycolmap.LossFunctionType.CAUCHY
        ba.ceres.solver_options.function_tolerance = 1e-6      # (the default, 0, runs on for dozens of steps that change nothing)
        for step in range(4):
            ba.constant_rig_from_world_rotation = step == 0      # first only where the cameras stand
            ba.refine_focal_length = free_focal and step > 0
            pycolmap.ObservationManager(rec).filter_all_points3D(4.0, 1.5)
            pycolmap.bundle_adjustment(rec, ba)
            rec = triangulate(rec, False)
        pycolmap.ObservationManager(rec).filter_all_points3D(4.0, 1.5)
        return rec

    rec = solve(True)
    # (Third person: there the tuning above holds the lens loosely. A turn swings the camera sideways, the way the
    # points shift in a turn anyway, so lens, turn rate and arm make up for one another: a duel's lens was tuned
    # to 75.8 degrees for 79.5. The adjustment sees the place in depth from every side of that swing, and its
    # lens is taken unless it is far out.)
    lens_found = float(next(iter(rec.cameras.values())).params[0])
    if abs(lens_found / focal - 1) > (0.15 if third else 0.05):      # the pictures do not pin the lens down: keep the measured one
        rec = solve(False)
    # Nothing in the pictures says how big the whole is or where it lies, and the adjustment is free to change
    # both: a duel came back a thousand times its size (cameras kilometres apart, at the right height; the
    # controller's numbers, which are measured after laying one path over the other, were right, and the cameras
    # and points written out were not). So what comes back is laid over the cameras it started from, on those
    # that stayed near them, before anything is read off it.
    ends = [(image_id, image.cam_from_world() if callable(image.cam_from_world) else image.cam_from_world) for image_id, image in rec.images.items()]
    came, went_ = np.array([-pose.rotation.matrix().T @ np.asarray(pose.translation) for _id, pose in ends]), np.array([wanted[image_id] for image_id, _pose in ends])
    back = similarity(came, went_); apart = np.linalg.norm((back[0] * (back[1] @ came.T)).T + back[2] - went_, axis=1)
    back = similarity(came[apart <= 3 * np.median(apart) + 1e-6], went_[apart <= 3 * np.median(apart) + 1e-6])
    rec.transform(pycolmap.Sim3d(back[0], pycolmap.Rotation3d(back[1]), back[2]))
    rec.extract_colors_for_all_images(str(data / "images"))
    camera = next(iter(rec.cameras.values()))
    poses, moved = [], []
    for image_id, image in rec.images.items():
        pose = image.cam_from_world() if callable(image.cam_from_world) else image.cam_from_world
        R = pose.rotation.matrix(); centre = -R.T @ np.asarray(pose.translation)
        moved.append(np.linalg.norm(centre - wanted[image_id]))
        poses.append({"name": image.name, "t": times[image.name], "centre": centre.tolist(), "rotation": R.T.tolist()})
    poses.sort(key=lambda p: p["t"])
    # A camera the adjustment threw far from both its neighbours in time saw too little to be placed: leave it out.
    centres = np.array([p["centre"] for p in poses]); jump = np.linalg.norm(centres[1:-1] - (centres[:-2] + centres[2:]) / 2, axis=1)
    lost = {poses[k + 1]["name"] for k in np.nonzero(jump > max(0.3 * c["eye_m"], 8 * np.median(jump)))[0]}
    poses = [p for p in poses if p["name"] not in lost]
    point_ids = sorted(rec.points3D.keys()); row = {pid: n for n, pid in enumerate(point_ids)}
    order = {p["name"]: n for n, p in enumerate(poses)}; name_of = {image_id: image.name for image_id, image in rec.images.items()}
    seen = np.array([(order[name_of[e.image_id]], row[pid]) for pid in point_ids for e in rec.points3D[pid].track.elements
                     if name_of[e.image_id] in order], np.int32)
    xyz = np.array([rec.points3D[pid].xyz for pid in point_ids], np.float32)
    print(f"{len(poses)} cameras ({len(lost)} left out), {len(xyz)} points, reprojection error {rec.compute_mean_reprojection_error():.2f} px; "
          f"adjustment moved the cameras from the given path by mean {np.mean(moved):.3f} m (median {np.median(moved):.3f}), the whole coming back {1 / back[0]:.3f} times its size", flush=True)

    # A camera that saw too few points was not placed by the pictures: it stands where it started, and where the
    # player was held back that is beyond the wall. It is moved as its placed neighbours were.
    t = np.array([p["t"] for p in poses]); centres = np.array([p["centre"] for p in poses])
    placed = np.bincount(seen[:, 0], minlength=len(poses)) >= 30
    if 3 <= placed.sum() < len(poses):
        begun_at = np.array([given(p["t"])[0] for p in poses])
        for k in np.flatnonzero(~placed):
            poses[k]["centre"] = (begun_at[k] + np.array([np.interp(t[k], t[placed], (centres - begun_at)[placed, axis]) for axis in range(3)])).tolist()

    # ---- the controller again, from the adjusted cameras ---------------------------------------------------
    t = np.array([p["t"] for p in poses]); centres = np.array([p["centre"] for p in poses])
    ahead = np.array([np.array(p["rotation"])[:, 2] for p in poses])
    yaw, pitch = np.unwrap(np.arctan2(ahead[:, 0], -ahead[:, 2])), np.arcsin(np.clip(ahead[:, 1], -1, 1))

    # The adjusted cameras in the game's frame: laid over the places they started from, on the cameras that stayed
    # near them (where a wall kept the player back the two part company, and the rest must not be dragged along).
    started = np.array([given(p["t"])[0] for p in poses]); laid = similarity(centres, started)
    apart = np.linalg.norm((laid[0] * (laid[1] @ centres.T)).T + laid[2] - started, axis=1)
    laid = similarity(centres[apart <= 3 * np.median(apart) + 1e-6], started[apart <= 3 * np.median(apart) + 1e-6])

    held_back = []

    def fit(numbers):
        """The simulated camera at the adjusted ones' times, how far apart they are in place (eye heights), and
        the similarity that lays the adjusted cameras in the game's frame: over the simulated ones, or, where the
        player was held back by something (the two paths then part for good), over the places they started from."""
        sim = np.array(probe.poses(build, float(t.max()) + 1, numbers)[1])
        sim = np.stack([np.interp(t, sim[:, 0], sim[:, k]) for k in (1, 2, 3, 4, 5)], 1)
        scale, R, shift = laid if held_back else similarity(centres, sim[:, :3])
        off = (scale * (R @ centres.T)).T + shift - sim[:, :3]
        return sim, float(np.median(np.linalg.norm(off, axis=1))) / c["eye_m"], off, (scale, R, shift)

    new = {**c, "hfov_deg": round(2 * math.degrees(math.atan(width / 2 / float(camera.params[0]))), 3)}
    # A sprint next to a walk: how fast the adjusted cameras travel in each, where the movement had time to build up.
    # Being stopped by something can only make a player slower than the keys say, never faster: the speed of a walk
    # is that of the stretches where the camera gets on (those within three tenths of its faster tenth), and a
    # stretch where a walking key is down and the camera makes under half of it is one where it was held back.
    # (Speeds over two fifths of a second, not between one frame and the next: a video at another rate than the game's
    # shows two game steps between some frames and three between others, and most single steps then read 17% slow.)
    walked = centres
    if third and heading is None and not driven:
        # And the rates of turning, from how far the adjusted cameras turned next to the simulated one (the same
        # loose hold: the duel's turn was tuned 6% fast).
        told = np.array(probe.poses(build, float(t.max()) + 1, new)[1]); sure = placed if placed.sum() >= 10 else np.ones(len(t), bool)
        for rate_keys, col, faced in ((("turn_deg_s", "mouse_yaw_deg"), 4, yaw), (("pitch_deg_s", "mouse_pitch_deg"), 5, pitch)):
            said = np.interp(t, told[:, 0], told[:, col])
            gain = float(np.polyfit(said[sure], faced[sure], 1)[0]) if np.ptp(said[sure]) >= 0.2 else 1.0
            for key in rate_keys:
                if new.get(key) and 0.7 < gain < 1.4:
                    new[key] = round(new[key] * gain, 7 if key.startswith("mouse_") else 4)
    if third and not driven:
        # The arm. The inputs give where the character went and which way the camera faced; an adjusted camera
        # stands off the character by the arm, so as the view turns it swings round: between two cameras a second
        # apart, what the camera travelled beyond the character is the arm times how far its axes turned. Only
        # stretches that turn are asked, and of those the half that fit best (half at a time): where the character
        # was held back by something the inputs' path is not the character's, and read as a whole that came out
        # as an arm of a metre and more on a first-person walk into a wall. Too little turning shows no arm, and
        # the tuned one stays.
        bare = np.array(probe.poses(build, float(t.max()) + 1, {**new, "orbit_m": 0.0, "shoulder_m": 0.0})[1])
        bare = np.stack([np.interp(t, bare[:, 0], bare[:, k]) for k in (1, 2, 3, 4, 5)], 1); cy, sy, cp, sp = np.cos(bare[:, 3]), np.sin(bare[:, 3]), np.cos(bare[:, 4]), np.sin(bare[:, 4])
        right_, back_ = np.stack([cy, 0 * cy, sy], 1), np.stack([-sy * cp, -sp, cy * cp], 1)
        sure = np.flatnonzero(placed if placed.sum() >= 10 else np.ones(len(t), bool)); apart_ = max(1, int(round(1.0 / float(np.median(np.diff(t))))))
        one, two = sure[:-apart_], sure[apart_:]; turning = np.linalg.norm(back_[two] - back_[one], axis=1) > 0.1; one, two = one[turning], two[turning]
        if len(one) >= 10:
            there_ = laid[0] * (laid[1] @ centres.T).T
            beyond = (there_[two] - there_[one]) - (bare[two, :3] - bare[one, :3]); swung = right_[two] - right_[one], back_[two] - back_[one]
            keep = np.ones(len(one), bool)
            for _ in range(4):
                arm = np.linalg.lstsq(np.stack([swung[0][keep].ravel(), swung[1][keep].ravel()], 1), beyond[keep].ravel(), rcond=None)[0]
                left = np.linalg.norm(beyond - arm[0] * swung[0] - arm[1] * swung[1], axis=1); keep = left <= np.median(left)
            new["shoulder_m"] = round(float(min(max(arm[0], LIMITS["shoulder_m"][0]), LIMITS["shoulder_m"][1])), 3)
            new["orbit_m"] = round(float(min(max(arm[1], LIMITS["orbit_m"][0]), LIMITS["orbit_m"][1])), 3)
        # (and speeds are the character's: each adjusted camera less its own arm)
        axes = np.array([p["rotation"] for p in poses]); walked = centres - (new["shoulder_m"] * axes[:, :, 0] - new["orbit_m"] * axes[:, :, 2]) / laid[0]
    if driven:
        # A vehicle, from the adjusted cameras: they are its path. What is compared is what no drift adds up in:
        # between two cameras half a second apart, how far the second stands ahead and to the right of the first
        # by the first's own heading, and how far it turned. First the pedals, with the camera facing as the
        # pictures say (how far ahead: top speed and reverse, how quickly each builds up, braking, rolling out);
        # then the wheel with the vehicle heading by itself (the turn: the circle at full lock and how quickly the
        # wheel follows its keys; to the right: the arm swings out as the camera turns and the vehicle runs out
        # from under a camera that follows late, so the arm's length and the following; and the keys' timing).
        # A fastest turn is kept only where the path is clearly better with one. What the recording never did (it
        # never reversed, never braked) leaves the path as it is whatever the number, which then stays as it was.
        way = ahead @ laid[1].T; there_ = laid[0] * (laid[1] @ centres.T).T + laid[2]
        saw_at = np.column_stack([there_, np.unwrap(np.arctan2(way[:, 0], -way[:, 2])), np.arcsin(np.clip(way[:, 1], -1, 1))])
        sure = np.flatnonzero(placed if placed.sum() >= 10 else np.ones(len(t), bool)); apart_ = max(1, int(round(0.5 / float(np.median(np.diff(t))))))
        one, two = sure[:-apart_], sure[apart_:]

        def went(P):
            d = P[two][:, [0, 2]] - P[one][:, [0, 2]]; cy, sy = np.cos(P[one, 3]), np.sin(P[one, 3])
            return np.stack([d[:, 0] * cy + d[:, 1] * sy, d[:, 0] * sy - d[:, 1] * cy, P[two, 3] - P[one, 3]], 1)

        def drives(numbers, tracked):
            sim = np.array(probe.poses(build, float(t.max()) + 1, numbers if tracked else {k: v for k, v in numbers.items() if k != "heading_track"})[1])
            return went(np.stack([np.interp(t, sim[:, 0], sim[:, k]) for k in (1, 2, 3, 4, 5)], 1))

        def with_(numbers, keys, x):
            out = {**numbers, "drive": dict(numbers["drive"])}
            for key, value in zip(keys, x):
                if key == "lead_frames":
                    out[key] = numbers[key] + 3 * value
                elif key == "orbit_m":
                    out[key] = min(LIMITS[key][1], numbers[key] * math.exp(value))
                else:
                    out["drive"][key] = min(30.0 if key.endswith("_per_s") else math.inf, numbers["drive"][key] * math.exp(value))
            return seated(out)

        def settle(numbers, keys, tracked, cost):
            """``numbers`` with ``keys`` where the path they drive is nearest the adjusted cameras', and how near; a key
            that changes nothing either way stays as it was."""
            asked = lambda x: cost(drives(with_(numbers, keys, x), tracked))
            found = minimize(asked, np.zeros(len(keys)), method="Nelder-Mead", options={
                "xatol": 0.005, "fatol": 1e-6, "maxfev": 150 * len(keys), "initial_simplex": np.vstack([np.zeros(len(keys)), 0.3 * np.eye(len(keys))])})
            x = found.x.copy()
            for k in range(len(keys)):
                if max(asked(np.where(np.arange(len(keys)) == k, x[k] + shift, x)) for shift in (-0.4, 0.4)) < found.fun * 1.01 + 1e-9:
                    x[k] = 0.0
            return with_(numbers, keys, x), float(asked(x))

        saw_ = went(saw_at); over = t[two] - t[one]; pace = saw_[:, 1] / over; reach = 5 * c["eye_m"]
        top = max(float(np.percentile(pace, 95)), 0.05 * c["eye_m"])
        new = seated({**new, "drive": {**new["drive"], "top_m_s": top, "reverse_m_s": max(-float(np.percentile(pace, 2)), 0.3 * top),
                                       "pitch_deg": round(math.degrees(float(np.median(saw_at[sure, 4]))), 2)}})
        new, ahead_off = settle(new, ["top_m_s", "accel_per_s", "coast_per_s", "reverse_m_s", "brake_per_s"], True, lambda d: float(np.abs(d[:, 1] - saw_[:, 1]).mean()))
        by_wheel = lambda d: float((np.abs(d[:, :2] - saw_[:, :2]).sum(1) + reach * np.abs(d[:, 2] - saw_[:, 2])).mean())
        hard = np.abs(saw_[:, 2]) >= 0.5 * np.percentile(np.abs(saw_[:, 2]), 90)
        if np.abs(saw_[:, 2]).sum() > math.radians(20) and hard.sum() >= 5:
            new["drive"]["turn_radius_m"] = float(np.clip(np.median(np.abs(saw_[hard, 1]) / np.abs(saw_[hard, 2])), 0.2 * c["eye_m"], 100 * c["eye_m"]))
            if float((drives(new, False)[:, 2] * saw_[:, 2]).sum()) < 0:      # the wheel's keys the other way round
                other = {"turn_left": "turn_right", "turn_right": "turn_left", "left": "right", "right": "left"}
                new["keys"] = {other.get(r, r): k for r, k in (new.get("keys") or {}).items()}
            turning = ["turn_radius_m", "steer_per_s", "follow_per_s", "orbit_m", "lead_frames"]
            free_, off_free = settle({**new, "drive": {k: v for k, v in new["drive"].items() if k != "turn_deg_s"}}, turning, False, by_wheel)
            fastest = math.degrees(float(np.percentile(np.abs(saw_[:, 2]) / over, 95)))
            capped, off_capped = settle({**free_, "drive": {**free_["drive"], "turn_deg_s": fastest}}, [*turning, "turn_deg_s"], False, by_wheel)
            new, wheel_off = (capped, off_capped) if off_capped < 0.97 * off_free else (free_, off_free)
        else:
            wheel_off = by_wheel(drives(new, False))
        new["drive"] = {k: round(float(v), 4) for k, v in new["drive"].items()}; new["orbit_m"], new["lead_frames"] = round(new["orbit_m"], 3), round(new["lead_frames"], 2)
        d = new["drive"]
        print(f"a vehicle, from the adjusted cameras: top speed {d['top_m_s']} m/s, reverse {d['reverse_m_s']}, building up at {d['accel_per_s']} /s, braking {d['brake_per_s']}, "
              f"rolling out {d['coast_per_s']}; full lock turns it on {d['turn_radius_m']} m" + (f", no faster than {d['turn_deg_s']} deg/s" if "turn_deg_s" in d else "")
              + f", the wheel follows at {d['steer_per_s']} /s; the camera {new['orbit_m']} m behind, following at {d['follow_per_s']} /s, looking {d['pitch_deg']} deg; "
              f"picture {new['lead_frames']} frames ahead of the keys. Over half a second its path is off the cameras' by {ahead_off:.3f} m ahead (facing as the pictures say) "
              f"and {wheel_off:.3f} m in all steering by itself", flush=True)
    gone = np.concatenate([[0.0], np.cumsum(laid[0] * np.linalg.norm(np.diff(walked[:, [0, 2]], axis=0), axis=1))]); passed = np.concatenate([[0.0], np.cumsum(np.maximum(np.diff(t), 1e-6))])
    half = max(1, int(round(0.2 / float(np.median(np.diff(passed)))))); first_, last_ = np.clip(np.arange(len(t) - 1) - half, 0, None), np.clip(np.arange(len(t) - 1) + half + 1, None, len(t) - 1)
    mode = movement(t); speed = (gone[last_] - gone[first_]) / (passed[last_] - passed[first_])
    going = lambda v: v[v >= 0.7 * np.percentile(v, 90)] if len(v) else v
    steady = lambda kind: going(speed[(mode[1:] == kind) & (mode[:-1] == kind)])
    if len(steady(1)) >= 5 and not inferred and not driven:
        usual = float(np.median(steady(1)))
        slow = (mode[1:] > 0) & (mode[:-1] > 0) & (speed < 0.5 * usual)
        for k in np.flatnonzero(slow):
            if held_back and t[k] - held_back[-1][1] < 0.25:
                held_back[-1][1] = float(t[k + 1])
            else:
                held_back.append([float(t[k]), float(t[k + 1])])
        held_back[:] = [[round(a, 2), round(b, 2)] for a, b in held_back if b - a >= 0.3]
        new["blocked"] = list(held_back)
        if held_back:                                     # (nobody held back: the walking speed stays the inputs', sized by the floor below)
            new["walk_m_s"] = round(usual, 3)
    free = np.ones(len(speed), bool)
    for a, b in held_back:
        free &= ~((t[:-1] >= a - 1e-6) & (t[1:] <= b + 1e-6))
    if len(steady(1)) >= 5 and len(steady(2)) >= 5 and not driven:
        # ... next to the walking just before and after it: a reconstruction's size wanders where the camera sees only
        # far things (a pier over open water came out 7% short, and a sprint along it read 8% slow against all the walking).
        middle, same = (t[1:] + t[:-1]) / 2, np.where(mode[1:] == mode[:-1], mode[1:], -1)
        beside = (same == 1) & free & (np.abs(middle[:, None] - middle[same == 2][None]).min(1) < 4.0)
        new["sprint_m_s"] = round(new["walk_m_s"] * float(np.median(steady(2)) / np.median(going(speed[beside]) if beside.sum() >= 5 else steady(1))), 3)

    def build_up(rate):
        """How well a response rate explains the adjusted cameras: by their places, or, where the player was held
        back somewhere (the places then part for good), by their speeds in the stretches that were free."""
        sim, misfit, _off, _laid = fit({**new, "response_per_s": rate})
        if not held_back:
            return misfit
        return float(np.median(np.abs(speed - np.linalg.norm(np.diff(sim[:, [0, 2]], axis=0), axis=1) / np.maximum(np.diff(t), 1e-6))[free]))

    if not driven:
        responses = {r: build_up(r) for r in (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30)}
        new["response_per_s"] = min(responses, key=responses.get)
    # The floor: the lowest level where points gather under the path. The cameras were put at eye_m above
    # y = 0; if the floor turns up elsewhere, the walking speed that set the reconstruction's size was off. How
    # far off is not known beforehand (a first speed four times too high put the floor outside a search made
    # in metres), so "under the path" and the levels are taken in proportion: a point counts when it lies
    # nearer to the path sideways than one and a half times as far as it lies below it, and levels are
    # compared by ratio.
    sim, place_misfit, off, (scale, R, shift) = fit(new)
    there = (scale * (R @ xyz.T.astype(np.float64))).T + shift
    stand = (scale * (R @ centres.T)).T + shift           # (under where the cameras were: the inputs alone walk on through walls)
    sideways = np.linalg.norm(there[:, None, [0, 2]] - stand[None, ::3, [0, 2]], axis=2)
    above = sim[::3][sideways.argmin(1), 1]; below = above - there[:, 1]; under = (below > 0) & (sideways.min(1) < 1.5 * below)
    level = np.log(below[under] / (above[under] if third else c["eye_m"]))        # log of eye heights below the camera (third person: of that camera's own height)
    edges = np.arange(math.log(0.05), math.log(40), 0.02); counts = np.convolve(np.histogram(level, edges)[0], [1, 2, 3, 2, 1], "same")
    floor, share = 0.0, 0.0
    for k in range(len(counts) - 2, 0, -1):               # from below: the first level where a fiftieth of them gather
        if counts[k] >= counts[k - 1] and counts[k] >= counts[k + 1] and len(level):
            gathered = np.abs(level - (edges[k] + 0.01)) < 0.03
            if gathered.mean() >= 0.02:
                floor, share = 1 - float(np.exp(np.median(level[gathered]))), float(gathered.mean())
                break
    # Only the first look may find the size far off: a later one that does has taken a table for the floor.
    grow = 1 / (1 - floor) if share and (attempt == 0 or abs(floor) < 0.1) else 1.0
    for key in ("walk_m_s", "sprint_m_s", *swing):        # (the arm is a length of the same reconstruction)
        if key in new:
            new[key] = round(new[key] * grow, 3)
    if driven:                                             # (and a vehicle's speeds and circle; the pivot is where that arm puts it under a camera at its height)
        new["drive"] = {k: round(v * grow, 4) if k in ("top_m_s", "reverse_m_s", "turn_radius_m") else v for k, v in new["drive"].items()}
        new["pivot_m"] = round(seated(new)["pivot_m"], 3)
    print(f"controller from the adjusted cameras: field of view {new['hfov_deg']} deg, response {c.get('response_per_s')} -> {new.get('response_per_s')} /s, "
          f"walk {c['walk_m_s']} -> {new['walk_m_s']} m/s, sprint {c.get('sprint_m_s')} -> {new.get('sprint_m_s')} (floor found at {floor:+.3f} eye "
          f"heights, {share:.1%} of the points under the path); the simulated camera is a median {place_misfit * c['eye_m']:.3f} m from the adjusted one"
          + (f"; held back by something in {len(held_back)} stretches ({sum(b - a for a, b in held_back):.1f} s): {held_back}" if held_back else ""), flush=True)
    carried = (t, stand[:, 0] * grow, stand[:, 2] * grow) if held_back else None      # (nobody held back: the inputs' path again, at the new size)
    if third:
        print(f"third person: the camera swings {new['orbit_m']} m behind and {new['shoulder_m']} m to the right of a pivot {new['pivot_m']} m over the character's feet "
              f"(started the round at {c['orbit_m']} and {c['shoulder_m']}); the adjustment's own lens {2 * math.degrees(math.atan(width / 2 / lens_found)):.2f} deg, "
              f"turn {c['turn_deg_s']} -> {new['turn_deg_s']} deg/s, pitch {c['pitch_deg_s']} -> {new['pitch_deg_s']}", flush=True)
    if heading is not None:
        # The heading again, from the adjusted cameras: what they changed in it, where they saw enough points to be
        # placed by them (one thrown out of line between its neighbours is put back: the middle of three).
        sim, _misfit, _off, (_size, R, _shift) = fit(new); way = ahead @ R.T
        found = np.arctan2(way[:, 0], -way[:, 2]); found = sim[:, 3] + (found - sim[:, 3] + np.pi) % (2 * np.pi) - np.pi
        sure = placed if placed.sum() >= 3 else np.ones(len(t), bool)
        for col, faced in ((0, found), (1, np.arcsin(np.clip(way[:, 1], -1, 1)))):
            change = (faced - sim[:, 3 + col])[sure]; change[1:-1] = np.median(np.stack([change[:-2], change[1:-1], change[2:]]), 0)
            heading[:, col] += np.interp(moments, t[sure], change)
        keep_heading()
    if inferred:
        new = retrace(new)
        print(f"the trace written again from the adjusted cameras: fastest turn {new['turn_deg_s']} deg/s, pitch {new['pitch_deg_s']}, travel {new['walk_m_s']} m/s; "
              f"replayed, it is a median {fit(new)[1] * c['eye_m']:.3f} m from them", flush=True)
    changed = max(abs(new[k] / c.get(k, c["walk_m_s"]) - 1) for k in ("walk_m_s", "sprint_m_s") if k in new)
    if third and max(new["orbit_m"], c["orbit_m"]) > 0.3:   # (a wrong arm starts the cameras in the wrong places as a wrong speed does, and so does a wrong turn)
        changed = max(changed, abs(new["orbit_m"] - c["orbit_m"]) / max(new["orbit_m"], c["orbit_m"]), abs(new["turn_deg_s"] / c["turn_deg_s"] - 1), abs(new["hfov_deg"] / c["hfov_deg"] - 1))
    if driven:
        # (Its cameras start the next round where this one left them. There always is a second: the first started
        # from a guess at the vehicle, and a third if the second still moved them.)
        changed, carried = float(attempt == 0 or np.median(moved) > 0.1 * c["eye_m"]), (t, stand[:, 0] * grow, stand[:, 2] * grow)
    c = new
    if changed < 0.05:
        break

(data / "sparse" / "0").mkdir(parents=True); rec.write(data / "sparse" / "0")
(data / "poses.json").write_text(json.dumps({"fps": video_fps / every, "width": width, "height": height, "focal": float(camera.params[0]), "poses": poses}))
np.savez(data / "points.npz", points=xyz, colours=np.array([rec.points3D[pid].color for pid in point_ids], np.uint8),
         seen_image=seen[:, 0], seen_point=seen[:, 1])
shutil.rmtree(work)
c.pop("heading_track" if driven else "", None)           # (a vehicle heads as its wheel says: the pictures' heading was only to measure it by)
c["walk_from"] = {**c.get("walk_from", {}), "points": c["walk_m_s"]}
(build / "controller.json").write_text(json.dumps(c, indent=1) + "\n")
# What the controller does not model, for whoever builds the game: the adjusted camera next to the simulated one.
sim, place_misfit, off, _similarity = fit(c)
cy, sy = np.cos(sim[:, 3]), np.sin(sim[:, 3])
residuals = np.column_stack([t, off[:, 0] * cy + off[:, 2] * sy, off[:, 1], off[:, 0] * sy - off[:, 2] * cy,
                             np.degrees(yaw - sim[:, 3] - np.median(yaw - sim[:, 3])), np.degrees(pitch - sim[:, 4])])
(build / "camera_residuals.json").write_text(json.dumps({"columns": ["t", "right_m", "up_m", "ahead_m", "yaw_deg", "pitch_deg"],
                                                        "rows": np.round(residuals, 3).tolist()}))
worst = residuals[np.argmax(np.abs(residuals[:, 1:4]).max(1))]
clock.append(time.time())
print(f"final: the simulated camera is a median {place_misfit * c['eye_m']:.3f} m from the adjusted one; furthest at {worst[0]:.1f} s "
      f"({worst[1]:+.2f} m right, {worst[2]:+.2f} up, {worst[3]:+.2f} ahead); took {clock[1] - clock[0]:.0f} s for frames and matching, "
      f"{clock[2] - clock[1]:.0f} s tuning, {clock[3] - clock[2]:.0f} s placing and adjusting")
