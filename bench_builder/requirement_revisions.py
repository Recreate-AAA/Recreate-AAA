"""Explicit, hash-bound metric amendments; never inferred from a build's score."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Any


def row_digest(row: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()


def apply_amendments(rows: list[dict[str, Any]], amendments: list[dict[str, Any]]) -> list[str]:
    """Validate every amendment before mutating rows. IDs and prior revisions are retained."""
    if not isinstance(amendments, list):
        raise ValueError("Metric amendments must be a list")
    catalog = {row["id"]: row for row in rows}
    prepared = {}
    for amendment in amendments:
        key = amendment["id"]
        original = catalog.get(key)
        changes = amendment["changes"]
        if (original is None or key in prepared or amendment.get("before_sha256") != row_digest(original)
                or not isinstance(amendment.get("reason"), str) or not amendment["reason"].strip()
                or not isinstance(changes, dict) or not changes
                or set(changes) - {"acceptance", "category", "informational", "evidence_refs", "evidence_note"}):
            raise ValueError("Metric amendment must match an existing row and document allowed changes")
        for field, value in changes.items():
            if field == "informational":
                valid = isinstance(value, bool)
            elif field == "evidence_refs":
                valid = isinstance(value, list) and all(isinstance(ref, str) and ref.strip() for ref in value)
            else:
                valid = isinstance(value, str) and bool(value.strip())
            if not valid:
                raise ValueError(f"Invalid metric amendment field: {field}")
        prepared[key] = deepcopy(changes)
    for key, changes in prepared.items():
        catalog[key].update(changes)
    return list(prepared)
