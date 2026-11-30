import json
import shutil
import subprocess

import pytest

from bench_builder import rule_probes as probes
from bench_builder.reference_frames import load_input_events

QUOTE = "Reloading the Unity takes 1.6 seconds."


def _contract(**changes):
    probe = {
        "id": "probe.reload", "requirement_id": "rule.reload_time", "checkpoint": "cp.fight",
        "duration_seconds": 4,
        "inputs": [{"t": 0.5, "event": "key_press", "key": "r"}, {"t": 0.6, "event": "key_release", "key": "r"}],
        "expect": [{"kind": "state", "path": "player.reloading", "op": "within_seconds", "value": 1.6,
                    "tolerance": 0.2, "from": 0.5, "to": False},
                   {"kind": "state", "path": "player.ammo", "op": "eq", "value": 12, "at": 3.5}],
        "observe": "The pistol leaves the screen while it reloads.",
        "source_refs": [{"source_id": "wiki-1", "quote": QUOTE, "claim": "reload time"}],
    }
    return {
        "observable_requirements": [
            {"id": "rule.reload_time", "priority": "critical", "category": "gameplay", "evidence_status": "documented",
             "source_kind": "wiki", "evidence_refs": [], "source_refs": probe["source_refs"]},
            {"id": "hud.ammo", "priority": "important", "category": "ui", "evidence_status": "observed",
             "source_kind": "video_and_wiki", "evidence_refs": ["ev.t3"], "source_refs": probe["source_refs"]},
        ],
        "reference_checkpoints": [{"id": "cp.fight"}],
        "rule_probes": [{**probe, **changes}],
    }


def _reload_log(ends_at):
    """A reload that starts with the press at 0.5 s and refills 3 -> 12 rounds at ``ends_at``."""
    return [{"t": round(i / 10, 1), "state": {"player": {
        "reloading": 0.5 < i / 10 < ends_at, "ammo": 12 if i / 10 >= ends_at else 3, "speed": 4.0}}}
        for i in range(0, 41)]


# Validation ----------------------------------------------------------------------------------

def test_documented_only_rows_are_wiki_rows_without_video_evidence():
    contract = _contract()
    assert [row["id"] for row in probes.documented_only(contract)] == ["rule.reload_time"]
    assert probes.probe_pending(contract, {"cp.fight"}) == []


def test_a_documented_gameplay_rule_needs_a_probe_or_a_reason():
    contract = _contract()
    contract["rule_probes"] = []
    contract["observable_requirements"] += [
        # Supporting rows and visual rows are not required to have one.
        {"id": "doc.sidearm", "priority": "supporting", "category": "gameplay", "evidence_status": "documented"},
        {"id": "visual.hair", "priority": "important", "category": "visual", "evidence_status": "documented"},
        {"id": "rule.locked_door", "priority": "important", "category": "lifecycle", "source_kind": "wiki",
         "unprobeable": "the hack needs a 40 s scripted approach"},
    ]
    pending = probes.probe_pending(contract, {"cp.fight"})
    assert len(pending) == 1 and pending[0].startswith("rule.reload_time: documented only")
    del contract["rule_probes"]
    assert probes.probe_pending(contract, set()) == pending


def test_malformed_probes_are_reported_by_id():
    bad_inputs = [{"t": 2, "event": "key_press"}, {"t": 1, "event": "tap", "key": "r"}, {"t": 9, "event": "mouse_move"}]
    contract = _contract(requirement_id="rule.unknown", checkpoint="cp.nowhere", duration_seconds=45,
                         inputs=bad_inputs, observe="",
                         expect=[{"kind": "state", "path": "player.ammo", "op": "roughly", "value": 1},
                                 {"kind": "state", "path": "player.ammo", "op": "approx", "value": 12},
                                 {"kind": "state", "path": "", "op": "eq", "value": 1},
                                 {"kind": "state", "path": "a", "op": "gt", "value": "many"},
                                 {"kind": "state", "path": "a", "op": "changes", "from": 3, "at": 2}],
                         source_refs=[{"source_id": "wiki-1"}])
    contract["rule_probes"].append(dict(contract["rule_probes"][0]))
    text = "\n".join(probes.probe_pending(contract, {"cp.fight"}))
    for expected in (
        "rule_probes.probe.reload: requirement_id 'rule.unknown' is not in observable_requirements",
        "rule_probes.probe.reload: checkpoint 'cp.nowhere' is not in reference_checkpoints",
        "rule_probes.probe.reload: duration_seconds is above 0 and at most 30",
        "inputs[0] key_press needs key or code",
        "inputs[1] needs a numeric t and an event from",
        "inputs[2] mouse_move needs dx/dy or canvas_x/canvas_y",
        "inputs are sorted by t, each inside 0..duration_seconds",
        "expect[0] op is one of eq, ne",
        "expect[1] approx needs a tolerance",
        "expect[2] needs the dotted window.__gameState path",
        "expect[3] gt needs a numeric value",
        "expect[4] at is not before from",
        "source_refs repeat the requirement's wiki citation",
        "rule_probes.probe.reload: needs a unique id",
        # Nothing probes the documented rule any more.
        "rule.reload_time: documented only",
    ):
        assert expected in text
    assert probes.probe_pending({"rule_probes": {}}, set()) == ["rule_probes: a list of probes"]
    empty = _contract(expect=[], observe=None)
    assert probes.probe_pending(empty, {"cp.fight"}) == [
        "rule_probes.probe.reload: needs at least one expect, or an observe sentence for reviewers"]


# Inputs --------------------------------------------------------------------------------------

def test_probe_inputs_round_trip_through_the_recording_loader(tmp_path):
    probe = {"id": "p", "requirement_id": "r", "duration_seconds": 3, "inputs": [
        {"t": 0.5, "event": "key_press", "key": "r"},
        {"t": 0.6, "event": "key_release", "code": "KeyR"},
        {"t": 1.0, "event": "key_press", "code": "Space", "shift": True},
        {"t": 1.25, "event": "mouse_move", "dx": 40, "dy": -3},
        {"t": 1.5, "event": "mouse_press", "button": 0, "canvas_x": 640, "canvas_y": 360},
        {"t": 2.0, "event": "key_press", "key": "ArrowUp"},
    ]}
    path = probes.write_probe_inputs(probe, tmp_path / "session" / "input.jsonl")
    events = load_input_events(path)
    assert [e["video_time_seconds"] for e in events] == [0.5, 0.6, 1.0, 1.25, 1.5, 2.0]
    assert [e["seq"] for e in events] == list(range(6)) and events[0]["time_ns"] == 500_000_000
    # A key event carries every field a recorded one does, whichever of key/code the probe gave.
    recorded = {"time_ns", "seq", "event", "key", "code", "keycode", "unicode", "repeat", "shift", "alt", "ctrl", "meta"}
    press, release, space, move, click, arrow = events
    assert recorded <= set(press) and "t" not in press
    assert (press["key"], press["code"], press["keycode"], press["unicode"]) == ("r", "KeyR", 82, 114)
    assert (release["key"], release["code"], release["event"]) == ("r", "KeyR", "key_release")
    assert (space["key"], space["code"], space["keycode"], space["unicode"], space["shift"]) == (" ", "Space", 32, 32, True)
    assert (arrow["code"], arrow["keycode"], arrow["unicode"]) == ("ArrowUp", 38, 0)
    assert (move["dx"], move["dy"]) == (40, -3) and "key" not in move
    assert (click["button"], click["canvas_x"]) == (0, 640)
    # The folder is a session the replay harness accepts, lasting the probe's duration.
    metadata = json.loads((path.parent / "session_metadata.json").read_text())
    assert metadata["schema"] == "gamegym.browser.session.v1" and metadata["status"] == "complete"
    assert metadata["timing"]["duration_seconds"] == 3.0 and metadata["viewport"] == {"width": 1280, "height": 720}


def test_probe_sessions_load_in_the_replay_backend(tmp_path):
    browser = pytest.importorskip("gamegym.browser")
    path = probes.write_probe_inputs(_contract()["rule_probes"][0], tmp_path / "session" / "input.jsonl")
    _, metadata, events = browser.load_browser_session(path.parent)
    assert [event["event"] for event in events] == ["key_press", "key_release"]
    assert metadata["timing"]["duration_seconds"] == 4.0


# Evaluation ----------------------------------------------------------------------------------

def _verdict(log, **expect):
    probe = {"id": "p", "requirement_id": "r", "expect": [{"kind": "state", **expect}]}
    result = probes.evaluate_probe(probe, log)
    return result["verdict"], result["checks"][0]


LOG = [{"t": 0.0, "state": {"player": {"ammo": 3, "speed": 4.0, "stance": "stand"}, "doors": [{"locked": True}]}},
       {"t": 1.0, "state": {"player": {"ammo": 3, "speed": 2.04, "stance": "crouch"}, "doors": [{"locked": True}]}},
       {"t": 2.0, "state": {"player": {"ammo": 12, "speed": 2.0, "stance": "crouch"}, "doors": [{"locked": True}]}}]


@pytest.mark.parametrize("expect, verdict, observed", [
    ({"path": "player.ammo", "op": "eq", "value": 12}, "pass", 12),              # default: the last sample
    ({"path": "player.ammo", "op": "eq", "value": 12, "at": 1.1}, "fail", 3),    # the sample nearest ``at``
    ({"path": "player.stance", "op": "ne", "value": "stand", "at": 1}, "pass", "crouch"),
    ({"path": "player.stance", "op": "ne", "value": "crouch"}, "fail", "crouch"),
    ({"path": "player.speed", "op": "lt", "value": 2.5}, "pass", 2.0),
    ({"path": "player.speed", "op": "lt", "value": 2.0}, "fail", 2.0),
    ({"path": "player.speed", "op": "le", "value": 2.0}, "pass", 2.0),
    ({"path": "player.speed", "op": "gt", "value": 3, "at": 0}, "pass", 4.0),
    ({"path": "player.speed", "op": "ge", "value": 4.5, "at": 0}, "fail", 4.0),
    ({"path": "player.speed", "op": "approx", "value": 2.0, "tolerance": 0.05, "at": 1}, "pass", 2.04),
    ({"path": "player.speed", "op": "approx", "value": 2.0, "tolerance": 0.01, "at": 1}, "fail", 2.04),
    ({"path": "player.ammo", "op": "changes"}, "pass", 12),
    ({"path": "player.ammo", "op": "changes", "from": 0, "at": 1}, "fail", 3),
    ({"path": "doors.0.locked", "op": "unchanged"}, "pass", True),               # list items by index
    ({"path": "player.speed", "op": "unchanged", "from": 1, "tolerance": 0.1}, "pass", 2.04),
    ({"path": "player.speed", "op": "unchanged", "from": 1}, "fail", 2.0),
    ({"path": "player.ammo", "op": "within_seconds", "value": 2.0, "from": 0, "to": 12}, "pass", 2.0),
    ({"path": "player.ammo", "op": "within_seconds", "value": 0.5, "from": 0, "to": 12}, "fail", 2.0),
    ({"path": "player.stance", "op": "within_seconds", "value": 1.0, "from": 0}, "pass", 1.0),  # first change
    ({"path": "player.ammo", "op": "within_seconds", "value": 1.0, "from": 0, "to": 30}, "fail", None),
    ({"path": "doors.0.locked", "op": "within_seconds", "value": 1.0, "to": True}, "fail", None),  # never left it
])
def test_each_op(expect, verdict, observed):
    got, check = _verdict(LOG, **expect)
    assert (got, check["observed"]) == (verdict, observed)
    assert check["ok"] is (verdict == "pass") and check["op"] == expect["op"]


def test_a_reload_that_ends_early_fails_with_the_measured_time():
    probe = _contract()["rule_probes"][0]
    passed = probes.evaluate_probe(probe, _reload_log(2.1))
    assert passed["verdict"] == "pass" and [c["ok"] for c in passed["checks"]] == [True, True]
    assert passed["checks"][0]["observed"] == 1.6 and passed["quote"] == QUOTE
    failed = probes.evaluate_probe(probe, _reload_log(0.9))
    assert failed["verdict"] == "fail" and failed["requirement_id"] == "rule.reload_time"
    assert failed["reason"] == ("expected player.reloading to become false within 1.6 ± 0.2 s of t=0.5; "
                                "it did after 0.4 s")


def test_a_path_the_build_never_exposes_is_inconclusive_not_a_pass():
    verdict, check = _verdict(LOG, path="player.reloading", op="eq", value=False)
    assert verdict == "inconclusive" and check["ok"] is None
    assert "never had `player.reloading`" in check["detail"]
    # ... also for checks that would pass on absence, and without any state at all.
    assert _verdict(LOG, path="player.reloading", op="unchanged")[0] == "inconclusive"
    assert _verdict(LOG, path="player.reloading", op="ne", value=True)[0] == "inconclusive"
    assert _verdict([], path="player.ammo", op="eq", value=3)[0] == "inconclusive"
    assert _verdict(None, path="player.ammo", op="eq", value=3)[0] == "inconclusive"
    # A value that cannot be compared, or no sample near the asked time, cannot be judged either.
    assert _verdict(LOG, path="player.stance", op="lt", value=3)[0] == "inconclusive"
    assert _verdict(LOG, path="player.ammo", op="eq", value=3, at=9)[0] == "inconclusive"
    # One contradicted check outweighs an unreadable one.
    mixed = {"id": "p", "requirement_id": "r", "expect": [
        {"kind": "state", "path": "player.reloading", "op": "eq", "value": False},
        {"kind": "state", "path": "player.ammo", "op": "eq", "value": 30}]}
    assert probes.evaluate_probe(mixed, LOG)["verdict"] == "fail"


def test_an_observe_only_probe_waits_for_a_reviewer():
    result = probes.evaluate_probe({"id": "p", "requirement_id": "r", "observe": "The screen tints green."}, LOG)
    assert result["verdict"] == "inconclusive" and result["checks"] == []
    assert result["reason"].endswith("a reviewer checks the captured frames: The screen tints green.")


# Reporting -----------------------------------------------------------------------------------

def _results():
    probe = _contract()["rule_probes"][0]
    hidden = {"id": "probe.crouch", "requirement_id": "rule.crouch_speed",
              "expect": [{"kind": "state", "path": "player.crouching", "op": "eq", "value": True}]}
    return [probes.evaluate_probe(probe, _reload_log(2.1)),
            probes.evaluate_probe(hidden, LOG),
            probes.evaluate_probe({**probe, "id": "probe.reload_fast"}, _reload_log(0.9))]


def test_feedback_lists_failures_first_with_the_wiki_quote():
    lines = probes.probe_feedback(_results())
    assert lines[1] == "### Rule probes (documented rules the recording never plays)"
    assert "passed: 1; failed: 1; inconclusive: 1" in lines[3]
    assert lines[4] == ("- `rule.reload_time` FAIL [probe.reload_fast]: expected player.reloading to become false "
                        "within 1.6 ± 0.2 s of t=0.5; it did after 0.4 s (wiki: \"" + QUOTE + "\")")
    assert lines[5].startswith("- `rule.crouch_speed` INCONCLUSIVE [probe.crouch]: window.__gameState never had")
    assert len(lines) == 6  # passes are counted, not listed
    assert probes.probe_feedback(_results(), limit=1)[-1] == "- ... and 1 more not passing"
    assert probes.probe_feedback([]) == []


def test_merge_adds_a_block_and_leaves_the_review_scores_alone():
    review = {"requirements": {"rule.reload_time": {"verdict": "pass", "reason": "pistol visible"}},
              "counts": {"pass": 1, "partial": 0, "fail": 0}, "weighted_confirmed_percent": 100.0, "confirmed": True}
    before = json.dumps(review, sort_keys=True)
    merged = probes.merge_probe_results(review, _results())
    assert json.dumps(review, sort_keys=True) == before and merged is not review
    assert {key: merged[key] for key in review} == review
    block = merged["rule_probes"]
    assert block["counts"] == {"pass": 1, "fail": 1, "inconclusive": 1} and block["total"] == 3
    # A requirement takes its worst probe verdict; the frame review's verdict is shown beside each probe.
    assert block["requirements"] == {"rule.reload_time": "fail", "rule.crouch_speed": "inconclusive"}
    assert [(p["id"], p["verdict"], p["review_verdict"]) for p in block["probes"]] == [
        ("probe.reload", "pass", "pass"), ("probe.crouch", "inconclusive", None), ("probe.reload_fast", "fail", "pass")]
    assert block["lines"][2].startswith("`rule.reload_time` FAIL [probe.reload_fast]: ")
    json.dumps(merged)


# State log -----------------------------------------------------------------------------------

class _Page:
    def __init__(self, data):
        self.data = data

    def evaluate(self, script):
        assert "__gbbStateLog" in script
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


def test_state_log_times_are_seconds_since_the_replay_started(tmp_path):
    path = tmp_path / "out" / "state.json"
    probes.write_state_log(_Page({"start": 1000.0, "samples": [
        {"t": 0.0, "performance_ms": 950.0, "state": {"a": 1}},
        {"t": 0.3, "performance_ms": 1250.0, "state": {"a": 2}},
        {"performance_ms": 1300.0, "error": "TypeError: boom"}]}), path)
    payload = json.loads(path.read_text())
    assert payload["schema"] == probes.STATE_LOG_SCHEMA and payload["replay_started"] and payload["errors"] == 1
    assert probes.load_state_log(path) == [{"t": -0.05, "state": {"a": 1}}, {"t": 0.25, "state": {"a": 2}}]
    # Without a replay the times stay relative to the first sample and the log is not used for a verdict.
    probes.write_state_log(_Page({"start": None, "samples": [{"t": 0.3, "performance_ms": 1250.0, "state": {}}]}), path)
    assert json.loads(path.read_text())["samples"] == [{"t": 0.3, "state": {}}]
    assert probes.load_state_log(path) is None
    probes.write_state_log(_Page(RuntimeError("page closed")), path)
    assert json.loads(path.read_text())["error"] == "page closed" and probes.load_state_log(path) is None
    assert probes.load_state_log(tmp_path / "missing.json") is None


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_state_recorder_keeps_bounded_plain_json(tmp_path):
    script = tmp_path / "recorder.js"
    script.write_text("""
      let now = 0; const ticks = [];
      globalThis.window = globalThis;
      globalThis.performance = {now: () => now};
      globalThis.setInterval = (callback) => { ticks.push(callback); };
      const run = () => { now += 100; ticks.forEach(tick => tick()); };
      """ + probes.STATE_RECORDER_SCRIPT + """
      run();                                    // no state yet: nothing recorded
      const state = {player: {ammo: 3, fire() {}, name: "x".repeat(500), speed: NaN}, big: Array(500).fill(1)};
      state.self = state;                       // a cycle
      state.deep = {a: {b: {c: {d: {e: {f: {g: 1}}}}}}};
      window.__gameState = state;
      run(); run(); run();                      // before the replay starts only the newest sample is kept
      const loading = window.__gbbStateLog.length;
      window.__gamegymReplayState = {start: now};
      state.player.ammo = 12;
      run();
      Object.defineProperty(window, "__gameState", {get() { throw new Error("boom"); }});
      run();
      for (let i = 0; i < 2000; i++) run();     // the log is bounded
      console.log(JSON.stringify({loading, total: window.__gbbStateLog.length, log: window.__gbbStateLog.slice(0, 3)}));
    """)
    out = json.loads(subprocess.run(["node", str(script)], check=True, capture_output=True, text=True).stdout)
    assert out["loading"] == 1 and out["total"] == 900
    first, second, error = out["log"]
    assert (first["performance_ms"], second["performance_ms"]) == (400, 500)
    assert first["t"] == pytest.approx(0.2) and second["t"] == pytest.approx(0.3)  # since the first sample
    assert first["state"]["player"] == {"ammo": 3, "name": "x" * 200, "speed": None}  # no function, capped string
    assert second["state"]["player"]["ammo"] == 12
    assert "self" not in first["state"] and len(first["state"]["big"]) == 64
    assert first["state"]["deep"] == {"a": {"b": {"c": {"d": {}}}}}  # depth capped
    assert error["error"] == "Error: boom" and "state" not in error


# Runner --------------------------------------------------------------------------------------

def test_runner_replays_each_probe_from_its_checkpoint_and_evaluates_the_state(tmp_path):
    contract = _contract()
    reload_probe = contract["rule_probes"][0]
    contract["rule_probes"] = [
        {key: value for key, value in reload_probe.items() if key != "source_refs"},
        {**reload_probe, "id": "probe/from start", "checkpoint": None},
        {**reload_probe, "id": "probe.crash"},
        {**reload_probe, "id": "probe.no_state"},
        {**reload_probe, "id": "probe.bad", "duration_seconds": 300},
    ]
    jobs = []

    def replay(job, limit):
        jobs.append((job, limit))
        session = tmp_path / "out" / job["state"].split("/")[-2] / "session"
        assert job["trajectory"] == str(session) and len(load_input_events(session / "input.jsonl")) == 2
        assert (session / "session_metadata.json").is_file()
        name = session.parent.name
        if name == "probe.crash":
            raise subprocess.CalledProcessError(1, "replay", stderr="trace\nValueError: WebGame project must contain index.html\n")
        if name != "probe.no_state":
            ends = 2.1 if job["checkpoint"] else 0.9
            (session.parent / "state.json").write_text(json.dumps(
                {"schema": probes.STATE_LOG_SCHEMA, "replay_started": True, "samples": _reload_log(ends)}))
            (session.parent / "recording.webm").write_bytes(b"webm")

    results = probes.run_probes(contract, tmp_path / "candidate", tmp_path / "out", replay=replay)
    assert [(r["id"], r["verdict"]) for r in results] == [
        ("probe.reload", "pass"), ("probe/from start", "fail"), ("probe.crash", "inconclusive"),
        ("probe.no_state", "inconclusive"), ("probe.bad", "inconclusive")]
    # The malformed probe is never replayed; the others get the replay_compare job shape plus the state log.
    assert len(jobs) == 4
    job, limit = jobs[0]
    assert job["project"] == str(tmp_path / "candidate") and job["checkpoint"] == {"id": "cp.fight"}
    assert job["state"] == str(tmp_path / "out" / "probe.reload" / "state.json") and limit == 4 + 240
    assert {"video", "screenshot", "trace", "diagnostics"} <= set(job)
    assert jobs[1][0]["checkpoint"] is None and "probe-from-start" in jobs[1][0]["state"]
    assert results[0]["quote"] == QUOTE  # taken from the requirement when the probe omits source_refs
    assert set(results[0]["artifacts"]) == {"video", "state_log"}
    assert results[2]["reason"] == "the replay failed: ValueError: WebGame project must contain index.html"
    assert results[3]["reason"].startswith("the replay wrote no state log")
    assert results[4]["reason"].startswith("the probe is malformed (probe.bad: duration_seconds")
    saved = json.loads((tmp_path / "out" / "rule_probes.json").read_text())
    assert saved["counts"] == {"pass": 1, "fail": 1, "inconclusive": 3} and len(saved["results"]) == 5
    assert probes.run_probes({}, tmp_path / "candidate", tmp_path / "none", replay=replay) == []
