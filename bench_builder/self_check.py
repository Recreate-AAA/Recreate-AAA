"""The builder's checks that must pass on the build as it stands: rule probes and controls.

A builder reports its own passes from screenshots and declares its goal complete. Two checks here are measured
instead of reported, and every completion claim meets them first, before any independent review. A requirement that carries a scored rule probe (one with a
state ``expect``) passes only once ``rule_probes`` has passed every such probe on this exact build. A first- or
third-person game is complete only once ``controls_check``, started from load as the delivery check starts it,
finds that it answers keys or mouse. Every change to the game is a new build version, so both run again after
it: the progress ledger takes a probed requirement's status from its probes, with no report needed
(``builder_progress``), and ``recreate status`` does not count the build complete, and lists the findings,
until both hold (``recreate/building.py``).

The tools record their latest result per build version under ``verification/`` in the candidate.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

PROBES = "verification/rule-probes/latest.json"
CONTROLS = "verification/controls-check/latest.json"
# The controls probe's checks that show a person can steer the game (as the delivery check counts them).
RESPONDS = ("mouse_look", "move_forward", "move_left", "move_right", "move_back", "gamepad_move", "gamepad_look")
_LISTED = 12


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def scored_probes(contract: Mapping[str, Any]) -> dict[str, list[str]]:
    """Requirement id -> ids of its rule probes that have a state ``expect`` (the scored ones)."""
    found: dict[str, list[str]] = {}
    for index, probe in enumerate(contract.get("rule_probes") or []):
        if isinstance(probe, dict) and probe.get("expect") and probe.get("requirement_id"):
            found.setdefault(str(probe["requirement_id"]), []).append(str(probe.get("id") or f"probe-{index}"))
    return found


def record_probes(candidate: Path, version: str | None, results: Sequence[Mapping[str, Any]], output: str) -> None:
    """Keep each probe's newest verdict with the build version it ran on."""
    path = Path(candidate) / PROBES
    ledger = _read(path)
    at = time.strftime("%Y-%m-%dT%H:%M:%S")
    for result in results:
        ledger[str(result.get("id"))] = {"build_version": version, "verdict": result.get("verdict"),
                                         "reason": str(result.get("reason") or "")[:400], "at": at, "output": output}
    _write(path, ledger)


def probe_results(candidate: Path) -> dict[str, Any]:
    return _read(Path(candidate) / PROBES)


def probe_gate(contract: Mapping[str, Any], candidate: Path, version: str | None) -> dict[str, str]:
    """Requirement id -> why its probed pass cannot count on this build; requirements whose scored probes all
    passed on ``version`` are left out."""
    results = probe_results(candidate)
    blocked: dict[str, str] = {}
    for requirement, probes in scored_probes(contract).items():
        reasons = []
        for probe in probes:
            entry = results.get(probe) or {}
            if not version or entry.get("build_version") != version:
                reasons.append(f"{probe} not run on this build")
            elif entry.get("verdict") != "pass":
                reasons.append(f"{probe} {entry.get('verdict')}: {str(entry.get('reason') or '')[:160]}")
        if reasons:
            blocked[requirement] = "; ".join(reasons)
    return blocked


def record_controls(candidate: Path, version: str | None, checkpoint: str, probe: Mapping[str, Any],
                    output: str) -> dict[str, Any]:
    """Keep the newest controls check from load (no checkpoint) with its build version; return its verdict."""
    verdicts = {str(check.get("id")): check.get("verdict") for check in probe.get("checks") or [] if isinstance(check, dict)}
    responds = [key for key in RESPONDS if verdicts.get(key) == "pass"]
    entry = {"build_version": version, "checkpoint": checkpoint or None, "playable": bool(responds),
             "responds": responds, "failing": sorted(key for key, value in verdicts.items() if value == "fail"),
             "status": probe.get("status"), "reason": str(probe.get("reason") or "")[:400],
             "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "output": output}
    if not checkpoint:   # only a check from load stands for what a player meets
        _write(Path(candidate) / CONTROLS, entry)
    return entry


def controls_gate(contract: Mapping[str, Any], candidate: Path, version: str | None) -> str | None:
    """Why the controls do not count on this build yet; None when they do or the camera is not probed."""
    from bench_builder.controls_probe import camera_mode

    mode, _ = camera_mode(dict(contract))
    if not mode:
        return None
    entry = _read(Path(candidate) / CONTROLS)
    if not version or entry.get("build_version") != version:
        return ("`controls_check` (no checkpoint: from load, as a player and the delivery check start) has not run "
                "on this build")
    if not entry.get("playable"):
        return ("`controls_check` from load found no key or mouse input that moves or turns the player"
                + (f" (failing: {', '.join(entry.get('failing') or [])})" if entry.get("failing") else "")
                + ". A player must be able to steer from load: let a click or key skip an opening cinematic")
    return None


def completion_findings(run_dir: Path) -> str | None:
    """Markdown findings that turn a completion claim back, or None when the build's own checks hold."""
    from bench_builder.builder_progress import BuilderProgressService

    service = BuilderProgressService(Path(run_dir))
    report = service.get_progress()
    progress = report.get("progress") or {}
    contract, _ = service.contract()
    version = report.get("current_version")
    lines: list[str] = []
    if not version:
        lines.append("- The candidate has no runnable index.html, so nothing could be checked.")
    if not progress.get("targetSatisfied"):
        pending = [row["requirement_id"] for row in report.get("checks") or [] if row.get("status") != "passed"]
        lines.append(f"- The progress ledger on the current build shows {progress.get('passed', 0)} of "
                     f"{progress.get('total', 0)} requirements passed; the target is {progress.get('targetPercent')}%. "
                     f"Not passed: {', '.join(pending[:30])}{' …' if len(pending) > 30 else ''}.")
    blocked = probe_gate(contract, service.candidate, version)
    if blocked:
        items = list(blocked.items())
        lines.append(f"- {len(items)} requirement(s) carry rule probes that have not passed on this build "
                     "(run `rule_probes` and fix what fails; they count as passed as soon as their probes pass):")
        lines += [f"  - {key}: {reason}" for key, reason in items[:_LISTED]]
        if len(items) > _LISTED:
            lines.append(f"  - … and {len(items) - _LISTED} more")
    controls = controls_gate(contract, service.candidate, version)
    if controls:
        lines.append(f"- {controls}.")
    if not lines:
        return None
    return ("The Harness checked your build as it stands before accepting the completion claim. Passes of "
            "requirements that carry a rule probe count only after `rule_probes` passed them on this exact build, "
            "and every change to the game is a new build, so run the checks again after your last change.\n\n"
            + "\n".join(lines))
