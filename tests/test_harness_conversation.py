import json
from pathlib import Path

import pytest

from bench_builder import harness_conversation as conversation


def acp(kind: str, **fields: object) -> dict:
    return {"method": "session/update", "params": {"update": {"sessionUpdate": kind, **fields}}}


def append(path: Path, *events: dict) -> None:
    with path.open("ab") as stream:
        for event in events:
            stream.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))


def entries(path: Path) -> list[dict]:
    return [json.loads(line)["entry"] for line in conversation.read_harness_conversation(path).splitlines() if line.startswith("{")]


def test_complete_terminal_call_survives_large_metadata_and_binary_payloads(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    append(path,
        acp("agent_message_chunk", content={"type": "text", "text": "Checking the board."}),
        acp("tool_call", toolCallId="cmd", title="node verify.mjs", status="in_progress", content=[{"type": "terminal", "terminalId": "cmd"}]),
        acp("agent_thought_chunk", content={"type": "text", "text": "private reasoning"}),
        acp("tool_call_update", toolCallId="cmd", content=[{"type": "content", "content": {"type": "image", "data": "binary-payload" * 20000}}]),
        acp("tool_call_update", toolCallId="cmd", _meta={"terminal_output_delta": {"data": "Passed\n"}}),
        acp("tool_call_update", toolCallId="cmd", status="completed", rawOutput={"formatted_output": "Passed\n", "exit_code": 0}),
        acp("tool_call_update", toolCallId="orphan", status="completed"),
        acp("agent_message_chunk", content={"type": "text", "text": "Build ready."}),
    )
    assert path.stat().st_size > 100_000
    result = entries(path)
    assert len(result) == 3
    assert result[0]["text"] == "Checking the board."
    assert result[1] == {"id": "cmd", "role": "tool", "title": "node verify.mjs", "status": "completed", "text": "Passed\n"}
    assert result[2]["text"] == "Build ready."
    assert "private reasoning" not in conversation.read_harness_conversation(path)
    assert "binary-payload" not in conversation.read_harness_conversation(path)


def test_incremental_poll_waits_for_complete_utf8_event_and_merges_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "events.jsonl"
    append(path, acp("tool_call", toolCallId="cmd", title="npm test", status="in_progress"))
    first = entries(path)
    consumed = []
    consume = conversation._Conversation.consume

    def record(self, event, offset):
        consumed.append(offset)
        consume(self, event, offset)

    monkeypatch.setattr(conversation._Conversation, "consume", record)
    assert entries(path) == first
    assert consumed == []
    event = (json.dumps(acp("tool_call_update", toolCallId="cmd", _meta={"terminal_output_delta": {"data": "通过"}}), ensure_ascii=False) + "\n").encode("utf-8")
    split = event.index("通".encode("utf-8")) + 1
    with path.open("ab") as stream:
        stream.write(event[:split])
    assert entries(path) == first
    assert consumed == []
    with path.open("ab") as stream:
        stream.write(event[split:])
    assert entries(path)[0]["text"] == "通过"
    assert len(consumed) == 1
    append(path, acp("tool_call_update", toolCallId="cmd", status="completed", rawOutput={"formatted_output": "通过\nAll passed"}))
    final = entries(path)
    assert final[0]["text"] == "通过\nAll passed"
    assert final[0]["id"] == first[0]["id"]
    assert len(consumed) == 2


@pytest.mark.parametrize("replacement", ["truncate", "rewrite", "replace"])
def test_cache_resets_when_log_is_rewritten(tmp_path: Path, replacement: str) -> None:
    path = tmp_path / "events.jsonl"
    append(path, acp("agent_message_chunk", content={"type": "text", "text": "Old run"}))
    assert entries(path)[0]["text"] == "Old run"
    new = "New" if replacement == "truncate" else "New run" * 10
    target = tmp_path / "replacement" if replacement == "replace" else path
    target.write_bytes(b"")
    append(target, acp("agent_message_chunk", content={"type": "text", "text": new}))
    if replacement == "replace":
        target.replace(path)
    assert [entry["text"] for entry in entries(path)] == [new]


def test_long_running_tool_keeps_title_after_recent_entries_are_bounded(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    append(path, acp("tool_call", toolCallId="long", title="Long verification", status="in_progress"))
    for index in range(170):
        append(path, {"type": "item.completed", "item": {"id": str(index), "type": "agent_message", "text": str(index)}})
    assert len(entries(path)) == 160
    append(path, acp("tool_call_update", toolCallId="long", status="completed", rawOutput={"formatted_output": "Verified"}))
    result = entries(path)
    assert len(result) == 160
    assert result[-1] == {"id": "long", "role": "tool", "title": "Long verification", "status": "completed", "text": "Verified"}
    assert conversation.read_harness_conversation(path).startswith("[Earlier Harness output omitted]")


def test_codex_cli_messages_tools_and_safe_file_changes(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    append(path,
        {"type": "item.started", "item": {"id": "cmd", "type": "command_execution", "command": "npm test"}},
        {"type": "item.completed", "item": {"id": "cmd", "type": "command_execution", "command": "npm test", "aggregated_output": "Passed"}},
        {"type": "item.updated", "item": {"id": "message", "type": "agent_message", "text": "Build"}},
        {"type": "item.completed", "item": {"id": "message", "type": "agent_message", "text": "Build ready."}},
        {"type": "item.completed", "item": {"id": "private", "type": "reasoning", "text": "hidden"}},
        acp("tool_call", toolCallId="edit", title="Edit game.js", content=[{"type": "diff", "path": "game.js", "newText": "large content" * 10000}]),
    )
    result = entries(path)
    assert len(result) == 3
    assert result[0]["text"] == "Passed"
    assert result[1]["text"] == "Build ready."
    assert result[2]["text"] == "Changed game.js"
