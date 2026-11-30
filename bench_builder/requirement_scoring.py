"""Dependency-aware, weighted requirement scoring shared by self-checks and independent reviews.

A requirement counts only when the prerequisites it relies on happened: a recreation that never
boards the elevator must not score the story beats that follow it. Weights keep story flow,
controls and replay fidelity from being outvoted by the many cheap HUD checks.

Gating asks whether a prerequisite happened for the instance the dependent relies on, not whether
its row is perfect everywhere. (Cyberpunk: review rounds 3-4 and the self-checks held back 7-8
passes on a distant door, a late scan tint and a RAM-cost panel missing in an earlier scan, while
the missed elevator was graded fail all the way down.)

- pass and partial mean it happened (partial: present but crude, late or wrong in value or
  detail); fail means it did not, and an ungraded prerequisite (pending, no verdict) has not been
  shown to. Only those two block.
- A requirement evidenced at reference time t relies on a prerequisite's latest evidence time at
  or before t, judged by that time's per-time verdict if given, else the row verdict. Its earlier
  times rely on nothing; if none of its times follows the prerequisite's first (or either row is
  untimed), it relies on the prerequisite row as a whole. ``requirement_group_id`` adds nothing
  here: every instance of a row shares the row's group.
- An instance that happened still blocks when something it relies on did not happen, so a story
  break voids everything downstream; dependency cycles count only while every member happens.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Weight by requirement id family (the prefix before the first dot), then by category; others weigh 1.
DEFAULT_WEIGHTS: dict[str, float] = {
    "flow": 3, "seq": 3, "lifecycle": 3, "gameplay": 3, "ctrl": 3, "fidelity": 3, "style": 3,
    "camera": 2, "world": 2, "agents": 2, "visual": 2, "temporal": 2,
    "ui": 1, "doc": 1, "inferred": 1,
}
HAPPENED = frozenset({"pass", "partial"})
# Review verdicts and self-check statuses that grade a requirement; anything else is ungraded.
_VERDICTS = {"pass": "pass", "passed": "pass", "partial": "partial", "fail": "fail", "failed": "fail"}
_TIME_REF = re.compile(r"\.t(\d+(?:\.\d+)?)$")


def dependency_map(entries: Any, known_ids: Iterable[str]) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    """``{requirement_id: prerequisites}`` from a contract's ``requirement_dependencies``.

    Entries that name unknown requirements are dropped and reported as warnings rather than
    blocking anything, so a stale dependency cannot zero a whole build.
    """
    known = set(known_ids)
    result: dict[str, list[str]] = {}
    unknown: set[str] = set()
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, Mapping):
            continue
        key = entry.get("requirement_id")
        prerequisites = entry.get("depends_on")
        if not isinstance(key, str) or not isinstance(prerequisites, list):
            continue
        if key not in known:
            unknown.add(key)
            continue
        for prerequisite in prerequisites:
            if not isinstance(prerequisite, str) or prerequisite == key:
                continue
            if prerequisite not in known:
                unknown.add(prerequisite)
            elif prerequisite not in result.setdefault(key, []):
                result[key].append(prerequisite)
    warnings = ([f"Ignored requirement dependencies naming {len(unknown)} unknown IDs: "
                 + ", ".join(sorted(unknown)[:5]) + ("…" if len(unknown) > 5 else "")] if unknown else [])
    return {key: tuple(value) for key, value in result.items()}, warnings


def normalize_verdict(value: Any) -> str | None:
    """"pass", "partial" or "fail" for a review verdict or self-check status; None when ungraded."""
    return _VERDICTS.get(str(value).strip().lower()) if isinstance(value, str) else None


def evidence_times(row: Mapping[str, Any]) -> list[float]:
    """Reference times cited by a requirement's evidence refs (``ev.r12.t31.5``), sorted."""
    return sorted({round(float(match.group(1)), 1) for ref in row.get("evidence_refs") or []
                   if (match := _TIME_REF.search(str(ref)))})


def time_key(t: float) -> str:
    """How a per-time verdict's reference time is written in JSON ("337.5", "342")."""
    return f"{round(float(t), 1):g}"


def parse_time_verdicts(raw: Any, times: Sequence[float]) -> dict[float, str]:
    """``{"337.5": "pass", ...}`` as normalized verdicts keyed by the row's own times.

    Each key goes to the nearest of the row's times (within 0.05 s) and is stored under that exact time:
    a row citing 50.833 and 50.867 keeps both verdicts (the first time within reach took them both, and
    the row then counted as not fully graded in every review). Times the row does not cite and values
    that are not verdicts are dropped.
    """
    result: dict[float, str] = {}
    for key, value in raw.items() if isinstance(raw, Mapping) else ():
        try:
            at = float(key)
        except (TypeError, ValueError):
            continue
        match = min(times, key=lambda t: abs(t - at), default=None)
        if match is not None and abs(match - at) <= 0.05 and (verdict := normalize_verdict(value)):
            result[match] = verdict
    return result


@dataclass(frozen=True)
class Blocker:
    """A prerequisite instance that did not happen; ``time`` None stands for the whole row."""

    requirement_id: str
    time: float | None
    # "fail", "ungraded", or "blocked": it happened, but something it relies on did not.
    verdict: str
    because: tuple[Blocker, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"id": self.requirement_id, "time": self.time, "verdict": self.verdict,
                **({"because": [cause.to_json() for cause in self.because]} if self.because else {})}


def _relied_instances(own: Sequence[float], other: Sequence[float], at: float | None) -> list[float | None]:
    """Instances (times; None = the whole row) of a prerequisite evidenced at ``other`` that a
    requirement evidenced at ``own`` relies on at its time ``at`` (None: at all of its times)."""
    if not own or not other or own[-1] + 1e-6 < other[0]:
        return [None]
    return sorted({max(t for t in other if t <= x + 1e-6) for x in (own if at is None else [at])
                   if x + 1e-6 >= other[0]})


def gate_passes(verdicts: Mapping[str, str | None], dependencies: Mapping[str, Sequence[str]],
                times: Mapping[str, Sequence[float]] | None = None,
                time_verdicts: Mapping[str, Mapping[float, str]] | None = None,
                ) -> tuple[set[str], dict[str, list[Blocker]]]:
    """The passes that count, and for every other pass the prerequisite instance that blocks it.

    ``verdicts`` maps graded requirements to pass/partial/fail (others are ungraded), ``times``
    gives evidence times and ``time_verdicts`` optional per-time verdicts keyed by those times.
    """
    times = {key: sorted({round(float(t), 1) for t in value}) for key, value in (times or {}).items()}
    per_time = {key: {round(float(t), 1): normalize_verdict(value) for t, value in values.items()}
                for key, values in (time_verdicts or {}).items()}

    def verdict(key: str, at: float | None) -> str:
        row = normalize_verdict(verdicts.get(key))
        if row is None:
            return "ungraded"
        return (per_time.get(key, {}).get(at) or row) if at is not None else row

    def relied(key: str, at: float | None) -> list[tuple[str, float | None]]:
        return [(prerequisite, instance) for prerequisite in dependencies.get(key, ())
                for instance in _relied_instances(times.get(key, ()), times.get(prerequisite, ()), at)]

    keys = {*verdicts, *dependencies, *(p for prerequisites in dependencies.values() for p in prerequisites)}
    nodes = [(key, at) for key in keys for at in (*times.get(key, ()), None)]
    reliance = {node: relied(*node) for node in nodes}
    # Shrinking fixpoint, so cycles terminate and keep their members only while all happen.
    happened = {node for node in nodes if verdict(*node) in HAPPENED}
    changed = True
    while changed:
        changed = False
        for node in list(happened):
            if any(other not in happened for other in reliance[node]):
                happened.discard(node)
                changed = True

    def blocker(node: tuple[str, float | None], seen: set) -> Blocker:
        state = verdict(*node)
        if state not in HAPPENED:
            return Blocker(node[0], node[1], state)
        seen.add(node)
        causes: dict[Blocker, None] = {}
        for other in reliance[node]:
            if other not in happened and other not in seen:
                found = blocker(other, seen)
                causes.update(dict.fromkeys(found.because if found.verdict == "blocked" else (found,)))
        return Blocker(node[0], node[1], "blocked", tuple(causes))

    counted: set[str] = set()
    blocked: dict[str, list[Blocker]] = {}
    for key, value in verdicts.items():
        if normalize_verdict(value) != "pass":
            continue
        # Per prerequisite, the earliest instance it relies on that did not happen.
        found: dict[str, Blocker] = {}
        for other in relied(key, None):
            if other not in happened and other[0] not in found:
                found[other[0]] = blocker(other, set())
        if found:
            blocked[key] = list(found.values())
        else:
            counted.add(key)
    return counted, blocked


def gate_self_checks(checks: Iterable[Mapping[str, Any]], requirements: Mapping[str, Mapping[str, Any]],
                     dependencies: Mapping[str, Sequence[str]]) -> tuple[set[str], dict[str, list[Blocker]]]:
    """``gate_passes`` for Builder check rows (status, optional per-time ``times``) by requirement id."""
    verdicts: dict[str, str | None] = {}
    per_time: dict[str, dict[float, str]] = {}
    times = {key: evidence_times(row) for key, row in requirements.items()}
    for check in checks:
        key = check["requirement_id"]
        verdicts[key] = normalize_verdict(check.get("status"))
        per_time[key] = parse_time_verdicts(check.get("times"), times.get(key, ()))
    return gate_passes(verdicts, dependencies, times, per_time)


def requirement_weight(row: Mapping[str, Any]) -> float:
    """An explicit positive ``weight``, else the id family's, else the category's, else 1."""
    explicit = row.get("weight")
    if (isinstance(explicit, (int, float)) and not isinstance(explicit, bool)
            and math.isfinite(explicit) and explicit > 0):
        return float(explicit)
    family = str(row.get("id") or row.get("requirement_id") or "").split(".", 1)[0]
    if family in DEFAULT_WEIGHTS:
        return float(DEFAULT_WEIGHTS[family])
    return float(DEFAULT_WEIGHTS.get(str(row.get("category") or ""), 1))


def weighted_percentage(rows: Iterable[Mapping[str, Any]], passed: Iterable[str]) -> float:
    """Share of requirement weight that passed, floored to 0.1 like the plain percentage."""
    passed = set(passed)
    total = got = 0.0
    for row in rows:
        weight = requirement_weight(row)
        total += weight
        if (row.get("id") or row.get("requirement_id")) in passed:
            got += weight
    return math.floor(got * 1000 / total + 1e-9) / 10 if total else 0
