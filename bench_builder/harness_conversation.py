"""Incremental, in-memory projection of public harness events for the web UI."""

from __future__ import annotations

from collections import OrderedDict
import json
from pathlib import Path
import threading
from typing import Any

_MAX_ENTRIES = 160
_MAX_TEXT = 8000
_LOCK = threading.RLock()
_CACHE: OrderedDict[Path, _Conversation] = OrderedDict()


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_text(part) for part in value)))
    part = _object(value)
    if part.get("type") == "text":
        return _text(part.get("text"))
    if part.get("type") == "content":
        return _text(part.get("content"))
    if part.get("type") == "diff":
        return f"Changed {part.get('path') or part.get('uri') or 'file'}"
    return ""


def _bounded(text: str) -> str:
    return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT] + "\n[Output truncated]"


class _Conversation:
    def __init__(self, identity: tuple[int, int]):
        self.identity = identity
        self.offset = 0
        self.anchor = b""
        self.entries: OrderedDict[str, dict] = OrderedDict()
        self.active_tools: dict[str, dict] = {}
        self.message_id: str | None = None
        self.truncated = False
        self.rendered = ""

    def consume(self, event: dict, offset: int) -> None:
        wrapped = _object(event.get("event")) or event
        update = _object(_object(wrapped.get("params")).get("update") or wrapped.get("update"))
        kind = update.get("sessionUpdate") or update.get("session_update")
        if kind in {"agent_message_chunk", "user_message_chunk"}:
            text = _text(update.get("content"))
            if not text:
                return
            role = "assistant" if kind == "agent_message_chunk" else "user"
            entry = self.entries.get(self.message_id or "")
            if not entry or entry.get("role") != role:
                self.message_id = f"message-{offset}"
                entry = {"id": self.message_id, "role": role, "text": ""}
                self.entries[self.message_id] = entry
            entry["text"] = _bounded(entry["text"] + text)
        elif kind in {"tool_call", "tool_call_update"}:
            identifier = str(update.get("toolCallId") or update.get("tool_call_id") or f"tool-{offset}")
            entry = self.entries.get(identifier) or self.active_tools.get(identifier)
            raw = _object(update.get("rawOutput"))
            output = _text(raw.get("formatted_output")) or _text(raw.get("content")) or _text(update.get("content"))
            delta = _text(_object(_object(update.get("_meta")).get("terminal_output_delta")).get("data"))
            title = _text(update.get("title")) or _text(_object(update.get("rawInput")).get("command"))
            # A status/usage update without its original call is not an empty tool.
            if entry is None and not (title or output or delta):
                return
            if kind == "tool_call":
                self.message_id = None
            if entry is None:
                entry = {"id": identifier, "role": "tool", "title": title or "Tool output", "text": ""}
            self.entries[identifier] = entry
            if title:
                entry["title"] = _bounded(title)
            if update.get("status"):
                entry["status"] = str(update["status"])
            if output:
                entry["text"] = _bounded(output)
            elif delta:
                entry["text"] = _bounded(entry["text"] + delta)
            if entry.get("status") in {"completed", "failed", "cancelled"}:
                self.active_tools.pop(identifier, None)
            else:
                self.active_tools[identifier] = entry
        elif wrapped.get("type") in {"item.started", "item.updated", "item.completed"}:
            item = _object(wrapped.get("item"))
            identifier = str(item.get("id") or f"item-{offset}")
            if item.get("type") == "agent_message":
                self.entries[identifier] = {"id": identifier, "role": "assistant", "text": _bounded(_text(item.get("text")))}
            elif item.get("type") in {"command_execution", "mcp_tool_call", "file_change"}:
                entry = self.entries.get(identifier, {"id": identifier, "role": "tool", "text": ""})
                entry["title"] = _bounded(_text(item.get("command") or item.get("tool")) or "File changes")
                entry["status"] = item.get("status") or ("running" if wrapped["type"] == "item.started" else "completed")
                output = _text(item.get("aggregated_output")) or _text(_object(item.get("result")).get("content"))
                if item.get("type") == "file_change":
                    output = "\n".join(str(_object(change).get("path", "")) for change in item.get("changes", []))
                if output:
                    entry["text"] = _bounded(output)
                self.entries[identifier] = entry
        elif wrapped.get("type") == "error" or wrapped.get("error"):
            identifier = f"error-{offset}"
            self.entries[identifier] = {"id": identifier, "role": "error", "text": _bounded(_text(_object(wrapped.get("error")).get("message") or wrapped.get("message")))}
            self.message_id = None
        elif wrapped.get("type") in {"turn.completed", "acp_turn_complete"} or "result" in wrapped:
            self.message_id = None
        while len(self.entries) > _MAX_ENTRIES:
            self.entries.popitem(last=False)
            self.truncated = True

    def read(self, path: Path) -> str:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, self.offset - len(self.anchor)))
            if size < self.offset or stream.read(len(self.anchor)) != self.anchor:
                self.__init__(self.identity)
            stream.seek(self.offset)
            changed = not self.rendered
            while stream.tell() < size:
                offset = stream.tell()
                line = stream.readline()
                if not line.endswith(b"\n") or stream.tell() > size:
                    break  # The producer has not finished this event yet.
                self.offset = stream.tell()
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                self.consume(_object(event), offset)
                changed = True
            stream.seek(max(0, self.offset - 128))
            self.anchor = stream.read(min(128, self.offset))
        if changed:
            # Only these public fields cross the API; binary payloads and reasoning do not.
            self.rendered = ("[Earlier Harness output omitted]\n" if self.truncated else "") + "\n".join(
                json.dumps({"type": "conversation.entry", "entry": entry}, ensure_ascii=False)
                for entry in self.entries.values()
            )
        return self.rendered


def read_harness_conversation(path: Path) -> str:
    """Read only appended events on repeated polls, retaining complete tool records."""
    if path.is_symlink() or not path.is_file():
        return ""
    path = path.resolve()
    with _LOCK:
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        cached = _CACHE.get(path)
        if cached is None or cached.identity != identity:
            cached = _Conversation(identity)
            _CACHE[path] = cached
        _CACHE.move_to_end(path)
        while len(_CACHE) > 8:
            _CACHE.popitem(last=False)
        return cached.read(path)
