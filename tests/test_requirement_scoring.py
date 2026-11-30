import math

import pytest

from bench_builder.requirement_scoring import (
    dependency_map, evidence_times, gate_passes, gate_self_checks, parse_time_verdicts, requirement_weight,
    time_key, weighted_percentage,
)

# The Cyberpunk contract's story chain around the elevator: prerequisites and evidence times.
ELEVATOR_CHAIN = {
    "flow.obj_enter_elevator": ((), [94.5, 97.5]),
    "flow.obj_talk_tbug": (("flow.obj_enter_elevator",), [107.5, 108.5, 109.5, 112.5]),
    "seq.elevator_ride": ((), [104.5, 118.5, 145.5, 148.5, 149.5, 150.5]),
    "flow.obj_follow_after_ride": (("flow.obj_talk_tbug", "seq.elevator_ride"), [145.5, 147.5, 148.5]),
    "flow.obj_head_apartment": (("flow.obj_follow_after_ride",), [186.6, 187.4, 188.1]),
    "flow.obj_hack_door": (("flow.obj_head_apartment",), [232.5, 234.5, 237.5, 238.5]),
    "gameplay.door_opens": (("flow.obj_hack_door",), [343.5, 344.5, 345.0, 346.5]),
    "flow.hostile_area_entry": (("gameplay.door_opens",), [346.5, 349.5, 352.5, 359.3]),
    "lifecycle.segment_end": (("flow.hostile_area_entry",), [356.3, 357.8, 359.3]),
}
CHAIN_DEPENDENCIES = {key: prerequisites for key, (prerequisites, _times) in ELEVATOR_CHAIN.items() if prerequisites}
CHAIN_TIMES = {key: times for key, (_prerequisites, times) in ELEVATOR_CHAIN.items()}


def _roots(blocker):
    return {(cause.requirement_id, cause.time, cause.verdict) for cause in blocker.because} or {
        (blocker.requirement_id, blocker.time, blocker.verdict)}


def test_dependency_map_keeps_known_prerequisites_and_warns_about_unknown_ids():
    entries = [
        {"requirement_id": "flow.ride", "depends_on": ["flow.board", "flow.board", "ghost.step"]},
        {"requirement_id": "ghost.end", "depends_on": ["flow.ride"]},
        {"requirement_id": "flow.board", "depends_on": ["flow.board"]},  # self-dependency is ignored
        {"requirement_id": "flow.call"},  # malformed entries are skipped
        "not a mapping",
    ]
    deps, warnings = dependency_map(entries, ["flow.board", "flow.ride", "flow.call"])
    assert deps == {"flow.ride": ("flow.board",)}
    assert warnings == ["Ignored requirement dependencies naming 2 unknown IDs: ghost.end, ghost.step"]
    assert dependency_map(None, ["a"]) == ({}, [])


def test_a_missed_elevator_still_voids_every_story_beat_after_it():
    verdicts = dict.fromkeys(ELEVATOR_CHAIN, "pass") | {"flow.obj_enter_elevator": "fail"}
    counted, blocked = gate_passes(verdicts, CHAIN_DEPENDENCIES, CHAIN_TIMES)
    assert counted == {"seq.elevator_ride"}  # the contract does not make the ride depend on the objective
    assert set(blocked) == set(ELEVATOR_CHAIN) - {"flow.obj_enter_elevator", "seq.elevator_ride"}
    assert [b.to_json() for b in blocked["flow.obj_talk_tbug"]] == [
        {"id": "flow.obj_enter_elevator", "time": 97.5, "verdict": "fail"}]
    assert blocked["lifecycle.segment_end"][0].to_json() == {
        "id": "flow.hostile_area_entry", "time": 352.5, "verdict": "blocked",
        "because": [{"id": "flow.obj_enter_elevator", "time": 97.5, "verdict": "fail"}]}
    for blockers in blocked.values():
        assert all(_roots(b) == {("flow.obj_enter_elevator", 97.5, "fail")} for b in blockers)
    # An elevator objective that shows up late still happened: nothing downstream is held back.
    counted, blocked = gate_passes(verdicts | {"flow.obj_enter_elevator": "partial"}, CHAIN_DEPENDENCIES, CHAIN_TIMES)
    assert counted == set(ELEVATOR_CHAIN) - {"flow.obj_enter_elevator"} and blocked == {}


def test_partial_prerequisites_happened_while_failed_or_ungraded_ones_block():
    deps = {"flow.ride": ("flow.board",)}
    assert gate_passes({"flow.board": "partial", "flow.ride": "pass"}, deps)[0] == {"flow.ride"}
    for state, shown in (("fail", "fail"), ("failed", "fail"), ("pending", "ungraded"), (None, "ungraded")):
        counted, blocked = gate_passes({"flow.board": state, "flow.ride": "pass"}, deps)
        assert counted == set()
        assert [b.to_json() for b in blocked["flow.ride"]] == [{"id": "flow.board", "time": None, "verdict": shown}]
    assert gate_passes({"flow.ride": "pass"}, deps)[1]["flow.ride"][0].verdict == "ungraded"
    # A partial that relies on a failed step did not really happen either.
    chain = {"flow.call": ("flow.ride",), "flow.ride": ("flow.board",)}
    counted, blocked = gate_passes({"flow.board": "fail", "flow.ride": "partial", "flow.call": "pass", "ui.hint": "pass"},
                                   chain)
    assert counted == {"ui.hint"}
    assert blocked["flow.call"][0].to_json() == {"id": "flow.ride", "time": None, "verdict": "blocked",
                                                 "because": [{"id": "flow.board", "time": None, "verdict": "fail"}]}


def test_dependents_rely_on_the_nearest_preceding_instance_of_a_prerequisite():
    deps = {"gameplay.qh_ram_deduction": ("ui.qh.ram_cost",), "ui.first_scan.hint": ("ui.qh.ram_cost",)}
    times = {"ui.qh.ram_cost": [283.5, 337.5], "gameplay.qh_ram_deduction": [342.1, 342.5, 342.9],
             "ui.first_scan.hint": [290.0]}
    verdicts = {"ui.qh.ram_cost": "partial", "gameplay.qh_ram_deduction": "pass", "ui.first_scan.hint": "pass"}
    # Round 4: '2 RAM COST' at 337.5 s, panel missing at 283.5 s (the earlier, unrelated scan).
    per_time = {"ui.qh.ram_cost": {337.5: "pass", 283.5: "fail"}}
    counted, blocked = gate_passes(verdicts, deps, times, per_time)
    assert counted == {"gameplay.qh_ram_deduction"}
    assert [b.to_json() for b in blocked["ui.first_scan.hint"]] == [
        {"id": "ui.qh.ram_cost", "time": 283.5, "verdict": "fail"}]
    # Without per-time verdicts the row verdict decides every instance.
    assert gate_passes(verdicts, deps, times)[0] == {"gameplay.qh_ram_deduction", "ui.first_scan.hint"}
    assert gate_passes(verdicts | {"ui.qh.ram_cost": "fail"}, deps, times)[0] == set()
    # A row a reviewer failed overall still happened at the instance its per-time verdict passes.
    assert gate_passes(verdicts | {"ui.qh.ram_cost": "fail"}, deps, times, per_time)[0] == {"gameplay.qh_ram_deduction"}


def test_each_dependent_time_relies_on_the_instance_before_it():
    deps = {"agents.jackie.waits_at_door": ("flow.obj_hack_door",)}
    times = {"flow.obj_hack_door": [232.5, 234.5, 237.5, 238.5], "agents.jackie.waits_at_door": [237.5, 277.5, 334.5]}
    verdicts = {"flow.obj_hack_door": "partial", "agents.jackie.waits_at_door": "pass"}
    late_tracker = {"flow.obj_hack_door": {232.5: "fail", 237.5: "pass", 238.5: "fail"}}
    counted, blocked = gate_passes(verdicts, deps, times, late_tracker)
    assert counted == set()  # 277.5 s and 334.5 s rely on the 238.5 s instance
    assert [b.to_json() for b in blocked["agents.jackie.waits_at_door"]] == [
        {"id": "flow.obj_hack_door", "time": 238.5, "verdict": "fail"}]
    assert gate_passes(verdicts, deps, times, {"flow.obj_hack_door": {232.5: "fail", 238.5: "partial"}})[0] == {
        "agents.jackie.waits_at_door"}  # 232.5 s comes before every time it relies on


@pytest.mark.parametrize(("dependent_times", "counted"), [
    ([55, 65], set()),  # 55 s relies on the failed 50 s instance
    ([65], {"d"}),
    ([10, 65], {"d"}),  # 10 s precedes the prerequisite and relies on nothing
    ([10], {"d"}),  # nothing aligns: the whole prerequisite row (partial) is what it relies on
    ([], {"d"}),  # untimed: the whole row
])
def test_dependent_times_pick_prerequisite_instances_or_the_whole_row(dependent_times, counted):
    times = {"p": [50, 60], "d": dependent_times}
    assert gate_passes({"p": "partial", "d": "pass"}, {"d": ("p",)}, times, {"p": {50: "fail", 60: "pass"}})[0] == counted
    blocked = gate_passes({"p": "fail", "d": "pass"}, {"d": ("p",)}, times)[1]
    assert blocked["d"][0].time == (50.0 if dependent_times == [55, 65] else 60.0 if 65 in dependent_times else None)


def test_dependency_cycles_terminate_and_need_every_member():
    deps = {"a": ("b",), "b": ("a",)}
    assert gate_passes({"a": "pass", "b": "pass"}, deps)[0] == {"a", "b"}
    assert gate_passes({"a": "pass", "b": "partial"}, deps)[0] == {"a"}
    counted, blocked = gate_passes({"a": "pass"}, deps)
    assert counted == set() and blocked["a"][0].verdict == "ungraded"
    counted, blocked = gate_passes({"a": "pass", "b": "pass", "c": "fail"}, {**deps, "b": ("a", "c")})
    assert counted == set() and _roots(blocked["a"][0]) == {("c", None, "fail")}


def test_per_time_verdicts_keep_the_rows_own_times_and_real_verdicts():
    times = [283.5, 337.5, 342.1]
    raw = {"337.5": "pass", "283.50": "FAILED", "300": "pass", "soon": "fail", "342.1": "maybe"}
    assert parse_time_verdicts(raw, times) == {283.5: "fail", 337.5: "pass"}
    assert parse_time_verdicts(["337.5"], times) == {} and parse_time_verdicts(None, times) == {}
    assert evidence_times({"evidence_refs": ["ev.r07.t337.5", "ev.r23.t283.5", "ev.ov.f00", "ev.r1.t337.5"]}) == [
        283.5, 337.5]
    assert (time_key(342.0), time_key(359.567), time_key(7.5)) == ("342", "359.6", "7.5")


def test_self_checks_gate_with_statuses_and_optional_per_time_statuses():
    requirements = {"ui.qh.ram_cost": {"evidence_refs": ["ev.r07.t337.5", "ev.r23.t283.5"]},
                    "gameplay.qh_ram_deduction": {"evidence_refs": ["ev.r35.t342.1"]}}
    deps = {"gameplay.qh_ram_deduction": ("ui.qh.ram_cost",)}
    checks = [{"requirement_id": "ui.qh.ram_cost", "status": "failed", "times": {"337.5": "passed", "283.5": "failed"}},
              {"requirement_id": "gameplay.qh_ram_deduction", "status": "passed"}]
    assert gate_self_checks(checks, requirements, deps)[0] == {"gameplay.qh_ram_deduction"}
    checks[0]["status"] = "needs_recheck"  # stale per-time statuses cannot grade an unverified row
    assert gate_self_checks(checks, requirements, deps)[1]["gameplay.qh_ram_deduction"][0].to_json() == {
        "id": "ui.qh.ram_cost", "time": 337.5, "verdict": "ungraded"}


def test_weights_prefer_explicit_values_then_id_family_then_category():
    assert requirement_weight({"id": "ui.minimap", "weight": 5}) == 5
    assert requirement_weight({"id": "flow.objective_sequence", "category": "ui"}) == 3
    assert requirement_weight({"id": "fidelity.replay.000-030"}) == 3
    assert requirement_weight({"id": "user.viewmodel.hand_grip", "category": "visual"}) == 2
    assert requirement_weight({"requirement_id": "ui.subtitle.text"}) == 1
    assert requirement_weight({"id": "custom", "category": "unknown"}) == 1
    for invalid in (0, -2, True, math.nan, "3"):
        assert requirement_weight({"id": "flow.x", "weight": invalid}) == 3


def test_weighted_percentage_counts_requirement_weight_and_floors_like_the_plain_one():
    rows = [{"id": "flow.board"}, {"id": "ui.a"}, {"id": "ui.b"}, {"id": "ui.c"}]
    assert weighted_percentage(rows, {"ui.a", "ui.b", "ui.c"}) == 50.0  # 3 of 6
    assert weighted_percentage(rows, {"flow.board"}) == 50.0
    assert weighted_percentage([{"id": "visual.x"}, {"id": "ui.y"}], {"ui.y"}) == 33.3
    assert weighted_percentage([], {"x"}) == 0


def test_times_a_frame_apart_each_keep_their_own_verdict():
    # GTA pursuit shot-12: three evidence frames 0.033 s apart. The first time within 0.05 s took the
    # verdict meant for the next one, so a row graded at every time still counted as not fully graded.
    times = [50.8, 50.833333, 50.866667, 61.0, 61.033333]
    graded = parse_time_verdicts({str(t): "pass" for t in times} | {"50.866667": "fail"}, times)
    assert graded == {50.8: "pass", 50.833333: "pass", 50.866667: "fail", 61.0: "pass", 61.033333: "pass"}
    assert parse_time_verdicts({"50.9": "partial", "50.93": "pass"}, times) == {50.866667: "partial"}   # nearest, in reach
