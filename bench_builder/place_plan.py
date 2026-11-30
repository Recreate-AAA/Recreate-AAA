"""Plan views of the contract's ``places`` beside the build's own top-down captures.

A place in the contract is a set of measurements (lanes and widths, frontage setbacks and heights,
landmarks, a route). Drawn to scale from above, it shows the builder at a glance whether its world has
the right shape before any dressing: a four-lane causeway with a median should not come out as a
six-lane boulevard. The build's side comes from ``window.__gbbTopDown`` (render kit
``installTopDownProbe``), captured by the replay once per shot.
"""

from __future__ import annotations

import base64
import io
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SIZE = 512
_ASPHALT, _MARK, _MEDIAN, _GRASS, _WALK = (58, 60, 66), (235, 235, 225), (150, 150, 150), (70, 120, 60), (170, 165, 155)
_FRONTAGE = {"towers": (120, 140, 175), "low_rise": (190, 160, 120), "fence": (110, 110, 110), "hedge": (60, 110, 55),
             "water": (60, 110, 170), "open": (205, 200, 170)}


def _num(value: Any, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) else default


def road_width(road: Mapping[str, Any]) -> float:
    """Kerb-to-kerb plus sidewalks, in metres."""
    median = road.get("median") if isinstance(road.get("median"), Mapping) else {}
    return (_num(road.get("lanes"), 2) * _num(road.get("lane_width_m"), 3.5) + 2 * _num(road.get("shoulder_m"))
            + _num(median.get("width_m")) + 2 * _num(road.get("sidewalk_m")))


def _extent(place: Mapping[str, Any]) -> float:
    """Half the side of the square the plan shows, in metres."""
    road = place.get("road") if isinstance(place.get("road"), Mapping) else {}
    reach = [road_width(road) / 2 + max([_num(f.get("setback_m")) + 20 for f in place.get("frontage") or []
                                         if isinstance(f, Mapping)] or [10])]
    reach += [abs(_num(p.get(k))) + 5 for p in (place.get("route") or []) + (place.get("landmarks") or [])
              if isinstance(p, Mapping) for k in ("x_m", "z_m")]
    if road:
        reach.append(min(_num(road.get("length_m"), 120), 400) / 2)
    interior = place.get("interior") if isinstance(place.get("interior"), Mapping) else {}
    if interior:
        reach.append(max(_num(interior.get("width_m"), 1.5), _num(interior.get("length_m"), 2.5)) * 0.75)
    return max(reach + [5.0])


def _rooms_bounds(place: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    """(min x, min z, max x, max z) of a rooms place: its walls, route and fixtures."""
    from bench_builder.room_plan import wall_segments

    xs, zs = [], []
    for x0, z0, x1, z1 in wall_segments(place):
        xs += [x0, x1]
        zs += [z0, z1]
    for point in (place.get("route") or []) + (place.get("fixtures") or []) + (place.get("openings") or []):
        if isinstance(point, Mapping) and isinstance(point.get("x_m"), (int, float)) and isinstance(point.get("z_m"), (int, float)):
            xs.append(point["x_m"])
            zs.append(point["z_m"])
    return (min(xs), min(zs), max(xs), max(zs)) if xs else None


_OPENING_COLOURS = {"door": (120, 200, 120), "elevator": (90, 170, 240), "stairs": (240, 170, 80),
                    "window": (150, 210, 240)}


def _render_rooms(place: Mapping[str, Any]):
    """A SIZE x SIZE floor plan of a rooms place: north (-Z) up, walls white, openings coloured, the
    route magenta with its start dot and time labels."""
    from PIL import Image, ImageDraw

    from bench_builder.room_plan import heading, wall_segments, well_formed_rooms

    image = Image.new("RGB", (SIZE, SIZE), (32, 34, 38))
    draw = ImageDraw.Draw(image)
    bounds = _rooms_bounds(place)
    if bounds is None:
        draw.text((12, SIZE // 2), "no rooms with numbers yet", fill=(230, 230, 230))
        return image
    min_x, min_z, max_x, max_z = bounds
    span = max(max_x - min_x, max_z - min_z, 4.0) * 1.12
    scale = (SIZE - 48) / span
    centre = ((min_x + max_x) / 2, (min_z + max_z) / 2)

    def px(x: float, z: float) -> tuple[float, float]:
        return SIZE / 2 + (x - centre[0]) * scale, SIZE / 2 + 8 + (z - centre[1]) * scale

    for key, room in well_formed_rooms(place).items():
        half_w, half_l = room["width_m"] / 2, room["length_m"] / 2
        yaw = math.radians(room.get("yaw_deg") or 0.0)
        corners = [px(room["x_m"] + lx * math.cos(yaw) - lz * math.sin(yaw),
                      room["z_m"] + lx * math.sin(yaw) + lz * math.cos(yaw))
                   for lx, lz in ((-half_w, -half_l), (half_w, -half_l), (half_w, half_l), (-half_w, half_l))]
        draw.polygon(corners, fill=(58, 60, 66))
        cx, cy = px(room["x_m"], room["z_m"])
        height = room.get("height_m")
        draw.text((cx - 30, cy - 12), f"{key}\n{room['width_m']:g} x {room['length_m']:g}"
                  + (f" h{height:g}" if isinstance(height, (int, float)) else ""), fill=(200, 205, 215))
    for x0, z0, x1, z1 in wall_segments(place):
        draw.line([px(x0, z0), px(x1, z1)], fill=(240, 240, 235), width=3)
    for opening in place.get("openings") or []:
        if isinstance(opening, Mapping) and isinstance(opening.get("x_m"), (int, float)) and isinstance(opening.get("z_m"), (int, float)):
            cx, cy = px(opening["x_m"], opening["z_m"])
            colour = _OPENING_COLOURS.get(str(opening.get("kind")), (200, 200, 120))
            radius = max(3.0, _num(opening.get("width_m"), 1.0) * scale / 2)
            draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=colour, width=2)
            draw.text((cx + radius + 2, cy - 6), str(opening.get("id", "")), fill=colour)
    for mark in place.get("fixtures") or []:
        if isinstance(mark, Mapping) and isinstance(mark.get("x_m"), (int, float)) and isinstance(mark.get("z_m"), (int, float)):
            cx, cy = px(mark["x_m"], mark["z_m"])
            draw.rectangle([cx - 4, cy - 4, cx + 4, cy + 4], fill=(250, 220, 40))
            draw.text((cx + 6, cy - 6), str(mark.get("id", "")), fill=(250, 220, 40))
    route = sorted((p for p in place.get("route") or [] if isinstance(p, Mapping)
                    and all(isinstance(p.get(k), (int, float)) for k in ("t", "x_m", "z_m"))), key=lambda p: p["t"])
    if len(route) > 1:
        draw.line([px(p["x_m"], p["z_m"]) for p in route], fill=(240, 80, 160), width=2)
    for index, point in enumerate(route):
        cx, cy = px(point["x_m"], point["z_m"])
        dx, dz = heading(point.get("yaw_deg") or 0.0)
        draw.line([(cx, cy), (cx + dx * 12, cy + dz * 12)], fill=(240, 80, 160), width=2)
        draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=(240, 80, 160))
        if index % max(1, len(route) // 12) == 0:
            draw.text((cx + 5, cy + 3), f"{point['t']:g}s", fill=(240, 150, 200))
    bar = 10 ** math.floor(math.log10(max(span / 4, 1)))
    bar = next(b for b in (bar * 5, bar * 2, bar) if b * scale <= SIZE / 4)
    draw.line([(12, SIZE - 14), (12 + bar * scale, SIZE - 14)], fill=(255, 255, 255), width=3)
    draw.text((12, SIZE - 32), f"{bar:g} m", fill=(255, 255, 255))
    draw.text((8, 6), f"{place.get('id', 'place')} (rooms), contract floor plan, -Z up", fill=(230, 230, 230))
    return image


def render_place_plan(place: Mapping[str, Any]):
    """A SIZE x SIZE plan of one place: -Z (forward along the route) is up, +X is right."""
    from PIL import Image, ImageDraw

    if place.get("kind") == "rooms":
        return _render_rooms(place)
    image = Image.new("RGB", (SIZE, SIZE), (32, 34, 38))
    draw = ImageDraw.Draw(image)
    half = _extent(place)
    # The route starts at the origin and runs up the image: place the origin low so the road ahead shows.
    scale = SIZE / (2 * half)
    origin = (SIZE / 2, SIZE * (0.85 if place.get("road") else 0.5))

    def px(x: float, z: float) -> tuple[float, float]:
        return origin[0] + x * scale, origin[1] + z * scale

    road = place.get("road") if isinstance(place.get("road"), Mapping) else {}
    if road:
        length = min(_num(road.get("length_m"), 2 * half), 4 * half)
        lanes, lane = int(_num(road.get("lanes"), 2)), _num(road.get("lane_width_m"), 3.5)
        median = road.get("median") if isinstance(road.get("median"), Mapping) else {}
        mw = _num(median.get("width_m")) if median.get("kind") not in (None, "none") else 0.0
        shoulder, walk = _num(road.get("shoulder_m")), _num(road.get("sidewalk_m"))
        half_road = (lanes * lane + mw) / 2 + shoulder
        if walk:
            for inner, outer in ((-half_road - walk, -half_road), (half_road, half_road + walk)):
                draw.rectangle([px(inner, 0)[0], px(0, -length)[1], px(outer, 0)[0], px(0, 0)[1]], fill=_WALK)
        x0, x1 = px(-half_road, -length)[0], px(half_road, 0)[0]
        draw.rectangle([min(x0, x1), px(0, -length)[1], max(x0, x1), px(0, 0)[1]], fill=_ASPHALT)
        if mw:
            colour = _GRASS if median.get("kind") == "grass" else _MEDIAN
            draw.rectangle([px(-mw / 2, 0)[0], px(0, -length)[1], px(mw / 2, 0)[0], px(0, 0)[1]], fill=colour)
        # Lane lines: lanes split evenly either side of the median when there is one.
        per_side = [lanes // 2, lanes - lanes // 2] if mw else [lanes]
        starts = [-(mw / 2) - per_side[0] * lane, mw / 2] if mw else [-(lanes * lane) / 2]
        for start, count in zip(starts, per_side):
            for index in range(count + 1):
                x = start + index * lane
                edge = index in (0, count)
                top, bottom = px(x, -length), px(x, 0)
                if edge:
                    draw.line([top, bottom], fill=_MARK, width=2)
                else:
                    step = max(4.0, 9 * scale)
                    y = bottom[1]
                    while y > top[1]:
                        draw.line([(top[0], y), (top[0], max(top[1], y - step / 2))], fill=_MARK, width=1)
                        y -= step
        for item in place.get("frontage") or []:
            if not isinstance(item, Mapping):
                continue
            side = -1 if item.get("side") == "left" else 1
            inner = half_road + walk + _num(item.get("setback_m"), 5)
            depth = 6 if item.get("kind") in ("fence", "hedge") else 18
            colour = _FRONTAGE.get(str(item.get("kind")), (150, 150, 150))
            spacing = _num(item.get("spacing_m"))
            if spacing and item.get("kind") in ("towers", "low_rise"):
                z, footprint = 0.0, max(6.0, spacing * 0.7)
                while z > -length:
                    a, b = px(side * inner, z), px(side * (inner + depth), z - footprint)
                    draw.rectangle([min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])], fill=colour)
                    z -= spacing
            else:
                a, b = px(side * inner, 0), px(side * (inner + (1.2 if depth == 6 else depth)), -length)
                draw.rectangle([min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])], fill=colour)
    interior = place.get("interior") if isinstance(place.get("interior"), Mapping) else {}
    if interior:
        w, l = _num(interior.get("width_m"), 1.5), _num(interior.get("length_m"), 2.6)
        draw.rectangle([*px(-w / 2, -l / 2), *px(w / 2, l / 2)], outline=(200, 200, 200), width=2)
        rows = int(_num(interior.get("seat_rows"), 2))
        for row in range(rows):
            z = -l / 2 + (row + 0.5) * l / max(rows, 1)
            for side in (-1, 1):
                draw.rectangle([*px(side * w / 4 - 0.22, z - 0.25), *px(side * w / 4 + 0.22, z + 0.25)],
                               fill=(90, 80, 70))
        for mount in interior.get("camera_mounts") or []:
            if isinstance(mount, Mapping):
                cx, cz = px(_num(mount.get("x")), _num(mount.get("z")))
                draw.ellipse([cx - 5, cz - 5, cx + 5, cz + 5], fill=(250, 220, 40))
                draw.text((cx + 6, cz - 6), str(mount.get("id", "")), fill=(250, 220, 40))
    route = [px(_num(p.get("x_m")), _num(p.get("z_m"))) for p in place.get("route") or [] if isinstance(p, Mapping)]
    if len(route) > 1:
        draw.line(route, fill=(240, 80, 160), width=3)
    for point in route[:1]:
        draw.ellipse([point[0] - 5, point[1] - 5, point[0] + 5, point[1] + 5], fill=(240, 80, 160))
    for mark in place.get("landmarks") or []:
        if isinstance(mark, Mapping):
            cx, cz = px(_num(mark.get("x_m")), _num(mark.get("z_m")))
            draw.rectangle([cx - 4, cz - 4, cx + 4, cz + 4], fill=(255, 255, 255))
            draw.text((cx + 6, cz - 6), str(mark.get("id", "")), fill=(255, 255, 255))
    # Scale bar: the largest round number of metres under a quarter of the image.
    bar = 10 ** math.floor(math.log10(max(half / 2, 1)))
    bar = next(b for b in (bar * 5, bar * 2, bar) if b * scale <= SIZE / 4)
    draw.line([(12, SIZE - 14), (12 + bar * scale, SIZE - 14)], fill=(255, 255, 255), width=3)
    draw.text((12, SIZE - 32), f"{bar:g} m", fill=(255, 255, 255))
    draw.text((8, 6), f"{place.get('id', 'place')} ({place.get('kind', '?')}), contract plan, forward = up",
              fill=(230, 230, 230))
    return image


def decode_data_url(url: str):
    """A PNG/JPEG data URL as a PIL image, or None."""
    from PIL import Image

    if not isinstance(url, str) or "," not in url or not url.startswith("data:image/"):
        return None
    try:
        return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")
    except Exception:  # noqa: BLE001 - a broken capture is just missing
        return None


def layout_sheets(contract: Mapping[str, Any], topdowns: Mapping[str, Path], out: Path) -> list[Path]:
    """One sheet per place: the contract plan, and beside it the build's top-down for each of its shots
    (``topdowns``: shot id -> image path). Places without any capture still get their plan."""
    from PIL import Image, ImageDraw

    out.mkdir(parents=True, exist_ok=True)
    sheets = []
    for place in contract.get("places") or []:
        if not isinstance(place, Mapping) or not place.get("id"):
            continue
        # Gameplay places have no shots: their top-down captures are keyed by the place id.
        captures = [(shot, topdowns[shot]) for shot in [*(place.get("shot_ids") or []), str(place["id"])]
                    if shot in topdowns][:3]
        sheet = Image.new("RGB", (SIZE * (1 + max(1, len(captures))), SIZE), (20, 20, 24))
        sheet.paste(render_place_plan(place), (0, 0))
        draw = ImageDraw.Draw(sheet)
        if not captures:
            draw.text((SIZE + 16, SIZE // 2), "no top-down capture from the build\n(window.__gbbTopDown)",
                      fill=(220, 220, 220))
        for index, (shot, path) in enumerate(captures, start=1):
            try:
                capture = Image.open(path).convert("RGB").resize((SIZE, SIZE))
            except OSError:
                continue
            sheet.paste(capture, (SIZE * index, 0))
            draw.text((SIZE * index + 8, 6), f"build top-down at {shot}", fill=(252, 238, 10))
        path = out / f"layout-{place['id']}.jpg"
        sheet.save(path, quality=88)
        sheets.append(path)
    return sheets
