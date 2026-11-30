"""scripts.direct_build hands each builder's turn to the agent that runs it: it starts no agent of its own."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from scripts import direct_build


def test_a_turn_waits_for_the_agent_and_returns_its_notes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(direct_build, "TURN_POLL_SECONDS", 0.05)
    answered = {}

    def the_agent():
        while not list(tmp_path.glob("turn-*.md")):
            time.sleep(0.02)
        task = next(p for p in tmp_path.glob("turn-*.md") if not p.name.endswith(".notes.md"))
        answered["prompt"] = task.read_text(encoding="utf-8")
        task.with_suffix(".notes.md").write_text("walls behind the splats; mirror scene 0.91\n", encoding="utf-8")
        task.with_suffix(".done").write_text("", encoding="utf-8")

    helper = threading.Thread(target=the_agent)
    helper.start()
    notes = direct_build.agent("Build the corridor.", 5, tmp_path)
    helper.join(timeout=5)
    assert notes == "walls behind the splats; mirror scene 0.91"
    assert answered["prompt"] == "Build the corridor."
    assert "YOUR TURN" in capsys.readouterr().out


def test_the_script_starts_no_agent():
    source = Path(direct_build.__file__).read_text(encoding="utf-8")
    for started in ("claude -p", "--agent-command", '"--model"', "DEFAULT_AGENT", "ThreadPoolExecutor"):
        assert started not in source
