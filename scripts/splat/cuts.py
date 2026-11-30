"""A recording with cuts: the camera stage, take by take.

scripts/splat/cameras.py asks ``takes()`` first when it is run with ``--cuts apart`` or ``--cuts join``. Where the
recording is one take it answers no and the stage goes on as ever. Where the picture jumps (a trailer's cuts, a
respawn, a loading screen) every take is given to the stage by itself (``--frames``, on the recording's own
clock, so the inputs still line up), and what comes back is put together:

1. A cut is a frame unlike the one before it in a way no camera does: the picture as a whole changes several
   times more than in the frames around it, and next to no point of the one is found again in the other (a
   light switched on changes the picture and keeps the points; a quick turn changes the frames around it too).
   Only hard cuts: a fade or a dissolve is not looked for.
2. The longest take goes first and its controller is the recording's; the others start from it (a recording
   without inputs: each from the trace the geometry model gave it). A take under a second and a half, or one
   the stage fails on (a title card, a camera that never moves), is left without cameras.
3. Every take is a scene of its own, set down well clear of the others along +x, so that one set of splats
   holds them all. With ``--cuts join`` takes of the same place are looked for first: a take's points are found
   again in a take already laid down by their descriptors, and three or more of them say how one lies in the
   other (a similarity; the best of many threes); with thirty that agree it lies there, the same scene.

Writes DATA as the stage does (images named TAKE_FRAME.jpg), with, in poses.json, ``take`` and ``scene`` on every
pose and ``takes``: per take ``from`` and ``to`` (seconds), ``scene``, ``placed``, ``focal`` (a take may have a
lens of its own; ``focal`` at the top is the longest take's) and ``size`` (what its own measure of the place
was multiplied by to fit the scene's). BUILD/controller.json is the longest take's with ``cuts``: per placed
take the moment of its first frame and where the controller's state is then (x, z, yaw, pitch), which
scripts/probe.py and controller.js jump to. Each take's own run stays in DATA/takes/NN (its log is log.txt).
Not handled: a heading track (a locked view) across cuts keeps the longest take's only.

Where this stands (2026-11-15). Checked: finding the cuts, on a recording put together from two others (both
cuts found, to the frame) and on nine recordings without cuts (none found); the takes of that recording each
came through the stage on the recording's clock; the jump at a cut is the same in probe.poses and controller.js.
Not checked: what is written for the whole (poses.json, points.npz, ``cuts``) against a known answer, a
recording without inputs, a third-person or vehicle recording with cuts. ``join`` is not to be relied on: in its
one run it laid a take of one place into a take of another (161 points agreeing at 0.53 times the size; the
take it was laid into had hardly travelled, so its points were poorly placed), and it has not been mended."""
import json, math, shutil, subprocess, sys
from pathlib import Path

import cv2
import numpy as np
import pycolmap

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import probe  # noqa: E402


def find(video: Path):
    """(the first frame of every take after the first, how many frames, frames a second)."""
    rate = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0", str(video)],
                          capture_output=True, text=True).stdout.strip().split("/")
    fps = float(rate[0]) / float(rate[1] if len(rate) > 1 else 1)
    small = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", "scale=160:90,format=gray", "-f", "rawvideo", "-"],
                                         capture_output=True, check=True).stdout, np.uint8).reshape(-1, 90, 160).astype(np.int16)
    change = np.concatenate([[0.0], np.abs(np.diff(small, axis=0)).mean((1, 2))]); cuts = []
    sift = cv2.SIFT_create(2000)
    for k in np.flatnonzero(change >= 4):                  # (grey levels in 255: a cut between two dark pictures is small)
        around = np.delete(change[max(1, k - 10):k + 11], min(k - 1, 10))
        if change[k] < 3 * np.median(around):
            continue
        two = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"select=eq(n\\,{k - 1})+eq(n\\,{k}),scale=640:360,format=gray",
                                            "-fps_mode", "passthrough", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout, np.uint8).reshape(-1, 360, 640)
        (spots_a, words_a), (spots_b, words_b) = (sift.detectAndCompute(picture, None) for picture in two[:2])
        found = 0
        if words_a is not None and words_b is not None and len(words_a) >= 8 and len(words_b) >= 8:
            near = [m for m, n in cv2.BFMatcher().knnMatch(words_a, words_b, k=2) if m.distance < 0.75 * n.distance]
            if len(near) >= 8:
                _F, kept = cv2.findFundamentalMat(np.float32([spots_a[m.queryIdx].pt for m in near]), np.float32([spots_b[m.trainIdx].pt for m in near]), cv2.FM_RANSAC, 2.0)
                found = int(kept.sum()) if kept is not None else 0
        if found < 20:
            cuts.append(int(k))
    return cuts, len(small), fps


def similarity(a, b):
    """Scale, rotation and shift taking points ``a`` onto ``b`` (Umeyama)."""
    ma, mb = a.mean(0), b.mean(0); A, B = a - ma, b - mb
    U, S, Vt = np.linalg.svd(B.T @ A / len(a)); E = np.diag([1.0, 1.0, np.sign(np.linalg.det(U @ Vt))])
    R = U @ E @ Vt; scale = float((S * np.diag(E)).sum() / max((A ** 2).sum(), 1e-12) * len(a))
    return scale, R, mb - scale * R @ ma


def seen_points(folder: Path, frames: int = 8):
    """Of a take's run, a spread of its frames: per frame the descriptors of the keypoints that became points, and those points."""
    rec = pycolmap.Reconstruction(folder / "sparse" / "0"); db = pycolmap.Database.open(folder / "database.db"); out = []
    ids = sorted(rec.images, key=lambda image_id: rec.images[image_id].name)
    for image_id in [ids[k] for k in sorted(set(np.linspace(0, len(ids) - 1, min(frames, len(ids))).astype(int)))]:
        has = np.array([p.has_point3D() for p in rec.images[image_id].points2D])
        words = np.asarray(db.read_descriptors(image_id).data)[has]
        out.append((words.astype(np.float32), np.array([rec.points3D[int(p.point3D_id)].xyz for p in rec.images[image_id].points2D if p.has_point3D()]).reshape(-1, 3)))
    db.close()
    return out


def lies_in(new, old, within: float):
    """How the take ``new`` lies in ``old`` (scale, rotation, shift) by the points both hold, and how many agree; None without thirty."""
    here, there = [], []
    for words_a, points_a in new:
        for words_b, points_b in old:
            if len(words_a) >= 2 and len(words_b) >= 2:
                for m, n in cv2.BFMatcher().knnMatch(words_a, words_b, k=2):
                    if m.distance < 0.8 * n.distance:
                        here.append(points_a[m.queryIdx]); there.append(points_b[m.trainIdx])
    if len(here) < 30:
        return None
    here, there = np.array(here), np.array(there); best = np.zeros(len(here), bool); pick = np.random.default_rng(0)
    for _ in range(2000):
        three = pick.choice(len(here), 3, replace=False); scale, R, shift = similarity(here[three], there[three])
        agree = np.linalg.norm((scale * (R @ here.T)).T + shift - there, axis=1) < within
        if 0.5 < scale < 2 and agree.sum() > best.sum():
            best = agree
    if best.sum() < 30:
        return None
    return (*similarity(here[best], there[best]), int(best.sum()))


def takes(build: Path, data: Path, options: list, join: bool = False) -> bool:
    first, count, fps = find(build / "recording.mp4")
    if not first:
        return False
    spans = list(zip([0, *first], [*first, count])); inferred = bool(json.loads((build / "controller.json").read_text()).get("inferred"))
    start = json.dumps({k: v for k, v in json.loads((build / "controller.json").read_text()).items() if k != "cuts"})       # (cuts of an earlier run are not this one's)
    ticks = [json.loads(line)["logical_replay_tick"] / 30 for line in (build / "frame_timestamps.jsonl").read_text().splitlines()] if (build / "frame_timestamps.jsonl").is_file() else []
    moment = lambda frame: ticks[frame] if frame < len(ticks) else frame / fps
    print(f"{len(first)} cuts, at " + ", ".join(f"{moment(k):.2f}" for k in first) + f" s: {len(spans)} takes, each by itself", flush=True)
    shutil.rmtree(data, ignore_errors=True); data.mkdir(parents=True)
    order = sorted(range(len(spans)), key=lambda k: spans[k][0] - spans[k][1]); done, numbers = [], {}
    for k in order:                                       # the longest first
        a, b = spans[k]; home = data / "takes" / f"{k:02d}"
        if (b - a) / fps < 1.5:
            continue
        (home / "build").mkdir(parents=True)
        for name in ("recording.mp4", "input.jsonl", "frame_timestamps.jsonl", "gamepad.jsonl"):
            if (build / name).is_file():
                (shutil.copy2 if name == "gamepad.jsonl" else lambda source, to: to.symlink_to(source.resolve()))(build / name, home / "build" / name)
        (home / "build" / "controller.json").write_text(start if inferred or not done else json.dumps(numbers[done[0]]))
        with open(home / "log.txt", "w") as log:
            ran = subprocess.run([sys.executable, str(Path(__file__).with_name("cameras.py")), str(home / "build"), str(home / "data"), *options, "--frames", str(a), str(b)],
                                 stdout=log, stderr=subprocess.STDOUT)
        placed = ran.returncode == 0 and (home / "data" / "poses.json").is_file()
        last = (home / "log.txt").read_text().strip().splitlines()[-1:] or [""]
        print(f"take {k} ({moment(a):.2f} to {moment(b - 1):.2f} s): " + (last[0] if placed else f"no cameras ({last[0][:200]})"), flush=True)
        if placed:
            done.append(k); numbers[k] = json.loads((home / "build" / "controller.json").read_text())
    if not done:
        raise SystemExit("a recording with cuts, and no take of it could be given cameras")
    longest = done[0]; c = numbers[longest]; folder = lambda k: data / "takes" / f"{k:02d}" / "data"

    # ---- the takes laid together -----------------------------------------------------------------------------
    held = {k: seen_points(folder(k)) if join else None for k in done}; lay = {longest: (1.0, np.eye(3), np.zeros(3))}; scene = {longest: 0}
    for k in done[1:]:
        found = [(j, lies_in(held[k], held[j], 0.15 * c["eye_m"])) for j in (lay if join else [])]
        found = [(j, f) for j, f in found if f]
        if found:
            j, (scale, R, shift, agreed) = max(found, key=lambda g: g[1][3]); s0, R0, t0 = lay[j]
            lay[k] = (s0 * scale, R0 @ R, s0 * (R0 @ shift) + t0); scene[k] = scene[j]
            print(f"take {k} lies in take {j}'s place by {agreed} points they share ({scale:.3f} times its own size)", flush=True)
        else:
            lay[k] = (1.0, np.eye(3), np.zeros(3)); scene[k] = max(scene.values()) + 1
            print(f"take {k}: a scene of its own ({scene[k]})" + (", sharing no points with the others" if join else ""), flush=True)
    loaded = {k: (json.loads((folder(k) / "poses.json").read_text()), np.load(folder(k) / "points.npz")) for k in done}
    moved = lambda k, xyz: (lay[k][0] * (lay[k][1] @ np.asarray(xyz, np.float64).T)).T + lay[k][2]
    edge = None                                           # scenes side by side along +x, fifty eye heights clear of each other
    for s in sorted(set(scene.values())):
        xs = np.concatenate([moved(k, loaded[k][1]["points"])[:, 0] for k in done if scene[k] == s]); low, high = np.percentile(xs, [2, 98])
        for k in done:
            if scene[k] == s and edge is not None:
                lay[k] = (lay[k][0], lay[k][1], lay[k][2] + np.array([edge + 50 * c["eye_m"] - low, 0, 0]))
        edge = high if edge is None else edge + 50 * c["eye_m"] + high - low

    (data / "images").mkdir(); poses, points, colours, seen_image, seen_point, cuts, listed = [], [], [], [], [], [], []
    for k in sorted(range(len(spans))):
        a, b = spans[k]; row = {"from": round(moment(a), 4), "to": round(moment(b - 1), 4), "placed": k in done}
        if k in done:
            meta, cloud = loaded[k]; base, base_point = len(poses), sum(len(p) for p in points)
            for p in meta["poses"]:
                name = f"{k:02d}_{p['name']}"; shutil.copy2(folder(k) / "images" / p["name"], data / "images" / name)
                if (folder(k) / "ignore" / (Path(p["name"]).stem + ".png")).is_file():
                    (data / "ignore").mkdir(exist_ok=True); shutil.copy2(folder(k) / "ignore" / (Path(p["name"]).stem + ".png"), data / "ignore" / (Path(name).stem + ".png"))
                poses.append({"name": name, "t": p["t"], "centre": moved(k, [p["centre"]])[0].tolist(), "rotation": (lay[k][1] @ np.array(p["rotation"])).tolist(),
                              "take": k, "scene": scene[k]})
            points.append(moved(k, cloud["points"]).astype(np.float32)); colours.append(cloud["colours"])
            seen_image.append(cloud["seen_image"] + base); seen_point.append(cloud["seen_point"] + base_point)
            # where the controller's state is at the take's first frame: under that camera, less its arm in third person
            at = poses[base]; ahead = np.array(at["rotation"])[:, 2]; yaw, pitch = math.atan2(ahead[0], -ahead[2]), math.asin(float(np.clip(ahead[1], -1, 1)))
            dx, _y, dz = probe.arm(c, yaw, pitch) if c.get("view") == "third" else (0.0, 0.0, 0.0)
            cuts.append({"t": round(at["t"], 4), "x": round(at["centre"][0] - float(dx), 4), "z": round(at["centre"][2] - float(dz), 4), "yaw": round(yaw, 5), "pitch": round(pitch, 5)})
            row.update(scene=scene[k], focal=meta["focal"], size=round(lay[k][0], 4), frames=len(meta["poses"]))
        listed.append(row)
    meta = loaded[longest][0]
    (data / "poses.json").write_text(json.dumps({"fps": meta["fps"], "width": meta["width"], "height": meta["height"], "focal": meta["focal"], "poses": poses, "takes": listed}))
    np.savez(data / "points.npz", points=np.concatenate(points), colours=np.concatenate(colours), seen_image=np.concatenate(seen_image), seen_point=np.concatenate(seen_point))
    shutil.copy2(folder(longest) / "mask.png", data / "mask.png")
    for name in ("hud.png", "camera_residuals.json", "heading.json"):
        if (folder(longest).parent / "build" / name).is_file():
            shutil.copy2(folder(longest).parent / "build" / name, build / name)
    if inferred:
        # A recording without inputs: each take wrote its trace again from its own cameras, as sticks over the
        # fastest it turned and travelled. One trace for the recording: every take's rows at their own moments,
        # over the fastest of all.
        most = {key: max(numbers[k][key] for k in done) for key in ("turn_deg_s", "pitch_deg_s", "walk_m_s")}; rows = {}
        for k in done:
            part = {key: numbers[k][key] / most[key] for key in most}
            for line in (folder(k).parent / "build" / "gamepad.jsonl").read_text().splitlines():
                r = json.loads(line) if line.strip() else None
                if r and moment(spans[k][0]) - 1e-6 <= r["time_ns"] / 1e9 < moment(spans[k][1] - 1) + 1 / fps:
                    r["left_stick"] = [round(v * part["walk_m_s"], 5) for v in r["left_stick"]]
                    r["right_stick"] = [round(r["right_stick"][0] * part["turn_deg_s"], 5), round(r["right_stick"][1] * part["pitch_deg_s"], 5)]; rows[r["frame"]] = r
        still = lambda n: {"frame": n, "time_ns": int(round(n * 1e9 / 30)), "buttons": [], "left_stick": [0.0, 0.0], "right_stick": [0.0, 0.0]}
        (build / "gamepad.jsonl").write_text("".join(json.dumps(rows.get(n) or still(n)) + "\n" for n in range(max(rows) + 1)))
        c = {**c, **most}
    (build / "controller.json").write_text(json.dumps({**c, "cuts": cuts}, indent=1) + "\n")
    print(f"{len(done)} of {len(spans)} takes have cameras, in {len(set(scene.values()))} scenes: {len(poses)} cameras, {sum(len(p) for p in points)} points", flush=True)
    return True
