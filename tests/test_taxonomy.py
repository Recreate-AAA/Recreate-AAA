from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from bench_builder.taxonomy import (
    TAXONOMY_VERSION, VOCABULARY_PATH, validate_requirement_taxonomy,
)
from bench_builder.video_agent_skill import snapshot_skill


def _design():
    return {
        "taxonomy_version": TAXONOMY_VERSION,
        "observable_requirements": [{
            "id": "coin.single_award",
            "category": "gameplay",
            "evaluation_unit": "event",
            "acceptance": "Each coin awards one unit across first and repeated contact.",
            "evidence_status": "inferred",
            "evidence_refs": ["source.1"],
            "taxonomy": {
                "primary_domain": "resources.collection",
                "level": "sequence",
                "requirement_group_id": "coin_collection",
                "secondary_domains": [],
            },
        }],
    }


def test_validation_preserves_legacy_fields_and_does_not_infer_evidence():
    design = _design()
    before = copy.deepcopy(design)
    assert validate_requirement_taxonomy(design, expected_version=TAXONOMY_VERSION) == []
    assert design == before
    del design["taxonomy_version"]
    del design["observable_requirements"][0]["taxonomy"]
    legacy = copy.deepcopy(design)
    assert validate_requirement_taxonomy(design) == []
    assert design == legacy
    # Removing labels cannot opt a newly bound package out.
    issues = validate_requirement_taxonomy(design, expected_version=TAXONOMY_VERSION)
    assert any("bound input manifest" in issue for issue in issues)
    assert any("coin.single_award.taxonomy" in issue for issue in issues)


@pytest.mark.parametrize(("field", "value"), [
    ("primary_domain", "gameplay"),
    ("primary_domain", "resources.invented"),
    ("primary_domain", ["resources.collection"]),
    ("level", "event"),
    ("level", None),
    ("requirement_group_id", ""),
    ("requirement_group_id", " coin_collection "),
    ("requirement_group_id", 1),
    ("secondary_domains", "interface.hud"),
    ("secondary_domains", ["unknown.leaf"]),
    ("secondary_domains", [{}]),
    ("secondary_domains", ["interface.hud", "interface.hud"]),
    ("secondary_domains", ["resources.collection"]),
])
def test_invalid_labels_report_the_requirement_and_field(field, value):
    design = _design()
    design["observable_requirements"][0]["taxonomy"][field] = value
    issues = validate_requirement_taxonomy(design)
    assert any(f"coin.single_award.taxonomy.{field}" in issue for issue in issues)


@pytest.mark.parametrize("version", [None, "", "gamedev-requirements-v2", [], {}])
def test_unknown_or_malformed_versions_are_not_accepted(version):
    design = _design()
    design["taxonomy_version"] = version
    assert any("taxonomy_version" in issue for issue in validate_requirement_taxonomy(design))


def test_partial_annotation_and_misspelled_keys_remain_pending():
    design = _design()
    row = copy.deepcopy(design["observable_requirements"][0])
    row["id"] = "coin.hud"
    del row["taxonomy"]
    design["observable_requirements"].append(row)
    annotation = design["observable_requirements"][0]["taxonomy"]
    annotation["primary_domains"] = annotation.pop("primary_domain")
    issues = validate_requirement_taxonomy(design)
    assert any("coin.hud.taxonomy" in issue for issue in issues)
    assert any("missing fields primary_domain" in issue for issue in issues)
    assert any("unknown fields primary_domains" in issue for issue in issues)
    del design["taxonomy_version"]
    assert any("taxonomy_version" in issue for issue in validate_requirement_taxonomy(design))


def test_duplicate_ids_cannot_hide_unannotated_requirements():
    design = _design()
    design["observable_requirements"].append({"id": "coin.single_award"})
    issues = validate_requirement_taxonomy(design)
    assert any("unique requirement ID" in issue for issue in issues)
    assert any("add primary_domain" in issue for issue in issues)


@pytest.mark.parametrize("requirements", [None, {}, ["invalid"], [{"id": []}]])
def test_malformed_requirement_collections_report_repairable_errors(requirements):
    design = _design()
    design["observable_requirements"] = requirements
    assert validate_requirement_taxonomy(design)


@pytest.mark.parametrize("native_codex", [True, False])
def test_skill_snapshot_binds_the_shared_vocabulary_and_validator(tmp_path, native_codex):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    skill = snapshot_skill(
        tmp_path / "analysis", tmp_path / "codex", run_dir, native_codex=native_codex,
    )
    vocabulary = skill.parent / "references/taxonomy.json"
    assert vocabulary.read_bytes() == VOCABULARY_PATH.read_bytes()
    provenance = json.loads((run_dir / "instructions.json").read_text())
    assert provenance["skill_files_sha256"]["references/taxonomy.json"] == hashlib.sha256(
        vocabulary.read_bytes()
    ).hexdigest()
    code = Path(__file__).resolve().parents[1] / "bench_builder/taxonomy.py"
    assert provenance["code_files_sha256"]["taxonomy.py"] == hashlib.sha256(code.read_bytes()).hexdigest()


def test_invalid_classification_is_explicit_and_cannot_change_status_counts():
    from bench_builder.taxonomy import project_requirement_taxonomy, summarize_requirement_taxonomy
    row = _design()["observable_requirements"][0]
    row["taxonomy"]["primary_domain"] = "new.invented"
    original = copy.deepcopy(row)
    metadata = project_requirement_taxonomy(row, TAXONOMY_VERSION)
    assert "taxonomy" not in metadata and metadata["taxonomy_issues"]
    assert row == original
    report = summarize_requirement_taxonomy(
        [{"id": row["id"], **metadata}], {row["id"]: "failed"},
        status_names=("passed", "failed", "pending"), default_status="pending",
        denominator="test_requirement_ids",
    )
    assert report["requirement_count"] == 1
    assert report["domains"] == {}
    assert report["invalid_requirement_ids"] == [row["id"]]
    assert report["unclassified"] == {"total": 1, "counts": {"passed": 0, "failed": 1, "pending": 0}}


RETIRED_LEAVES = (
    "social.roles", "social.cooperation", "social.shared_state",
    "narrative.dialogue", "narrative.branching", "narrative.story_state",
    "audio.events", "audio.mix", "audio.continuity", "flow.persistence",
)


def test_active_scope_is_single_player_without_experience_audio_or_story_systems():
    vocabulary = json.loads(VOCABULARY_PATH.read_text())
    assert TAXONOMY_VERSION == "gamedev-requirements-v2-draft"
    assert set(vocabulary["domains"]) == {
        "controls", "space", "rules", "resources", "agents", "flow", "world", "interface", "visuals",
    }
    assert sum(len(domain["leaves"]) for domain in vocabulary["domains"].values()) == 27
    assert set(vocabulary["levels"]) == {"structure", "transition", "sequence"}


@pytest.mark.parametrize("leaf", RETIRED_LEAVES)
@pytest.mark.parametrize("secondary", [False, True])
def test_retired_labels_are_invalid_for_v2_but_preserved_under_v1(leaf, secondary):
    from bench_builder.taxonomy import project_requirement_taxonomy

    design = _design()
    row = design["observable_requirements"][0]
    if secondary:
        row["taxonomy"]["secondary_domains"] = [leaf]
    else:
        row["taxonomy"]["primary_domain"] = leaf
    assert validate_requirement_taxonomy(design)
    design["taxonomy_version"] = "gamedev-requirements-v1-draft"
    before = copy.deepcopy(design)
    assert not validate_requirement_taxonomy(design, expected_version=design["taxonomy_version"])
    assert project_requirement_taxonomy(row, design["taxonomy_version"])["taxonomy"] == row["taxonomy"]
    assert design == before
    assert any("bound input manifest" in error for error in validate_requirement_taxonomy(design, expected_version=TAXONOMY_VERSION))


def test_experience_is_historical_only_and_keeps_historical_diagnostics():
    from bench_builder.taxonomy import summarize_requirement_taxonomy

    design = _design()
    row = design["observable_requirements"][0]
    row["taxonomy"]["level"] = "experience"
    assert validate_requirement_taxonomy(design)
    row["taxonomy_version"] = "gamedev-requirements-v1-draft"
    report = summarize_requirement_taxonomy(
        [row], {row["id"]: "unknown"}, status_names=("pass", "fail", "unknown"),
        default_status="unknown", denominator="historical_requirements",
    )
    assert report["levels"]["experience"]["counts"]["unknown"] == 1
    assert not report["invalid_requirement_ids"]


def test_archived_vocabulary_is_bound_into_new_skill_snapshots(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    skill = snapshot_skill(tmp_path / "analysis", tmp_path / "codex", run_dir)
    relative = "references/taxonomy-versions/gamedev-requirements-v1-draft.json"
    original = VOCABULARY_PATH.parent / "taxonomy-versions/gamedev-requirements-v1-draft.json"
    assert (skill.parent / relative).read_bytes() == original.read_bytes()
    metadata = json.loads((run_dir / "instructions.json").read_text())
    assert metadata["skill_files_sha256"][relative] == hashlib.sha256(original.read_bytes()).hexdigest()
