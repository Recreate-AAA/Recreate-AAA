"""Durable evidence state for one Video-Agent-grounded Builder project.

The Video Agent owns the source contract.  This ledger records what a specific
Builder project has or has not demonstrated without rewriting that contract.
Writes are atomic so a later build/play controller can safely resume after a
process restart.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Mapping, Sequence
import uuid

from bench_builder.taxonomy import project_requirement_taxonomy


BUILDER_EVIDENCE_NAME = "builder_evidence.json"
BUILDER_EVIDENCE_SCHEMA_VERSION = 1
BUILDER_EVIDENCE_STATUSES = frozenset({"verified", "gap", "unverified"})


class BuilderEvidenceError(RuntimeError):
    """Raised when a Builder evidence ledger is malformed or mismatched."""


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _ledger_lock(path: Path) -> threading.RLock:
    key = str(path).casefold()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    if path.is_symlink():
        raise BuilderEvidenceError("Builder evidence ledger must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise BuilderEvidenceError("Builder evidence directory must not be a symlink")
    temporary = path.parent / f".{uuid.uuid4().hex[:8]}.tmp"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        last_error: PermissionError | None = None
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                return
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.02 * (attempt + 1))
        if last_error is not None:
            raise last_error
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise BuilderEvidenceError("Builder evidence ledger does not exist")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BuilderEvidenceError("Builder evidence ledger is unreadable") from exc
    if not isinstance(payload, dict):
        raise BuilderEvidenceError("Builder evidence ledger is invalid")
    return payload


def _local_ledger_path(path: Path) -> Path:
    raw = Path(path)
    if raw.is_symlink():
        raise BuilderEvidenceError("Builder evidence ledger must not be a symlink")
    return Path(os.path.abspath(raw))


def _validate_ledger(payload: Mapping[str, Any]) -> None:
    if payload.get("schema_version") != BUILDER_EVIDENCE_SCHEMA_VERSION:
        raise BuilderEvidenceError("Builder evidence schema is unsupported")
    if not str(payload.get("task_id") or "") or not str(
        payload.get("build_id") or ""
    ):
        raise BuilderEvidenceError("Builder evidence identity is invalid")
    if not isinstance(payload.get("requirements"), list) or not isinstance(
        payload.get("evidence"), list
    ):
        raise BuilderEvidenceError("Builder evidence collections are invalid")
    identifiers: set[str] = set()
    for requirement in payload["requirements"]:
        if not isinstance(requirement, dict):
            raise BuilderEvidenceError("Builder evidence requirement is invalid")
        identifier = str(requirement.get("id") or "")
        status = str(requirement.get("status") or "")
        if not identifier or identifier in identifiers or status not in {
            "pending",
            *BUILDER_EVIDENCE_STATUSES,
        }:
            raise BuilderEvidenceError("Builder evidence requirement state is invalid")
        identifiers.add(identifier)


def _read_contract(path: Path | None) -> tuple[dict[str, Any], str]:
    if path is None:
        return {}, ""
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        return {}, ""
    try:
        raw = source.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}, ""
    return (
        payload if isinstance(payload, dict) else {},
        hashlib.sha256(raw).hexdigest(),
    )


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item]


def _requirement_records(
    contract: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    raw_requirements = contract.get("observable_requirements")
    if not isinstance(raw_requirements, list):
        return [], ["observable_requirements is missing or is not an array"]
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    identifiers: set[str] = set()
    for index, raw in enumerate(raw_requirements):
        if not isinstance(raw, Mapping):
            warnings.append(f"observable_requirements[{index}] is not an object")
            continue
        identifier = str(raw.get("id") or "").strip()
        if not identifier:
            warnings.append(f"observable_requirements[{index}] has no id")
            continue
        if identifier in identifiers:
            warnings.append(f"observable requirement id is duplicated: {identifier}")
            continue
        identifiers.add(identifier)
        evidence_refs = raw.get("evidence_refs")
        records.append(
            {
                "id": identifier,
                "priority": str(raw.get("priority") or "supporting"),
                "preconditions": _string_list(raw.get("preconditions")),
                "action": str(raw.get("action") or ""),
                "expected_observations": _string_list(
                    raw.get("expected_observations")
                ),
                "forbidden_observations": _string_list(
                    raw.get("forbidden_observations")
                ),
                "source_evidence_status": str(
                    raw.get("evidence_status") or "not_observed"
                ),
                "source_evidence_refs": _string_list(evidence_refs),
                "confidence": str(raw.get("confidence") or "low"),
                **project_requirement_taxonomy(raw, contract.get("taxonomy_version")),
                **{key: raw[key] for key in (
                    "category", "attribute", "acceptance", "evaluation_method",
                    "target_type_ids", "target_instance_ids", "scope",
                ) if key in raw},
                "status": "pending",
                "attempt_count": 0,
                "last_evidence_id": None,
                "updated_at": None,
            }
        )
    return records, warnings


def _summary(requirements: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"pending": 0, "verified": 0, "gap": 0, "unverified": 0}
    for requirement in requirements:
        status = str(requirement.get("status") or "pending")
        if status in counts:
            counts[status] += 1
    return counts


def initialize_builder_evidence(
    path: Path,
    *,
    task_id: str,
    build_id: str,
    game_design_path: Path | None,
    source_contract_path: str = "video_agent/analysis/game_design.json",
) -> dict[str, Any]:
    """Create an idempotent ledger seeded from observable requirements."""

    ledger_path = _local_ledger_path(path)
    with _ledger_lock(ledger_path):
        if ledger_path.is_file():
            payload = _read_json(ledger_path)
            _validate_ledger(payload)
            if payload.get("task_id") != task_id or payload.get("build_id") != build_id:
                raise BuilderEvidenceError("Builder evidence belongs to another build")
            return payload

        contract, contract_sha256 = _read_contract(game_design_path)
        requirements, warnings = (
            _requirement_records(contract) if game_design_path is not None else ([], [])
        )
        timestamp = _now()
        payload: dict[str, Any] = {
            "schema_version": BUILDER_EVIDENCE_SCHEMA_VERSION,
            "task_id": str(task_id),
            "build_id": str(build_id),
            "revision": 0,
            "created_at": timestamp,
            "updated_at": timestamp,
            "source_contract": {
                "path": source_contract_path if game_design_path is not None else "",
                "sha256": contract_sha256,
                "schema_version": contract.get("schema_version"),
                **({"taxonomy_version": contract["taxonomy_version"]} if "taxonomy_version" in contract else {}),
            },
            "contract_warnings": warnings,
            "requirement_dependencies": (
                contract.get("requirement_dependencies", [])
                if isinstance(contract.get("requirement_dependencies", []), list)
                else []
            ),
            "reference_checkpoints": (
                contract.get("reference_checkpoints", [])
                if isinstance(contract.get("reference_checkpoints", []), list)
                else []
            ),
            "requirements": requirements,
            **{key: contract[key] for key in (
                "object_catalog", "reference_instances", "coverage_matrix",
            ) if key in contract},
            "evidence": [],
            "summary": _summary(requirements),
        }
        _atomic_write_json(ledger_path, payload)
        return payload


