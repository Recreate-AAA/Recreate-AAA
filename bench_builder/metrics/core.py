"""Token fields, parsers for each agent's own usage reports, and small file helpers.

Every usage record uses the same fields. ``input_tokens`` is uncached input, ``cached_input_tokens``
are cache reads and ``cache_write_tokens`` cache writes, whatever convention the agent reports in.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

_LOG = logging.getLogger(__name__)


def safely(function: Callable[..., Any], *args: Any, default: Any = None, **kwargs: Any) -> Any:
    """Run one metrics step. Metrics never stop or fail a build or an evaluation: errors are logged."""
    try:
        return function(*args, **kwargs)
    except Exception:  # noqa: BLE001 - any metrics failure is only logged
        _LOG.warning("Metrics step %s failed", getattr(function, "__name__", function), exc_info=True)
        return default


TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens",
                "reasoning_tokens", "total_tokens")
USAGE_FIELDS = (*TOKEN_FIELDS, "cost_usd")

# ACP session/prompt results (Claude and Codex ACP adapters) report uncached input already.
_ACP_KEYS = {
    "input_tokens": ("inputTokens", "input_tokens"),
    "cached_input_tokens": ("cachedReadTokens", "cachedInputTokens", "cached_input_tokens"),
    "cache_write_tokens": ("cachedWriteTokens", "cacheWriteTokens", "cache_write_input_tokens"),
    "output_tokens": ("outputTokens", "output_tokens"),
    "reasoning_tokens": ("thoughtTokens", "reasoningTokens", "reasoning_output_tokens"),
    "total_tokens": ("totalTokens", "total_tokens"),
}


def count(value: Any) -> int | None:
    """A non-negative integer count, or None."""
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def sum_usage(rows: Iterable[Mapping[str, Any]], fields: Iterable[str] = USAGE_FIELDS) -> dict[str, Any]:
    """Field-wise sums; a field that no row reports stays None."""
    rows = list(rows)
    totals: dict[str, Any] = {}
    for field in fields:
        values = [row[field] for row in rows if _number(row.get(field))]
        total = sum(values) if values else None
        totals[field] = round(total, 4) if isinstance(total, float) else total
    return totals


def _with_total(usage: dict[str, Any]) -> dict[str, Any]:
    if usage.get("total_tokens") is None:
        parts = [usage[field] for field in TOKEN_FIELDS[:4] if usage.get(field) is not None]
        usage["total_tokens"] = sum(parts) if parts else None
    return usage


def acp_usage(usage: Mapping[str, Any]) -> dict[str, Any]:
    """The usage of one ACP session/prompt result."""
    return {field: next((count(usage[key]) for key in keys if key in usage), None) for field, keys in _ACP_KEYS.items()}


def codex_usage(usage: Mapping[str, Any]) -> dict[str, Any]:
    """Codex's own counts (``turn.completed`` usage, rollout ``total_token_usage``), whose input includes cache reads."""
    total_input, cached = count(usage.get("input_tokens")), count(usage.get("cached_input_tokens"))
    return {
        "input_tokens": None if total_input is None else max(0, total_input - (cached or 0)),
        "cached_input_tokens": cached, "cache_write_tokens": count(usage.get("cache_write_input_tokens")),
        "output_tokens": count(usage.get("output_tokens")),
        "reasoning_tokens": count(usage.get("reasoning_output_tokens")), "total_tokens": count(usage.get("total_tokens")),
    }


def claude_usage(result: Mapping[str, Any]) -> dict[str, Any]:
    """One Claude Code stream-json ``result`` event: every model's tokens, cost, model time and turns."""
    per_model = result.get("modelUsage")
    rows = list(per_model.values()) if isinstance(per_model, Mapping) and per_model else [result.get("usage") or {}]
    usage = sum_usage(({
        "input_tokens": count(row.get("inputTokens", row.get("input_tokens"))),
        "cached_input_tokens": count(row.get("cacheReadInputTokens", row.get("cache_read_input_tokens"))),
        "cache_write_tokens": count(row.get("cacheCreationInputTokens", row.get("cache_creation_input_tokens"))),
        "output_tokens": count(row.get("outputTokens", row.get("output_tokens"))),
        "reasoning_tokens": count(row.get("thinkingTokens")),
    } for row in rows if isinstance(row, Mapping)), TOKEN_FIELDS)
    return {**_with_total(usage), "cost_usd": float(result.get("total_cost_usd") or 0),
            "model_seconds": float(result.get("duration_ms") or 0) / 1000, "turns": count(result.get("num_turns")) or 0}


def _events(path: Path, marker: str) -> list[dict[str, Any]]:
    """The JSON events of a log whose line contains ``marker`` (other lines are not parsed)."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        if marker not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def event_log_usage(directory: Path) -> dict[str, Any] | None:
    """A judge's usage from the event log it left: Claude Code (with cost) or Codex (no price)."""
    results = [event for event in _events(directory / "claude-events.jsonl", '"result"') if event.get("type") == "result"]
    if results:
        rows = [claude_usage(event) for event in results]
        usage = sum_usage(rows, (*USAGE_FIELDS, "model_seconds", "turns"))
        usage["model_seconds"] = round(usage["model_seconds"] or 0, 1)
        return {"backend": "claude_code", **usage}
    turns = [event for event in _events(directory / "codex-events.jsonl", "turn.completed")
             if event.get("type") == "turn.completed"]
    if turns:
        usage = sum_usage((codex_usage(event.get("usage") or {}) for event in turns), TOKEN_FIELDS)
        return {"backend": "codex", **usage, "cost_usd": None, "model_seconds": None, "turns": len(turns)}
    return None


def _rollout_text(path: Path) -> str | None:
    """A Codex rollout's text; Codex compresses older ones to ``.jsonl.zst``."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if path.suffix == ".zst":
        try:
            from compression import zstd  # Python 3.14+
        except ImportError:
            return None
        try:
            data = zstd.decompress(data)
        except zstd.ZstdError:
            return None
    return data.decode("utf-8", errors="replace")


def codex_rollout_usage(path: Path) -> dict[str, Any] | None:
    """The last cumulative ``token_count`` of one Codex rollout file."""
    text = _rollout_text(path)
    for line in reversed(text.splitlines() if text else []):
        if '"token_count"' not in line:
            continue
        try:
            usage = json.loads(line)["payload"]["info"]["total_token_usage"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(usage, Mapping) and count(usage.get("input_tokens")) is not None:
            return codex_usage(usage)
    return None


def codex_session_usage(session_id: str | None) -> dict[str, Any] | None:
    """Cumulative usage of a Codex session, from its rollout under ``$CODEX_HOME/sessions``.

    Codex's ACP adapter reports only the last model call in a prompt result, so a long goal turn
    would otherwise look like a single call.
    """
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    if not session_id or not root.is_dir():
        return None
    for path in sorted(root.rglob(f"rollout-*{session_id}*.jsonl*"), reverse=True):
        usage = codex_rollout_usage(path)
        if usage is not None:
            return usage
    return None


def seconds_between(start: Any, end: Any) -> float | None:
    try:
        first, last = datetime.fromisoformat(str(start)), datetime.fromisoformat(str(end))
    except (TypeError, ValueError):
        return None
    first = first if first.tzinfo else first.replace(tzinfo=timezone.utc)
    last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
    return round((last - first).total_seconds(), 1)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_json(path: Path, value: Any) -> None:
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(temporary, path)
