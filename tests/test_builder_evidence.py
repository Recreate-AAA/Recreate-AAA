from __future__ import annotations

import json
from pathlib import Path


from bench_builder.builder_evidence import (
    initialize_builder_evidence,
)


def _game_design(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "observable_requirements": [
                    {
                        "id": "core.place_unit",
                        "priority": "critical",
                        "preconditions": ["an empty cell is visible"],
                        "action": "click the empty cell",
                        "expected_observations": ["the unit appears in the cell"],
                        "forbidden_observations": ["the resource cost remains unchanged"],
                        "evidence_status": "observed",
                        "evidence_refs": ["samples/video-0001/t012000ms.png"],
                        "confidence": "high",
                    },
                    {
                        "id": "lifecycle.restart",
                        "priority": "important",
                        "evidence_status": "not_observed",
                        "evidence_refs": [],
                    },
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_initialize_builder_evidence_is_restart_safe_and_contract_seeded(
    tmp_path: Path,
) -> None:
    contract = _game_design(tmp_path / "game_design.json")
    ledger_path = tmp_path / "job" / "builder_evidence.json"

    created = initialize_builder_evidence(
        ledger_path,
        task_id="video-task",
        build_id="build-one",
        game_design_path=contract,
    )
    original_bytes = ledger_path.read_bytes()
    reopened = initialize_builder_evidence(
        ledger_path,
        task_id="video-task",
        build_id="build-one",
        game_design_path=contract,
    )

    assert reopened == created
    assert ledger_path.read_bytes() == original_bytes
    assert created["revision"] == 0
    assert created["summary"] == {
        "pending": 2,
        "verified": 0,
        "gap": 0,
        "unverified": 0,
    }
    assert [item["id"] for item in created["requirements"]] == [
        "core.place_unit",
        "lifecycle.restart",
    ]
    assert created["requirements"][0]["source_evidence_refs"] == [
        "samples/video-0001/t012000ms.png"
    ]
    assert created["requirements"][0]["action"] == "click the empty cell"
    assert created["requirements"][0]["expected_observations"] == [
        "the unit appears in the cell"
    ]
    assert len(created["source_contract"]["sha256"]) == 64


