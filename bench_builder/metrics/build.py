"""Build round metrics: the live record of the round in progress and the history of finished rounds.

``agent/build-metrics.json`` is rewritten while a round runs. Continue Build rounds reuse the run
directory, so each finished round is appended to ``agent/build-metrics-rounds.jsonl``; totals are
computed from that file, never stored.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Mapping

from bench_builder.harness_plugins.base import HarnessMetricsSink, HarnessMetricsUpdate

from .core import TOKEN_FIELDS, acp_usage, codex_session_usage, count, now, read_json, sum_usage

LIVE_NAME = "build-metrics.json"
ROUNDS_NAME = "build-metrics-rounds.jsonl"
_FINAL = {"complete", "failed", "blocked", "timed_out", "cancelled"}
# HarnessMetricsUpdate counters; its ``rounds`` are the goal turns of one build round ("turns" here).
_COUNTERS = (*TOKEN_FIELDS, "rounds", "tool_uses", "image_inspections")
ROUND_FIELDS = (*TOKEN_FIELDS, "cost_usd", "turns", "tool_uses", "image_inspections", "duration_seconds")
_LOG = logging.getLogger(__name__)


class AcpMetricsAdapter:
    """Turn a raw ACP event stream (acpx, native ACP) into metrics updates for any agent.

    Tokens are summed over session/prompt results; the cost is the session's running total from
    ``usage_update``, which restarts with each new acpx queue-owner process. It runs inside the
    harness's event loop, so it never raises: a failure is logged once and the event skipped.
    """

    def __init__(self, sink: HarnessMetricsSink) -> None:
        self._sink = sink
        self._tool_calls: set[str] = set()
        self._image_calls: set[str] = set()
        self._usage: dict[str, int] = {}
        self._session_tokens: dict[str, int] = {}  # agents that report tokens in usage_update instead
        self._cost_base = 0.0
        self._cost_last: float | None = None
        self._model: str | None = None
        self._session_id: str | None = None
        self._context_window: int | None = None
        self._warned = False

    def _publish(self) -> None:
        usage = self._usage or self._session_tokens
        self._sink.publish(HarnessMetricsUpdate(
            status="running", model=self._model,
            model_parameters={"context": f"{self._context_window:,}"} if self._context_window is not None else None,
            **{field: usage.get(field) for field in TOKEN_FIELDS},
            cost_usd=None if self._cost_last is None else self._cost_base + self._cost_last,
            session_id=self._session_id, rounds=1,
            tool_uses=len(self._tool_calls), image_inspections=len(self._image_calls),
        ))

    def consume_line(self, line: str) -> None:
        """Consume one raw ACP JSON-RPC line."""
        try:
            event = json.loads(line)
        except ValueError:
            return
        self.consume_event(event)

    def consume_event(self, event: Any) -> None:
        """Consume one parsed ACP event and publish if it changes the metrics; never raises."""
        try:
            if isinstance(event, Mapping):
                self._consume(event)
        except Exception:  # noqa: BLE001 - metrics never stop the harness
            if not self._warned:
                self._warned = True
                _LOG.warning("Skipping ACP events the metrics adapter cannot read", exc_info=True)

    def _consume(self, event: Mapping[str, Any]) -> None:
        result = event.get("result")
        if isinstance(result, Mapping) and result.get("stopReason") and isinstance(result.get("usage"), Mapping):
            for field, value in acp_usage(result["usage"]).items():
                if value is not None:
                    self._usage[field] = self._usage.get(field, 0) + value
            self._publish()
            return
        if event.get("type") == "acp_session_update":
            params = event.get("update")
        elif event.get("method") == "session/update":
            outer = event.get("params")
            if not isinstance(outer, Mapping):
                return
            if isinstance(outer.get("sessionId"), str):
                self._session_id = outer["sessionId"]
            params = outer.get("update") if isinstance(outer.get("update"), Mapping) else outer
        else:
            params = event
        if not isinstance(params, Mapping):
            return
        kind = str(params.get("sessionUpdate") or params.get("type") or "")
        changed = False
        if kind in {"tool_call", "tool_call_update"}:
            tool = str(params.get("toolCallId") or params.get("tool_call_id") or params.get("id") or "")
            if tool and tool not in self._tool_calls:
                self._tool_calls.add(tool)
                changed = True
            if tool and tool not in self._image_calls:
                # Tool outputs can be large; only the call's name and input say what it is.
                searchable = json.dumps({key: params.get(key) for key in ("title", "kind", "rawInput", "name")},
                                        ensure_ascii=False, default=str).casefold()
                if any(marker in searchable for marker in ("view_image", "view image", "inspect_image", "open_image")):
                    self._image_calls.add(tool)
                    changed = True
        elif kind in {"session_info_update", "usage_update"}:
            model = _nested(params, ("model", "modelId", "model_id"))
            if isinstance(model, str) and model.strip() and model.strip() != self._model:
                self._model, changed = model.strip(), True
            context = count(_nested(params, ("contextWindow", "context_window")))
            if context is not None and context != self._context_window:
                self._context_window, changed = context, True
            nested_usage = params.get("usage")
            for field, value in (acp_usage(nested_usage) if isinstance(nested_usage, Mapping) else {}).items():
                if value is not None and value > self._session_tokens.get(field, -1):
                    self._session_tokens[field], changed = value, True
            cost = params.get("cost")
            amount = cost.get("amount") if isinstance(cost, Mapping) else None
            if isinstance(amount, (int, float)) and not isinstance(amount, bool) and amount >= 0:
                if self._cost_last is not None and amount < self._cost_last:
                    self._cost_base += self._cost_last
                if amount != self._cost_last:
                    self._cost_last, changed = float(amount), True
        if changed:
            self._publish()


def _nested(value: Any, keys: tuple[str, ...]) -> Any:
    if isinstance(value, Mapping):
        for key in keys:
            if key in value:
                return value[key]
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    return next((found for found in (_nested(child, keys) for child in children) if found is not None), None)


class BuildMetrics:
    """The live metrics record of one build round (a HarnessMetricsSink).

    Plugins publish cumulative snapshots from the harness's event loop; counters only grow.
    ``publish`` never raises or waits: a write that fails, or meets another process holding the file
    (Windows readers), is skipped and caught up on the next update. Only a round's final status
    retries briefly, since no update follows it.
    """

    def __init__(self, path: Path, *, plugin_id: str, agent: str, model: str, started: float | None = None) -> None:
        self._path = Path(path)
        self._plugin_id, self._agent, self._model = plugin_id, agent, model
        self._started = time.monotonic() if started is None else started
        self._started_at = now()
        self._status = "preparing"
        self._session_id: str | None = None
        self._parameters: dict[str, str] = {}
        self._counters: dict[str, int | None] = {field: None for field in _COUNTERS}
        self._cost: float | None = None
        self._lock = threading.Lock()
        self._warned = False
        self.publish(HarnessMetricsUpdate())

    def snapshot(self) -> dict[str, Any]:
        counters = {("turns" if key == "rounds" else key): value for key, value in self._counters.items()}
        return {
            "status": self._status, "plugin_id": self._plugin_id, "agent": self._agent, "model": self._model or None,
            "session_id": self._session_id, "started_at": self._started_at,
            "elapsed_seconds": int(max(0.0, time.monotonic() - self._started)),
            **{field: counters[field] for field in TOKEN_FIELDS},
            "cost_usd": None if self._cost is None else round(self._cost, 4),
            "turns": counters["turns"], "tool_uses": counters["tool_uses"],
            "image_inspections": counters["image_inspections"],
            **({"model_parameters": dict(sorted(self._parameters.items()))} if self._parameters else {}),
        }

    def publish(self, update: HarnessMetricsUpdate) -> None:
        try:
            self._merge(update)
        except Exception:  # noqa: BLE001 - metrics never stop the harness
            if not self._warned:
                self._warned = True
                _LOG.warning("Could not record build metrics in %s", self._path, exc_info=True)

    def _merge(self, update: HarnessMetricsUpdate) -> None:
        with self._lock:
            if update.status is not None:
                self._status = str(update.status).strip().casefold()
            if update.model is not None:
                self._model = str(update.model).strip()
            if update.session_id:
                self._session_id = str(update.session_id).strip()
            for key, value in (update.model_parameters or {}).items():
                if str(key).strip() and str(value).strip():
                    self._parameters[str(key).strip()] = str(value).strip()
            for field in _COUNTERS:
                if getattr(update, field) is not None:
                    self._counters[field] = max(int(getattr(update, field)), self._counters[field] or 0)
            if update.cost_usd is not None:
                self._cost = max(float(update.cost_usd), self._cost or 0.0)
            self._write(attempts=5 if self._status in _FINAL else 1)

    def _write(self, attempts: int) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(json.dumps(self.snapshot(), indent=2) + "\n", encoding="utf-8", newline="\n")
            for attempt in range(attempts):
                try:
                    os.replace(temporary, self._path)
                    return
                except PermissionError:
                    if attempt + 1 < attempts:
                        time.sleep(0.05)
        finally:
            temporary.unlink(missing_ok=True)


def render_markdown(snapshot: Mapping[str, Any], rounds: list[Mapping[str, Any]] | None = None) -> str:
    """The build page's metrics table: the current round, and all finished rounds when there are several."""
    def cell(value: Any, money: bool = False) -> str:
        if value is None:
            return "—"
        return f"{value:,.2f}" if money else f"{value:,}" if isinstance(value, int) else str(value).replace("|", "\\|")

    elapsed = int(snapshot.get("elapsed_seconds") or 0)
    hours, rest = divmod(elapsed, 3600)
    row = [snapshot.get("status"), snapshot.get("plugin_id"), snapshot.get("agent"), snapshot.get("model"),
           *(snapshot.get(field) for field in TOKEN_FIELDS)]
    cells = [cell(value) for value in row] + [cell(snapshot.get("cost_usd"), money=True)] + [
        cell(snapshot.get(field)) for field in ("turns", "tool_uses", "image_inspections")] + [
        f"{hours:02d}:{rest // 60:02d}:{rest % 60:02d}"]
    text = ("# Live build metrics\n\n"
            "| Status | Harness | Agent | Model | Input tokens | Cached input | Cache write | Output tokens | "
            "Reasoning tokens | Total tokens | Cost (USD) | Turns | Tool use | Image inspections | Elapsed |\n"
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n"
            f"| {' | '.join(cells)} |\n")
    if rounds and len(rounds) > 1:
        totals = round_totals(rounds)
        text += (f"\nAll {len(rounds)} finished rounds: {cell(totals['input_tokens'])} input, "
                 f"{cell(totals['cached_input_tokens'])} cached, {cell(totals['output_tokens'])} output tokens; "
                 f"USD {cell(totals['cost_usd'], money=True)}; {cell(totals['tool_uses'])} tool uses.\n")
    return text + "\nUnavailable fields are shown as —.\n"


def read_rounds(path: Path) -> list[dict[str, Any]]:
    """Finished rounds in order, the latest entry of each round (a retried round replaces its earlier one)."""
    latest: dict[int, dict[str, Any]] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            entry = json.loads(line)
            latest[int(entry["round"])] = entry
        except (ValueError, KeyError, TypeError):
            continue
    return [latest[number] for number in sorted(latest)]


def round_totals(rounds: list[Mapping[str, Any]]) -> dict[str, Any]:
    return {"rounds": len(rounds), **sum_usage(rounds, ROUND_FIELDS)}


def append_rounds(agent_dir: Path, entries: list[Mapping[str, Any]], *, replace: bool = False) -> Path:
    path = Path(agent_dir) / ROUNDS_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w" if replace else "a", encoding="utf-8", newline="\n") as stream:
        stream.writelines(json.dumps(entry) + "\n" for entry in entries)
    return path


def finish_round(agent_dir: Path, *, build_round: int, agent: str, started_at: str, finished_at: str,
                 duration_seconds: float) -> dict[str, Any]:
    """Append the finished round's live record to the round history and return the entry.

    Codex's ACP adapter reports only each prompt's last model call, so a Codex round takes its tokens
    from the session's own rollout (the increase since the previous round), or records them as unknown.
    """
    agent_dir = Path(agent_dir)
    snapshot = read_json(agent_dir / LIVE_NAME)
    entry: dict[str, Any] = {
        "round": int(build_round), "status": snapshot.get("status"), "model": snapshot.get("model"),
        "started_at": started_at, "finished_at": finished_at, "duration_seconds": round(float(duration_seconds), 1),
        **{field: snapshot.get(field) for field in (*TOKEN_FIELDS, "cost_usd", "turns", "tool_uses",
                                                    "image_inspections")},
    }
    if agent == "codex":
        session = codex_session_usage(snapshot.get("session_id"))
        if session is None:
            entry.update({field: None for field in TOKEN_FIELDS}, tokens_source="unavailable")
        else:
            before = next((round_["session_usage"] for round_ in reversed(read_rounds(agent_dir / ROUNDS_NAME))
                           if round_["round"] < build_round and isinstance(round_.get("session_usage"), dict)), {})
            entry.update({field: max(0, session[field] - int(before.get(field) or 0))
                          for field in TOKEN_FIELDS if isinstance(session.get(field), int)},
                         session_usage=session, tokens_source="codex_session")
    append_rounds(agent_dir, [entry])
    return entry
