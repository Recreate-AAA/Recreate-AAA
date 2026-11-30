"""Floor plans in the contract: rooms, the openings between them, and the player's route through them.

A walkthrough video shows rooms one view at a time, and a builder working from words invents a
different building: a 4 m corridor becomes a hall, a door ends up five metres from where the player
stops. A place of kind ``rooms`` pins the plan down in metres:

    rooms     [{id, x_m, z_m, width_m, length_m, height_m, yaw_deg?}]   centre, X extent, Z extent
    openings  [{id, kind, rooms: [a, b | "outside"], x_m, z_m, width_m, height_m?}]
    route     [{t, x_m, z_m, yaw_deg}]    where the camera is over time; yaw 0 faces -Z, + turns right
    views     [{t, forward_m, left_m, right_m, ceiling_m}]   measure_room readings behind the plan

in the place's frame (origin where the player enters, -Z the way they first face, +X to their right).
Every ``yaw_deg`` is a heading, clockwise seen from above, the same as the scene probe's ``camera.yaw_deg``.
This module checks that a plan is self-consistent (openings sit on walls, every room can be reached,
the route stays inside rooms and only changes room through an opening, and the plan agrees with its
own measured views) and casts rays through it, so the same numbers can be asked of a build.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

OPENING_KINDS = {"door", "doorway", "arch", "elevator", "stairs", "window", "gap"}
OUTSIDE = "outside"
_ROOM_RANGES = {"width_m": (0.5, 400), "length_m": (0.5, 400), "height_m": (1.6, 60)}
_ON_WALL_M = 0.6        # an opening this close to a room's wall is on it
_INSIDE_MARGIN_M = 0.35
_VIEW_FACTOR = 1.7      # plan and measured view may differ by this factor before it is reported
DEFAULT_OPENING_HEIGHT = 2.1


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _local(room: Mapping[str, Any], x: float, z: float) -> tuple[float, float]:
    """A place point in the room's own axes (centre at 0, 0)."""
    dx, dz = x - room["x_m"], z - room["z_m"]
    yaw = math.radians(room.get("yaw_deg") or 0.0)
    return dx * math.cos(yaw) + dz * math.sin(yaw), -dx * math.sin(yaw) + dz * math.cos(yaw)


def _world(room: Mapping[str, Any], lx: float, lz: float) -> tuple[float, float]:
    yaw = math.radians(room.get("yaw_deg") or 0.0)
    return (room["x_m"] + lx * math.cos(yaw) - lz * math.sin(yaw),
            room["z_m"] + lx * math.sin(yaw) + lz * math.cos(yaw))


def contains(room: Mapping[str, Any], x: float, z: float, margin: float = 0.0) -> bool:
    lx, lz = _local(room, x, z)
    return abs(lx) <= room["width_m"] / 2 + margin and abs(lz) <= room["length_m"] / 2 + margin


def wall_distance(room: Mapping[str, Any], x: float, z: float) -> float:
    """Distance from a point to the room's nearest wall line (0 on the wall)."""
    lx, lz = _local(room, x, z)
    half_w, half_l = room["width_m"] / 2, room["length_m"] / 2
    outside = math.hypot(max(abs(lx) - half_w, 0.0), max(abs(lz) - half_l, 0.0))
    if outside > 0:
        return outside
    return min(half_w - abs(lx), half_l - abs(lz))


def well_formed_rooms(place: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The rooms of a place that have every number needed to do geometry, by id."""
    rooms = {}
    for room in place.get("rooms") or []:
        if (isinstance(room, Mapping) and room.get("id") and all(_number(room.get(k)) for k in
                                                                 ("x_m", "z_m", "width_m", "length_m"))
                and room["width_m"] > 0 and room["length_m"] > 0):
            rooms[str(room["id"])] = dict(room)
    return rooms


def room_at(place: Mapping[str, Any], x: float, z: float, margin: float = _INSIDE_MARGIN_M) -> str | None:
    """The id of the room a point is in: strictly inside first, then within ``margin`` of one."""
    rooms = well_formed_rooms(place)
    for tolerance in (0.0, margin):
        for key, room in rooms.items():
            if contains(room, x, z, tolerance):
                return key
    return None


def _openings(place: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [dict(o) for o in place.get("openings") or []
            if isinstance(o, Mapping) and _number(o.get("x_m")) and _number(o.get("z_m"))
            and _number(o.get("width_m")) and o["width_m"] > 0]


def wall_segments(place: Mapping[str, Any]) -> list[tuple[float, float, float, float]]:
    """Every solid stretch of wall as (x0, z0, x1, z1): each room's four sides with its openings cut out."""
    segments = []
    openings = _openings(place)
    for room in well_formed_rooms(place).values():
        half_w, half_l = room["width_m"] / 2, room["length_m"] / 2
        corners = [(-half_w, -half_l), (half_w, -half_l), (half_w, half_l), (-half_w, half_l)]
        for (ax, az), (bx, bz) in zip(corners, corners[1:] + corners[:1]):
            length = math.hypot(bx - ax, bz - az)
            ux, uz = (bx - ax) / length, (bz - az) / length
            gaps = []
            for opening in openings:
                lx, lz = _local(room, opening["x_m"], opening["z_m"])
                along = (lx - ax) * ux + (lz - az) * uz
                across = abs((lx - ax) * -uz + (lz - az) * ux)
                if across <= _ON_WALL_M and -opening["width_m"] / 2 < along < length + opening["width_m"] / 2:
                    gaps.append((max(0.0, along - opening["width_m"] / 2), min(length, along + opening["width_m"] / 2)))
            cursor = 0.0
            for start, end in sorted(gaps):
                if start > cursor + 1e-6:
                    segments.append((*_world(room, ax + ux * cursor, az + uz * cursor),
                                     *_world(room, ax + ux * start, az + uz * start)))
                cursor = max(cursor, end)
            if cursor < length - 1e-6:
                segments.append((*_world(room, ax + ux * cursor, az + uz * cursor), *_world(room, bx, bz)))
    return segments


def heading(yaw_deg: float, azimuth_deg: float = 0.0) -> tuple[float, float]:
    """Unit (x, z) direction for a heading (0 faces -Z, positive turns right) plus an azimuth to the right."""
    angle = math.radians(yaw_deg + azimuth_deg)
    return math.sin(angle), -math.cos(angle)


def cast(segments: Sequence[tuple[float, float, float, float]], x: float, z: float, yaw_deg: float,
         azimuth_deg: float = 0.0, limit: float = 200.0) -> float | None:
    """Distance from (x, z) to the first wall along a direction, or None when nothing is hit."""
    dx, dz = heading(yaw_deg, azimuth_deg)
    best = None
    for x0, z0, x1, z1 in segments:
        ex, ez = x1 - x0, z1 - z0
        denominator = dx * ez - dz * ex
        if abs(denominator) < 1e-9:
            continue
        t = ((x0 - x) * ez - (z0 - z) * ex) / denominator
        s = ((x0 - x) * dz - (z0 - z) * dx) / denominator
        if t > 1e-6 and -1e-6 <= s <= 1 + 1e-6 and t <= limit and (best is None or t < best):
            best = t
    return best


def pose_at(route: Sequence[Mapping[str, Any]], t: float) -> dict[str, float] | None:
    """The route's position and yaw at ``t`` (linear between points, held at the ends)."""
    points = sorted((p for p in route if isinstance(p, Mapping) and all(_number(p.get(k)) for k in ("t", "x_m", "z_m"))),
                    key=lambda p: p["t"])
    if not points:
        return None
    if t <= points[0]["t"]:
        first = points[0]
        return {"x_m": first["x_m"], "z_m": first["z_m"], "yaw_deg": first.get("yaw_deg") or 0.0}
    for a, b in zip(points, points[1:]):
        if a["t"] <= t <= b["t"]:
            k = (t - a["t"]) / (b["t"] - a["t"]) if b["t"] > a["t"] else 0.0
            ya, yb = a.get("yaw_deg") or 0.0, b.get("yaw_deg") or 0.0
            turn = (yb - ya + 180) % 360 - 180
            return {"x_m": a["x_m"] + (b["x_m"] - a["x_m"]) * k, "z_m": a["z_m"] + (b["z_m"] - a["z_m"]) * k,
                    "yaw_deg": ya + turn * k}
    last = points[-1]
    return {"x_m": last["x_m"], "z_m": last["z_m"], "yaw_deg": last.get("yaw_deg") or 0.0}


def expected_view(place: Mapping[str, Any], t: float, hfov_deg: float = 80.0, bins: int = 9) -> dict[str, Any] | None:
    """What the plan says the camera sees at ``t``, in the terms ``measure_room`` reports: ``forward_m``
    along the view centre, ``left_m`` / ``right_m`` sideways clearance read from the outer directions of
    the field of view (range x sin azimuth, as the scan does), and ``longest_m`` the longest sightline."""
    pose = pose_at(place.get("route") or [], t)
    if pose is None:
        return None
    segments = wall_segments(place)
    view = {"t": t, **{k: round(v, 2) for k, v in pose.items()}, "room": room_at(place, pose["x_m"], pose["z_m"])}
    step = hfov_deg / bins
    azimuths = [-hfov_deg / 2 + step * (index + 0.5) for index in range(bins)]
    ranges = [cast(segments, pose["x_m"], pose["z_m"], pose["yaw_deg"], azimuth) for azimuth in azimuths]

    def clearance(indices: Sequence[int]) -> float | None:
        offsets = [ranges[i] * abs(math.sin(math.radians(azimuths[i]))) for i in indices if ranges[i] is not None]
        return round(min(offsets), 2) if offsets else None

    hits = [r for r in ranges if r is not None]
    view.update(forward_m=round(ranges[bins // 2], 2) if ranges[bins // 2] is not None else None,
                left_m=clearance((0, 1)), right_m=clearance((bins - 2, bins - 1)),
                # A ray that leaves through an opening sees further than any wall in the plan.
                longest_m=round(max(hits), 2) if len(hits) == len(ranges) else None)
    room = well_formed_rooms(place).get(view["room"] or "")
    view["ceiling_m"] = room.get("height_m") if room else None
    return view


def plan_pending(label: str, place: Mapping[str, Any], hfov_deg: float = 80.0,
                 track: Sequence[Mapping[str, Any]] | None = None) -> list[str]:
    """What is wrong with a ``rooms`` place, as messages for the Video Agent (empty when it holds up)."""
    pending: list[str] = []
    listed = place.get("rooms")
    if not isinstance(listed, list) or not listed:
        return [f"{label}: a rooms place lists its rooms with x_m, z_m, width_m, length_m and height_m "
                "(measure them with measure_room)"]
    ids: set[str] = set()
    for index, room in enumerate(listed):
        name = f"{label}.rooms[{index}]" if not isinstance(room, Mapping) or not room.get("id") else f"{label}.{room['id']}"
        if not isinstance(room, Mapping) or not room.get("id"):
            pending.append(f"{name}: a room is an object with an id")
            continue
        if str(room["id"]) in ids or str(room["id"]) == OUTSIDE:
            pending.append(f"{name}: room ids are unique (and never '{OUTSIDE}')")
        ids.add(str(room["id"]))
        if not all(_number(room.get(k)) for k in ("x_m", "z_m")):
            pending.append(f"{name}: x_m and z_m are the room's centre in the place frame")
        for key, (low, high) in _ROOM_RANGES.items():
            value = room.get(key)
            if not _number(value) or not low <= value <= high:
                pending.append(f"{name}: {key} {value!r} must be a number of metres in {low:g}..{high:g}")
    rooms = well_formed_rooms(place)
    names = list(rooms)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ra, rb = rooms[a], rooms[b]
            if ra.get("yaw_deg") or rb.get("yaw_deg"):
                continue
            overlap_x = min(ra["x_m"] + ra["width_m"] / 2, rb["x_m"] + rb["width_m"] / 2) - max(
                ra["x_m"] - ra["width_m"] / 2, rb["x_m"] - rb["width_m"] / 2)
            overlap_z = min(ra["z_m"] + ra["length_m"] / 2, rb["z_m"] + rb["length_m"] / 2) - max(
                ra["z_m"] - ra["length_m"] / 2, rb["z_m"] - rb["length_m"] / 2)
            if overlap_x > 0.5 and overlap_z > 0.5:
                pending.append(f"{label}: rooms `{a}` and `{b}` overlap by {overlap_x:.1f} x {overlap_z:.1f} m; "
                               "rooms share a wall, they do not overlap")
    links: dict[str, set[str]] = {key: set() for key in rooms}
    for index, opening in enumerate(place.get("openings") or []):
        name = (f"{label}.openings[{index}]" if not isinstance(opening, Mapping) or not opening.get("id")
                else f"{label}.{opening['id']}")
        if not isinstance(opening, Mapping):
            pending.append(f"{name}: an opening is an object")
            continue
        if opening.get("kind") not in OPENING_KINDS:
            pending.append(f"{name}: kind is one of {', '.join(sorted(OPENING_KINDS))}")
        between = opening.get("rooms")
        if (not isinstance(between, list) or len(between) != 2
                or any(str(r) not in rooms and r != OUTSIDE for r in between) or between[0] == between[1]):
            pending.append(f"{name}: rooms names the two rooms it joins (the second may be '{OUTSIDE}')")
            continue
        if not all(_number(opening.get(k)) for k in ("x_m", "z_m", "width_m")) or not 0.3 <= opening["width_m"] <= 30:
            pending.append(f"{name}: x_m, z_m (its centre on the wall) and width_m (0.3..30 m) are numbers")
            continue
        for key in between:
            if key != OUTSIDE:
                gap = wall_distance(rooms[str(key)], opening["x_m"], opening["z_m"])
                if gap > _ON_WALL_M:
                    pending.append(f"{name}: is {gap:.1f} m from the nearest wall of `{key}`; an opening sits on "
                                   "the wall of each room it joins")
        a, b = (str(r) for r in between)
        if a in links and b in links:
            links[a].add(b)
            links[b].add(a)
    if len(rooms) > 1:
        reached, queue = {names[0]}, [names[0]]
        while queue:
            for neighbour in links[queue.pop()]:
                if neighbour not in reached:
                    reached.add(neighbour)
                    queue.append(neighbour)
        cut_off = [key for key in names if key not in reached]
        if cut_off:
            pending.append(f"{label}: no chain of openings leads from `{names[0]}` to "
                           f"{', '.join(f'`{k}`' for k in cut_off[:5])}; add the openings between rooms")
    pending.extend(_route_pending(label, place, rooms, links))
    pending.extend(_view_pending(label, place, hfov_deg, len(rooms), track))
    return pending


def _route_pending(label: str, place: Mapping[str, Any], rooms: Mapping[str, Mapping[str, Any]],
                   links: Mapping[str, set[str]]) -> list[str]:
    route = [p for p in place.get("route") or [] if isinstance(p, Mapping)
             and all(_number(p.get(k)) for k in ("t", "x_m", "z_m"))]
    if len(route) < 2:
        return [f"{label}: route needs at least two points {{t, x_m, z_m, yaw_deg}}: where the camera is when "
                "it enters, at each turn and doorway, and where it ends"]
    problems, previous, before = [], None, None
    for point in sorted(route, key=lambda p: p["t"]):
        if before is not None and point["t"] > before["t"]:
            moved = math.hypot(point["x_m"] - before["x_m"], point["z_m"] - before["z_m"])
            if moved / (point["t"] - before["t"]) > _MAX_SPEED_MPS:
                problems.append(f"{label}: the route covers {moved:.0f} m between t={before['t']:g} and "
                                f"t={point['t']:g} ({moved / (point['t'] - before['t']):.0f} m/s); check the scale "
                                "or add the points in between")
        before = point
        here = room_at(place, point["x_m"], point["z_m"])
        if here is None:
            problems.append(f"{label}: route point t={point['t']:g} ({point['x_m']:g}, {point['z_m']:g}) is inside "
                            "no room; widen a room or move the point")
        elif previous is not None and here != previous and here not in links.get(previous, ()):
            problems.append(f"{label}: the route goes from `{previous}` to `{here}` at t={point['t']:g} but no "
                            "opening joins them")
        previous = here or previous
    return problems[:6] + ([f"{label}: and {len(problems) - 6} more route problems"] if len(problems) > 6 else [])


_MAX_SPEED_MPS = 9.0    # a route faster than a sprint is a wrong scale or a missing point


_DISPUTE_SHARE = 0.15   # of a place's measured seconds may contradict the plan before it blocks the hand-off


def _view_pending(label: str, place: Mapping[str, Any], hfov_deg: float, rooms: int,
                  track: Sequence[Mapping[str, Any]] | None = None) -> list[str]:
    """Disagreements between plan and footage that must be fixed before the plan is handed on."""
    return _view_findings(label, place, hfov_deg, rooms, track)[0]


def plan_disputes(label: str, place: Mapping[str, Any], hfov_deg: float = 80.0,
                  track: Sequence[Mapping[str, Any]] | None = None) -> list[str]:
    """Disagreements that are handed on instead of blocking: a few seconds where the frames see past a
    planned wall, and rooms whose readings come out narrower than drawn (furniture and people shorten a
    reading as well as a wall does). The scan is a single-frame estimate and about one confident reading
    in five is wrong in dark scenes, so demanding zero disagreement stalls the analysis on the
    instrument's own noise. The build is measured against the frames themselves, which settles these."""
    rooms = [r for r in place.get("rooms") or [] if isinstance(r, Mapping)]
    return _view_findings(label, place, hfov_deg, len(rooms), track)[1]


def _view_findings(label: str, place: Mapping[str, Any], hfov_deg: float, rooms: int,
                   track: Sequence[Mapping[str, Any]] | None = None) -> tuple[list[str], list[str]]:
    """The plan against the measurements of the footage: (blocking lines, handed-on disputes).

    ``track`` is the per-second space track (``scan_walkthrough``); the place's own ``views`` are added to
    it. A frame cannot see through a wall: where a reading shows open space well beyond the plan's wall,
    the plan (or the route's position or heading then) is wrong. Track rows are single noisy frames, so a
    contradiction is reported when it holds for at least two readings in a row, as one line per stretch.
    The reverse is weaker, because a person or a crate also shortens a reading, so a room is called too
    wide only when the readings taken in it agree."""
    spans = time_spans(place)
    dense = [row for row in track or [] if isinstance(row, Mapping) and _number(row.get("t"))
             and row.get("confidence") == "medium" and any(a <= row["t"] <= b for a, b in spans)]
    # A stretch the plan cannot explain for a stated reason (a window, a mirror, a depth model fooled by a
    # screen) may be set aside, but not most of the place: then it is the plan that is wrong.
    waived = [(float(e["start"]), float(e["end"])) for e in place.get("measurement_exceptions") or []
              if isinstance(e, Mapping) and _number(e.get("start")) and _number(e.get("end"))
              and str(e.get("reason") or "").strip()]
    excused = [row for row in dense if any(a <= row["t"] <= b for a, b in waived)]
    # A place with a handful of measured seconds (a lift cabin) may still excuse a few of them.
    if dense and len(excused) > max(3, 0.25 * len(dense)):
        return [f"{label}: measurement_exceptions set aside {len(excused)} of {len(dense)} measured seconds; at most "
                "a quarter of a place (or three seconds of a briefly seen one) may be excused. Fix the plan and "
                "the route instead"], []
    measured_seconds = len(dense)
    dense = [row for row in dense if not any(a <= row["t"] <= b for a, b in waived)]
    own = [v for v in place.get("views") or [] if isinstance(v, Mapping) and _number(v.get("t"))]
    if not dense and not place.get("views_unavailable"):
        wanted = max(2, rooms)
        if len(own) < wanted:
            return [f"{label}: call scan_walkthrough once for the video (it saves the per-second space track "
                    f"the plan is checked against), or give views at least {wanted} measure_room readings "
                    "{t, forward_m, left_m, right_m, ceiling_m}; or set views_unavailable to the reason no frame "
                    "here shows a floor"], []
    readings = sorted([(float(v["t"]), v, True) for v in own] + [(float(r["t"]), r, False) for r in dense],
                      key=lambda item: item[0])
    through: dict[str, list[tuple[float, float, float, dict, bool]]] = {}
    sides: dict[str, list[tuple[float, float]]] = {}
    for t, view, chosen in readings:
        expected = expected_view(place, t, hfov_deg)
        if expected is None:
            continue
        for key in ("forward_m", "left_m", "right_m"):
            measured, planned = view.get(key), expected.get(key)
            if not _number(measured) or measured <= 0 or not planned:
                through.setdefault(key, []).append((t, 0.0, 0.0, expected, False))   # breaks a stretch
                continue
            if measured > planned * _VIEW_FACTOR and measured - planned > 1.0:
                through.setdefault(key, []).append((t, measured, planned, expected, True))
            else:
                through.setdefault(key, []).append((t, measured, planned, expected, False))
                if key != "forward_m" and expected["room"]:
                    sides.setdefault(expected["room"], []).append((measured, planned))
    chosen_times = {t for t, _view, chosen in readings if chosen}
    problems: list[tuple[float, str]] = []
    narrower: list[str] = []
    seen_through: float = 0
    words = {"forward_m": "ahead", "left_m": "to the left", "right_m": "to the right"}
    for key, rows in through.items():
        stretch: list[tuple[float, float, float, dict, bool]] = []
        for row in [*rows, (math.inf, 0.0, 0.0, {}, False)]:
            if row[4] and (not stretch or row[0] - stretch[-1][0] <= 3.0):
                stretch.append(row)
                continue
            if stretch and (len(stretch) >= 2 or stretch[0][0] in chosen_times):
                first, last = stretch[0], stretch[-1]
                measured = sorted(r[1] for r in stretch)[len(stretch) // 2]
                planned = sorted(r[2] for r in stretch)[len(stretch) // 2]
                when = (f"t={first[0]:g}" if len(stretch) == 1 else
                        f"t={first[0]:g}-{last[0]:g} ({len(stretch)} readings)")
                pose = first[3]
                # A reading the analyst chose to record is theirs to reconcile; only the automatic track is noisy.
                seen_through += math.inf if any(r[0] in chosen_times for r in stretch) else len(stretch)
                problems.append((-len(stretch), (
                    f"{label}: at {when} the frames see about {measured:g} m {words[key]}, but the plan puts a wall "
                    f"{planned:g} m {words[key]} of the route (there: {pose['x_m']:g}, {pose['z_m']:g} facing "
                    f"{pose['yaw_deg']:g} deg, room `{pose['room']}`): the camera would see through it. Give the "
                    "route the position and heading the frames show then, or move the wall")))
            stretch = [row] if row[4] else []
    for room, pairs in sides.items():
        ratios = sorted(planned / measured for measured, planned in pairs)
        if len(ratios) >= 3 and ratios[len(ratios) // 2] > _VIEW_FACTOR:
            measured = sorted(m for m, _ in pairs)[len(pairs) // 2]
            planned = sorted(p for _, p in pairs)[len(pairs) // 2]
            narrower.append(f"{label}: {len(pairs)} readings in `{room}` put the side walls about "
                            f"{measured:g} m away, the plan about {planned:g} m: the room is narrower than drawn, "
                            "the route is off its axis, or furniture stands between the camera and the walls")
    lines = [text for _weight, text in sorted(problems)]
    # Frames that see past a planned wall block the hand-off only when there are many of them: a few
    # seconds are within what the scan gets wrong by itself.
    if seen_through <= max(3, _DISPUTE_SHARE * measured_seconds):
        return [], lines + narrower
    lines[-1 if len(lines) <= 6 else 5] += (
        ". If a stretch has a cause the plan cannot show (a window, a mirror, a screen that fools the depth "
        "model), list it in measurement_exceptions [{start, end, reason}]")
    blocking = lines[:6] + ([f"{label}: and {len(lines) - 6} more stretches disagree with the plan"] if len(lines) > 6 else [])
    return blocking, narrower


def time_spans(place: Mapping[str, Any]) -> list[tuple[float, float]]:
    """The seconds of the source a place covers: ``time_spans`` or the extent of its route."""
    spans = [(float(a), float(b)) for a, b in place.get("time_spans") or []
             if _number(a) and _number(b) and b > a] if isinstance(place.get("time_spans"), list) else []
    if not spans:
        times = [p["t"] for p in place.get("route") or [] if isinstance(p, Mapping) and _number(p.get("t"))]
        if len(times) > 1:
            spans = [(min(times), max(times))]
    return spans


def uncovered(places: Sequence[Mapping[str, Any]], duration: float, gap: float = 5.0) -> list[tuple[float, float]]:
    """Stretches of 0..duration longer than ``gap`` seconds that no place covers."""
    spans = sorted(span for place in places if isinstance(place, Mapping) for span in time_spans(place))
    holes, cursor = [], 0.0
    for start, end in spans:
        if start - cursor > gap:
            holes.append((round(cursor, 1), round(start, 1)))
        cursor = max(cursor, end)
    if duration - cursor > gap:
        holes.append((round(cursor, 1), round(duration, 1)))
    return holes
