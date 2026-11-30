from __future__ import annotations

import hashlib

import pytest

from bench_builder import video_agent_inventory as inventory
from bench_builder import wiki_evidence as wiki
from bench_builder.wiki_storage import read_json, save_json


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "video_agent"
    text = "Potion mechanics\nIn version 1.0, a healing potion restores 50 HP. It consumes one potion.\nAt full health no HP is added."
    article = root / "wiki/pages/wiki-potion.txt"
    article.parent.mkdir(parents=True)
    article.write_text(text, encoding="utf-8")
    config = {"enabled": True, "game_name": "Fixture game", "game_version": "1.0"}
    source = {"id": "wiki-potion", "url": "https://wiki.example.org/Potion", "title": "Potion",
              "kind": "community_wiki", "path": "wiki/pages/wiki-potion.txt",
              "sha256": hashlib.sha256(article.read_bytes()).hexdigest(), "read_complete": True}
    save_json(root / "wiki/config.json", config)
    save_json(root / "wiki/manifest.json", {"version": 1, "sources": [source], "failures": []})
    design = {"wiki_research": {"enabled": True, "scope": "Potion mechanics in version 1.0", "limitations": []},
              "observable_requirements": [{"id": "heal", "evidence_status": "documented", "evidence_refs": [],
                  "acceptance": "Drinking a potion at low health restores 50 HP", "evaluation_unit": "event",
                  "source_refs": [{"source_id": "wiki-potion", "quote": "a healing potion restores 50 HP.",
                                   "claim": "Potion restores 50 HP in version 1.0"}]}],
              # Gameplay footage without a recorded trace: the inputs read from it (bench_builder.inferred_input).
              "input_timeline": {"controls": {"drink": "KeyR"}, "mouse_deg_per_px": 0.1,
                                 "control": [{"start": 0.0, "end": 1.0, "camera": "none"}],
                                 "actions": [{"t": 0.5, "action": "drink"}]}}
    save_json(root / "analysis/game_design.json", design)
    return root, design, article


def test_enabled_requires_verified_full_article_citations(package):
    root, design, article = package
    assert wiki.validate_wiki_evidence(root, design) == []
    loaded = wiki.load_cited_sources(root, design)
    assert loaded["wiki-potion"]["text"] == article.read_bytes().decode("utf-8")
    design["observable_requirements"][0]["source_refs"][0]["quote"] = "Potion heals 500 HP"
    assert "absent from snapshot" in wiki.validate_wiki_evidence(root, design)[0]


@pytest.mark.parametrize("mutation, message", [
    (lambda d, m: d["observable_requirements"][0].update(source_refs=[]), "need source_refs"),
    (lambda d, m: m["sources"][0].update(read_complete=False), "not been read completely"),
    (lambda d, m: m["sources"][0].update(sha256="modified"), "digest"),
    (lambda d, m: m["sources"][0].update(path="../secret.txt"), "relative path"),
    (lambda d, m: d["observable_requirements"][0]["source_refs"][0].update(source_id="invented"), "unknown Wiki"),
])
def test_missing_fabricated_unread_or_modified_sources_cannot_complete(package, mutation, message):
    root, design, _ = package
    manifest = read_json(root / "wiki/manifest.json")
    mutation(design, manifest)
    save_json(root / "wiki/manifest.json", manifest)
    assert message in wiki.validate_wiki_evidence(root, design)[0]


def test_disabled_mode_cannot_smuggle_documented_claims(package):
    root, design, _ = package
    save_json(root / "wiki/config.json", {"enabled": False})
    assert "require Wiki research enabled" in wiki.validate_wiki_evidence(root, design)[0]
    assert wiki.validate_wiki_evidence(root, {"observable_requirements": []}) == []


def test_failed_research_can_complete_only_with_explicit_limitations(package):
    root, design, _ = package
    design["observable_requirements"] = []
    save_json(root / "wiki/manifest.json", {"sources": [], "failures": [{"url": "https://wiki.example.org", "error": "HTTP 403"}]})
    assert "limitations" in wiki.validate_wiki_evidence(root, design)[0]
    design["wiki_research"]["limitations"] = ["Wiki returned HTTP 403; mechanics are unresolved."]
    assert wiki.validate_wiki_evidence(root, design) == []


def test_inventory_completion_includes_wiki_checks(package, monkeypatch):
    root, design, _ = package
    monkeypatch.setattr(inventory, "_status", lambda *_: {"ready": True, "pending": [], "counts": {}})
    assert inventory.inventory_status(root / "samples", root / "analysis")["ready"]
    design["observable_requirements"][0]["source_refs"][0]["quote"] = "fabrication"
    save_json(root / "analysis/game_design.json", design)
    assert not inventory.inventory_status(root / "samples", root / "analysis")["ready"]


def _list_image(root, *, downloaded=True):
    """Add one image to the manifest, saved under wiki/images when `downloaded`."""
    record = {"id": "wiki-img-map", "url": "https://wiki.example.org/images/Cellar_map.png",
              "caption": "Cellar map", "page_id": "wiki-potion"}
    if downloaded:
        saved = root / "wiki/images/wiki-img-map.png"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(b"saved map pixels")
        record.update(path="wiki/images/wiki-img-map.png", sha256=hashlib.sha256(saved.read_bytes()).hexdigest())
    manifest = read_json(root / "wiki/manifest.json")
    manifest["images"] = [record]
    save_json(root / "wiki/manifest.json", manifest)
    return {"source_id": "wiki-img-map", "claim": "The cellar has two rooms joined by a north corridor"}


def test_downloaded_image_can_be_cited_by_requirements_and_places(package):
    root, design, _ = package
    ref = _list_image(root)
    design["observable_requirements"][0]["source_refs"].append(ref)
    design["places"] = [{"id": "cellar", "kind": "interior", "source_refs": [ref]}, "not an object"]
    assert wiki.validate_wiki_evidence(root, design) == []
    loaded = wiki.load_cited_sources(root, design)
    assert loaded["wiki-img-map"]["path"] == "wiki/images/wiki-img-map.png"
    assert "text" in loaded["wiki-potion"]


@pytest.mark.parametrize("downloaded, mutation, message", [
    (False, lambda root, ref: None, "has not been downloaded"),
    (True, lambda root, ref: (root / "wiki/images/wiki-img-map.png").write_bytes(b"replaced"), "digest"),
    (True, lambda root, ref: ref.update(quote="a healing potion restores 50 HP."), "a claim and no quote"),
    (True, lambda root, ref: ref.update(claim=" "), "a claim and no quote"),
    (True, lambda root, ref: ref.update(source_id="wiki-img-invented"), "unknown Wiki"),
])
def test_image_citation_needs_a_saved_unchanged_image_and_a_claim(package, downloaded, mutation, message):
    root, design, _ = package
    ref = _list_image(root, downloaded=downloaded)
    mutation(root, ref)
    design["places"] = [{"id": "cellar", "kind": "interior", "source_refs": [ref]}]
    assert message in wiki.validate_wiki_evidence(root, design)[0]


def test_image_record_cannot_point_at_a_file_outside_the_image_directory(package):
    root, design, article = package
    ref = _list_image(root)
    manifest = read_json(root / "wiki/manifest.json")
    manifest["images"][0].update(path="wiki/pages/wiki-potion.txt", sha256=hashlib.sha256(article.read_bytes()).hexdigest())
    save_json(root / "wiki/manifest.json", manifest)
    design["observable_requirements"][0]["source_refs"] = [ref]
    assert "inside wiki/images" in wiki.validate_wiki_evidence(root, design)[0]


def test_places_follow_the_page_citation_rules(package):
    root, design, _ = package
    design["places"] = [{"id": "shop", "kind": "interior", "source_refs": [
        {"source_id": "wiki-potion", "quote": "It consumes one potion.", "claim": "Potions are single use"}]}]
    assert wiki.validate_wiki_evidence(root, design) == []
    design["places"][0]["source_refs"][0]["quote"] = "The shop is 12 m wide"
    assert "shop: quoted Wiki text is absent" in wiki.validate_wiki_evidence(root, design)[0]
