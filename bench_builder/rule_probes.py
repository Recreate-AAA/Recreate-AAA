"""Rule probes: scripted tests for documented rules the recording never exercises.

The independent review replays the recorded inputs and compares frames with the source video, so a rule
that comes from a wiki article and is never played in the recording ("reloading takes 1.6 s") is checked
by nothing. A rule probe tests one such requirement without a reference video: start the build at a
checkpoint, play a short scripted input sequence, and read the build's own ``window.__gameState`` back.

The contract lists them in ``rule_probes`` (see ``probe_pending`` for the schema). This module validates
them, writes each probe's inputs as a session the replay harness plays, records the state during the
replay, and judges the ``expect`` checks. A check whose state path the build never exposes is
inconclusive, never a pass. Results are reported beside the frame review and do not change its score.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "gamedevbench.rule-probes.v1"
STATE_LOG_SCHEMA = "gamedevbench.game-state-log.v1"
STATE_NAME = "state.json"
RESULTS_NAME = "rule_probes.json"
MAX_PROBE_SECONDS = 30.0
# Documented-only rows in these categories with these priorities need a probe (or say why they cannot have one).
PROBED_CATEGORIES = frozenset({"gameplay", "temporal", "lifecycle"})
PROBED_PRIORITIES = frozenset({"critical", "important"})
_COMPARE_OPS = ("eq", "ne", "lt", "le", "gt", "ge", "approx")
OPS = (*_COMPARE_OPS, "changes", "unchanged", "within_seconds")
# The input events the replay harness dispatches (GameGym's replay scheduler).
INPUT_EVENTS = frozenset({"key_press", "key_release", "mouse_move", "mouse_press", "mouse_release", "wheel",
                          "pointer_lock", "focus"})
VERDICTS = ("pass", "fail", "inconclusive")
# A state sample this close to a requested time stands for it (the recorder polls every 100 ms).
_NEAREST_SECONDS = 0.25
# Default ± for within_seconds: two polls.
_TIME_TOLERANCE = 0.2
# Startup, loading and capture finalisation around a probe's own seconds (as replay_compare allows).
REPLAY_OVERHEAD_SECONDS = 240
_MISSING = object()

# Installed into a probe's replay page before its own scripts (as the scene-probe recorder is). Every 100 ms
# it copies window.__gameState into window.__gbbStateLog as {t, performance_ms, state}, t in seconds since
# the first sample. Only plain JSON is kept: functions, symbols and cycles are dropped, and depth, width,
# string length and values per sample are capped. Until the replay starts only the newest sample is kept,
# so a long load cannot use up the log. A missing or throwing state never disturbs the game.
STATE_RECORDER_SCRIPT = r"""
(() => {
  if (window.__gbbStateLog) return;
  const log = [];
  let first = null, budget = 0;
  Object.defineProperty(window, "__gbbStateLog", {value: log});
  const clean = (value, depth, parents) => {
    if (--budget < 0) return undefined;
    if (value === null || typeof value === "boolean") return value;
    if (typeof value === "number") return Number.isFinite(value) ? value : null;
    if (typeof value === "string") return value.slice(0, 200);
    if (typeof value !== "object" || depth >= 6 || parents.has(value)) return undefined;
    parents.add(value);
    let out;
    if (Array.isArray(value) || (ArrayBuffer.isView(value) && typeof value.length === "number")) {
      out = [];
      for (let index = 0; index < Math.min(value.length, 64); index++) {
        const item = clean(value[index], depth + 1, parents);
        out.push(item === undefined ? null : item);
      }
    } else {
      out = {};
      for (const key of Object.keys(value).slice(0, 200)) {
        let item;
        try { item = clean(value[key], depth + 1, parents); } catch (error) { continue; }
        if (item !== undefined) out[key] = item;
      }
    }
    parents.delete(value);
    return out;
  };
  const poll = () => {
    const now = performance.now();
    try {
      const state = window.__gameState;
      if (!state || typeof state !== "object") return;
      if (first === null) first = now;
      budget = 2000;
      const sample = {t: (now - first) / 1000, performance_ms: now, state: clean(state, 0, new Set())};
      if (!window.__gamegymReplayState && log.length && "state" in log[log.length - 1]) log[log.length - 1] = sample;
      else if (log.length < 900) log.push(sample);
    } catch (error) {
      if (log.length < 900) log.push({performance_ms: now, error: String(error).slice(0, 200)});
    }
  };
  setInterval(poll, 100);
})();
"""


# Contract ---------------------------------------------------------------------------------

def documented_only(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Requirements a wiki article supports and no video evidence shows."""
    return [row for row in contract.get("observable_requirements") or []
            if isinstance(row, dict) and not row.get("evidence_refs")
            and (row.get("evidence_status") == "documented" or row.get("source_kind") == "wiki")]


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _input_pending(event: Any) -> str | None:
    """What is wrong with one scripted input, or None."""
    if not isinstance(event, dict) or not _number(event.get("t")) or event.get("event") not in INPUT_EVENTS:
        return f"needs a numeric t and an event from {', '.join(sorted(INPUT_EVENTS))}"
    kind = event["event"]
    if kind in ("key_press", "key_release") and not any(
            isinstance(event.get(k), str) and event[k] for k in ("key", "code")):
        return f"{kind} needs key or code, as in a recorded input.jsonl"
    if kind == "mouse_move" and not any(_number(event.get(k)) for k in ("dx", "dy", "canvas_x", "canvas_y",
                                                                         "normalized_x", "normalized_y")):
        return "mouse_move needs dx/dy or canvas_x/canvas_y"
    return None


def _expect_pending(expect: Any, duration: float) -> str | None:
    """What is wrong with one expectation, or None."""
    if not isinstance(expect, dict) or expect.get("kind") != "state":
        return 'kind is "state"'
    if not isinstance(expect.get("path"), str) or not expect["path"].strip():
        return "needs the dotted window.__gameState path it reads"
    op = expect.get("op")
    if op not in OPS:
        return f"op is one of {', '.join(OPS)}"
    if op in _COMPARE_OPS and "value" not in expect:
        return f"{op} needs a value"
    if op in ("lt", "le", "gt", "ge", "approx", "within_seconds") and not _number(expect.get("value")):
        return f"{op} needs a numeric value" + (" (seconds)" if op == "within_seconds" else "")
    if op == "approx" and "tolerance" not in expect:
        return "approx needs a tolerance"
    if "tolerance" in expect and (not _number(expect["tolerance"]) or expect["tolerance"] < 0):
        return "tolerance is a non-negative number"
    for key in ("at", "from"):
        if key in expect and (not _number(expect[key]) or not 0 <= expect[key] <= duration):
            return f"{key} is a time in seconds inside the probe"
    if _number(expect.get("at")) and _number(expect.get("from")) and expect["at"] < expect["from"]:
        return "at is not before from"
    return None


def _probe_pending(label: str, probe: Any, requirement_ids: set[str], checkpoint_ids: set[str]) -> list[str]:
    if not isinstance(probe, dict):
        return [f"{label}: an object"]
    pending = []
    if probe.get("requirement_id") not in requirement_ids:
        pending.append(f"{label}: requirement_id {probe.get('requirement_id')!r} is not in observable_requirements")
    if probe.get("checkpoint") is not None and probe["checkpoint"] not in checkpoint_ids:
        pending.append(f"{label}: checkpoint {probe['checkpoint']!r} is not in reference_checkpoints "
                       "(null starts at the beginning)")
    duration = probe.get("duration_seconds")
    if not _number(duration) or not 0 < duration <= MAX_PROBE_SECONDS:
        pending.append(f"{label}: duration_seconds is above 0 and at most {MAX_PROBE_SECONDS:g}")
        duration = MAX_PROBE_SECONDS
    inputs = probe.get("inputs")
    if not isinstance(inputs, list):
        pending.append(f"{label}: inputs is a list of events ([] for a probe that only waits)")
        inputs = []
    for index, event in enumerate(inputs):
        problem = _input_pending(event)
        if problem:
            pending.append(f"{label}: inputs[{index}] {problem}")
    times = [event["t"] for event in inputs if isinstance(event, dict) and _number(event.get("t"))]
    if times != sorted(times) or any(not 0 <= t <= duration for t in times):
        pending.append(f"{label}: inputs are sorted by t, each inside 0..duration_seconds")
    expects = probe.get("expect") or []
    if not isinstance(expects, list):
        pending.append(f"{label}: expect is a list")
        expects = []
    for index, expect in enumerate(expects):
        problem = _expect_pending(expect, duration)
        if problem:
            pending.append(f"{label}: expect[{index}] {problem}")
    observe = probe.get("observe")
    if observe is not None and not isinstance(observe, str):
        pending.append(f"{label}: observe is one sentence a reviewer can check on the captured frames")
    if not expects and not str(observe or "").strip():
        pending.append(f"{label}: needs at least one expect, or an observe sentence for reviewers")
    refs = probe.get("source_refs")
    if refs is not None and (not isinstance(refs, list) or any(
            not isinstance(ref, dict) or not str(ref.get("quote") or "").strip() for ref in refs)):
        pending.append(f"{label}: source_refs repeat the requirement's wiki citation ({{source_id, quote, claim}})")
    return pending


def probe_pending(contract: Mapping[str, Any], checkpoint_ids: set[str]) -> list[str]:
    """Rule-probe checks: every critical or important documented-only gameplay, temporal or lifecycle
    requirement has a probe or an ``unprobeable`` reason, and every ``rule_probes`` entry is well formed
    (existing requirement and checkpoint, inputs sorted inside a duration of at most 30 s, an ``expect``
    or an ``observe``)."""
    probes = contract.get("rule_probes")
    if probes is None:
        probes = []
    if not isinstance(probes, list):
        return ["rule_probes: a list of probes"]
    requirement_ids = {row.get("id") for row in contract.get("observable_requirements") or [] if isinstance(row, dict)}
    pending: list[str] = []
    seen: set[str] = set()
    for index, probe in enumerate(probes):
        key = probe.get("id") if isinstance(probe, dict) else None
        label = f"rule_probes.{key}" if isinstance(key, str) and key.strip() else f"rule_probes[{index}]"
        if isinstance(probe, dict) and (not isinstance(key, str) or not key.strip() or key in seen):
            pending.append(f"{label}: needs a unique id")
        seen.add(key if isinstance(key, str) else "")
        pending.extend(_probe_pending(label, probe, requirement_ids, checkpoint_ids))
    probed = {probe.get("requirement_id") for probe in probes if isinstance(probe, dict)}
    for row in documented_only(contract):
        if (row.get("priority") in PROBED_PRIORITIES and row.get("category") in PROBED_CATEGORIES
                and row.get("id") not in probed and not str(row.get("unprobeable") or "").strip()):
            pending.append(f"{row.get('id')}: documented only (no video evidence), so the replay never checks it; "
                           'add a rule_probes entry for it, or "unprobeable": "<reason>" on the requirement')
    return pending


# Inputs -----------------------------------------------------------------------------------

# key -> (code, keycode) for keys that are not a single letter or digit, as recordings store them.
_NAMED_KEYS = {
    " ": ("Space", 32), "Enter": ("Enter", 13), "Escape": ("Escape", 27), "Tab": ("Tab", 9),
    "Backspace": ("Backspace", 8), "Shift": ("ShiftLeft", 16), "Control": ("ControlLeft", 17),
    "Alt": ("AltLeft", 18), "ArrowLeft": ("ArrowLeft", 37), "ArrowUp": ("ArrowUp", 38),
    "ArrowRight": ("ArrowRight", 39), "ArrowDown": ("ArrowDown", 40),
}
_CODE_KEYS = {code: key for key, (code, _) in _NAMED_KEYS.items()}
_CHARACTER_CODE = re.compile(r"(?:Key([A-Z])|Digit(\d))$")


def _key_fields(event: Mapping[str, Any]) -> dict[str, Any]:
    """The key fields a recorded key event carries, completed from whichever of key/code the probe gives."""
    key, code = event.get("key"), event.get("code")
    if not key:
        match = _CHARACTER_CODE.match(str(code))
        key = (match.group(1).lower() if match.group(1) else match.group(2)) if match else _CODE_KEYS.get(code, code)
    if not code:
        if len(key) == 1 and key.isascii() and key.isalnum():
            code = ("Digit" if key.isdigit() else "Key") + key.upper()
        else:
            code = _NAMED_KEYS.get(key, (key, 0))[0]
    single = len(key) == 1
    keycode = ord(key.upper()) if single and key.isascii() and key.isalnum() else _NAMED_KEYS.get(key, (code, 0))[1]
    return {"key": key, "code": code, "keycode": keycode, "unicode": ord(key) if single else 0,
            "repeat": False, "shift": False, "alt": False, "ctrl": False, "meta": False}


def write_probe_inputs(probe: Mapping[str, Any], path: Path) -> Path:
    """Write the probe's inputs to ``path`` as a recording-format ``input.jsonl`` (``time_ns``, ``seq``,
    the recorded key fields), with the ``session_metadata.json`` beside it that makes the folder a session
    the replay harness plays for ``duration_seconds``."""
    events = []
    for sequence, event in enumerate(sorted(probe.get("inputs") or [], key=lambda item: float(item["t"]))):
        fields = {key: value for key, value in event.items() if key not in ("t", "event")}
        if event["event"] in ("key_press", "key_release"):
            fields = {**_key_fields(event), **fields}
        events.append({"time_ns": round(float(event["t"]) * 1_000_000_000), "seq": sequence,
                       "event": event["event"], **fields})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    metadata = {
        "schema": "gamegym.browser.session.v1", "status": "complete",
        "source": {"kind": "rule-probe", "probe": probe.get("id"), "requirement_id": probe.get("requirement_id")},
        "viewport": {"width": 1280, "height": 720},
        "timing": {"duration_seconds": float(probe["duration_seconds"])},
    }
    (path.parent / "session_metadata.json").write_text(json.dumps(metadata, indent=1) + "\n", encoding="utf-8")
    return path


# State log --------------------------------------------------------------------------------

def write_state_log(page: Any, path: Path) -> None:
    """Save the game states a replay page recorded, in seconds since the replay started (never raises).

    Without a started replay the times stay relative to the first sample and ``replay_started`` is false."""
    try:
        data = page.evaluate("""() => ({
          start: window.__gamegymReplayState ? window.__gamegymReplayState.start : null,
          samples: (window.__gbbStateLog || []).slice()})""")
        start = data.get("start")
        samples = [{"t": round(float(item["t"]) if start is None
                               else (float(item["performance_ms"]) - float(start)) / 1000, 3),
                    "state": item["state"]}
                   for item in data.get("samples") or [] if isinstance(item.get("state"), dict)]
        payload = {"schema": STATE_LOG_SCHEMA, "replay_started": start is not None, "samples": samples,
                   "errors": sum("error" in item for item in data.get("samples") or [])}
    except Exception as exc:  # state collection must never fail the replay itself
        payload = {"schema": STATE_LOG_SCHEMA, "replay_started": False, "samples": [], "error": str(exc)[:500]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def load_state_log(path: Path | None) -> list[dict[str, Any]] | None:
    """State samples ``[{t, state}]`` on the probe's clock; None without a log or when the replay never
    started (its times would not line up with the inputs)."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not payload.get("replay_started"):
        return None
    return [item for item in payload.get("samples") or [] if isinstance(item, dict)]


# Evaluation -------------------------------------------------------------------------------

def _lookup(state: Any, path: str) -> Any:
    """The value at a dotted path (list items by index), or ``_MISSING``."""
    for part in path.split("."):
        if isinstance(state, Mapping) and part in state:
            state = state[part]
        elif isinstance(state, list) and part.isdigit() and int(part) < len(state):
            state = state[int(part)]
        else:
            return _MISSING
    return state


def _differs(a: Any, b: Any, tolerance: float) -> bool:
    if _number(a) and _number(b):
        return abs(a - b) > tolerance + 1e-9
    return a != b


def _show(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)[:80]


def _check(expect: Mapping[str, Any], samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One expectation against the state samples: ``ok`` is True, False, or None when it cannot be judged."""
    path, op = str(expect.get("path") or ""), expect.get("op")

    def result(ok: bool | None, observed: Any, detail: str) -> dict[str, Any]:
        return {**expect, "observed": observed, "ok": ok, "detail": detail}

    series = [(float(sample["t"]), value) for sample in samples
              if (value := _lookup(sample.get("state"), path)) is not _MISSING]
    if not series:
        return result(None, None, f"window.__gameState never had `{path}`, so the build does not expose it")
    tolerance = expect.get("tolerance")
    start = expect.get("from")
    end = expect.get("at")

    if op in _COMPARE_OPS:
        at, observed = series[-1] if end is None else min(series, key=lambda item: abs(item[0] - end))
        if end is not None and abs(at - end) > _NEAREST_SECONDS:
            return result(None, None, f"no sample of `{path}` near t={end:g} (nearest at t={at:g})")
        wanted = expect.get("value")
        when = f"at t={at:g}"
        if op in ("eq", "ne"):
            ok = (observed == wanted) is (op == "eq")
            words = "to be" if op == "eq" else "not to be"
            return result(ok, observed, f"expected {path} {words} {_show(wanted)} {when}; it was {_show(observed)}")
        if not _number(observed) or not _number(wanted):
            return result(None, observed, f"`{path}` was {_show(observed)} {when}, not a number to compare")
        if op == "approx":
            ok = abs(observed - wanted) <= (tolerance or 0) + 1e-9
            return result(ok, observed, f"expected {path} to be {wanted:g} ± {tolerance or 0:g} {when}; "
                                        f"it was {observed:g}")
        ok = {"lt": observed < wanted, "le": observed <= wanted, "gt": observed > wanted, "ge": observed >= wanted}[op]
        sign = {"lt": "<", "le": "≤", "gt": ">", "ge": "≥"}[op]
        return result(ok, observed, f"expected {path} {sign} {wanted:g} {when}; it was {observed:g}")

    # The remaining checks watch the path between ``from`` and ``at`` (default: all of the probe), starting
    # from its value as of ``from``: the last sample at or before it, so an input at ``from`` is not yet in it.
    begin = series[0][0] if start is None else float(start)
    finish = series[-1][0] if end is None else float(end)
    before = [item for item in series if item[0] <= begin + 1e-9]
    window = before[-1:] + [item for item in series if begin + 1e-9 < item[0] <= finish + _NEAREST_SECONDS / 5]
    span = f"between t={begin:g} and t={finish:g}"
    if len(window) < 2:
        return result(None, None, f"fewer than two samples of `{path}` {span}")
    first = window[0][1]
    if op in ("changes", "unchanged"):
        change = next(((t, value) for t, value in window[1:] if _differs(value, first, tolerance or 0)), None)
        if op == "changes":
            return result(change is not None, change[1] if change else first,
                          f"expected {path} to change {span}; "
                          + (f"it went from {_show(first)} to {_show(change[1])} at t={change[0]:g}" if change
                             else f"it stayed {_show(first)}"))
        return result(change is None, change[1] if change else first,
                      f"expected {path} to stay {_show(first)} {span}; "
                      + (f"it became {_show(change[1])} at t={change[0]:g}" if change else "it did"))

    # within_seconds: the path becomes ``to`` (or, without ``to``, first changes) value ± tolerance seconds
    # after ``from``. Becoming means arriving: a path that already equals ``to`` must leave it first.
    seconds, slack = float(expect["value"]), _TIME_TOLERANCE if tolerance is None else float(tolerance)
    if "to" in expect:
        target = expect["to"]
        goal = f"to become {_show(target)}"
        left = next((index for index, (_, value) in enumerate(window) if value != target), None)
        if left is None:
            return result(False, None, f"expected {path} {goal} within {seconds:g} ± {slack:g} s of t={begin:g}; "
                                       f"it never left {_show(target)}")
        hit = next((t for t, value in window[left + 1:] if value == target), None)
    else:
        goal = "to change"
        hit = next((t for t, value in window[1:] if value != first), None)
    expected = f"expected {path} {goal} within {seconds:g} ± {slack:g} s of t={begin:g}"
    if hit is None:
        return result(False, None, f"{expected}; it had not by t={window[-1][0]:g} (stayed {_show(window[-1][1])})")
    elapsed = round(hit - begin, 3)
    return result(abs(elapsed - seconds) <= slack + 1e-9, elapsed, f"{expected}; it did after {elapsed:g} s")


def _quote(refs: Any) -> str:
    quote = next((str(ref["quote"]) for ref in refs or [] if isinstance(ref, dict) and ref.get("quote")), "")
    quote = " ".join(quote.split())
    return quote if len(quote) <= 160 else quote[:157] + "..."


def evaluate_probe(probe: Mapping[str, Any], state_log: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """Judge one probe's ``expect`` checks against ``[{"t": seconds, "state": {...}}]`` sampled from
    ``window.__gameState`` while its inputs played.

    ``fail`` when a check is contradicted; ``inconclusive`` when a check cannot be judged (the build never
    exposes its path, or no sample is near its time) or the probe has only an ``observe`` sentence;
    ``pass`` only when every check holds."""
    samples = sorted((sample for sample in state_log or []
                      if isinstance(sample, Mapping) and _number(sample.get("t"))), key=lambda sample: sample["t"])
    checks = [_check(expect, samples) for expect in probe.get("expect") or []]
    observe = str(probe.get("observe") or "").strip()
    failed = [check["detail"] for check in checks if check["ok"] is False]
    unknown = [check["detail"] for check in checks if check["ok"] is None]
    if failed:
        verdict, reason = "fail", "; ".join(failed)
    elif not samples and checks:
        verdict, reason = "inconclusive", "the replay recorded no window.__gameState, so no check could be read"
    elif unknown:
        verdict, reason = "inconclusive", "; ".join(unknown)
    elif not checks:
        verdict, reason = "inconclusive", ("state cannot show this rule; a reviewer checks the captured frames: "
                                           + observe if observe else "the probe has no expect checks")
    else:
        verdict, reason = "pass", "; ".join(check["detail"] for check in checks)
    quote = _quote(probe.get("source_refs"))
    return {"id": probe.get("id"), "requirement_id": probe.get("requirement_id"), "verdict": verdict,
            "checks": checks, "reason": reason, **({"observe": observe} if observe else {}),
            **({"quote": quote} if quote else {})}


# Reporting --------------------------------------------------------------------------------

def _probe_line(result: Mapping[str, Any]) -> str:
    quote = f' (wiki: "{result["quote"]}")' if result.get("quote") else ""
    return (f"`{result.get('requirement_id')}` {str(result.get('verdict')).upper()} [{result.get('id')}]: "
            f"{result.get('reason')}{quote}")


def _counts(results: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {verdict: sum(result.get("verdict") == verdict for result in results) for verdict in VERDICTS}


def merge_probe_results(requirements_review: Mapping[str, Any], results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A copy of a frame-comparison review with a separate ``rule_probes`` block: counts, one entry and one
    line per probe (beside the frame review's verdict for the same requirement), and each probed
    requirement's worst probe verdict. Scores, counts and ``confirmed`` are left as they are."""
    reviewed = requirements_review.get("requirements") or {}
    by_requirement: dict[str, str] = {}
    for result in results:
        key = str(result.get("requirement_id"))
        by_requirement[key] = min(by_requirement.get(key, "pass"), str(result.get("verdict")),
                                  key=("fail", "inconclusive", "pass").index)
    probes = [{**{key: result[key] for key in ("id", "requirement_id", "verdict", "reason", "observe", "quote")
                  if key in result},
               "review_verdict": (reviewed.get(result.get("requirement_id")) or {}).get("verdict")}
              for result in results]
    return {**requirements_review, "rule_probes": {
        "schema": SCHEMA, "counts": _counts(results), "total": len(results), "requirements": by_requirement,
        "probes": probes, "lines": [_probe_line(result) for result in results]}}


def probe_feedback(results: Sequence[Mapping[str, Any]], limit: int = 10) -> list[str]:
    """Markdown lines for the builder: probe counts, then failed and inconclusive probes (failed first)."""
    if not results:
        return []
    counts = _counts(results)
    lines = ["", "### Rule probes (documented rules the recording never plays)", "",
             f"Scripted probes passed: {counts['pass']}; failed: {counts['fail']}; inconclusive: "
             f"{counts['inconclusive']}. Each starts your build at a checkpoint, plays scripted inputs and reads "
             "`window.__gameState`; a path the state never has is inconclusive, not a pass."]
    open_results = sorted((result for result in results if result.get("verdict") != "pass"),
                          key=lambda result: result.get("verdict") != "fail")
    lines += [f"- {_probe_line(result)}" for result in open_results[:limit]]
    if len(open_results) > limit:
        lines.append(f"- ... and {len(open_results) - limit} more not passing")
    return lines


# Runner -----------------------------------------------------------------------------------

def _safe_name(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value))[:60] or "probe"


def probe_job(probe: Mapping[str, Any], candidate_dir: Path, out: Path, scratch: Path) -> dict[str, Any]:
    """The replay job for one probe: ``replay_compare_tools`` job keys, plus ``state`` for the state log."""
    return {
        "project": str(candidate_dir),
        "checkpoint": None if probe.get("checkpoint") is None else {"id": probe["checkpoint"]},
        "trajectory": str(out / "session"), "video": str(out / "recording.webm"),
        "screenshot": str(out / "candidate-last.png"), "trace": str(scratch / "trace.zip"),
        "diagnostics": str(out / "replay.diagnostics.json"), "state": str(out / STATE_NAME),
        "wait_until_loaded": True,
    }


def _default_replay(job: dict, limit: float) -> None:
    """The evaluator's headless replay in its isolated worker, inside the machine-wide replay slot."""
    from bench_builder.heavy_jobs import heavy_job
    from bench_builder.replay_compare_tools import run_replay_job

    with heavy_job(f"rule_probe {Path(job['project']).name}"):
        run_replay_job(job, limit)


def run_probes(contract: Mapping[str, Any], candidate_dir: Path, out_dir: Path, *,
               replay: Callable[[dict, float], None] | None = None) -> list[dict[str, Any]]:
    """Run every ``rule_probes`` entry against the build in ``candidate_dir`` and return the evaluated results.

    Each probe gets ``out_dir/<probe id>/``: its inputs as a session, then ``replay(job, limit_seconds)``
    (default: the headless replay ``replay_compare`` uses) plays them from the probe's checkpoint with the
    state recorder installed and leaves the state log at ``job["state"]``. A malformed probe, a failed
    replay or a missing state log is an inconclusive result, never a pass. Results are also written to
    ``out_dir/rule_probes.json``."""
    replay = replay or _default_replay
    rows = {row.get("id"): row for row in contract.get("observable_requirements") or [] if isinstance(row, dict)}
    checkpoints = {item.get("id") for item in contract.get("reference_checkpoints") or [] if isinstance(item, dict)}
    results = []
    for index, probe in enumerate(contract.get("rule_probes") or []):
        name = probe.get("id") if isinstance(probe, dict) and probe.get("id") else f"probe-{index}"
        problems = _probe_pending(str(name), probe, set(rows), checkpoints)
        if problems:
            results.append({"id": name, "requirement_id": probe.get("requirement_id") if isinstance(probe, dict)
                            else None, "verdict": "inconclusive", "checks": [],
                            "reason": f"the probe is malformed ({problems[0]})"})
            continue
        # A probe that omits the citation reports its requirement's.
        probe = {**probe, "source_refs": probe.get("source_refs") or rows[probe["requirement_id"]].get("source_refs")}
        out = out_dir / _safe_name(name)
        write_probe_inputs(probe, out / "session" / "input.jsonl")
        error = None
        with tempfile.TemporaryDirectory(prefix="gbb-rule-probe-") as scratch:
            try:
                replay(probe_job(probe, candidate_dir, out, Path(scratch)),
                       float(probe["duration_seconds"]) + REPLAY_OVERHEAD_SECONDS)
            except subprocess.TimeoutExpired:
                error = "the replay did not finish and was stopped"
            except subprocess.CalledProcessError as exc:
                error = "the replay failed: " + ((exc.stderr or "").strip().splitlines()[-1:]
                                                 or [f"exit {exc.returncode}"])[0][:300]
            except Exception as exc:  # noqa: BLE001 - one broken probe must not stop the others
                error = f"the replay failed: {type(exc).__name__}: {str(exc)[:300]}"
        log = None if error else load_state_log(out / STATE_NAME)
        if error is None and log is None:
            error = "the replay wrote no state log (the state recorder is not installed, or the replay never started)"
        result = evaluate_probe(probe, log)
        if error:
            result.update(verdict="inconclusive", reason=error)
        result["artifacts"] = {key: str(path) for key, path in (("video", out / "recording.webm"),
                                                                ("state_log", out / STATE_NAME)) if path.is_file()}
        results.append(result)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / RESULTS_NAME).write_text(json.dumps(
        {"schema": SCHEMA, "counts": _counts(results), "results": results}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return results
