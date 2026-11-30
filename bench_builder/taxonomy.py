"""Versioned labels for existing requirements; never rewrites their content.

The same vocabulary file is read by the validator and copied into the Video
Agent's skill snapshot. Classification remains the agent's evidence-grounded
authoring decision; this module only checks its structure and vocabulary.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence


VOCABULARY_PATH = (
    Path(__file__).resolve().parents[1]
    / "skills/video-to-game-understanding/references/taxonomy.json"
)
_VOCABULARY = json.loads(VOCABULARY_PATH.read_text(encoding="utf-8"))
TAXONOMY_VERSION: str = _VOCABULARY["version"]
_VOCABULARIES = {
    value["version"]: value
    for path in sorted((VOCABULARY_PATH.parent / "taxonomy-versions").glob("*.json"))
    for value in [json.loads(path.read_text(encoding="utf-8"))]
}
_VOCABULARIES[TAXONOMY_VERSION] = _VOCABULARY
SUPPORTED_TAXONOMY_VERSIONS = frozenset(_VOCABULARIES)
LEVELS = frozenset(_VOCABULARY["levels"])
PRIMARY_DOMAINS = frozenset(
    f"{domain}.{leaf}"
    for domain, definition in _VOCABULARY["domains"].items()
    for leaf in definition["leaves"]
)
_FIELDS = frozenset(
    {"primary_domain", "level", "requirement_group_id", "secondary_domains"}
)


def validate_requirement_taxonomy(
    design: Mapping[str, Any], *, expected_version: str | None = None,
) -> list[str]:
    """Return actionable issues without changing the contract.

    Versionless, unannotated legacy contracts remain valid. Declaring a version
    opts into complete annotation at handoff (partial files can still be saved).
    New packages pin expected_version in their tool-owned input manifest so
    deleting taxonomy fields cannot silently downgrade the output to legacy.
    Archived versions remain valid only according to their original vocabulary;
    the expected version still prevents an old version satisfying a new package.
    """
    requirements = design.get("observable_requirements", [])
    has_annotations = isinstance(requirements, list) and any(
        isinstance(row, dict) and "taxonomy" in row for row in requirements
    )
    if "taxonomy_version" not in design and not has_annotations and expected_version is None:
        return []

    pending: list[str] = []
    version = design.get("taxonomy_version")
    vocabulary = _VOCABULARIES.get(version) if isinstance(version, str) else None
    if vocabulary is None:
        pending.append(f"taxonomy_version: expected a supported version ({', '.join(sorted(SUPPORTED_TAXONOMY_VERSIONS))})")
    levels = frozenset((vocabulary or _VOCABULARY)["levels"])
    domains = frozenset(
        f"{domain}.{leaf}" for domain, definition in (vocabulary or _VOCABULARY)["domains"].items()
        for leaf in definition["leaves"]
    )
    if expected_version is not None and version != expected_version:
        pending.append("taxonomy_version: must match the bound input manifest")
    if not isinstance(requirements, list):
        return [*pending, "observable_requirements: taxonomy requires a list of requirements"]

    seen: set[str] = set()
    for index, requirement in enumerate(requirements):
        location = f"observable_requirements[{index}]"
        if not isinstance(requirement, dict):
            pending.append(f"{location}: requirement must be an object")
            continue
        rid = requirement.get("id")
        if not isinstance(rid, str) or not rid.strip() or rid in seen:
            pending.append(f"{location}: taxonomy requires a nonempty, unique requirement ID")
        else:
            seen.add(rid)
            location = rid
        annotation = requirement.get("taxonomy")
        if not isinstance(annotation, dict):
            pending.append(f"{location}.taxonomy: add primary_domain, level, requirement_group_id and secondary_domains")
            continue
        missing = _FIELDS - annotation.keys()
        extra = annotation.keys() - _FIELDS
        if missing:
            pending.append(f"{location}.taxonomy: missing fields {', '.join(sorted(missing))}")
        if extra:
            pending.append(f"{location}.taxonomy: unknown fields {', '.join(sorted(extra))}")

        primary = annotation.get("primary_domain")
        if not isinstance(primary, str) or primary not in domains:
            pending.append(f"{location}.taxonomy.primary_domain: use a controlled leaf ID from references/taxonomy.json")
        level = annotation.get("level")
        if not isinstance(level, str) or level not in levels:
            pending.append(f"{location}.taxonomy.level: use {', '.join(sorted(levels))} for {version}")
        group = annotation.get("requirement_group_id")
        if not isinstance(group, str) or not group.strip() or group != group.strip():
            pending.append(f"{location}.taxonomy.requirement_group_id: use a nonempty, stable task-local ID without surrounding whitespace")
        secondary = annotation.get("secondary_domains")
        if not isinstance(secondary, list) or any(
            not isinstance(leaf, str) or leaf not in domains for leaf in secondary
        ):
            pending.append(f"{location}.taxonomy.secondary_domains: use a list of controlled leaf IDs (or [])")
        elif len(secondary) != len(set(secondary)) or primary in secondary:
            pending.append(f"{location}.taxonomy.secondary_domains: remove duplicates and the primary domain")
    return pending


def project_requirement_taxonomy(
    requirement: Mapping[str, Any], taxonomy_version: str | None = None,
) -> dict[str, Any]:
    """Detach valid display metadata; malformed labels never break legacy reads.

    The caller supplies the owning contract's version before serializing a row.
    Projected rows carry that version through immutable snapshots and checks.
    Invalid annotations remain explicit issues and are counted as unclassified.
    """
    version = requirement.get("taxonomy_version", taxonomy_version)
    metadata = {"taxonomy_version": version} if isinstance(version, str) else {}
    if "taxonomy" not in requirement:
        if requirement.get("taxonomy_issues"):
            metadata["taxonomy_issues"] = deepcopy(requirement["taxonomy_issues"])
        return metadata
    issues = validate_requirement_taxonomy({
        "taxonomy_version": version,
        "observable_requirements": [{
            "id": requirement.get("id", requirement.get("requirement_id")),
            "taxonomy": requirement["taxonomy"],
        }],
    })
    if issues:
        metadata["taxonomy_issues"] = issues
    else:
        metadata["taxonomy"] = deepcopy(requirement["taxonomy"])
    return metadata


def summarize_requirement_taxonomy(
    requirements: Sequence[Mapping[str, Any]], statuses: Mapping[str, str], *,
    status_names: Sequence[str], default_status: str, denominator: str,
) -> dict[str, Any]:
    """Count unique requirements AFTER the caller's existing status aggregation.

    No score, weights, applicability decisions or secondary-domain duplication.
    Conflicting labels on repeated IDs stay unclassified rather than picking one.
    """
    metadata_by_id: dict[str, dict[str, Any]] = {}
    for requirement in requirements:
        rid = requirement.get("id", requirement.get("requirement_id"))
        metadata = project_requirement_taxonomy(requirement)
        if rid in metadata_by_id and metadata_by_id[rid] != metadata:
            metadata = {"taxonomy_issues": [f"{rid}: conflicting taxonomy across checks"]}
        metadata_by_id[rid] = metadata

    def counts(ids: Sequence[str]) -> dict[str, Any]:
        values = {name: 0 for name in status_names}
        for rid in ids:
            state = statuses.get(rid, default_status)
            values[state if state in values else default_status] += 1
        return {"total": len(ids), "counts": values}

    axes: dict[str, dict[str, list[str]]] = {
        key: {} for key in ("domains", "subdomains", "levels", "groups")
    }
    unclassified = []
    invalid = []
    versions = set()
    for rid, metadata in metadata_by_id.items():
        if metadata.get("taxonomy_version"):
            versions.add(metadata["taxonomy_version"])
        annotation = metadata.get("taxonomy")
        if not annotation:
            unclassified.append(rid)
            if metadata.get("taxonomy_issues"):
                invalid.append(rid)
            continue
        for axis, value in (
            ("domains", annotation["primary_domain"].split(".")[0]),
            ("subdomains", annotation["primary_domain"]),
            ("levels", annotation["level"]),
            ("groups", annotation["requirement_group_id"]),
        ):
            axes[axis].setdefault(value, []).append(rid)
    return {
        "denominator": denominator,
        "requirement_count": len(metadata_by_id),
        "annotated_requirement_count": len(metadata_by_id) - len(unclassified),
        "taxonomy_versions": sorted(versions),
        "invalid_requirement_ids": sorted(invalid),
        "unclassified": counts(unclassified),
        **{axis: {key: counts(ids) for key, ids in sorted(groups.items())}
           for axis, groups in axes.items()},
        "note": "Diagnostic counts of unique requirement IDs; secondary labels add no count. Not a benchmark score.",
    }
