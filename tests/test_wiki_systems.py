"""The Wiki research deliverables: systems table, maps item, their coverage, and where they reach."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from bench_builder import contract_audit as audit
from bench_builder import video_agent_inventory as inventory
from bench_builder import wiki_research
from bench_builder import wiki_sources as sources
from bench_builder import wiki_systems as systems
from bench_builder.wiki_storage import read_json, save_json

TEXT = ("Reloading\nReloading the pistol takes 1.6 seconds and refills the 12 round magazine.\n"
        "Since patch 2.0 the clock is hidden in the HUD.\nSprinting drains no stamina outside combat.")
QUOTE = {"source_id": "wiki-reload", "quote": "Reloading the pistol takes 1.6 seconds", "claim": "Reload time"}


def _key(t: float, event: str, code: str, key: str) -> str:
    return json.dumps({"time_ns": int(t * 1e9), "event": event, "code": code, "key": key, "repeat": False}) + "\n"


@pytest.fixture
def package(tmp_path):
    """A video task: ``video_agent/`` (the Video Agent's package) with ``recordings/`` beside it."""
    root = tmp_path / "task" / "video_agent"
    article = root / "wiki/pages/wiki-reload.txt"
    article.parent.mkdir(parents=True)
    article.write_text(TEXT, encoding="utf-8")
    source = {"id": "wiki-reload", "url": "https://wiki.example.org/wiki/Reloading", "title": "Reloading",
              "final_url": "https://wiki.example.org/wiki/Reloading", "kind": "community_wiki",
              "path": "wiki/pages/wiki-reload.txt", "sha256": hashlib.sha256(article.read_bytes()).hexdigest(),
              "read_complete": True}
    save_json(root / "wiki/config.json", {"enabled": True, "game_name": "Fixture game", "game_version": "1.0",
                                          "seed_urls": ["https://wiki.example.org/wiki/Reloading"], "max_pages": 5})
    save_json(root / "wiki/manifest.json", {"version": 1, "sources": [source], "failures": [], "images": [],
                                            "searches": [{"query": "stamina wiki", "results": []}]})
    save_json(root / "input-manifest.json", {"schema_version": 1, "analysis_dir": "analysis",
                                             systems.PIN: systems.VERSION})
    recording = tmp_path / "task" / "recordings" / "session-1"
    (recording / "nitrogen").mkdir(parents=True)
    (recording / "input.jsonl").write_text(
        _key(0.0, "key_press", "KeyW", "w") + _key(4.0, "key_release", "KeyW", "w")
        + _key(5.0, "key_press", "KeyR", "r") + _key(5.1, "key_release", "KeyR", "r")
        + _key(9.0, "key_press", "KeyR", "r") + _key(9.2, "key_release", "KeyR", "r")
        + json.dumps({"time_ns": int(2e9), "event": "mouse_move", "dx": 4, "dy": 0}) + "\n", encoding="utf-8")
    (recording / "nitrogen" / "controls.json").write_text(json.dumps({"inputs": [
        {"id": "left_stick_up", "label": "Left stick up", "code": "KeyW"},
        {"id": "north", "label": "Triangle (North face button)", "code": "KeyR"}]}), encoding="utf-8")
    return root


def _design() -> dict:
    """A complete analysis: every input and HUD type in a row, one adopted rule with its probe, maps closed."""
    return {
        "object_catalog": [{"type_id": "ammo-counter", "category": "ui"}, {"type_id": "clock", "category": "ui"},
                           {"type_id": "crate", "category": "prop"},
                           {"type_id": "recorder-overlay", "category": "ui", "reference_only": True}],
        "observable_requirements": [
            {"id": "reload.time", "priority": "important", "category": "gameplay", "evidence_status": "documented",
             "source_kind": "wiki", "evidence_refs": [], "acceptance": "Reloading takes 1.6 s.", "source_refs": [QUOTE]},
            {"id": "ui.ammo", "category": "ui", "evidence_status": "observed", "evidence_refs": ["ev.t5"],
             "acceptance": "Counter shows 12."}],
        "reference_checkpoints": [],
        "rule_probes": [{"id": "probe.reload", "requirement_id": "reload.time", "checkpoint": None,
                         "inputs": [{"t": 0.5, "event": "key_press", "code": "KeyR"}], "duration_seconds": 4,
                         "expect": [{"kind": "state", "path": "player.ammo", "op": "within_seconds", "from": 0.5,
                                     "to": 12, "value": 1.6}]}],
        "wiki_research": {"enabled": True, "scope": "The recorded minute", "limitations": [], "systems": [
            {"id": "reload", "system": "Reloading", "inputs": ["KeyR"], "type_ids": ["ammo-counter"],
             "observed": "Triangle at 5 s and 9 s refills the counter", "pages": ["wiki-reload"],
             "wiki_says": "Reload takes 1.6 s; magazine holds 12.", "requirement_ids": ["reload.time", "ui.ammo"]},
            {"id": "move", "system": "Movement and stamina", "inputs": ["left_stick", "mouse_move"],
             "not_adopted": {"reason": "not_documented", "detail": "No article gives a walking speed.",
                             "searched": ["stamina"]}},
            {"id": "clock", "system": "HUD clock", "type_ids": ["clock"],
             "not_adopted": {"reason": "version_conflict", "detail": "The recording shows a clock at 3 s.",
                             "source_refs": [{"source_id": "wiki-reload", "claim": "Patch 2.0 hides the clock",
                                              "quote": "Since patch 2.0 the clock is hidden in the HUD."}]}}],
            "maps": {"status": "none_found", "pages": ["wiki-reload"]}},
    }


def test_inputs_come_from_the_recording_beside_the_package_with_their_gamepad_names(package):
    assert systems.recordings_root(package) == package.parent
    used = {entry["input"]: entry for entry in systems.used_inputs(package)}
    assert used["KeyR"] == {"input": "KeyR", "key": "r", "pad": "north", "label": "Triangle (North face button)",
                            "count": 2, "held_seconds": 0.3, "first_seconds": [5.0, 9.0]}
    assert used["KeyW"]["held_seconds"] == 4.0 and used["mouse_move"] == {
        "input": "mouse_move", "count": 1, "first_seconds": [2.0]}
    # A row names an input by code, key, pad id or label, or by a prefix that groups a stick's directions.
    assert all(systems._covers(name, used["KeyW"]) for name in ("KeyW", "w", "left_stick_up", "left_stick", "Left stick"))
    assert not systems._covers("right_stick", used["KeyW"]) and not systems._covers("", used["KeyW"])
    assert systems.used_inputs(package / "missing") == []


def test_a_complete_table_is_ready_and_reports_what_was_done(package):
    report = systems.coverage(package, _design())
    assert report["ready"] and report["pending"] == []
    assert report["systems"] == {"rows": 3, "adopted": 1, "not_documented": 1, "version_conflict": 1,
                                 "out_of_scope": 0, "no_access": 0, "open": 0}
    assert report["inputs"] == {"used": 3, "without_row": []}
    assert report["hud_types"] == {"total": 2, "without_row": []}  # overlays of the recorder are not the game's HUD
    assert report["pages"] == {"read": 1, "partially_read": 0, "limit": 5, "unused": 4,
                               "systems_without_page": ["move"]}
    assert report["maps"]["status"] == "none_found"
    # Unused pages with a system nobody read a page for is advice, never a blocker.
    assert "4 of 5 pages are unused" in report["advice"][0] and "move" in report["advice"][0]
    assert systems.summary(report) == ("Wiki: 1 of 3 systems adopted, 2 explained, 0 open; 1 rule probes; "
                                       "1 of 5 pages read; maps none_found")


def test_a_missing_table_lists_the_inputs_and_hud_types_to_cover(package):
    design = _design()
    del design["wiki_research"]["systems"], design["wiki_research"]["maps"]
    report = systems.coverage(package, design)
    assert not report["ready"]
    assert report["pending"][0].startswith("wiki_research.systems: missing. Write one row per game system")
    assert report["pending"][1].endswith("no row names: KeyR (Triangle (North face button)) x2, left_stick x1, mouse_move x1")
    assert report["pending"][2].endswith("HUD types no row names in type_ids: ammo-counter, clock")
    assert report["pending"][3].startswith("wiki_research.maps: say whether the Wiki has a map")
    assert [entry["input"] for entry in report["inputs"]["without_row"]] == ["KeyR", "KeyW", "mouse_move"]


def _row(design: dict, key: str) -> dict:
    return next(row for row in design["wiki_research"]["systems"] if row["id"] == key)


@pytest.mark.parametrize("mutate, message", [
    (lambda d: _row(d, "reload").update(requirement_ids=["ui.ammo"]), "none of its requirement_ids cites the Wiki"),
    (lambda d: _row(d, "reload").update(requirement_ids=["invented"]), "not in observable_requirements: invented"),
    (lambda d: _row(d, "reload").pop("wiki_says"), "`wiki_says` states the rule"),
    (lambda d: d.update(rule_probes=[]), "adopted without a rule probe: add a rule_probes entry for reload.time"),
    (lambda d: _row(d, "reload").update(not_adopted={"reason": "out_of_scope", "detail": "x"}), "has both"),
    (lambda d: _row(d, "reload").update(type_ids=["invented"]), "type_ids not in object_catalog: invented"),
    (lambda d: _row(d, "move").pop("not_adopted"), "is neither adopted nor explained"),
    (lambda d: _row(d, "move")["not_adopted"].update(reason="unsure"), "is neither adopted nor explained"),
    (lambda d: _row(d, "move")["not_adopted"].update(detail=" "), "not_adopted.detail says why"),
    (lambda d: _row(d, "move")["not_adopted"].update(searched=["never run"]), "not_documented names the search_wiki queries"),
    # A page read for something else does not show that this system is undocumented.
    (lambda d: (_row(d, "move")["not_adopted"].pop("searched"), _row(d, "move").update(pages=["wiki-reload"])),
     "not_documented names the search_wiki queries"),
    (lambda d: _row(d, "move").update(not_adopted={"reason": "out_of_scope", "detail": "Cutscene only."}),
     "out_of_scope names what was read or searched"),
    (lambda d: _row(d, "move")["not_adopted"].update(reason="no_access"), "no_access applies after a failed request"),
    (lambda d: _row(d, "clock")["not_adopted"]["source_refs"][0].update(quote="The clock is always shown."),
     "version_conflict quotes the passage"),
    (lambda d: _row(d, "clock")["not_adopted"].pop("source_refs"), "version_conflict quotes the passage"),
    (lambda d: _row(d, "clock").update(id="move"), "needs a unique id"),
    (lambda d: _row(d, "clock").pop("type_ids"), "names what in the recording belongs to it"),
])
def test_a_row_without_a_checked_outcome_is_open(package, mutate, message):
    design = _design()
    mutate(design)
    report = systems.coverage(package, design)
    assert not report["ready"] and report["systems"]["open"] == 1
    assert any(message in line for line in report["pending"]), report["pending"]


def test_reasons_are_checked_against_the_research_record(package):
    design = _design()
    # Ruling a system out takes a read page or a search that was really run.
    _row(design, "move")["not_adopted"] = {"reason": "out_of_scope", "detail": "Walking is scripted in this clip."}
    _row(design, "move")["pages"] = ["wiki-reload"]
    assert systems.coverage(package, design)["systems"]["out_of_scope"] == 1
    # no_access is accepted once a failed request (or a reached page limit) is on record.
    _row(design, "move").pop("pages")
    _row(design, "move")["not_adopted"].update(reason="no_access")
    manifest = read_json(package / "wiki/manifest.json")
    save_json(package / "wiki/manifest.json", {**manifest, "failures": [{"status": "blocked", "url": "https://wiki.example.org/wiki/Sprint"}]})
    assert systems.coverage(package, design)["systems"]["no_access"] == 1
    save_json(package / "wiki/manifest.json", manifest)
    save_json(package / "wiki/config.json", {**read_json(package / "wiki/config.json"), "max_pages": 1})
    assert systems.coverage(package, design)["ready"]
    # An adopted rule that state cannot show says so on the requirement instead of having a probe.
    design["rule_probes"] = []
    design["observable_requirements"][0]["unprobeable"] = "An animation length the build's state does not expose."
    assert systems.coverage(package, design)["ready"]
    # Nothing adopted is reported, not blocked.
    _row(design, "reload").pop("requirement_ids")
    _row(design, "reload")["not_adopted"] = {"reason": "out_of_scope", "detail": "Nothing is reloaded in the clip."}
    _row(design, "reload")["pages"] = ["wiki-reload"]
    report = systems.coverage(package, design)
    assert report["ready"] and report["advice"][0].startswith("No system is adopted from the Wiki")


def test_maps_are_found_and_cited_or_searched_and_not_found(package):
    design = _design()
    manifest = read_json(package / "wiki/manifest.json")
    picture = package / "wiki/images/wiki-img-plan.png"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"png")
    listed = {"id": "wiki-img-plan", "url": "https://img.example.org/a/ab/Level_1_floor_plan.png", "caption": "",
              "alt": "", "section": "Gallery"}
    save_json(package / "wiki/manifest.json", {**manifest, "images": [listed, {
        "id": "wiki-img-art", "url": "https://img.example.org/a/ab/Concept_art.png", "caption": "Roadmap art"}]})
    report = systems.coverage(package, design)
    # "none found" does not stand while a listed image that looks like a map was never opened.
    assert report["maps"]["candidates_not_opened"] == ["wiki-img-plan"]
    assert "look like maps and were not opened: read_wiki_image wiki-img-plan" in report["pending"][-1]
    saved = {**listed, "path": "wiki/images/wiki-img-plan.png", "sha256": hashlib.sha256(b"png").hexdigest()}
    save_json(package / "wiki/manifest.json", {**manifest, "images": [saved]})
    assert systems.coverage(package, design)["ready"]  # opened and judged not to be this place
    design["wiki_research"]["maps"] = {"status": "found"}
    assert "no place or requirement cites a saved Wiki image" in systems.coverage(package, design)["pending"][-1]
    design["places"] = [{"id": "level-1", "source_refs": [{"source_id": "wiki-img-plan", "claim": "Two rooms."}]}]
    design["wiki_research"]["subjects"] = [{"id": "level-1", "place_ids": ["level-1"], "pages": ["wiki-reload"]}]
    report = systems.coverage(package, design)
    assert report["ready"] and report["maps"] == {"status": "found", "cited_images": ["wiki-img-plan"],
                                                  "candidates_not_opened": []}
    design["wiki_research"]["maps"] = {"status": "none_found", "pages": ["wiki-unread"]}
    assert "names the fully read pages" in systems.coverage(package, design)["pending"][-1]
    # When every request failed there is no page to name; the failures are the record.
    save_json(package / "wiki/manifest.json", {"version": 1, "sources": [], "images": [], "searches": [],
                                               "failures": [{"status": "blocked", "url": "https://wiki.example.org/wiki/Reloading"}]})
    design["wiki_research"]["maps"] = {"status": "none_found"}
    assert not any(line.startswith("wiki_research.maps") for line in systems.coverage(package, design)["pending"])


def test_the_status_check_and_the_wiki_status_report_coverage_only_for_jobs_that_owe_it(package, monkeypatch):
    monkeypatch.setattr(inventory, "_status", lambda *_: {"ready": True, "pending": ["other work"], "counts": {}})
    design = _design()
    design["wiki_research"]["systems"].pop()   # the clock row: its HUD type is no longer covered
    save_json(package / "analysis/game_design.json", design)
    status = inventory.inventory_status(package / "samples", package / "analysis")
    # Wiki lines come first: the status tool and the runner's feedback cut the list.
    assert status["pending"] == ["wiki_research.systems: HUD types no row names in type_ids: clock", "other work"]
    assert status["wiki_coverage"]["systems"]["rows"] == 2 and "pending" not in status["wiki_coverage"]
    service = wiki_research.WikiResearchService(package, fetcher=lambda _: pytest.fail("no fetch"))
    assert service.get_wiki_status()["coverage"]["hud_types"]["without_row"] == ["clock"]

    save_json(package / "analysis/game_design.json", _design())
    assert inventory.inventory_status(package / "samples", package / "analysis")["pending"] == ["other work"]
    assert service.get_wiki_status()["coverage"]["ready"]

    # Analyses made before the pin, and research that is off, are not checked and report nothing.
    save_json(package / "analysis/game_design.json", {**_design(), "wiki_research": {
        "enabled": True, "scope": "The recorded minute", "limitations": []}})
    save_json(package / "input-manifest.json", {"schema_version": 1, "analysis_dir": "analysis"})
    status = inventory.inventory_status(package / "samples", package / "analysis")
    assert status["pending"] == ["other work"] and "wiki_coverage" not in status
    assert "coverage" not in service.get_wiki_status() and systems.package_coverage(package) is None
    save_json(package / "input-manifest.json", {"schema_version": 1, systems.PIN: systems.VERSION})
    save_json(package / "wiki/config.json", {"enabled": False})
    assert not systems.required(package) and systems.package_coverage(package, _design()) is None


def test_an_unreadable_contract_counts_as_an_empty_table(package):
    (package / "analysis").mkdir()
    (package / "analysis/game_design.json").write_text("{ not json", encoding="utf-8")
    report = systems.package_coverage(package)
    assert report["pending"][0].startswith("wiki_research.systems: missing")


def test_the_status_tool_finds_the_recording_beside_the_package(tmp_path, monkeypatch):
    from bench_builder import feel_track, source_tracks
    from test_video_agent_tools import _service

    video = _service(tmp_path)
    (video.package_dir.parent / "recordings").mkdir(exist_ok=True)
    analysis = video.package_dir / "analysis"
    analysis.mkdir()
    asked = []
    monkeypatch.setattr(source_tracks, "save_source_tracks", lambda *_: {})
    monkeypatch.setattr(feel_track, "save_feel_track", lambda package, *_: asked.append(package) or "feel")
    tracks = inventory.VideoInventoryService(video, analysis)._refresh_channel_tracks()
    # The task folder, not the Video Agent's own package: that is where recordings/ lives.
    assert asked == [video.package_dir.parent] and tracks == {feel_track.FILE: "feel"}


# Search --------------------------------------------------------------------------------------

def test_search_asks_the_seed_wiki_itself_before_public_search(package):
    asked = []

    def site(url, terms):
        asked.append((url, terms))
        return [{"url": "https://wiki.example.org/wiki/Stamina", "title": "Stamina"}] if terms == "stamina" else []

    service = wiki_research.WikiResearchService(
        package, site_search_fn=site, search_fn=lambda query: [{"url": "https://other.example.org/wiki/X", "title": query}])
    result = service.search_wiki("Fixture game stamina wiki")
    # The game's name and the word "wiki" would only narrow a search inside the game's own wiki.
    assert asked == [("https://wiki.example.org/wiki/Reloading", "stamina")]
    assert result["status"] == "ok" and result["provider"] == "mediawiki:wiki.example.org"
    assert result["results"] == [{"url": "https://wiki.example.org/wiki/Stamina", "title": "Stamina"}]
    fallback = service.search_wiki("grappling hook")
    assert fallback["provider"] == "custom" and fallback["results"][0]["url"] == "https://other.example.org/wiki/X"
    assert fallback["warnings"] == ['wiki.example.org: no article matches "grappling hook"']
    recorded = read_json(package / "wiki/manifest.json")["searches"]
    assert [item["query"] for item in recorded[-2:]] == ["Fixture game stamina wiki", "grappling hook wiki"]


def test_mediawiki_search_merges_title_and_text_matches(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        if "/w/api.php" not in url:
            raise sources.WikiFetchError("Wiki returned HTTP 404", "error")
        if "action=opensearch" in url:
            body = ["dash", ["Dash"], [""], ["https://wiki.example.org/wiki/Dash"]]
        else:
            body = {"query": {"pages": [
                {"index": 2, "title": "Stamina", "fullurl": "https://wiki.example.org/wiki/Stamina"},
                {"index": 1, "title": "Dash", "fullurl": "https://wiki.example.org/wiki/Dash"},
                {"index": 3, "title": "Local", "fullurl": "http://localhost/wiki/Local"}]}}
        return sources.FetchResult(json.dumps(body).encode(), url, "application/json")

    monkeypatch.setattr(sources, "fetch_public_url", fetch)
    found = sources.search_mediawiki("https://wiki.example.org/wiki/Reloading", "dash stamina")
    assert found == [{"url": "https://wiki.example.org/wiki/Dash", "title": "Dash"},
                     {"url": "https://wiki.example.org/wiki/Stamina", "title": "Stamina"}]
    assert calls[0].startswith("https://wiki.example.org/api.php?") and "search=dash%20stamina" in calls[0]
    monkeypatch.setattr(sources, "fetch_public_url", lambda url: sources.FetchResult(b"<html>", url, "text/html"))
    with pytest.raises(sources.WikiFetchError, match="no MediaWiki search API"):
        sources.search_mediawiki("https://guide.example.org/Reloading", "dash")


# Downstream ----------------------------------------------------------------------------------

def test_the_audit_labels_wiki_only_rows_itself_and_records_coverage(package, tmp_path):
    asked = []

    def reviewer(command, cwd, prompt):
        rows = json.loads(prompt.split("## Requirements\n\n", 1)[1])
        asked.extend(row["id"] for row in rows)
        return {"requirements": [{"id": row["id"], "evidence_quality": "clear", "reason": "legible"} for row in rows]}

    design = _design()
    design["evidence"] = [{"id": "ev.t5", "timestamp_seconds": 5.0}]
    design["observable_requirements"].append({
        "id": "lore.name", "category": "visual", "evidence_status": "documented", "evidence_refs": [],
        "acceptance": "The pistol is called Unity.", "source_refs": [QUOTE]})
    annotated, _ = audit.audit_contract(
        design, video=tmp_path / "clip.mp4", duration=20.0, output=tmp_path / "audit", command=object(),
        reviewer_runner=reviewer, renderer=lambda video, at, output: True,
        attainability={"status": "no_input_trace"}, wiki_coverage=systems.coverage(package, design))
    rows = {row["id"]: row for row in annotated["observable_requirements"]}
    # No reviewer is asked whether frames show a rule the recording never plays.
    assert asked == ["ui.ammo"]
    assert rows["reload.time"]["informational"] is True
    assert "Rule probe `probe.reload` tests it by script and counts in the play score" in rows["reload.time"]["evidence_note"]
    assert "without a rule probe" in rows["lore.name"]["evidence_note"]
    record = annotated["contract_audit"]
    assert record["status"] == "done" and record["observability"]["documented_only"] == ["reload.time", "lore.name"]
    assert record["wiki_coverage"]["systems"]["adopted"] == 1 and "open_rows" not in record["wiki_coverage"]
    assert "Wiki: 1 of 3 systems adopted" in audit.summary_line(record)
    # Without reviewers the Wiki-only rows are labelled all the same; a contract without them is untouched.
    checked, _ = audit.audit_contract(design, video=tmp_path / "clip.mp4", duration=20.0, output=tmp_path / "checks",
                                      attainability={"status": "no_input_trace"})
    assert checked["observable_requirements"][0]["informational"] is True
    assert "wiki_coverage" not in checked["contract_audit"] and "Wiki:" not in audit.summary_line(checked["contract_audit"])


def test_adopted_rules_reach_the_builder_instructions():
    from bench_builder.video_build_task import _space_lines

    text = _space_lines(_design())
    assert "## Game systems the Wiki documents" in text
    assert "- Reloading: Reload takes 1.6 s; magazine holds 12. (keys KeyR) → `reload.time`, `ui.ammo`" in text
    assert "Movement and stamina" not in text          # rows that adopted nothing are not instructions
    assert "`player.ammo`" in text                      # the probe's state path, from the existing section
    plain = _design()
    del plain["wiki_research"]
    assert "the Wiki documents" not in _space_lines(plain) and systems.adopted_rules({}) == []


BOSS = ("The Boss\nPart 1\nThe Squire\n- Squire Slash: a quick slash from the left side, twice.\nPart 2\nThe Boss\n"
        "Phase 1\n- Cloud Walk: bows his head then dashes a long distance forward, slashing once.\n"
        "- Ashina Cross: sheathes his katana and channels for 2.8 seconds, then unleashes the art.\n- Gallery\n")
CROSS = {"source_id": "wiki-boss", "quote": "Ashina Cross: sheathes his katana and channels for 2.8 seconds",
         "claim": "Ashina Cross wind-up"}
CLOUD = "Cloud Walk: bows his head then dashes a long distance forward"


def _with_boss_page(package) -> dict:
    article = package / "wiki/pages/wiki-boss.txt"
    article.write_text(BOSS, encoding="utf-8")
    manifest = read_json(package / "wiki/manifest.json")
    manifest["sources"].append({"id": "wiki-boss", "url": "https://wiki.example.org/wiki/Boss", "title": "The Boss",
                                "final_url": "https://wiki.example.org/wiki/Boss", "kind": "community_wiki",
                                "path": "wiki/pages/wiki-boss.txt", "read_complete": True,
                                "sha256": hashlib.sha256(article.read_bytes()).hexdigest()})
    save_json(package / "wiki/manifest.json", manifest)
    design = _design()
    design["object_catalog"].append({"type_id": "boss", "category": "character"})
    return design


def _cross_requirement_and_probe(design: dict) -> None:
    design["observable_requirements"].append({
        "id": "boss.cross", "priority": "important", "category": "gameplay", "evidence_status": "documented",
        "source_kind": "wiki", "evidence_refs": [], "acceptance": "Ashina Cross winds up for 2.8 s.",
        "source_refs": [CROSS]})
    design["rule_probes"].append({"id": "probe.cross", "requirement_id": "boss.cross", "checkpoint": None,
                                  "inputs": [], "duration_seconds": 5,
                                  "expect": [{"kind": "state", "path": "boss.windup_seconds", "op": "approx",
                                              "value": 2.8, "at": 3}]})


def _boss_subject() -> list:
    return [{"id": "boss", "type_ids": ["boss"], "pages": ["wiki-boss"], "skip": [
        {"source_id": "wiki-boss", "from": "Part 1", "to": "Part 2", "reason": "out_of_scope",
         "detail": "The squire is not fought in the recording."}]}]


def _boss_checklist(cloud_quote: str = CLOUD) -> list:
    return [
        {"id": "boss.cross", "subject": "boss", "kind": "move", "source_refs": [CROSS],
         "requirement_ids": ["boss.cross"]},
        {"id": "boss.cloud", "subject": "boss", "kind": "move",
         "source_refs": [{"source_id": "wiki-boss", "quote": cloud_quote, "claim": "Opener"}],
         "not_adopted": {"reason": "out_of_scope", "detail": "Never used in the recorded fight."}}]


def test_every_list_item_on_a_characters_articles_needs_a_checklist_row(package):
    design = _with_boss_page(package)
    report = systems.coverage(package, design)
    assert not report["ready"] and report["subjects"]["characters_without"] == ["boss"]
    assert report["pending"][0].startswith("wiki_research.subjects: missing. One row per character and place")
    design["wiki_research"]["subjects"] = _boss_subject()
    report = systems.coverage(package, design)
    # The squire's section is skipped and "- Gallery" is navigation: two moves are left, and neither has a row.
    assert report["checklist"]["items"] == 2 and report["checklist"]["uncovered"] == 2
    line = next(line for line in report["pending"] if line.startswith("wiki_research.checklist: 2 of 2"))
    assert "Cloud Walk: bows his head" in line and "Squire" not in line
    _cross_requirement_and_probe(design)
    design["rule_probes"][-1]["expect"] = []
    design["wiki_research"]["checklist"] = _boss_checklist("Cloud Walk: bows his head")
    report = systems.coverage(package, design)
    # A quote shorter than 40 characters does not stand for a longer item; an adopted item needs a scored probe.
    assert report["checklist"]["uncovered"] == 1 and "Cloud Walk" in report["checklist"]["uncovered_items"][0]
    assert any("checklist.boss.cross: no scored rule probe" in line for line in report["pending"])
    design["wiki_research"]["checklist"] = _boss_checklist()
    design["rule_probes"][-1]["expect"] = [{"kind": "state", "path": "boss.windup_seconds", "op": "approx",
                                            "value": 2.8, "at": 3}]
    report = systems.coverage(package, design)
    assert report["ready"], report["pending"]
    assert report["checklist"] == {"rows": 2, "adopted": 1, "not_adopted": 1, "open": 0, "items": 2,
                                   "uncovered": 0, "uncovered_items": []}
    assert systems.summary(report).endswith("checklist 1 adopted, 1 explained, 0 open, 0 of 2 items uncovered")
    assert systems.checklist_rules(design) == [
        "- boss (move): Ashina Cross: sheathes his katana and channels for 2.8 seconds → `boss.cross`"]


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["wiki_research"]["subjects"][0].update(pages=[]), "`pages` lists the fully read articles"),
    (lambda d: d["wiki_research"]["subjects"][0].update(pages=["wiki-unread"]), "pages not fully read: wiki-unread"),
    (lambda d: d["wiki_research"]["subjects"][0]["skip"][0].update({"from": "Part 9"}), "`from` is a whole line"),
    (lambda d: d["wiki_research"]["subjects"][0]["skip"][0].update(reason="boring"), "gives reason"),
    (lambda d: d["wiki_research"]["subjects"][0].update(type_ids=["ghost"]), "not in object_catalog or places: ghost"),
    (lambda d: d["wiki_research"]["subjects"][0].update(
        not_adopted={"reason": "not_documented", "detail": "x", "searched": ["boss moves"]}), "not_documented names"),
    (lambda d: d["wiki_research"]["checklist"][0].update(subject="nobody"), "`subject` names a wiki_research.subjects"),
    (lambda d: d["wiki_research"]["checklist"][0]["source_refs"][0].update(quote="Ashina Cross: invented"),
     "source_refs quote the item exactly"),
    (lambda d: d["wiki_research"]["checklist"][0].pop("requirement_ids"), "is neither adopted nor explained"),
    (lambda d: d["wiki_research"]["checklist"][0].update(requirement_ids=["ui.ammo"]), "none of its requirement_ids cites"),
])
def test_an_open_subject_or_checklist_row_says_what_is_missing(package, mutate, message):
    design = _with_boss_page(package)
    _cross_requirement_and_probe(design)
    design["wiki_research"]["subjects"] = _boss_subject()
    design["wiki_research"]["checklist"] = _boss_checklist()
    assert systems.coverage(package, design)["ready"]
    design = json.loads(json.dumps(design))
    for row in design["wiki_research"]["checklist"]:
        row["source_refs"] = [dict(ref) for ref in row["source_refs"]]
    mutate(design)
    report = systems.coverage(package, design)
    assert not report["ready"] and any(message in line for line in report["pending"]), report["pending"]


def test_the_video_agent_skill_asks_for_the_checklist():
    """From tests/test_video_agent.py, which Recreate-AAA no longer carries (it tests the harness's runner)."""
    root = Path(__file__).resolve().parents[1] / "skills" / "video-to-game-understanding"
    skill = (root / "SKILL.md").read_text(encoding="utf-8")
    contract = (root / "references" / "contract.md").read_text(encoding="utf-8")
    assert "`wiki_research.systems`, `wiki_research.subjects`, `wiki_research.checklist` and `wiki_research.maps`" in skill
    assert "**Checklist, item by item.**" in skill and "`checklist`: `[{id, subject, kind" in contract
