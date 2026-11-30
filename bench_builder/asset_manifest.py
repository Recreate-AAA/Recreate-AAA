"""Video Agent asset manifest: the 3D models a Builder needs and how to generate them.

The Video Agent writes ``asset_manifest`` in game_design.json, derived from its own
object_catalog and reference_instances (``draft_asset_manifest`` returns a
skeleton). The host pre-generates the entries with Tripo before the Builder's
first turn (bench_builder.asset_pregen); nothing here calls Tripo.
"""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping

from bench_builder.tripo_tools import RIG_PRESETS, TEXTURE_TIERS

SKILL_SECTION = "## Asset manifest\n"


def asset_manifest_pinned(package_dir: Path | str) -> bool:
    """Whether the package's input manifest asks Video Agent for an asset manifest.

    Video Agent jobs with the ``tripo_assets`` workflow feature pin it; without the pin the
    skill section, the draft tool and the inventory requirement are left out.
    """
    try:
        manifest = json.loads((Path(package_dir) / "input-manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and "asset_manifest_version" in manifest


def without_skill_section(skill: str) -> str:
    """The Video Agent skill text without its asset-manifest section."""
    start = skill.find(SKILL_SECTION)
    if start < 0:
        return skill
    end = skill.find("\n## ", start + len(SKILL_SECTION))
    return skill[:start] + (skill[end + 1:] if end >= 0 else "")

ASSET_MANIFEST_VERSION = 1
ASSET_KINDS = ("character", "prop", "environment-piece", "viewmodel")
GENERATION_ROUTES = ("text_to_model", "concept_image_to_model")
FORWARD_CONVENTIONS = ("depicted_front", "muzzle", "none")
PIVOTS = ("base", "grip", "center", "back")
INSTANCING_STRATEGIES = ("single", "clone", "instanced")
PRIORITIES = ("critical", "important", "supporting")
SIZE_KEYS = ("width", "height", "depth")
KIND_DEFAULTS: dict[str, dict[str, str]] = {
    "character": {"generation": "concept_image_to_model", "forward": "depicted_front", "pivot": "base"},
    "prop": {"generation": "text_to_model", "forward": "depicted_front", "pivot": "base"},
    "environment-piece": {"generation": "text_to_model", "forward": "depicted_front", "pivot": "base"},
    "viewmodel": {"generation": "text_to_model", "forward": "muzzle", "pivot": "grip"},
}
# Tripo request defaults; an entry's optional ``quality`` overrides them.
KIND_QUALITY: dict[str, dict[str, Any]] = {
    "character": {"face_limit": 20000, "texture_quality": "standard"},
    "prop": {"face_limit": 8000, "texture_quality": "standard"},
    "environment-piece": {"face_limit": 8000, "texture_quality": "standard"},
    "viewmodel": {"face_limit": 15000, "texture_quality": "detailed"},
}
# The dimension that sets the uniform scale unless expected_size_m names a primary.
# A T-posed character's span or a weapon's height says little about its scale.
PRIMARY_DIMENSION = {"character": "height", "viewmodel": "depth"}
ASSET_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_MAX_REFERENCES = 8
_NOT_3D = {"ui", "hud", "overlay", "effect", "effects", "vfx", "particle", "particles", "text", "menu",
           "icon", "subtitle", "notification", "prompt", "screen", "cursor", "crosshair"}
_CHARACTER = {"character", "characters", "npc", "enemy", "enemies", "creature", "person", "people",
              "animal", "human", "humanoid", "boss", "companion"}
_SPACES = {"environment", "level", "terrain", "architecture", "space", "room", "scene", "world"}


def _words(value: object) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def _kind_for(category: object, first_person: bool) -> str | None:
    words = _words(category)
    if words & _NOT_3D:
        return None
    if words & _CHARACTER:
        return "character"
    if words & {"weapon", "weapons", "gun", "viewmodel", "hands"}:
        return "viewmodel" if first_person else "prop"
    if "player" in words:
        return "viewmodel" if first_person else "character"
    if words <= _SPACES and words:
        return "environment-piece"
    return "prop"


def game_key(design: Mapping[str, Any], fallback: str = "") -> str:
    """Folder name for the per-game asset library, from the identified title."""
    identity = design.get("game_identity")
    title = identity.get("title") if isinstance(identity, Mapping) else ""
    for value in (title, fallback):
        slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").casefold()).strip("-")[:64].strip("-")
        if slug:
            return slug
    return "unknown-game"


def _brand_phrases(design: Mapping[str, Any]) -> list[str]:
    identity = design.get("game_identity")
    if not isinstance(identity, Mapping):
        return []
    phrases = []
    for key in ("title", "developer", "publisher", "franchise", "series"):
        value = " ".join(str(identity.get(key) or "").casefold().split())
        if len(value) >= 4:
            phrases.append(value)
    return phrases


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _same(left: object, right: object) -> bool:
    if _number(left) and _number(right):
        return math.isclose(float(left), float(right), abs_tol=.001)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def _reference(instance: Mapping[str, Any], evidence: Mapping[str, Any]) -> dict[str, Any]:
    return {"instance_id": instance.get("instance_id"), "video_id": evidence.get("video_id"),
            "timestamp_seconds": evidence.get("timestamp_seconds"), "frame_path": evidence.get("frame_path"),
            "bbox_xyxy": instance.get("bbox_xyxy")}


def _entry_issues(entry: Mapping[str, Any], catalog: Mapping[str, Mapping], instances: Mapping[str, Mapping],
                  evidence: Mapping[str, Mapping], phrases: list[str]) -> list[str]:
    issues: list[str] = []
    kind = entry.get("kind")
    if kind not in ASSET_KINDS:
        issues.append(".kind: use " + ", ".join(ASSET_KINDS))
    type_ids = entry.get("type_ids")
    if not isinstance(type_ids, list) or not type_ids:
        issues.append(".type_ids: name the object_catalog types this model renders")
        type_ids = []
    for type_id in type_ids:
        if type_id not in catalog:
            issues.append(f".type_ids: unknown type {type_id}")
        elif catalog[type_id].get("reference_only"):
            issues.append(f".type_ids: {type_id} is reference_only and is not built into the game")
    references = entry.get("references")
    if not isinstance(references, list) or not 1 <= len(references) <= _MAX_REFERENCES:
        issues.append(f".references: cite 1-{_MAX_REFERENCES} reference_instances, clearest crop first")
        references = []
    for index, reference in enumerate(references):
        where = f".references[{index}]"
        instance = instances.get(reference.get("instance_id")) if isinstance(reference, Mapping) else None
        if instance is None:
            issues.append(f"{where}: instance_id must name a reference_instances entry")
            continue
        instance_id = instance.get("instance_id")
        if instance.get("type_id") not in type_ids:
            issues.append(f"{where}: instance {instance_id} is not one of type_ids")
        expected = _reference(instance, evidence.get(instance.get("evidence_ref"), {}))
        wrong = [key for key, value in expected.items() if not _same(reference.get(key), value)]
        if wrong:
            issues.append(f"{where}: {', '.join(wrong)} must match instance {instance_id} and its evidence")
    prompt = entry.get("prompt")
    if not isinstance(prompt, str) or len(prompt.strip()) < 12:
        issues.append(".prompt: describe the visible shape, materials, colours and wear for text-to-model")
    elif len(prompt) > 1024:
        issues.append(".prompt: at most 1024 characters")
    else:
        text = " ".join(prompt.casefold().split())
        names = [p for p in phrases if re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", text)]
        if names or any(mark in prompt for mark in "™®©"):
            issues.append(".prompt: remove game, brand and company names" + (f" ({', '.join(names)})" if names else ""))
    negative = entry.get("negative_prompt", "")
    if not isinstance(negative, str) or len(negative) > 255:
        issues.append(".negative_prompt: optional text of at most 255 characters")
    generation = entry.get("generation")
    if generation not in GENERATION_ROUTES:
        issues.append(".generation: use text_to_model or concept_image_to_model")
    size = entry.get("expected_size_m")
    dimensions = {key: size.get(key) for key in SIZE_KEYS if key in size} if isinstance(size, Mapping) else {}
    if not dimensions or any(not _number(value) or not .005 <= value <= 1000 for value in dimensions.values()):
        issues.append(".expected_size_m: give width, height and/or depth in metres (0.005-1000)")
    elif kind in PRIMARY_DIMENSION and PRIMARY_DIMENSION[kind] not in dimensions:
        issues.append(f".expected_size_m: a {kind} needs its {PRIMARY_DIMENSION[kind]}")
    if isinstance(size, Mapping) and "primary" in size and size["primary"] not in dimensions:
        issues.append(".expected_size_m.primary: must name one of the given dimensions")
    if entry.get("forward") not in FORWARD_CONVENTIONS:
        issues.append(".forward: use depicted_front (side shown facing the viewer), muzzle, or none")
    if entry.get("pivot") not in PIVOTS:
        issues.append(".pivot: use " + ", ".join(PIVOTS))
    instancing = entry.get("instancing")
    if not isinstance(instancing, Mapping) or instancing.get("strategy") not in INSTANCING_STRATEGIES:
        issues.append(".instancing.strategy: use single, clone (animated copies) or instanced (static copies)")
    if entry.get("priority", "important") not in PRIORITIES:
        issues.append(".priority: use " + ", ".join(PRIORITIES))
    rig = entry.get("rig")
    if rig is not None:
        animations = rig.get("animations", []) if isinstance(rig, Mapping) else None
        if kind != "character" or generation != "concept_image_to_model":
            issues.append(".rig: only characters generated through concept_image_to_model are rigged")
        if (not isinstance(animations, list) or len(animations) > 8 or len(set(map(str, animations))) != len(animations)
                or any(item not in RIG_PRESETS for item in animations)):
            issues.append(".rig.animations: up to 8 distinct presets from " + ", ".join(RIG_PRESETS))
    quality = entry.get("quality")
    if quality is not None:
        if not isinstance(quality, Mapping):
            issues.append(".quality: optional object")
        else:
            face_limit = quality.get("face_limit", 20000)
            if not isinstance(face_limit, int) or isinstance(face_limit, bool) or not 500 <= face_limit <= 200000:
                issues.append(".quality.face_limit: 500-200000")
            if quality.get("texture_quality", "standard") not in TEXTURE_TIERS:
                issues.append(".quality.texture_quality: use " + ", ".join(TEXTURE_TIERS))
            if not isinstance(quality.get("smart_low_poly", False), bool):
                issues.append(".quality.smart_low_poly: true or false")
    return issues


def validate_asset_manifest(design: Mapping[str, Any], *, required: bool) -> list[str]:
    """Structural checks for game_design.json.asset_manifest; not a visual Judge."""
    if "asset_manifest" not in design:
        return (["asset_manifest: write the 3D asset manifest (draft_asset_manifest gives a skeleton), "
                 "or [] when nothing needs a generated model"] if required else [])
    entries = design["asset_manifest"]
    if not isinstance(entries, list):
        return ["asset_manifest: must be a list of asset entries"]
    catalog = {t.get("type_id"): t for t in design.get("object_catalog", []) if isinstance(t, Mapping)}
    instances = {i.get("instance_id"): i for i in design.get("reference_instances", []) if isinstance(i, Mapping)}
    evidence = {e.get("id"): e for e in design.get("evidence", []) if isinstance(e, Mapping)}
    phrases = _brand_phrases(design)
    pending: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        label = f"asset_manifest[{index}]"
        if not isinstance(entry, Mapping):
            pending.append(f"{label}: must be an object")
            continue
        asset_id = entry.get("id")
        if not isinstance(asset_id, str) or not ASSET_ID.fullmatch(asset_id):
            pending.append(f"{label}.id: 1-64 chars of a-z, 0-9, '_' or '-' (it becomes the asset folder)")
        elif asset_id in seen:
            pending.append(f"{label}.id: duplicate {asset_id}")
        else:
            seen.add(asset_id)
            label = f"asset_manifest.{asset_id}"
        pending.extend(label + issue for issue in _entry_issues(entry, catalog, instances, evidence, phrases))
    return pending


def draft_asset_manifest(design: Mapping[str, Any]) -> dict[str, Any]:
    """Skeleton entries derived from object_catalog and reference_instances.

    Fills ids, kinds, reference times/crops, defaults and observed instance
    counts. Prompts and expected sizes are left for the Video Agent to write.
    """
    identity = design.get("game_identity")
    first_person = "first" in str(identity.get("perspective", "") if isinstance(identity, Mapping) else "").casefold()
    evidence = {e.get("id"): e for e in design.get("evidence", []) if isinstance(e, Mapping)}
    instances = [i for i in design.get("reference_instances", []) if isinstance(i, Mapping)]
    instance_types = {i.get("instance_id"): i.get("type_id") for i in instances}
    rank = {name: index for index, name in enumerate(PRIORITIES)}
    priority: dict[str, int] = {}
    for requirement in design.get("observable_requirements", []):
        if not isinstance(requirement, Mapping):
            continue
        targets = set(requirement.get("target_type_ids") or [])
        targets |= {instance_types.get(i) for i in requirement.get("target_instance_ids") or []}
        level = rank.get(requirement.get("priority"), len(PRIORITIES) - 1)
        for type_id in targets - {None}:
            priority[type_id] = min(priority.get(type_id, level), level)
    entries, skipped, used = [], [], set()
    for item in design.get("object_catalog", []):
        if not isinstance(item, Mapping) or not item.get("type_id"):
            continue
        type_id = item["type_id"]
        if item.get("reference_only"):
            skipped.append({"type_id": type_id, "reason": "reference_only overlay"})
            continue
        kind = _kind_for(item.get("category"), first_person)
        if kind is None:
            skipped.append({"type_id": type_id, "reason": "UI, text or effect: draw it, do not model it"})
            continue
        observed = [i for i in instances if i.get("type_id") == type_id and i.get("evidence_ref") in evidence]
        if not observed:
            skipped.append({"type_id": type_id, "reason": "no reference_instances to cite"})
            continue

        def area(instance: Mapping[str, Any]) -> float:
            box = instance.get("bbox_xyxy") or [0, 0, 0, 0]
            return (box[2] - box[0]) * (box[3] - box[1]) if len(box) == 4 and all(map(_number, box)) else 0.0

        best = sorted(observed, key=area, reverse=True)[:4]
        per_frame = Counter(i.get("evidence_ref") for i in observed)
        count = len(observed)
        # Observations over time are not copies: only simultaneous sightings or distinct
        # tracks show a character twice, and a held weapon is always one object.
        tracks = len({i.get("track_id") for i in observed if i.get("track_id")})
        if kind == "viewmodel":
            strategy = "single"
        elif kind == "character":
            strategy = "clone" if max(per_frame.values()) > 1 or tracks > 1 else "single"
        else:
            strategy = "instanced" if count > 1 else "single"
        asset_id = base = (re.sub(r"[^a-z0-9_-]+", "-", type_id.casefold()).strip("-_")[:64] or "asset")
        suffix = 2
        while asset_id in used:
            asset_id = f"{base[:60]}-{suffix}"
            suffix += 1
        used.add(asset_id)
        entries.append({
            "id": asset_id, "kind": kind, "type_ids": [type_id], "name": item.get("name", ""),
            "priority": PRIORITIES[priority.get(type_id, len(PRIORITIES) - 1)],
            "references": [_reference(i, evidence[i["evidence_ref"]]) for i in best],
            "prompt": "", "generation": KIND_DEFAULTS[kind]["generation"], "expected_size_m": {},
            "forward": KIND_DEFAULTS[kind]["forward"], "pivot": KIND_DEFAULTS[kind]["pivot"],
            "instancing": {"strategy": strategy, "observed_instances": count,
                           "max_per_frame": max(per_frame.values()), "notes": ""},
        })
    return {
        "version": ASSET_MANIFEST_VERSION, "entries": entries, "skipped": skipped,
        "next": ("Review each entry against its crops: write prompt and expected_size_m, fix kind, forward, "
                 "pivot, generation and instancing (counts are observations, not proven copies), merge variants "
                 "that share one mesh, turn whole spaces into one reusable piece (a wall section, pillar or door "
                 "frame), drop what simple geometry builds better, then save the list as "
                 "game_design.json.asset_manifest."),
    }
