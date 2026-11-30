"""What a recording draws on the screen over the place: a HUD, a counter, a banner, with when each was there.

    python scripts/splat/overlays.py BUILD [DATA]

Run after cameras.py (DATA: its frames and what it found; BUILD/.splat/data unless given). cameras.py already knows
where the screen is drawn on: what never moves is BUILD/hud.png, and what is there part of the time is blacked out,
frame by frame, in DATA/ignore (blocks whose matched points stay put while the camera turns). That says where,
coarsely, and roughly when. Here each such block becomes pictures with their times:

- when is read from the block's own pixels: it is there in every frame in which they have its colours, so it starts
  on the frame it came up, not on the first frame the camera happened to turn;
- its pixels are those that, between two frames with the camera turned, keep their colour and do not have the
  colour the place would have brought there (the other frame's picture, turned as the camera turned). Sky or a
  bare wall behind a banner keep their colour too and are exactly what the turned picture shows: so the picture
  is the lettering and its panel, not a square of the place;
- where its content changes (a counter going up) one picture ends and the next begins.

A third-person player's own figure is blacked out by cameras.py too; where moving.json has it in the picture, the
blocks are left alone.
What cameras.py did not notice (a prompt up for a moment while the camera was still) is not found here either.

Writes BUILD/overlays.json: {"width", "height", "elements": [{"box": [x0, y0, x1, y1] of the picture (0 to 1),
"from", "to" (seconds; "to" null where it stays to the end), "file", "after": {"key", "seconds"} where it came up
within half a second of a key going down}]} and BUILD/overlays/N.png, each element's picture (transparent where it
is not). overlays.js draws them over the page by the game's clock.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from scipy import ndimage

HELD = 24.0                          # of 255: a pixel has the colour it had
OTHER = 30.0                         # of 255: it is not the colour the place would have brought there
TURNED, WIDEST = 1.5, 12.0           # degrees between two frames for the pair to say whose a pixel is
WALKED, STILL = 0.3, 0.2             # metres the camera walks to say as much; and the part of either under which it has not moved
NEAR = 1.0                           # seconds: frames are compared with those this near in time
LEAST = 0.3                          # seconds an element has to last
SMALLEST = 60                        # pixels an element has to have
BLOCK = 32                           # pixels: cameras.py blacks out blocks of this size


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build", type=Path); parser.add_argument("data", type=Path, nargs="?")
    args = parser.parse_args()
    data = args.data or args.build / ".splat" / "data"
    cameras = json.loads((data / "poses.json").read_text()); frames, W, H = cameras["poses"], cameras["width"], cameras["height"]
    t = np.array([frame["t"] for frame in frames]); step = float(np.median(np.diff(t))) if len(t) > 1 else 0.1
    seen = {}

    def whole(k):                                            # frame k, at the cameras' size
        if k not in seen:
            if len(seen) > 120:
                seen.clear()
            # As filmed where exposure.py has taken a changing exposure out of DATA/images: the screen is drawn on after the
            # exposure, so in the evened frames a banner's bright letters change from frame to frame and only their dark
            # shadows "keep their colour" (the Quay's banner came out as a dim scrap of its shadows).
            filmed = data / "images_as_filmed" / frames[k]["name"]
            seen[k] = cv2.resize(cv2.imread(str(filmed if filmed.is_file() else data / "images" / frames[k]["name"])), (W, H)).astype(np.int16)
        return seen[k]

    f = cameras["focal"]; K = np.array([[f, 0, W / 2], [0, f, H / 2], [0, 0, 1]]); spin = [np.array(frame["rotation"]) for frame in frames]
    angle = lambda i, j: np.degrees(np.arccos(np.clip((np.trace(spin[i].T @ spin[j]) - 1) / 2, -1, 1)))
    out = args.build / "overlays"; out.mkdir(exist_ok=True)
    for stale in out.glob("*.png"):
        stale.unlink()
    presses = sorted((json.loads(line)["time_ns"] / 1e9, json.loads(line).get("code")) for line in (args.build / "input.jsonl").read_text().splitlines()
                     if line.strip() and json.loads(line).get("event") == "key_press") if (args.build / "input.jsonl").is_file() else []
    listed = []
    # BUILD/decisions.json overrules what is found here, case by case: {"screen": {"drop": [[x0, y0, x1, y1], ...] (what
    # lies in such a box of the picture, 0 to 1, is not the screen's after all), "add": [{"box": [x0, y0, x1, y1], "at":
    # seconds}] (something that is, and a moment it is there: a prompt nothing here noticed; when it came and went is read
    # from its pixels, as for the others)}}.
    decided = (json.loads((args.build / "decisions.json").read_text()).get("screen") or {}) if (args.build / "decisions.json").is_file() else {}

    def keep(picture, alpha, x0, y0, first, last, told=False):
        ys, xs = np.nonzero(alpha > 0.5)
        if len(ys) < SMALLEST:
            return
        if not told and any(d[0] * W <= x0 + xs.mean() <= d[2] * W and d[1] * H <= y0 + ys.mean() <= d[3] * H for d in decided.get("drop") or []):
            return
        a0, a1, b0, b1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1; began = float(t[first]); before = [(began - at, key) for at, key in presses if 0 <= began - at <= 0.5]
        box = [round((x0 + a0) / W, 4), round((y0 + b0) / H, 4), round((x0 + a1) / W, 4), round((y0 + b1) / H, 4)]
        for earlier in listed:                               # (the same thing again within a second of its going, at the same place: it never went; something passed behind it)
            e0, e1, e2, e3 = earlier["box"]; shared = max(0, min(e2, box[2]) - max(e0, box[0])) * max(0, min(e3, box[3]) - max(e1, box[1]))
            if earlier["to"] is not None and 0 <= began - earlier["to"] <= 1.0 and shared > 0.6 * min((e2 - e0) * (e3 - e1), (box[2] - box[0]) * (box[3] - box[1])):
                earlier["to"] = None if last == len(frames) - 1 else round(float(t[last]) + step / 2, 3); return
        soft = cv2.GaussianBlur(alpha[b0:b1, a0:a1].astype(np.float32), (0, 0), 0.8)
        cv2.imwrite(str(out / f"{len(listed)}.png"), np.dstack([picture[b0:b1, a0:a1], soft * 255]).astype(np.uint8))
        listed.append({"box": box, "from": round(began, 3) if first else 0.0,
                       "to": None if last == len(frames) - 1 else round(float(t[last]) + step / 2, 3), "file": f"overlays/{len(listed)}.png"}
                      | ({"after": {"key": min(before)[1], "seconds": round(min(before)[0], 2)}} if before and first else {}))

    fixed = np.zeros((H, W), bool)
    if (args.build / "hud.png").is_file():                   # what never moved: there throughout, as cameras.py cut it out
        hud = cv2.resize(cv2.imread(str(args.build / "hud.png"), cv2.IMREAD_UNCHANGED), (W, H)); fixed = hud[..., 3] > 127
        count, labels, stats, _centres = cv2.connectedComponentsWithStats(cv2.dilate(fixed.astype(np.uint8), np.ones((9, 9), np.uint8)))
        for n in range(1, count):
            x0, y0, w, h = stats[n, :4]; keep(hud[y0:y0 + h, x0:x0 + w, :3], (fixed & (labels == n))[y0:y0 + h, x0:x0 + w].astype(np.float32), x0, y0, 0, len(frames) - 1)
    # What was there part of the time: cameras.py's blocks, joined where they touch in the picture or from one frame to the next.
    blocked = np.zeros((len(frames), H // BLOCK + 1, W // BLOCK + 1), bool)
    for k, frame in enumerate(frames):
        mask = data / "ignore" / (Path(frame["name"]).stem + ".png")
        if mask.is_file():
            black = cv2.resize(cv2.imread(str(mask), cv2.IMREAD_GRAYSCALE), (W, H), interpolation=cv2.INTER_NEAREST) < 127
            ys, xs = np.nonzero(black); blocked[k, ys // BLOCK, xs // BLOCK] = True
    # (cameras.py blacks out a third-person player's own figure as well, since it keeps its place on the screen: where a
    # thing that moves was in the picture (moving.json), the blocks are not the screen's)
    for thing in json.loads((args.build / "moving.json").read_text())["things"] if (args.build / "moving.json").is_file() else []:
        for row in thing["seen"]:
            if row.get("box"):
                k = int(np.argmin(np.abs(t - row["t"]))); a0, b0, a1, b1 = row["box"]
                blocked[k, int(b0 * H) // BLOCK:int(b1 * H) // BLOCK + 1, int(a0 * W) // BLOCK:int(a1 * W) // BLOCK + 1] = False
    labels, count = ndimage.label(blocked, structure=np.ones((3, 3, 3)))
    spans = []

    def own(picture, x0, y0, x1, y1, first, last):
        """Which pixels of this part of the picture are an element's that is there from frame ``first`` to ``last`` (None where
        the camera never turned meanwhile: nothing says what is its and what the place's)."""
        # Its pixels: where, with the camera turned between two frames, the colour stayed and is not what the place would
        # have brought there (the other frame's picture turned as the camera turned). Sky or a bare wall behind a banner
        # keep their colour too, and are exactly what the turned picture shows: they are not the banner.
        stayed, strange, said = (np.zeros(picture.shape[:2], np.float32) for _ in range(3))
        for i in np.unique(np.linspace(first, last, min(8, last - first + 1)).astype(int)):
            near = sorted((j for j in np.flatnonzero(np.abs(t - t[i]) <= NEAR) if j != i and first <= j <= last and TURNED <= angle(i, j) <= WIDEST), key=lambda j: abs(t[j] - t[i]))[:4]
            for j in near:
                brought = cv2.warpPerspective(whole(j), K @ spin[i].T @ spin[j] @ np.linalg.inv(K), (W, H), flags=cv2.INTER_LINEAR, borderValue=(-999, -999, -999))[y0:y1, x0:x1]
                covered = brought[..., 0] > -500; here = whole(i)[y0:y1, x0:x1]
                stayed += covered & (np.abs(here - whole(j)[y0:y1, x0:x1]).max(2) < HELD); strange += covered & (np.abs(here - brought).max(2) > OTHER); said += covered
        alpha = (said >= 2) & (stayed >= 0.8 * said) & (strange >= 0.5 * said) & ~fixed[y0:y1, x0:x1]
        core = cv2.morphologyEx(alpha.astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)); alpha = cv2.dilate(core, np.ones((3, 3), np.uint8)) > 0
        return (alpha, core) if said.max() >= 2 and alpha.sum() >= SMALLEST else None

    def found(cut, x0, y0, x1, y1, start, stop, done):
        """A stretch of blocks from frame ``start``: its picture, its own pixels and when (or the last frame looked at, or None)."""
        # The picture it has from here on: each pixel's middle colour over the next second.
        ahead = list(range(start, min(stop, start + int(1 / step)) + 1)); picture = np.median(np.stack([cut[k] for k in ahead]), 0)
        # When: every frame in which the block still has that picture's colours where the picture has any contrast (a
        # recording's exposure may drift: one gain for the block is allowed for).
        marked = np.abs(picture - cv2.blur(picture, (15, 15))).max(2) > HELD / 2
        if marked.sum() < SMALLEST:
            return None

        def there(k):
            gain = np.median(cut[k][marked].sum(1) / np.maximum(picture[marked].sum(1), 1.0))
            return 0.5 < gain < 2 and (np.abs(cut[k] - gain * picture).max(2)[marked] < HELD).mean() >= 0.8

        first = last = start
        while first - 1 in cut and first - 1 > done and there(first - 1):
            first -= 1
        while last + 1 in cut and there(last + 1):
            last += 1
        if t[last] - t[first] < LEAST:
            return last
        read = own(picture, x0, y0, x1, y1, first, last)
        return (picture, *read, first, last) if read else last

    def pointed(cut, x0, y0, x1, y1, at):
        """A box someone pointed out, at a frame it is there: its picture, its own pixels and when. Each pixel keeps the colour
        it has at that frame for a while. Where that is the camera's doing (it lasts while the camera stays put and ends as
        the camera moves) the pixel is the place's; it is the element's where it is not: it keeps its colour while the camera
        turns or walks on, or changes while the camera is still. Those pixels come and go together, and that is when (the
        commonest coming and going among them)."""
        count = len(frames); picture = np.median(np.stack([cut[k] for k in range(max(0, at - 1), min(count, at + 2))]), 0)
        same = np.stack([np.abs(cut[k] - picture).max(2) < HELD for k in range(count)])
        on = lambda rows: np.where(rows.all(0), len(rows), np.argmin(rows, 0))          # how many frames from `at` it lasts, either way
        came, went = at - on(same[at::-1]) + 1, at + on(same[at:]) - 1
        centre = [np.array(frame["centre"]) for frame in frames]                        # how far the camera is from where it was at `at`: 1 = enough to say whose a pixel is
        moved = np.array([max(angle(at, k) / TURNED, float(np.linalg.norm(centre[k] - centre[at])) / WALKED) for k in range(count)])
        its = lambda first, last: bool(moved[first:last + 1].max() >= 1 or (first > 0 and moved[first - 1] < STILL) or (last < count - 1 and moved[last + 1] < STILL))
        marked = (np.abs(picture - cv2.blur(picture, (15, 15))).max(2) > HELD / 2) & same[at] & ~fixed[y0:y1, x0:x1]
        if not marked.any():
            return None
        pairs, counts = np.unique(np.stack([came[marked], went[marked]], 1), axis=0, return_counts=True)
        for n in sorted(range(len(counts)), key=lambda n: (not its(*pairs[n]), -counts[n]))[:5]:        # (none of them the element's by that: then all of the box, as long as it lasts)
            first, last = (int(v) for v in pairs[n])
            alpha = same[at] & (np.abs(came - first) <= 1) & (np.abs(went - last) <= 1) & ~fixed[y0:y1, x0:x1]
            core = cv2.morphologyEx(alpha.astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
            if core.sum() >= SMALLEST:
                # (which of them are its own, as for the others, where the camera turned meanwhile: a flat sky beside it keeps its colour as long)
                held = np.median(np.stack([cut[k] for k in np.unique(np.linspace(first, last, min(9, last - first + 1)).astype(int))]), 0)
                return (held, *(own(held, x0, y0, x1, y1, first, last) or (cv2.dilate(core, np.ones((3, 3), np.uint8)) > 0, core)), first, last)
        return None

    def element(cut, x0, y0, x1, y1, start, stop, done, told=False):
        """What this part of the picture holds from frame ``start`` on: when it is there and which pixels are its own, kept as
        an element when it is one. ``cut``: the part, frame by frame; ``done``: the last frame an element before it took;
        ``told``: someone pointed it out at that frame. Returns (the last frame taken, the frame to go on from)."""
        read = pointed(cut, x0, y0, x1, y1, start) if told else found(cut, x0, y0, x1, y1, start, stop, done)
        if read is None:
            return done, start + int(1 / step) + 1
        if not isinstance(read, tuple):
            return read, read + 1
        picture, alpha, core, first, last = read; before = done
        # (and now that its own pixels are known, when again, by them: it is there while its pixels and the rim round them
        # are light and dark in the pattern its picture has. A pattern, not colours: the place behind it changes, and a
        # recording's exposure may drift and take the element's colours with it.)
        rim = (cv2.dilate(core, np.ones((9, 9), np.uint8)) > 0) & ~alpha; both = alpha | rim; light = lambda image: image.sum(2)[both].astype(np.float64)
        shape = light(picture) - light(picture).mean()

        def there(k):
            now = light(cut[k]); now -= now.mean()
            return float((now * shape).sum()) >= 0.5 * np.sqrt(float((now * now).sum()) * float((shape * shape).sum()) + 1e-9)

        while first - 1 in cut and first - 1 > before and there(first - 1):
            first -= 1
        while last + 1 in cut and there(last + 1):
            last += 1
        keep(picture, alpha.astype(np.float32), x0, y0, first, last, told); spans.append((x0, y0, x1, y1, first, last))
        return last, last + 1

    for n in range(1, count + 1):
        ks, rows, cols = np.nonzero(labels == n); y0, y1, x0, x1 = rows.min() * BLOCK, min(H, (rows.max() + 1) * BLOCK), cols.min() * BLOCK, min(W, (cols.max() + 1) * BLOCK)
        cut = {k: whole(k)[y0:y1, x0:x1].copy() for k in range(max(0, ks.min() - int(2 / step)), len(frames))}      # (from two seconds before: it may have come up before the camera turned; to the end: it may stay)
        start, done = ks.min(), -1
        while start <= ks.max():
            covering = [span for span in spans if span[0] < x1 and x0 < span[2] and span[1] < y1 and y0 < span[3] and span[4] <= start <= span[5]]
            if covering:                                     # (already found, from an earlier stretch of blocks, and still there)
                start = max(span[5] for span in covering) + 1; continue
            done, start = element(cut, x0, y0, x1, y1, start, ks.max(), done)
    for told in decided.get("add") or []:                    # something pointed out: a box of the picture and a moment it is there; when it came and went is read from its pixels
        x0, y0, x1, y1 = (round(v * s) for v, s in zip(told["box"], (W, H, W, H))); at = int(np.argmin(np.abs(t - told["at"])))
        element({k: whole(k)[y0:y1, x0:x1].copy() for k in range(len(frames))}, x0, y0, x1, y1, at, len(frames) - 1, -1, told=True)
    (args.build / "overlays.json").write_text(json.dumps({"width": W, "height": H, "elements": listed}) + "\n")
    always = sum(1 for e in listed if e["from"] == 0 and e["to"] is None)
    print(f"{len(listed)} things drawn on the screen: {always} there throughout, {len(listed) - always} part of the time"
          + (f" ({sum(1 for e in listed if 'after' in e)} of them came up on a key)" if any("after" in e for e in listed) else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
