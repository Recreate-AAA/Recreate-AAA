import json
import subprocess

import pytest

from bench_builder.harness_plugins import acpx
from bench_builder.harness_plugins.base import HarnessPluginError


@pytest.mark.parametrize("agent", ["codex", "gemini", "claude", "qoder", "cursor"])
def test_acpx_discovers_models_from_a_fresh_adapter_session(tmp_path, monkeypatch, agent):
    calls = []
    metadata = {
        "current_model_id": "gpt-6-astra",
        "config_options": [
            {"id": "model", "category": "model", "options": [
                {"value": "gpt-6-astra", "name": "GPT-6 Astra"},
                {"name": "Future models", "options": [
                    {"value": "provider/future-model", "name": "Future Model"},
                ]},
            ]},
            {"id": "reasoning_effort", "options": [{"value": "ultra", "name": "Ultra"}]},
        ],
        "available_models": ["gpt-6-astra", "provider/future-model", "legacy-model"],
    }

    def control(argv, *, cwd, timeout):
        calls.append(argv)
        assert cwd == tmp_path
        assert timeout <= 60
        action = argv[argv.index("sessions") + 1]
        payload = {"acpx": metadata} if action == "show" else {"action": action}
        return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

    monkeypatch.setattr(acpx, "_resolve_acpx_command", lambda: ("test-acpx",))
    monkeypatch.setattr(acpx, "_run_control", control)
    plugin = acpx.AcpxHarnessPlugin()

    choices = plugin.models(tmp_path, {"agent": agent})

    assert [(item.model_id, item.display_name, item.options) for item in choices] == [
        ("gpt-6-astra", "GPT-6 Astra", {"agent": agent}),
        ("provider/future-model", "Future Model", {"agent": agent}),
        ("legacy-model", "legacy-model", {"agent": agent}),
    ]
    assert [call[call.index("sessions") + 1] for call in calls] == ["new", "show", "close"]
    session = calls[0][-1]
    assert session.startswith("gbb-models-")
    assert all(call[-1] == session for call in calls)
    assert all(call[call.index("sessions") - 1] == agent for call in calls)
    assert all("--model" not in call and "prompt" not in call for call in calls)
    assert all("--deny-all" in call and "--no-fs" in call and "--no-terminal" in call for call in calls)


@pytest.mark.parametrize("failure", ["new", "show", "invalid_json", "missing_metadata", "timeout"])
def test_acpx_model_discovery_closes_session_on_failure(tmp_path, monkeypatch, failure):
    calls = []

    def control(argv, **_kwargs):
        action = argv[argv.index("sessions") + 1]
        calls.append(action)
        if failure == "timeout" and action == "new":
            raise subprocess.TimeoutExpired(argv, 60)
        if action == failure:
            return subprocess.CompletedProcess(argv, 1, "", "adapter unavailable")
        stdout = "invalid" if failure == "invalid_json" else "{}"
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr(acpx, "_resolve_acpx_command", lambda: ("test-acpx",))
    monkeypatch.setattr(acpx, "_run_control", control)

    with pytest.raises(HarnessPluginError, match="model discovery"):
        acpx.AcpxHarnessPlugin().models(tmp_path, {"agent": "codex"})

    assert calls[-1] == "close"


def test_acpx_model_discovery_requires_the_harness_command(tmp_path, monkeypatch):
    monkeypatch.setattr(acpx, "_resolve_acpx_command", lambda: None)
    with pytest.raises(HarnessPluginError, match="unavailable"):
        acpx.AcpxHarnessPlugin().models(tmp_path, {"agent": "codex"})


def test_acpx_buffer_overflow_after_prompt_result_counts_as_finished():
    result = json.dumps({"jsonrpc": "2.0", "id": 11, "result": {"stopReason": "end_turn"}})
    overflow = json.dumps({"jsonrpc": "2.0", "id": None, "error": {
        "code": -32603, "message": "Message buffer exceeded 10485760 bytes", "data": {"acpxCode": "RUNTIME"}}})
    other = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": "Agent crashed"}})
    assert acpx._turn_ended_despite_result_overflow(f"{result}\n{overflow}\n", "")
    assert not acpx._turn_ended_despite_result_overflow(f"{overflow}\n", "")
    assert not acpx._turn_ended_despite_result_overflow(f"{result}\n{other}\n", "")
    assert not acpx._turn_ended_despite_result_overflow(f"{result}\n", "")


def test_acpx_goal_text_ignores_the_echoed_prompt_and_joins_split_markers():
    prompt = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "session/prompt", "params": {"prompt": [
        {"type": "text", "text": "If blocked, end with `GAMEDEV_BENCH_GOAL_BLOCKED: <reason>`."}]}})
    chunks = [json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part}}}})
        for part in ("Done.\n\nGAME", "DEV_BENCH", "_GOAL_COM", "PLETE")]
    tool = json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "rawOutput": "GAMEDEV_BENCH_GOAL_BLOCKED from prompt.md"}}})
    stdout = "\n".join([prompt, tool, *chunks])
    assert acpx.session_loop_status(acpx._agent_message_text(stdout)) == "complete"
    assert acpx.session_loop_status(acpx._agent_message_text(prompt)) is None
