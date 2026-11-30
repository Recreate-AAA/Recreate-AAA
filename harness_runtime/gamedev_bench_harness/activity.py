"""Rolling inactivity deadlines for local agent event streams."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import re
import threading
import time
from typing import Any, Mapping


class AgentActivity:
    def __init__(self, timeout_seconds: float) -> None:
        self.timeout_seconds = timeout_seconds
        self._last_activity = time.monotonic()
        self._lock = threading.Lock()
        self._updates: OrderedDict[str, str] = OrderedDict()

    def observe(self, event: Any, *, plain_text: bool = False) -> None:
        if isinstance(event, str):
            if not event.strip():
                return
            try:
                event = json.loads(event)
            except ValueError:
                if not plain_text or re.search(
                    r"(?i)(^\s*(error|warning|retrying|heartbeat)\b|"
                    r"\bHTTP(?:/\d(?:\.\d)?)?\s+[45]\d\d\b)", event
                ):
                    return
                event = {"type": "text", "text": event}
        if not isinstance(event, Mapping) or event.get("error"):
            return
        kind = event.get("type") or event.get("method")
        if kind in {"session/update", "acp_session_update"}:
            params = event.get("params", event)
            if not isinstance(params, Mapping):
                return
            event = params.get("update", params)
            if not isinstance(event, Mapping):
                return
            kind = event.get("sessionUpdate") or event.get("session_update")
        if kind == "tool_call_update":
            meta = event.get("_meta") or {}
            delta = meta.get("terminal_output_delta") if isinstance(meta, Mapping) else None
            if isinstance(delta, Mapping) and str(delta.get("data") or "").strip():
                # ACPX streams background terminal output in this extension.
                # Equal text deltas can be legitimate successive output.
                kind, event = "text", {"text": delta["data"]}
            else:
                event = {key: value for key, value in event.items() if key != "_meta"}
                if not any(event.get(key) for key in ("status", "content", "rawOutput", "rawInput")):
                    return
        chunks = {"agent_message_chunk", "agent_thought_chunk", "text", "stream_event"}
        updates = {
            "tool_call", "tool_call_update", "usage_update", "plan",
            "assistant", "user", "result", "acp_permission", "acp_elicitation",
        }
        if kind not in chunks | updates or event.get("is_error"):
            return
        if kind in chunks and not (event.get("content") or event.get("text") or event.get("event")):
            return
        content = event.get("content")
        if isinstance(content, Mapping) and content.get("type") == "text" and not content.get("text"):
            return
        with self._lock:
            # Repeated polling of the same tool status/usage is not progress.
            if kind in updates:
                key = str(event.get("toolCallId") or event.get("tool_call_id") or kind)
                value = json.dumps(event, sort_keys=True, default=str)
                if self._updates.get(key) == value:
                    return
                self._updates[key] = value
                self._updates.move_to_end(key)
                if len(self._updates) > 128:
                    self._updates.popitem(last=False)
            self._last_activity = time.monotonic()

    def remaining(self) -> float:
        with self._lock:
            return self.timeout_seconds - (time.monotonic() - self._last_activity)

    async def wait(self, awaitable):
        """Wait without a total duration cap, cancelling only after inactivity."""
        task = asyncio.ensure_future(awaitable)
        try:
            while not task.done():
                remaining = self.remaining()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.wait({task}, timeout=remaining)
            return await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
