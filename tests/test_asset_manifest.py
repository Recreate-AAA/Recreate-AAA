import asyncio
import copy

import pytest

from bench_builder import video_agent_inventory as inventory
from bench_builder.asset_manifest import (
    ASSET_MANIFEST_VERSION, draft_asset_manifest, game_key, validate_asset_manifest,
)
from bench_builder.video_agent_tools import create_video_agent_mcp_server
from test_video_agent_inventory import _ready_design, _workflow


def _design():
    frame = "samples/video-0001/request-0001/frame-{:04d}.png"
    return {
        "game_identity": {"title": "Neon Rescue 2091", "developer": "Example Studio", "perspective": "first-person"},
        "evidence": [
            {"id": "e1", "video_id": "video-0001", "timestamp_seconds": 1.5, "frame_path": frame.format(0),
             "image_size": [640, 360]},
            {"id": "e2", "video_id": "video-0001", "timestamp_seconds": 4.5, "frame_path": frame.format(1),
             "image_size": [640, 360]},
        ],
        "object_catalog": [
            {"type_id": "guard", "name": "Guard", "category": "character", "states": ["idle"]},
            {"type_id": "car", "name": "Parked car", "category": "environment_prop", "states": ["parked"]},
            {"type_id": "pistol", "name": "Player pistol", "category": "weapon", "states": ["held"]},
            {"type_id": "garage", "name": "Parking garage", "category": "environment", "states": ["traversed"]},
            {"type_id": "hud_ammo", "name": "Ammo counter", "category": "ui", "states": ["shown"]},
            {"type_id": "recorder_logo", "name": "Recorder watermark", "category": "external_overlay",
             "reference_only": True},
            {"type_id": "barrel", "name": "Barrel", "category": "prop"},
        ],
        "reference_instances": [
            {"instance_id": "i.guard.1", "type_id": "guard", "evidence_ref": "e1", "bbox_xyxy": [100, 50, 160, 300]},
            {"instance_id": "i.car.1", "type_id": "car", "evidence_ref": "e1", "bbox_xyxy": [300, 200, 400, 260]},
            {"instance_id": "i.car.2", "type_id": "car", "evidence_ref": "e1", "bbox_xyxy": [420, 200, 600, 300]},
            {"instance_id": "i.car.3", "type_id": "car", "evidence_ref": "e2", "bbox_xyxy": [10, 200, 90, 250]},
            {"instance_id": "i.pistol.1", "type_id": "pistol", "evidence_ref": "e2", "bbox_xyxy": [400, 250, 600, 360]},
            {"instance_id": "i.garage.1", "type_id": "garage", "evidence_ref": "e2", "bbox_xyxy": [0, 0, 640, 360]},
            {"instance_id": "i.hud.1", "type_id": "hud_ammo", "evidence_ref": "e2", "bbox_xyxy": [560, 320, 630, 350]},
        ],
        "observable_requirements": [
            {"id": "car.paint", "priority": "critical", "target_type_ids": ["car"]},
            {"id": "guard.coat", "priority": "important", "target_instance_ids": ["i.guard.1"]},
        ],
    }


def _completed(design):
    entries = draft_asset_manifest(design)["entries"]
    sizes = {"character": {"height": 1.8}, "viewmodel": {"depth": .2},
             "environment-piece": {"width": 4.0, "height": 3.0, "depth": .4}}
    for entry in entries:
        entry["prompt"] = f"weathered {entry['id']} with scuffed grey paint, isolated, no background"
        entry["expected_size_m"] = sizes.get(entry["kind"], {"width": 1.8, "height": 1.4, "depth": 4.2})
    return entries


def test_draft_derives_entries_from_catalog_and_instances():
    draft = draft_asset_manifest(_design())
    entries = {entry["id"]: entry for entry in draft["entries"]}
    assert list(entries) == ["guard", "car", "pistol", "garage"]
    assert {r["type_id"]: r["reason"] for r in draft["skipped"]}.keys() == {"hud_ammo", "recorder_logo", "barrel"}
    guard, car, pistol = entries["guard"], entries["car"], entries["pistol"]
    assert (guard["kind"], guard["generation"], guard["forward"], guard["pivot"]) == (
        "character", "concept_image_to_model", "depicted_front", "base")
    assert (pistol["kind"], pistol["forward"], pistol["pivot"]) == ("viewmodel", "muzzle", "grip")
    assert entries["garage"]["kind"] == "environment-piece"
    assert [r["instance_id"] for r in car["references"]] == ["i.car.2", "i.car.1", "i.car.3"]  # Largest first.
    assert car["references"][0] == {"instance_id": "i.car.2", "video_id": "video-0001", "timestamp_seconds": 1.5,
                                    "frame_path": "samples/video-0001/request-0001/frame-0000.png",
                                    "bbox_xyxy": [420, 200, 600, 300]}
    assert car["instancing"] == {"strategy": "instanced", "observed_instances": 3, "max_per_frame": 2, "notes": ""}
    assert (car["priority"], guard["priority"], pistol["priority"]) == ("critical", "important", "supporting")
    # Repeated sightings of the one held weapon are not copies; two guards in one frame are.
    assert pistol["instancing"]["strategy"] == guard["instancing"]["strategy"] == "single"
    crowd = _design()
    crowd["reference_instances"].append({"instance_id": "i.guard.2", "type_id": "guard", "evidence_ref": "e1",
                                         "bbox_xyxy": [200, 50, 260, 300]})
    assert draft_asset_manifest(crowd)["entries"][0]["instancing"]["strategy"] == "clone"
    # Prompts and sizes are the Video Agent's job; the skeleton is not yet a valid manifest.
    pending = validate_asset_manifest({**_design(), "asset_manifest": draft["entries"]}, required=True)
    assert any(p.startswith("asset_manifest.car.prompt") for p in pending)
    assert any(p.startswith("asset_manifest.car.expected_size_m") for p in pending)
    third_person = copy.deepcopy(_design())
    third_person["game_identity"]["perspective"] = "third-person"
    assert {e["id"]: e["kind"] for e in draft_asset_manifest(third_person)["entries"]}["pistol"] == "prop"


@pytest.mark.parametrize(("change", "message"), [
    (lambda e: e[0].update(kind="monster"), "asset_manifest.guard.kind"),
    (lambda e: e[1].update(type_ids=["nope"]), "unknown type nope"),
    (lambda e: e[1].update(type_ids=["recorder_logo"]), "reference_only"),
    (lambda e: e[1]["references"][0].update(timestamp_seconds=9.9), "must match instance i.car.2"),
    (lambda e: e[1].update(references=[]), "asset_manifest.car.references"),
    (lambda e: e[1]["references"].append(dict(e[0]["references"][0])), "not one of type_ids"),
    (lambda e: e[1].update(prompt="a car like in Neon  Rescue 2091"), "(neon rescue 2091)"),
    (lambda e: e[1].update(prompt="a branded soda machine™ isolated"), "remove game, brand"),
    (lambda e: e[1].update(prompt="car"), "asset_manifest.car.prompt"),
    (lambda e: e[1].update(generation="magic"), "asset_manifest.car.generation"),
    (lambda e: e[1].update(expected_size_m={"height": -1}), "asset_manifest.car.expected_size_m"),
    (lambda e: e[0].update(expected_size_m={"width": .5}), "a character needs its height"),
    (lambda e: e[1].update(expected_size_m={"depth": 4.2, "primary": "height"}), "primary"),
    (lambda e: e[1].update(forward="up"), "asset_manifest.car.forward"),
    (lambda e: e[1].update(pivot="top"), "asset_manifest.car.pivot"),
    (lambda e: e[1].update(instancing={}), "asset_manifest.car.instancing.strategy"),
    (lambda e: e[1].update(priority="urgent"), "asset_manifest.car.priority"),
    (lambda e: e[1].update(rig={"animations": ["walk"]}), "only characters"),
    (lambda e: e[0].update(rig={"animations": ["moonwalk"]}), "rig.animations"),
    (lambda e: e[1].update(quality={"face_limit": 10}), "quality.face_limit"),
    (lambda e: e[1].update(id="guard"), "duplicate guard"),
    (lambda e: e[1].update(id="Bad ID"), "asset_manifest[1].id"),
])
def test_each_manifest_field_is_checked(change, message):
    design = _design()
    entries = _completed(design)
    assert validate_asset_manifest({**design, "asset_manifest": entries}, required=True) == []
    change(entries)
    pending = validate_asset_manifest({**design, "asset_manifest": entries}, required=True)
    assert any(message in issue for issue in pending), pending


def test_generic_words_from_a_title_are_allowed_and_required_only_when_pinned():
    design = _design()
    design["game_identity"]["title"] = "Elden Ring"
    entries = _completed(design)
    entries[1]["prompt"] = "a rusted car with a chrome ring light on the grille, isolated, no background"
    assert validate_asset_manifest({**design, "asset_manifest": entries}, required=True) == []
    assert validate_asset_manifest(design, required=False) == []
    assert validate_asset_manifest(design, required=True)[0].startswith("asset_manifest: write")
    assert validate_asset_manifest({**design, "asset_manifest": []}, required=True) == []  # A 2D game.
    assert validate_asset_manifest({**design, "asset_manifest": {}}, required=True) == [
        "asset_manifest: must be a list of asset entries"]
    assert game_key(design) == "elden-ring"
    assert game_key({}, "task:Demo 1") == "task-demo-1" and game_key({}) == "unknown-game"


def test_inventory_requires_the_manifest_only_for_pinned_packages(tmp_path):
    workflow = _workflow(tmp_path)
    design, _ = _ready_design(workflow)
    design_path = workflow.analysis_dir / "game_design.json"
    inventory._save(design_path, design)
    assert workflow.get_inventory_status()["ready"]  # Legacy packages stay valid.

    manifest_path = workflow.video.package_dir / "input-manifest.json"
    manifest = inventory._read(manifest_path)
    manifest["asset_manifest_version"] = ASSET_MANIFEST_VERSION
    inventory._save(manifest_path, manifest)
    status = workflow.get_inventory_status()
    assert not status["ready"] and any(p.startswith("asset_manifest: write") for p in status["pending"])

    draft = workflow.draft_asset_manifest()
    assert [entry["id"] for entry in draft["entries"]] == ["shape"]
    entry = draft["entries"][0]
    entry.update(prompt="a flat grey rectangular panel with bevelled edges, isolated", expected_size_m={"height": 1})
    design["asset_manifest"] = [entry]
    inventory._save(design_path, design)
    ready = workflow.get_inventory_status()
    assert ready["ready"], ready["pending"]

    manifest["asset_manifest_version"] = 99
    inventory._save(manifest_path, manifest)
    assert any("asset_manifest_version" in p for p in workflow.get_inventory_status()["pending"])


def test_draft_tool_is_registered_for_the_video_agent_only(tmp_path):
    workflow = _workflow(tmp_path)
    va = create_video_agent_mcp_server(workflow.video, workflow.analysis_dir)
    # Only a package pinned by a tripo_assets job offers the draft tool.
    assert "draft_asset_manifest" not in {tool.name for tool in asyncio.run(va.list_tools())}
    manifest_path = workflow.video.package_dir / "input-manifest.json"
    manifest = inventory._read(manifest_path)
    manifest["asset_manifest_version"] = ASSET_MANIFEST_VERSION
    inventory._save(manifest_path, manifest)
    va = create_video_agent_mcp_server(workflow.video, workflow.analysis_dir)
    assert "draft_asset_manifest" in {tool.name for tool in asyncio.run(va.list_tools())}
    builder = create_video_agent_mcp_server(workflow.video)
    assert "draft_asset_manifest" not in {tool.name for tool in asyncio.run(builder.list_tools())}
    assert workflow.draft_asset_manifest()["entries"] == []
