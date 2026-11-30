"""Room scan: distances to the floor, walls and ceiling of one frame, from relative depth.

A monocular depth model gives inverse depth up to an unknown scale and offset, so it cannot say that a
corridor is 2 m wide. A camera standing on a floor can: with no roll, every floor pixel in an image row is
at the same distance, 1/Z is linear in the row and zero at the horizon, and the same holds for a flat
ceiling. The floor (and ceiling) is also the FARTHEST thing in each row, so the per-row low percentile of
the model's output is a V with its tip at the horizon:

    D = a / Z + b          floor:   D = p_f * (v - v_h) + b      ceiling: D = p_c * (v_h - v) + b

Fitting the two arms gives the horizon ``v_h`` and offset ``b``; the floor slope and the camera height
``h`` give the scale ``a = p_f * f * h / cos(pitch)``. From there every pixel has a position, and the frame
reduces to a fan of ranges, like a 2D lidar: how far the nearest wall or obstacle is in each direction.
Distances are in camera heights (``height_m=1``) or metres (``height_m`` given).

The scan is the same computation on a reference frame and a build frame, so it compares their SPACE and
ignores materials, colour and art style. It needs a visible floor; without one it reports ``no_floor``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

SCAN_ID = "room-scan.v1"
BINS = 9
DEFAULT_HFOV = 70.0
_MIN_FLOOR_ROWS, _MIN_CEILING_ROWS = 8, 6
_ARM_REACH = 0.25          # the viewmodel and HUD sit closer than this many camera heights
_FLOOR_BAND = 0.15         # |height above the floor| that still counts as floor, in camera heights
# Walls are read at eye level. A first-person weapon, hands and floor clutter sit low in the frame and
# would otherwise read as obstacles a couple of metres ahead in every frame of both games.
_BODY_BAND = (0.5, 1.6)
_EYE_LEVEL_DEG = (-14.0, 10.0)   # elevation of the rays that read walls (negative = above the horizon)
_MAX_RANGE = 20.0          # camera heights; beyond this the model's offset error dominates


def _arm(rows, values, tolerance, sign, minimum, least_rise):
    """The longest run of rows ending at the image edge whose values lie on one line.

    The floor reaches the bottom edge and the ceiling the top edge; between them the profile flattens
    where an end wall cuts both off. ``sign`` +1 is the floor arm (rows are ordered edge-last), -1 the
    ceiling arm (edge-first). Returns (slope, intercept, first_row, last_row) or None."""
    import numpy as np

    if len(rows) < minimum:
        return None
    order = np.argsort(rows)
    rows, values = rows[order], values[order]
    if sign < 0:
        rows, values = rows[::-1], values[::-1]   # walk from the far end towards the top edge
    best = None
    for start in range(0, len(rows) - minimum + 1):
        x, y = rows[start:], values[start:]
        slope, intercept = np.polyfit(x, y, 1)
        keep = np.abs(y - (slope * x + intercept)) < tolerance
        if keep.sum() < max(minimum, 0.85 * len(x)):
            continue
        slope, intercept = np.polyfit(x[keep], y[keep], 1)
        if slope * sign <= 0 or abs(slope) * (x.max() - x.min()) < least_rise:
            continue
        best = (float(slope), float(intercept), float(x.min()), float(x.max()))
        break
    return best


def calibrate(raw, *, hfov_deg: float = DEFAULT_HFOV, horizon_y: float | None = None,
              valid=None) -> dict[str, Any]:
    """Horizon, offset and floor slope of a raw inverse-depth map (2D array, larger = nearer).

    ``horizon_y`` (0..1 from the top) fixes the horizon when it is known; ``valid`` masks pixels out."""
    import numpy as np

    depth = np.asarray(raw, float)
    height, width = depth.shape
    if valid is None:
        valid = np.ones_like(depth, bool)
    spread = float(np.percentile(depth[valid], 98) - np.percentile(depth[valid], 2)) if valid.any() else 0.0
    if spread < 1e-6:
        return {"status": "flat"}
    masked = np.where(valid, depth, np.nan)
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # rows that are masked out entirely
        profile = np.nanpercentile(masked, 8, axis=1)
    rows = np.arange(height, dtype=float)
    seen = np.isfinite(profile) & (valid.sum(axis=1) > width * 0.25)
    # The profile's own range sets the scale: a weapon held close stretches the frame's spread, not the floor's.
    swing = float(np.nanmax(profile[seen]) - np.nanmin(profile[seen])) if seen.any() else 0.0
    tolerance = max(0.04 * swing, 0.008 * spread)
    least_rise = max(0.3 * swing, 0.06 * spread)
    low = seen & (rows > height * 0.3)
    floor = _arm(rows[low], profile[low], tolerance, +1, _MIN_FLOOR_ROWS, least_rise)
    if floor is None:
        return {"status": "no_floor"}
    p_floor, q_floor, floor_top, floor_bottom = floor
    high = seen & (rows < min(floor_top, height * 0.7))
    ceiling = _arm(rows[high], profile[high], tolerance, -1, _MIN_CEILING_ROWS, 0.5 * least_rise)
    focal = (width / 2) / math.tan(math.radians(hfov_deg) / 2)
    method, p_ceiling = "floor+ceiling", None
    if horizon_y is not None:
        v_h, method = float(horizon_y) * height, "floor+horizon"
        offset = p_floor * v_h + q_floor
        if ceiling is not None:
            p_ceiling = ceiling[0]
    elif ceiling is not None:
        p_ceiling, q_ceiling = ceiling[0], ceiling[1]
        v_h = (q_ceiling - q_floor) / (p_floor - p_ceiling)
        offset = p_floor * v_h + q_floor
    else:
        # No ceiling in view: the farthest thing in the frame stands in for infinity.
        offset, method = float(np.percentile(depth[valid], 1)) - 0.5 * tolerance, "floor+far"
        v_h = (offset - q_floor) / p_floor
    if not -0.75 * height <= v_h <= 1.75 * height or v_h >= floor_bottom:
        return {"status": "no_floor"}
    pitch = math.atan((height / 2 - v_h) / focal)  # positive: looking down
    floor_rows = int(floor_bottom - floor_top) + 1
    confidence = "medium" if method != "floor+far" and floor_rows >= 15 else "low"
    return {"status": "ok", "method": method, "confidence": confidence, "focal_px": focal,
            "horizon_row": v_h, "offset": offset, "floor_slope": p_floor, "ceiling_slope": p_ceiling,
            "pitch_rad": pitch, "floor_rows": floor_rows, "tolerance": tolerance,
            "floor_span": [floor_top, floor_bottom]}


def positions(raw, calibration: Mapping[str, Any], height_m: float = 1.0):
    """Per pixel: (lateral +right, forward, above floor, known, ray elevation below the horizon in degrees);
    lengths in ``height_m`` units."""
    import numpy as np

    depth = np.asarray(raw, float)
    rows, columns = depth.shape
    focal, pitch = calibration["focal_px"], calibration["pitch_rad"]
    scale = calibration["floor_slope"] * focal * height_m / math.cos(pitch)
    known = depth - calibration["offset"] > scale / (_MAX_RANGE * height_m)
    z = np.where(known, scale / np.maximum(depth - calibration["offset"], 1e-9), np.nan)
    x = (np.arange(columns) + 0.5 - columns / 2)[None, :] / focal
    y = (np.arange(rows) + 0.5 - rows / 2)[:, None] / focal
    cos, sin = math.cos(pitch), math.sin(pitch)
    lateral = z * x
    forward = z * (cos - y * sin)
    above = height_m - z * (y * cos + sin)
    # Elevation of each pixel's ray below the horizon, in degrees (same for every pixel of a row).
    elevation = np.degrees(np.arctan(y) + pitch) * np.ones_like(depth)
    return lateral, forward, above, known, elevation


def scan(raw, *, hfov_deg: float = DEFAULT_HFOV, height_m: float = 1.0, horizon_y: float | None = None,
         valid=None, bins: int = BINS) -> dict[str, Any]:
    """The room scan of one frame (see the module docstring)."""
    import numpy as np

    depth = np.asarray(raw, float)
    if valid is None:
        valid = np.ones_like(depth, bool)
    calibration = calibrate(depth, hfov_deg=hfov_deg, horizon_y=horizon_y, valid=valid)
    if calibration["status"] != "ok":
        return {"id": SCAN_ID, "status": calibration["status"]}
    lateral, forward, above, known, elevation = positions(depth, calibration, height_m)
    reach = np.hypot(lateral, forward)
    usable = valid & known & (forward > 0) & (reach > _ARM_REACH * height_m)
    solid = (usable & (above > _BODY_BAND[0] * height_m) & (above < _BODY_BAND[1] * height_m)
             & (elevation > _EYE_LEVEL_DEG[0]) & (elevation < _EYE_LEVEL_DEG[1]))
    ground = usable & (np.abs(above) <= _FLOOR_BAND * height_m)
    azimuth = np.degrees(np.arctan2(lateral, forward))
    half = hfov_deg / 2
    edges = np.linspace(-half, half, bins + 1)
    ranges, opened = [], []
    for start, end in zip(edges[:-1], edges[1:]):
        wedge = (azimuth >= start) & (azimuth < end)
        hits = reach[wedge & solid]
        if hits.size >= 6:
            ranges.append(round(float(np.percentile(hits, 15)), 2))
            opened.append(False)
        else:
            # Nothing stands in this direction as far as the floor can be seen.
            floor = reach[wedge & ground]
            ranges.append(round(float(np.percentile(floor, 90)), 2) if floor.size >= 6 else None)
            opened.append(True)
    limit = _MAX_RANGE * height_m * 0.9
    for index, value in enumerate(ranges):
        if value is not None and value >= limit:   # too far to tell apart: open as far as the scan reaches
            ranges[index], opened[index] = round(limit, 2), True
    middles = [(a + b) / 2 for a, b in zip(edges[:-1], edges[1:])]

    def side(indices):
        # Along a side wall range * sin(azimuth) is constant: the sideways clearance.
        offsets = [ranges[i] * abs(math.sin(math.radians(middles[i]))) for i in indices
                   if ranges[i] is not None and not opened[i]]
        return round(min(offsets), 2) if offsets else None

    known_ranges = [(r, m) for r, m in zip(ranges, middles) if r is not None]
    longest = max(known_ranges) if known_ranges else None

    ceiling = None
    if calibration["ceiling_slope"]:
        above_camera = calibration["floor_slope"] / -calibration["ceiling_slope"] * height_m
        if 0.05 * height_m < above_camera < 20 * height_m:
            ceiling = round(height_m + above_camera, 2)
    return {"id": SCAN_ID, "status": "ok", "method": calibration["method"],
            "confidence": calibration["confidence"], "unit": "m" if height_m != 1.0 else "camera_heights",
            "hfov_deg": hfov_deg, "horizon_y": round(calibration["horizon_row"] / depth.shape[0], 3),
            "pitch_deg": round(-math.degrees(calibration["pitch_rad"]), 1),
            "azimuths_deg": [round(float(m), 1) for m in middles],
            "ranges": ranges, "open": opened, "forward": ranges[bins // 2],
            "longest": {"range": longest[0], "azimuth_deg": round(float(longest[1]), 1)} if longest else None,
            "left": side((0, 1)), "right": side((bins - 2, bins - 1)), "ceiling": ceiling,
            "floor_rows": calibration["floor_rows"]}


def compare_scans(reference: Mapping[str, Any], build: Mapping[str, Any]) -> dict[str, Any]:
    """How alike two scans are: 1 = the same free space in every direction, 0 = at least 2x off."""
    if reference.get("status") != "ok" or build.get("status") != "ok":
        return {"status": "unmeasured",
                "reason": f"reference {reference.get('status')}, build {build.get('status')}"}
    scores, ratios = [], []
    for ref, got, ref_open, got_open in zip(reference["ranges"], build["ranges"], reference["open"], build["open"]):
        if ref is None or got is None:
            continue
        if ref_open and got_open:
            scores.append(1.0)
            continue
        # An open direction is a lower bound: a wall beyond it is still consistent.
        if ref_open and got >= ref or got_open and ref >= got:
            scores.append(1.0)
            continue
        ratio = got / ref
        ratios.append(ratio)
        # Within 25% counts as the same; 2.8x apart counts as a different place.
        scores.append(min(1.0, max(0.0, 1.0 - (abs(math.log2(ratio)) - 0.32) / 1.17)))
    if len(scores) < 3:
        return {"status": "unmeasured", "reason": "fewer than three comparable directions"}
    confidence = "medium" if reference["confidence"] == build["confidence"] == "medium" else "low"
    result = {"status": "ok", "score": round(sum(scores) / len(scores), 3), "directions": len(scores),
              "confidence": confidence,
              "pitch_difference_deg": round(build["pitch_deg"] - reference["pitch_deg"], 1)}
    for key in ("forward", "left", "right", "ceiling"):
        if reference.get(key) and build.get(key):
            result[f"{key}_ratio"] = round(build[key] / reference[key], 2)
    return result


def describe(scan_result: Mapping[str, Any]) -> str:
    """One line a person or an agent can read: 'ahead 6.2, left wall 1.1, right wall 1.3, ceiling 2.9 m'."""
    if scan_result.get("status") != "ok":
        return f"not measured ({scan_result.get('status')})"
    unit = " m" if scan_result["unit"] == "m" else " camera heights"
    parts = [f"{label} {scan_result[key]:g}{unit}" for key, label in
             (("forward", "ahead"), ("left", "left clearance"), ("right", "right clearance"), ("ceiling", "ceiling"))
             if scan_result.get(key) is not None]
    longest = scan_result.get("longest")
    if longest and scan_result.get("forward") is not None and longest["range"] > 1.3 * scan_result["forward"]:
        parts.append(f"longest sightline {longest['range']:g}{unit} at {longest['azimuth_deg']:+g} deg")
    return (", ".join(parts) if parts else "open floor") + f", looking {abs(scan_result['pitch_deg']):g} deg " + (
        "down" if scan_result["pitch_deg"] < 0 else "up")


def top_down(raw, scan_result: Mapping[str, Any], *, height_m: float = 1.0, horizon_y: float | None = None,
             valid=None, size: int = 384, extent: float | None = None):
    """A plan view of what one frame shows (camera at the bottom centre looking up): floor grey, walls and
    obstacles white, with a metre (or camera-height) grid. PIL image, or None when the frame has no scan."""
    import numpy as np
    from PIL import Image, ImageDraw

    if scan_result.get("status") != "ok":
        return None
    depth = np.asarray(raw, float)
    if valid is None:
        valid = np.ones_like(depth, bool)
    calibration = calibrate(depth, hfov_deg=scan_result["hfov_deg"],
                            horizon_y=horizon_y if horizon_y is not None else scan_result["horizon_y"], valid=valid)
    if calibration["status"] != "ok":
        return None
    lateral, forward, above, known, elevation = positions(depth, calibration, height_m)
    usable = valid & known & (forward > _ARM_REACH * height_m)
    finite = [r for r in scan_result["ranges"] if r is not None]
    extent = extent or min(max(finite + [4 * height_m]) * 1.25, _MAX_RANGE * height_m)
    scale = size / extent
    image = Image.new("RGB", (size, size), (18, 20, 24))
    draw = ImageDraw.Draw(image)
    step = next(s for s in (0.5, 1, 2, 5, 10, 20, 50) if extent / s <= 10) * (1 if height_m != 1.0 else 1)
    for k in range(1, int(extent / step) + 1):
        radius = k * step * scale
        draw.arc([size / 2 - radius, size - radius, size / 2 + radius, size + radius], 180, 360, fill=(52, 56, 64))
        draw.text((size / 2 + 3, size - radius - 11), f"{k * step:g}", fill=(120, 126, 138))
    pixels = image.load()
    px = np.round(size / 2 + lateral * scale)
    py = np.round(size - 1 - forward * scale)
    inside = usable & (px >= 0) & (px < size) & (py >= 0) & (py < size)
    for kind, colour in ((np.abs(above) <= _FLOOR_BAND * height_m, (86, 92, 100)),
                         ((above > _BODY_BAND[0] * height_m) & (above < _BODY_BAND[1] * height_m)
                          & (elevation > _EYE_LEVEL_DEG[0]) & (elevation < _EYE_LEVEL_DEG[1]), (240, 240, 235))):
        ys, xs = np.nonzero(inside & kind)
        for cx, cy in zip(px[ys, xs].astype(int), py[ys, xs].astype(int)):
            for dx in (0, 1):
                for dy in (0, 1):
                    if cx + dx < size and cy + dy < size:
                        pixels[cx + dx, cy + dy] = colour
    draw.polygon([(size / 2 - 5, size - 1), (size / 2 + 5, size - 1), (size / 2, size - 11)], fill=(250, 220, 40))
    return image


def masked_out(frame, masks: Sequence[Sequence[float]] = ()):
    """Validity mask for a frame at scan resolution: False inside ``masks`` (normalised x0,y0,x1,y1) and
    where the frame is a flat black block (recording privacy masks)."""
    import numpy as np
    from PIL import Image, ImageFilter

    grey = frame.convert("L")
    dark = np.asarray(grey.filter(ImageFilter.MaxFilter(9)), float) <= 6
    valid = ~dark
    height, width = valid.shape
    for x0, y0, x1, y1 in masks:
        valid[int(y0 * height):int(math.ceil(y1 * height)), int(x0 * width):int(math.ceil(x1 * width))] = False
    return valid


def resize_mask(valid, shape):
    import numpy as np
    from PIL import Image

    image = Image.fromarray((np.asarray(valid) * 255).astype("uint8")).resize((shape[1], shape[0]), Image.NEAREST)
    return np.asarray(image) > 127


def _median(values: Sequence[float]) -> float | None:
    ordered = sorted(v for v in values if v is not None)
    return round(ordered[len(ordered) // 2], 2) if ordered else None


def segment_track(rows: Sequence[Mapping[str, Any]], *, tolerance: float = 0.45, minimum: int = 5,
                  gap: int = 4) -> list[dict[str, Any]]:
    """A per-second space track boiled down to the stretches where the space stays the same.

    A walk through a building is a handful of rooms, not 360 separate readings: while the side-to-side
    width holds steady the camera is in one corridor or room, and a lasting change starts the next. Sizes
    come from the confident readings (floor and ceiling both found) when a stretch has any; single odd
    seconds do not split a stretch. Each segment gives the seconds it covers, the median width, side
    clearances and ceiling, and how far the camera could see, so a floor plan can be drafted from a dozen
    lines. ``gap`` or more seconds with no floor in view (close-ups, a wall, a menu) are a ``no_floor``
    segment."""
    def width(row: Mapping[str, Any]) -> float | None:
        left, right = row.get("left_m"), row.get("right_m")
        return left + right if isinstance(left, (int, float)) and isinstance(right, (int, float)) else None

    ordered = sorted((r for r in rows if isinstance(r.get("t"), (int, float))), key=lambda r: r["t"])
    sure = [r for r in ordered if r.get("status") == "ok" and r.get("confidence") == "medium"]
    # Outdoors nothing has a ceiling, so nothing is "medium": fall back to every measured second.
    trusted_level = "medium" if len(sure) >= 0.15 * max(1, len(ordered)) else None

    def trusted(row: Mapping[str, Any]) -> bool:
        return row.get("status") == "ok" and (trusted_level is None or row.get("confidence") == trusted_level)

    groups: list[dict[str, Any]] = []
    blind = 0       # consecutive seconds with no floor
    odd: list[Mapping[str, Any]] = []   # trusted rows that disagree with the current stretch, not yet a new one
    for row in ordered:
        if row.get("status") != "ok":
            blind += 1
            if blind == gap and groups and groups[-1]["kind"] == "space":
                # The blind seconds so far were filed with the stretch before: they open the no-floor one.
                taken = [r for r in groups[-1]["rows"][-(gap - 1):] if r.get("status") != "ok"]
                groups[-1]["rows"] = [r for r in groups[-1]["rows"] if r not in taken]
                groups.append({"kind": "no_floor", "rows": taken})
            if not groups:
                groups.append({"kind": "no_floor", "rows": []})
            groups[-1]["rows"].append(row)
            continue
        blind = 0
        if not groups or groups[-1]["kind"] == "no_floor":
            groups.append({"kind": "space", "rows": [row]})
            odd = []
            continue
        current = groups[-1]
        reference = _median([width(r) for r in current["rows"] if trusted(r)][-8:])
        value = width(row) if trusted(row) else None
        if value is not None and reference is not None and abs(math.log(max(value, 0.05) / max(reference, 0.05))) > math.log(1 + tolerance):
            odd.append(row)
            # Three confident seconds in a row that agree with each other and not with the stretch: a new space.
            if len(odd) >= 3:
                # Everything from the first of them on belongs to the new space.
                moved = [r for r in current["rows"] if r["t"] >= odd[0]["t"]]
                current["rows"] = [r for r in current["rows"] if r["t"] < odd[0]["t"]]
                groups.append({"kind": "space", "rows": [*moved, row]})
                odd = []
            else:
                current["rows"].append(row)
            continue
        if value is not None:
            odd = []
        current["rows"].append(row)
    merged: list[dict[str, Any]] = []
    for group in groups:
        if not group["rows"]:
            continue
        if merged and len(group["rows"]) < minimum and group["kind"] == "space" and merged[-1]["kind"] == "space":
            merged[-1]["rows"].extend(group["rows"])
        else:
            merged.append(group)
    segments = []
    for group in merged:
        rows_here = sorted(group["rows"], key=lambda r: r["t"])
        measured = [r for r in rows_here if r.get("status") == "ok"]
        segment: dict[str, Any] = {"start": rows_here[0]["t"], "end": rows_here[-1]["t"], "seconds": len(rows_here),
                                   "measured": len(measured)}
        best = [r for r in measured if trusted(r)] or measured
        if group["kind"] == "no_floor" or not best:
            segments.append({**segment, "kind": "no_floor"})
            continue
        span = _median([width(r) for r in best])
        reach = sorted((r.get("longest_m") or r.get("forward_m") or 0) for r in best)
        sight = reach[min(len(reach) - 1, int(len(reach) * 0.8))]
        segment.update(kind="corridor" if span is not None and sight > 2.5 * span else "room" if span is not None else "open",
                       width_m=span, left_m=_median([r.get("left_m") for r in best]),
                       right_m=_median([r.get("right_m") for r in best]),
                       ceiling_m=_median([r.get("ceiling_m") for r in best]),
                       forward_m=_median([r.get("forward_m") for r in best]), sightline_m=round(sight, 2),
                       confident_readings=sum(r.get("confidence") == "medium" for r in measured))
        segments.append(segment)
    return segments
