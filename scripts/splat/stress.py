"""Does the camera stage hold when a recording is not like the ones it was developed on?

    uv run python -m scripts.splat.stress SESSION OUT --eye-height H [--seconds 24] [--only NAME,NAME]

Every recording the method was developed on is 1280x720 at 30 frames a second with the same lens, in step with
its inputs and cleanly encoded. This makes versions of SESSION that are not (smaller, another shape and so
another lens, another frame rate, mirrored so that the turn keys swap, starting late so that the picture is
out of step with the keys, heavily compressed, with panels and a crosshair drawn over it, with what a capture
of a real game adds (drifting exposure, motion blur, grain, a dark picture at a low bit rate), played on a gamepad:
every held key as the matching stick pushed all the way, with no keys left in the trace, and with no input trace
at all: the camera's motion then has to come from the picture, and its path is printed next to the one the
true inputs give in "as is"), runs the controller measurement, scripts/splat/cameras.py and scripts/splat/depth.py
on each, and prints what comes out side by side. The answers are known from the original: the same rates and
speed everywhere, a lens that follows from the crop, a lead that follows from the late start.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# name: (video filter, seconds cut from the start, x264 quality)
VARIANTS = {"as is": (None, 0.0, 16), "960x540": ("scale=960:540", 0.0, 16), "4:3 crop": ("crop=ih*4/3:ih", 0.0, 16),
            "24 fps": ("fps=24", 0.0, 16), "mirrored": ("hflip", 0.0, 16), "starts 0.4 s late": (None, 0.4, 16),
            "heavy compression": (None, 0.0, 38), "as a gamepad": (None, 0.0, 16), "no inputs": (None, 0.0, 16),
            # What a capture of a real game adds to the picture: exposure that follows the view (a third of a stop either
            # way over seven seconds), blur over the frames either side (and so a picture one frame late), grain, and
            # all of it at once in a dark picture at a low bit rate.
            "exposure drifts": ("geq=lum='clip(lum(X,Y)*(1+0.25*sin(2*PI*T/7)),0,255)':cb='cb(X,Y)':cr='cr(X,Y)'", 0.0, 16),
            "motion blur": ("tmix=frames=3:weights='1 2 1'", 0.0, 16), "grain": ("noise=alls=14:allf=t+u", 0.0, 16),
            "dark capture": ("tmix=frames=3:weights='1 2 1',eq=gamma=0.6:saturation=0.8,noise=alls=8:allf=t+u", 0.0, 32),
            "with a HUD": ("drawbox=x=40:y=30:w=260:h=70:color=white@0.85:t=fill,drawbox=x=iw/2-12:y=ih/2-2:w=24:h=4:color=white:t=fill,"
                           "drawbox=x=iw/2-2:y=ih/2-12:w=4:h=24:color=white:t=fill,drawbox=x=iw-190:y=ih-60:w=160:h=36:color=black@0.6:t=fill", 0.0, 16)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("session", type=Path); parser.add_argument("out", type=Path)
    parser.add_argument("--eye-height", type=float, required=True); parser.add_argument("--seconds", type=float, default=24.0)
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)
    from scripts import direct_build

    for name, (video_filter, late, quality) in VARIANTS.items():
        if args.only and name not in args.only.split(","):
            continue
        build = args.out / name.replace(" ", "-").replace(":", "x")
        shutil.rmtree(build, ignore_errors=True); build.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", str(late), "-i", str(args.session / "recording.mp4"), "-t", str(args.seconds),
                        *(["-vf", video_filter] if video_filter else []), "-an", "-c:v", "libx264", "-crf", str(quality), "-pix_fmt", "yuv420p",
                        str(build / "recording.mp4")], check=True)
        rows = [line for line in (args.session / "input.jsonl").read_text().splitlines()
                if line.strip() and json.loads(line).get("time_ns", 0) < (args.seconds + late) * 1e9]
        (build / "input.jsonl").write_text("\n".join(rows) + "\n")
        ticks = args.session / "frame_timestamps.jsonl"          # which game step each frame shows: true only while the frames stay as they were
        if ticks.is_file() and not late and "fps=" not in (video_filter or ""):
            shutil.copy2(ticks, build / "frame_timestamps.jsonl")
        pad = args.session / "nitrogen" / "gamepad.jsonl"          # a recording played on a gamepad keeps its sticks (their times hold while nothing is cut off the start)
        if pad.is_file() and not late and name not in ("as a gamepad", "no inputs"):
            (build / "nitrogen").mkdir()
            (build / "nitrogen" / "gamepad.jsonl").write_text("\n".join(
                line for line in pad.read_text().splitlines() if line.strip() and json.loads(line).get("time_ns", 0) < args.seconds * 1e9) + "\n")
        if name == "no inputs":
            (build / "input.jsonl").write_text("")
        if name == "as a gamepad":
            # Gamepad-API axes (y down), one row per frame: W/S/A/D on the left stick, the arrows on the right. With
            # full pushes only, the dead zone and the curve cannot be seen and must not matter.
            events, down, pad = sorted((json.loads(row) for row in rows), key=lambda e: e["time_ns"]), set(), []
            push = lambda plus, minus: float((plus in down) - (minus in down))
            for frame in range(int(args.seconds * 30)):
                while events and events[0]["time_ns"] <= frame * 1e9 / 30:
                    e = events.pop(0); (down.add if e["event"] == "key_press" else down.discard)(e["code"])
                pad.append(json.dumps({"frame": frame, "time_ns": round(frame * 1e9 / 30), "buttons": [],
                                       "left_stick": [push("KeyD", "KeyA"), push("KeyS", "KeyW")],
                                       "right_stick": [push("ArrowRight", "ArrowLeft"), push("ArrowDown", "ArrowUp")]}))
            (build / "nitrogen").mkdir(); (build / "nitrogen" / "gamepad.jsonl").write_text("\n".join(pad) + "\n")
            (build / "input.jsonl").write_text("")
        direct_build.controller(build, build, args.eye_height)
        if not (build / "controller.json").is_file():
            print(f"{name:20s} the controller could not be measured", flush=True)
            continue
        first = json.loads((build / "controller.json").read_text())
        done = subprocess.run([str(ROOT / "runs/cv-runtime/bin/python"), str(ROOT / "scripts/splat/cameras.py"), str(build), str(build / "data")],
                              text=True, capture_output=True, cwd=ROOT)
        if not (build / "data" / "poses.json").is_file():
            print(f"{name:20s} cameras.py failed: {done.stderr.strip().splitlines()[-1][:200] if done.stderr.strip() else ''}", flush=True)
            continue
        subprocess.run([str(ROOT / "runs/cv-runtime/bin/python"), str(ROOT / "scripts/splat/depth.py"), str(build / "data"), "--build", str(build)],
                       text=True, capture_output=True)
        c = json.loads((build / "controller.json").read_text())
        apart = ""
        if name == "no inputs" and (args.out / "as-is" / "controller.json").is_file():
            import numpy as np

            from scripts import probe
            true, found = (np.array(probe.poses(folder, args.seconds - 0.1)[1]) for folder in (args.out / "as-is", build))
            # Laid over each other first (a turn about the vertical, a shift, a size): where a path starts and which way it
            # faces there is a choice, and the page is built round whichever was made. The size is printed by itself.
            a, b = found[:, [1, 3]] - found[:, [1, 3]].mean(0), true[:, [1, 3]] - true[:, [1, 3]].mean(0)
            U, S, Vt = np.linalg.svd(b.T @ a); turn = U @ np.diag([1, np.sign(np.linalg.det(U @ Vt))]) @ Vt; size = S.sum() / (a ** 2).sum()
            place = np.linalg.norm(size * a @ turn.T - b, axis=1)
            heading = np.degrees(found[:, 4] - true[:, 4]); heading = np.abs(heading - np.median(heading))
            speed = np.linalg.norm(np.diff(found[:, [1, 3]], axis=0), axis=1) * 30; speed_true = np.linalg.norm(np.diff(true[:, [1, 3]], axis=0), axis=1) * 30
            apart = (f"  against the true inputs' path, laid over it (size {size:.3f}): place median {np.median(place):.3f} m, worst {place.max():.3f} at "
                     f"{true[place.argmax(), 0]:.1f} s; heading median {np.median(heading):.2f} deg, worst {heading.max():.2f} at {true[heading.argmax(), 0]:.1f} s; "
                     f"usual speed while travelling {np.median(speed[speed > 0.3 * speed.max()]):.2f} m/s (true {np.median(speed_true[speed_true > 0.3 * speed_true.max()]):.2f}); "
                     f"as they are, heading is off by a median {np.median(np.abs(np.degrees(found[:, 4] - true[:, 4]))):.1f} deg")
        miss = next((line.split("they miss by ")[1].split(";")[0] for line in done.stdout.splitlines() if "they miss by" in line), "?")
        took = next(("  took " + line.split("; took ")[1] for line in done.stdout.splitlines() if "; took " in line), "")
        moved = next((line.split("(median ")[1].split(")")[0] for line in reversed(done.stdout.splitlines()) if "(median " in line), "?")
        print(f"{name:20s} lens {c['hfov_deg']:6.2f} (first {first['hfov_deg']})  turn {c['turn_deg_s']:6.2f}  pitch {c['pitch_deg_s']:6.2f}  "
              f"walk {c['walk_m_s']:.3f} {c.get('walk_from')}  lead {c.get('lead_frames')}  turn right = {c['keys'].get('turn_right')}  "
              + (f"sticks: dead {c['stick_dead']} power {c['stick_power']} look response {c.get('look_response_per_s')} signs {c['stick_signs']}  "
                 if "stick_signs" in c else "") + f"miss {miss}  cameras moved median {moved} m{took}{apart}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
