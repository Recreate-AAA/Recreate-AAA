import json
import subprocess
from pathlib import Path

from PIL import Image

from bench_builder import detect_compare as detect


def _box(cx, cy, width=0.1, height=0.2):
    return [round(cx - width / 2, 4), round(cy - height / 2, 4), round(cx + width / 2, 4), round(cy + height / 2, 4)]


def _det(type_id, cx, cy, width=0.1, height=0.2, confidence=0.8):
    return {"type_id": type_id, "box": _box(cx, cy, width, height), "confidence": confidence}


def _statuses(rows):
    return sorted((row["type_id"], row["status"]) for row in rows)


def test_catalog_classes_keep_placed_things_and_their_exemplars(tmp_path):
    (tmp_path / "samples").mkdir()
    Image.new("RGB", (64, 36)).save(tmp_path / "samples/frame.png")
    contract = {"object_catalog": [
        {"type_id": "jackie", "name": "Jackie Welles (companion NPC)", "category": "character",
         "exemplars": [{"frame_path": "samples/frame.png", "bbox_xyxy": [4, 4, 20, 30]},
                       {"frame_path": "samples/other.png", "bbox_xyxy": [0, 0, 5, 5]}]},
        {"type_id": "crate", "name": "'ALL FOODS' crate", "category": "environment_prop",
         "exemplars": [{"frame_path": "samples/gone.png", "bbox_xyxy": [0, 0, 5, 5]}]},
        {"type_id": "minimap", "name": "HUD minimap", "category": "ui"},
        {"type_id": "portrait", "name": "Caller portrait", "category": "ui_character"},
        {"type_id": "mask", "name": "Redaction mask", "category": "external_overlay"},
        {"type_id": "garage", "name": "Parking garage space", "category": "environment"},
        {"type_id": "old", "name": "Old thing", "category": "item", "reference_only": True},
    ]}
    classes = detect.catalog_classes(contract, tmp_path)
    assert [(item["type_id"], item["prompt"]) for item in classes] == [("jackie", "jackie welles"), ("crate", "all foods crate")]
    assert classes[0]["exemplar"] == {"frame_path": str((tmp_path / "samples/frame.png").resolve()),
                                      "bbox_xyxy": [4, 4, 20, 30]}
    assert "exemplar" not in classes[1]  # its frame is not on disk
    assert all("exemplar" not in item for item in detect.catalog_classes(contract))
    many = {"object_catalog": [{"type_id": f"t{n}", "name": f"thing {n}", "category": "item"} for n in range(60)]}
    assert len(detect.catalog_classes(many)) == detect.MAX_CLASSES


def test_matching_reports_match_off_missing_and_extra():
    reference = [_det("guard", 0.52, 0.61, height=0.38), _det("crate", 0.2, 0.8), _det("door", 0.8, 0.5)]
    build = [_det("guard", 0.31, 0.44, height=0.12), _det("crate", 0.22, 0.81), _det("car", 0.5, 0.5)]
    rows = detect.match_detections(reference, build, 214.5)
    assert _statuses(rows) == [("car", "extra_in_build"), ("crate", "match"), ("door", "missing_in_build"),
                               ("guard", "off")]
    guard = next(row for row in rows if row["type_id"] == "guard")
    assert (guard["dx"], guard["dy"], guard["height_ratio"]) == (-0.21, -0.17, 0.316)
    assert guard["reference_box"] == _box(0.52, 0.61, height=0.38) and guard["build_confidence"] == 0.8
    assert "build_box" not in next(row for row in rows if row["type_id"] == "door")
    # The same place at a very different size is off too.
    assert detect.match_detections([_det("crate", 0.5, 0.5, height=0.2)], [_det("crate", 0.5, 0.5, height=0.3)], 0)[0]["status"] == "off"


def test_matching_takes_overlapping_boxes_first_then_the_nearest_centre():
    reference = [_det("guard", 0.2, 0.5), _det("guard", 0.8, 0.5)]
    # The first build guard is nearer to the left reference guard but overlaps the right one.
    build = [_det("guard", 0.72, 0.5), _det("guard", 0.45, 0.5), _det("guard", 0.5, 0.1)]
    rows = detect.match_detections(reference, build, 1.0)
    pairs = {tuple(row["reference_box"]): row.get("build_box") for row in rows if row["status"] != "extra_in_build"}
    assert pairs[tuple(_box(0.8, 0.5))] == _box(0.72, 0.5)
    assert pairs[tuple(_box(0.2, 0.5))] == _box(0.45, 0.5)
    assert [row["build_box"] for row in rows if row["status"] == "extra_in_build"] == [_box(0.5, 0.1)]


def _tracked(reference_path, build_path, type_id="guard"):
    """Match rows for one object seen at the given centres, moment by moment (None = not detected)."""
    sides = [detect.link_tracks([[_det(type_id, *centre)] if centre else [] for centre in path])
             for path in (reference_path, build_path)]
    return [row for n in range(len(reference_path)) for row in detect.match_detections(sides[0][n], sides[1][n], float(n))]


def test_tracks_link_the_nearest_detection_of_a_class_across_a_one_moment_gap():
    linked = detect.link_tracks([
        [_det("guard", 0.2, 0.5), _det("guard", 0.8, 0.5), _det("crate", 0.2, 0.5)],
        [_det("guard", 0.78, 0.5)],
        [_det("guard", 0.24, 0.5), _det("guard", 0.76, 0.5)],
        [], [],
        [_det("guard", 0.76, 0.5)],
    ])
    assert [[d["track"] for d in moment] for moment in linked] == [
        ["guard#1", "guard#2", "crate#1"], ["guard#2"], ["guard#1", "guard#2"], [], [], ["guard#3"]]
    # A jump across the frame is another object, not the same one moving; so is a sighting much later.
    assert [d["track"] for moment in detect.link_tracks([[_det("car", 0.1, 0.5)], [_det("car", 0.9, 0.5)]])
            for d in moment] == ["car#1", "car#2"]
    parked = [[_det("car", 0.5, 0.5)]] * 3
    assert [d["track"] for moment in detect.link_tracks(parked, [10.0, 12.0, 20.0]) for d in moment] == [
        "car#1", "car#1", "car#2"]


def test_tracks_flag_a_different_direction_or_speed():
    right = [(0.3, 0.5), (0.35, 0.5), (0.4, 0.5), (0.45, 0.5)]
    same = detect.compare_tracks(_tracked(right, [(0.5, 0.6), (0.55, 0.6), (0.6, 0.6), (0.65, 0.6)]))
    assert len(same) == 1 and same[0]["flags"] == [] and same[0]["status"] == "match"
    assert same[0]["reference_step"] == [0.05, 0.0] and same[0]["moments"] == [0.0, 1.0, 2.0, 3.0]

    opposite = detect.compare_tracks(_tracked(right, [(0.45, 0.5), (0.4, 0.5), (0.35, 0.5), (0.3, 0.5)]))[0]
    assert opposite["flags"] == ["direction"] and opposite["cosine"] == -1.0 and opposite["build_step"] == [-0.05, 0.0]

    fast = detect.compare_tracks(_tracked(right, [(0.3, 0.5), (0.4, 0.5), (0.5, 0.5), (0.6, 0.5)]))[0]
    assert fast["flags"] == ["speed"] and fast["speed_ratio"] == 2.0

    parked = detect.compare_tracks(_tracked(right, [(0.3, 0.5)] * 4))[0]
    assert parked["flags"] == ["speed"] and parked["cosine"] is None and parked["speed_ratio"] == 0.2

    still = detect.compare_tracks(_tracked([(0.3, 0.5)] * 3, [(0.6, 0.5), (0.602, 0.5), (0.6, 0.5)]))[0]
    assert still["flags"] == [] and still["cosine"] is None

    # Two shared moments are not a motion.
    assert detect.compare_tracks(_tracked(right[:2], right[:2])) == []
    assert detect.compare_tracks(_tracked(right, [right[0], None, None, right[3]])) == []


def test_probe_audit_checks_each_reported_object_against_the_build_frame():
    build = {10.0: [_det("guard", 0.5, 0.5), _det("crate", 0.2, 0.8)], 20.0: [_det("guard", 0.5, 0.5)]}
    samples = [
        {"t": 10.2, "objects": [
            {"type_id": "guard", "instance_id": "guard-0", "box": _box(0.51, 0.5), "visible": True},
            {"type_id": "crate", "instance_id": "crate-0", "box": _box(0.7, 0.3), "visible": True},
            {"type_id": "car", "instance_id": "car-0", "box": _box(0.4, 0.4), "visible": True},
            {"type_id": "guard", "instance_id": "guard-1", "box": _box(0.9, 0.5), "visible": False},
            {"type_id": "minimap", "instance_id": "hud", "box": _box(0.9, 0.1), "visible": True},
            {"type_id": "crate", "instance_id": "offscreen", "box": [1.2, 0.2, 1.4, 0.4], "visible": True},
        ]},
        {"t": 20.5, "objects": [{"type_id": "guard", "instance_id": "guard-0", "box": _box(0.5, 0.5), "visible": True}]},
    ]
    rows = detect.audit_probe(build, samples, {"guard", "crate", "car"})
    assert [(row["t"], row["instance_id"], row["status"]) for row in rows] == [
        (10.0, "guard-0", "confirmed"), (10.0, "crate-0", "displaced"), (10.0, "car-0", "unseen")]
    assert rows[0]["probe_t"] == 10.2 and rows[0]["iou"] > 0.8
    assert rows[1]["detected_box"] == _box(0.2, 0.8) and rows[1]["iou"] == 0.0
    # A box partly off screen is compared by its visible part.
    edge = detect.audit_probe({0.0: [_det("guard", 0.95, 0.5)]},
                              [{"t": 0.0, "objects": [{"type_id": "guard", "box": [0.9, 0.4, 1.3, 0.6]}]}], {"guard"})
    assert edge[0]["status"] == "confirmed" and edge[0]["probe_box"] == [0.9, 0.4, 1.0, 0.6]


def _pair(path):
    Image.new("RGB", (1286, 386), (20, 24, 22)).save(path)
    return path


def _fake_runner(table, prompted=("guard", "crate", "car"), calls=None):
    """Stands in for the CV script: writes ``table[frame name]`` as that frame's detections."""
    def run(command, **_kwargs):
        request = json.loads(Path(command[2]).read_text(encoding="utf-8"))
        if calls is not None:
            calls.append((command, request))
        frames = [{"frame_path": frame["frame_path"], "image_size": list(Image.open(frame["frame_path"]).size),
                   "detections": table.get(Path(frame["frame_path"]).stem, [])} for frame in request["frames"]]
        Path(command[command.index("--output") + 1]).write_text(json.dumps(
            {"model": "fake-yoloe.pt", "prompts": {"text": 0, "visual": len(prompted)}, "prompted": list(prompted),
             "unprompted": [c["type_id"] for c in request["classes"] if c["type_id"] not in prompted],
             "frames": frames}), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


CLASSES = [{"type_id": "guard", "prompt": "guard"}, {"type_id": "crate", "prompt": "crate"},
           {"type_id": "car", "prompt": "car"}, {"type_id": "sign", "prompt": "sign"}]


def test_detection_layout_measures_pairs_through_the_runner(tmp_path):
    table = {}
    for n, t in enumerate((1, 2, 3)):
        table[f"{t}-ref"] = [_det("guard", 0.3 + 0.05 * n, 0.5), _det("crate", 0.2, 0.8), _det("car", 0.7, 0.3),
                             _det("crate", 0.6, 0.6, confidence=0.12),           # below the threshold
                             _det("car", 0.5, 0.5, width=0.99, height=0.99),     # a whole space, not an object
                             _det("sign", 0.5, 0.2)]                             # a class nothing prompted
        table[f"{t}-build"] = [_det("guard", 0.6 - 0.05 * n, 0.5), _det("crate", 0.21, 0.8), _det("sign", 0.5, 0.2)]
    table["3-build"].append(_det("guard", 0.9, 0.2))
    probe = [{"t": 1.1, "objects": [{"type_id": "crate", "instance_id": "crate-0", "box": _box(0.21, 0.8), "visible": True},
                                    {"type_id": "guard", "instance_id": "guard-0", "box": _box(0.1, 0.1), "visible": True},
                                    {"type_id": "car", "instance_id": "car-0", "box": _box(0.7, 0.3), "visible": True}]},
             {"t": 2.6, "objects": [{"type_id": "crate", "instance_id": "crate-0", "box": _box(0.21, 0.8)}]}]
    calls = []
    pairs = {float(t): _pair(tmp_path / f"pair_{t}.jpg") for t in (1, 2, 3)} | {9.0: tmp_path / "unreadable.jpg"}
    result = detect.detection_layout(pairs, tmp_path / "work", CLASSES, probe_samples=probe,
                                     runner=_fake_runner(table, calls=calls))

    command, request = calls[0]
    assert command[1].endswith("cv_detect_pairs.py") and command[command.index("--conf") + 1] == str(detect.CONFIDENCE)
    assert [Path(frame["frame_path"]).name for frame in request["frames"]] == [
        "1-ref.png", "1-build.png", "2-ref.png", "2-build.png", "3-ref.png", "3-build.png"]
    assert Image.open(request["frames"][0]["frame_path"]).size == (640, 360) and request["classes"] == CLASSES
    assert result["id"] == "detect-layout.v1" and result["status"] == "measured" and result["model"] == "fake-yoloe.pt"
    assert result["unprompted"] == ["sign"] and result["detections"] == {"reference": 9, "build": 7}
    assert result["summary"] == {
        "moments": 3, "pairs_matched": 3, "off": 3, "missing_in_build": 3, "extra_in_build": 1,
        "placement_score": 0.333,
        "probe": {"checked": 3, "confirmed": 1, "displaced": 1, "unseen": 1},
        "tracks": {"compared": 2, "direction": 1, "speed": 0}}
    assert list(result["moments"]) == ["1", "2", "3"]
    assert _statuses(result["moments"]["3"]) == [("car", "missing_in_build"), ("crate", "match"),
                                                 ("guard", "extra_in_build"), ("guard", "off")]
    guard = next(track for track in result["tracks"] if track["type_id"] == "guard")
    assert guard["flags"] == ["direction"] and guard["moments"] == [1.0, 2.0, 3.0]
    assert json.loads(json.dumps(result)) == result

    lines = detect.detection_feedback(result)
    assert lines[1].startswith("### Detected layout")
    assert "in place: 3; off: 3; not detected in the build: 3; only in the build: 1" in lines[3]
    assert lines[4] == ("- probe: 1 of 3 reported objects are where the build's frame shows them (1 detected "
                        "elsewhere, 1 not detected at all) — the probe boxes are not computed from the rendered meshes")
    assert lines[5] == ("- probe t=1 s `guard-0`: probe box (0.10, 0.10) height 0.20; the frame shows it at "
                        "(0.60, 0.50) height 0.20")
    assert lines[6] == ("- t=1-3 s `guard`: reference moves (+0.05, +0.00) per step; build (-0.05, +0.00) — "
                        "it moves the wrong way")
    # Worst first: the guard is furthest off at t=1, and missing objects come after the misplaced ones.
    assert lines[7] == ("- t=1 s `guard`: reference box centre (0.30, 0.50) height 0.20; build (0.60, 0.50) height "
                        "0.20 — move left 0.30")
    assert lines[-1] == ("- t=3 s `car`: reference box centre (0.70, 0.30) height 0.20; nothing of that kind "
                         "detected in the build frame")
    assert len(detect.detection_feedback(result, limit=2)) == len(lines) - 5


def test_feedback_says_how_to_move_and_resize_and_how_fast_it_moves():
    rows = detect.match_detections([_det("npc-guard", 0.52, 0.61, height=0.38)],
                                   [_det("npc-guard", 0.31, 0.44, height=0.12)], 214.5)
    track = {"type_id": "car", "moments": [150.0, 151.0, 152.0], "reference_step": [0.02, 0.0],
             "build_step": [0.06, 0.0], "cosine": 1.0, "speed_ratio": 3.0, "flags": ["speed"], "status": "off"}
    result = {"status": "measured", "summary": {"pairs_matched": 0, "off": 1, "missing_in_build": 0, "extra_in_build": 0,
                                                "probe": {"checked": 4, "confirmed": 3, "displaced": 0, "unseen": 1}},
              "moments": {"214.5": rows}, "tracks": [track, {**track, "flags": []}], "probe": []}
    lines = detect.detection_feedback(result)
    assert ("- t=214.5 s `npc-guard`: reference box centre (0.52, 0.61) height 0.38; build (0.31, 0.44) height 0.12 "
            "— move right 0.21, down 0.17, 3.2x taller") in lines
    assert "- t=150-152 s `car`: reference moves (+0.02, +0.00) per step; build (+0.06, +0.00) — it moves 3.0x too fast" in lines
    # A probe the detector mostly confirms is reported without the accusation.
    assert lines[4].endswith("(0 detected elsewhere, 1 not detected at all)") and len(lines) == 7
    assert detect.detection_feedback(None) == [] and detect.detection_feedback({"status": "unavailable"}) == []


def test_detection_layout_without_the_runtime_or_prompts_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr("bench_builder.video_agent_inventory.cv_runtime",
                        lambda: (tmp_path / "missing-python", tmp_path / "missing-model"))
    pairs = {0.0: _pair(tmp_path / "pair.jpg")}
    result = detect.detection_layout(pairs, tmp_path / "work", CLASSES)
    assert result["status"] == "unavailable" and "missing-python" in result["reason"]
    assert not (tmp_path / "work").exists()

    result = detect.detection_layout(pairs, tmp_path / "work", CLASSES, runner=_fake_runner({}, prompted=()))
    assert result["status"] == "unavailable" and "exemplars" in result["reason"]


def test_detection_layout_reports_errors_instead_of_raising(tmp_path):
    pairs = {0.0: _pair(tmp_path / "pair.jpg")}
    assert detect.detection_layout(pairs, tmp_path / "work", [])["status"] == "error"
    assert detect.detection_layout({0.0: tmp_path / "none.jpg"}, tmp_path / "work", CLASSES,
                                   runner=_fake_runner({}))["reason"] == "no readable pair images"
    failed = detect.detection_layout(pairs, tmp_path / "work", CLASSES,
                                     runner=lambda command, **_: subprocess.CompletedProcess(command, 1, "", "boom"))
    assert failed == {"id": "detect-layout.v1", "status": "error", "reason": "boom"}

    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    assert "did not finish" in detect.detection_layout(pairs, tmp_path / "work", CLASSES, runner=slow)["reason"]
    silent = detect.detection_layout(pairs, tmp_path / "work", CLASSES,
                                     runner=lambda command, **_: subprocess.CompletedProcess(command, 0, "", ""))
    assert silent["status"] == "error" and "no readable detections" in silent["reason"]
