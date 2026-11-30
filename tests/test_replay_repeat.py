import json

from bench_builder import replay_repeat as r


def replay(folder, cameras, states=None, late=0.0):
    folder.mkdir()
    pose = lambda x: {"position": [x, 1.6, 0], "yaw_deg": 0, "pitch_deg": 0, "hfov_deg": 80}
    (folder / "probe.json").write_text(json.dumps({"replay_started": True, "samples": [
        {"t": round(i * 0.25 + late, 3), "camera": pose(x)} for i, x in enumerate(cameras)]}))
    if states:
        (folder / "state.json").write_text(json.dumps({"replay_started": True, "samples": [
            {"t": round(i * 0.1, 3), "state": state} for i, state in enumerate(states)]}))
    return folder


def test_two_replays_of_the_same_files_agree_or_the_first_difference_is_named(tmp_path):
    walk = [i * 0.1 for i in range(20)]
    states = [{"boss": {"hp": 100 - i}, "shots": [i]} for i in range(20)]
    first = replay(tmp_path / "a", walk, states)
    assert r.compare(first, replay(tmp_path / "b", walk, states)) == {"status": "identical", "moments": 40, "differing": 0}
    other = [dict(s, boss={"hp": s["boss"]["hp"] - (i >= 12)}) for i, s in enumerate(states)]
    found = r.compare(first, replay(tmp_path / "c", walk, other))
    assert found["status"] == "differs" and found["differing"] == 8
    assert found["first_difference"] == {"t": 1.2, "what": "state.boss.hp", "first": 88, "second": 87}
    assert "state.boss.hp 88 against 87" in r.told(found)
    assert r.compare(first, replay(tmp_path / "d", walk[:5]))["status"] == "unmeasured"


def test_delayed_inputs_move_the_camera_a_second_later_and_the_cut_off_end_does_not_count(tmp_path):
    walk = [i * 0.1 for i in range(40)]
    first = replay(tmp_path / "a", walk, [{"clock": i} for i in range(40)])
    late = replay(tmp_path / "b", [0.0] * 4 + walk[:32] + [9.0] * 8, [{"clock": i + 10} for i in range(40)])
    assert r.compare(first, late, shift=1.0, until=8.75) == {"status": "identical", "moments": 32, "differing": 0}
    assert r.compare(first, late, shift=1.0)["status"] == "differs"            # past the recording's end
    by_clock = replay(tmp_path / "c", walk)                                   # a camera path played back by time
    assert r.compare(first, by_clock, shift=1.0, until=8.75)["first_difference"]["what"] == "camera.position[0]"
