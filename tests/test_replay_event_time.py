"""A replay must preserve event-time intervals independently of delivery jitter."""
import ast
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch()
        yield instance
        instance.close()


def scheduler():
    source = Path(__file__).resolve().parents[1] / "third_party/gamegym/GameDevGym/gamegym/browser.py"
    tree = ast.parse(source.read_text())
    return next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "REPLAY_SCHEDULER"
                        for target in node.targets))


def capture(browser, frames):
    page = browser.new_page()
    page.set_content("<canvas tabindex='0'></canvas>")
    page.evaluate("""() => {
      window.clock = 1000; window.frames = []; window.received = [];
      performance.now = () => clock;
      window.requestAnimationFrame = callback => frames.push(callback);
      for (const type of ['keydown', 'keyup', 'mousemove', 'mousedown', 'mouseup', 'wheel'])
        document.addEventListener(type, e => received.push({type, code:e.code || '',
          stamp:e.timeStamp, delivered:clock, x:e.movementX || 0}));
    }""")
    page.evaluate(scheduler())
    meta = page.evaluate("""() => __gamegymStartReplay([
      {event:'key_press', code:'KeyA', time_ns:10000000},
      {event:'mouse_move', dx:3, time_ns:15000000},
      {event:'mouse_press', button:0, time_ns:20000000},
      {event:'wheel', delta_y:5, time_ns:25000000},
      {event:'key_release', code:'KeyA', time_ns:40000000},
      {event:'key_press', code:'KeyD', time_ns:50000000}
    ], false, {})""")
    for value in frames:
        page.evaluate("value => {clock = value; const callbacks = frames.splice(0); callbacks.forEach(f => f(clock));}", value)
    trace = page.evaluate("received")
    stop = page.evaluate("() => {clock = 2000; return __gamegymStopReplay();}")
    cleanup = page.evaluate("received.slice(-2)")
    page.close()
    return meta, trace, stop, cleanup


def test_source_timestamps_survive_delivery_jitter_and_lateness_is_not_hidden(browser):
    a = capture(browser, [1010, 1015, 1020, 1025, 1040, 1050])
    b = capture(browser, [1023, 1038, 1063])
    for result in (a, b):
        meta, events, stop, cleanup = result
        assert meta["event_timestamp_mode"] == "recorded_source_time"
        assert [e["stamp"] for e in events] == [1010, 1015, 1020, 1025, 1040, 1050]
        assert events[4]["stamp"] - events[0]["stamp"] == 30
        assert stop["dispatched_event_count"] == 6
        assert stop["sum_dx"] == 3
        assert stop["released_key_count"] == stop["released_button_count"] == 1
        # Stop-generated releases are new events, not reused source-time zero events.
        assert all(e["stamp"] != 1000 for e in cleanup)
    assert a[2]["max_event_lateness_ns"] == 0
    assert b[2]["max_event_lateness_ns"] == 23000000
    assert [e["delivered"] for e in a[1]] != [e["delivered"] for e in b[1]]
