"""Grade a recreation on the game itself, not on a source's non-game content.

Trailers and other edited sources mix game footage with marketing: publisher and title cards,
logos, platform marks, rating badges, release dates and slogans. The Video Agent marks it
(``content: "non_game"`` on a shot, ``non_game: true`` on an ``object_catalog`` type). A shot is
non-game when it says so, or when it has subjects and every one of them is a non-game type.
``non_game_intervals`` gives the time ranges reviewers do not grade.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping


def non_game_types(contract: Mapping[str, Any], extra: Iterable[str] = ()) -> set[str]:
    marked = {str(item.get("type_id")) for item in contract.get("object_catalog") or []
              if isinstance(item, Mapping) and item.get("non_game") is True}
    return marked | {str(value) for value in extra}


def _instance_types(contract: Mapping[str, Any]) -> dict[str, str]:
    return {str(item.get("instance_id")): str(item.get("type_id")) for item in contract.get("reference_instances") or []
            if isinstance(item, Mapping) and item.get("instance_id")}


def non_game_shots(contract: Mapping[str, Any], types: set[str]) -> list[dict[str, Any]]:
    instances = _instance_types(contract)
    shots = []
    for shot in contract.get("shot_list") or []:
        content = str(shot.get("content") or "").casefold()
        subjects = [instances.get(str(key), str(key)) for key in shot.get("subjects") or []]
        if content == "non_game" or (content != "game" and subjects and all(t in types for t in subjects)):
            shots.append(shot)
    return shots


def non_game_intervals(contract: Mapping[str, Any]) -> list[tuple[float, float]]:
    """The time ranges of the non-game shots, merged; read from a scoped or an unscoped contract."""
    recorded = (contract.get("game_scope") or {}).get("intervals")
    if recorded is not None:
        spans = [(float(a), float(b)) for a, b in recorded]
    else:
        spans = [(float(s["start_seconds"]), float(s["end_seconds"]))
                 for s in non_game_shots(contract, non_game_types(contract))]
    merged: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def in_intervals(t: float, intervals: Iterable[tuple[float, float]]) -> bool:
    return any(start <= t < end for start, end in intervals)


