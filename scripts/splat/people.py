"""Where the people are in a recording's frames: patches for moving.py to follow them from.

    python scripts/splat/people.py DATA [--point T,X,Y ...]

Run after cameras.py. moving.py finds what moves by geometry: what other moments see through. A figure that is
always in the picture (the player's own, seen from behind), one that walks a round and comes back to where it
stood, or one the depths misjudge gives it nothing to go on. A person is found by looking like one: a detector
(YOLOX trained on photographs and drawn art, through rtmlib) is run on a kept frame about every second, and each
body it finds becomes a patch (the middle of its box). moving.py follows these before its own, and still asks of
each thing whether it moves.

``--point T,X,Y`` names a thing outright, whatever it is: at T seconds, the thing at X, Y of the picture (0 0 the
top left corner, 1 1 the bottom right). For what no detector knows to look for (a beast, a machine) and geometry
misses: it is followed from that point, kept, and taken to be what the player is up against (splat_build
--opponent).

Writes DATA/people/N.png (white = the patch, at the cameras' picture size) and DATA/people/seeds.json:
[{"image": the kept frame's name, "file": "N.png", "box": the body's box in that picture}], the named things first
(with "point" and "named" in place of "box"), then the people, largest first.
"""
import argparse, json
from pathlib import Path

import cv2
import numpy as np

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument("data", type=Path); parser.add_argument("--point", action="append", default=[])
args = parser.parse_args()
cameras = json.loads((args.data / "poses.json").read_text()); W, H = cameras["width"], cameras["height"]
out = args.data / "people"; out.mkdir(exist_ok=True); found, named = [], []
for told in args.point:
    at, x, y = (float(v) for v in told.split(",")); frame = min(cameras["poses"], key=lambda frame: abs(frame["t"] - at))
    patch = np.zeros((H, W), np.uint8); cv2.circle(patch, (round(x * W), round(y * H)), max(3, round(0.03 * H)), 255, -1)
    named.append((frame["name"], patch, {"point": [x * W, y * H], "named": True}))
try:
    from rtmlib import YOLOX
    from rtmlib.tools.solution.wholebody3d import Wholebody3d
    find = YOLOX(Wholebody3d.MODE["balanced"]["det"], model_input_size=(640, 640), backend="onnxruntime", device="cpu")
except ImportError:                                          # no detector on this machine: the named things alone
    find = lambda picture: []
for frame in cameras["poses"][::max(1, round(cameras["fps"]))]:
    picture = cv2.resize(cv2.imread(str(args.data / "images" / frame["name"])), (W, H))
    for x0, y0, x1, y1 in find(picture):
        if (y1 - y0) < 0.08 * H:                             # too small to follow or to read a pose from
            continue
        patch = np.zeros((H, W), np.uint8)
        cv2.ellipse(patch, (round((x0 + x1) / 2), round((y0 + y1) / 2)), (max(2, round(0.3 * (x1 - x0))), max(2, round(0.4 * (y1 - y0)))), 0, 0, 360, 255, -1)
        found.append((frame["name"], patch, {"box": [float(x0), float(y0), float(x1), float(y1)]}))
found.sort(key=lambda item: -int(item[1].sum())); found = named + found
for n, (_name, patch, _how) in enumerate(found):
    cv2.imwrite(str(out / f"{n}.png"), patch)
(out / "seeds.json").write_text(json.dumps([{"image": name, "file": f"{n}.png"} | how for n, (name, _patch, how) in enumerate(found)]))
print(f"{len(found) - len(named)} sightings of people on {len(cameras['poses'][::max(1, round(cameras['fps']))])} frames looked at" + (f"; {len(named)} things named" if named else ""))
