"""Read Builder's existing self-check ledger for the workbench; never run a Judge."""

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any

from bench_builder.contract_audit import is_informational, run_contract_audit_summary
from bench_builder.requirement_scoring import dependency_map, gate_self_checks, weighted_percentage


_RUNTIME_CHECKS = ("startup", "core_controls", "main_flow", "terminal_transition")


def _read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _status(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("status")
    return {"passed": "passed", "pass": "passed", "partial": "partial",
            "failed": "failed", "fail": "failed", "unavailable": "unavailable"}.get(
        str(value).strip().lower(), "pending"
    )


def _run_directory(run_root: Path, task_id: str, run_id: str) -> Path | None:
    if not task_id or not run_id:
        return None
    if any(value in {".", ".."} or any(c in value for c in "/\\:")
           for value in (task_id, run_id)):
        return None
    root = run_root.resolve()
    run = (root / task_id / run_id).resolve()
    return run if run.is_relative_to(root) else None


# The control log can hold whole session dumps (megabytes) while the status is polled every second:
# keep only the fields read below and parse only what was appended since the last poll.
_CONTROL_FIELDS = ("action", "goal_turn", "review_round", "error", "confirmed", "summary", "stop_reason")
_CONTROL_CACHE: dict[str, tuple[tuple[int, int, bytes], int, list[dict[str, Any]]]] = {}
_CONTROL_LOCK = threading.Lock()


def _control_records(path: Path) -> list[dict[str, Any]]:
    """Records of a file another process is still appending to (a torn last line is skipped)."""
    key = str(path)
    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            # Each build round rewrites the log in place (same inode) and it may at once be longer than
            # before: its first bytes, and a line end just before the cached offset, tell an append apart.
            identity = (stat.st_dev, stat.st_ino, stream.read(256))
            with _CONTROL_LOCK:
                cached = _CONTROL_CACHE.get(key)
            offset, records = 0, []
            if cached is not None and cached[0] == identity and 0 < cached[1] <= stat.st_size:
                stream.seek(cached[1] - 1)
                if stream.read(1) == b"\n":
                    offset, records = cached[1], list(cached[2])
            stream.seek(offset)
            tail = None
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    record = None
                record = {field: record[field] for field in _CONTROL_FIELDS if field in record} \
                    if isinstance(record, dict) else None
                if not line.endswith(b"\n"):
                    tail = record  # still being written: shown now, parsed again next time
                    break
                offset += len(line)
                if record is not None:
                    records.append(record)
    except OSError:
        return []
    with _CONTROL_LOCK:
        _CONTROL_CACHE.pop(key, None)
        _CONTROL_CACHE[key] = identity, offset, records
        while len(_CONTROL_CACHE) > 16:
            del _CONTROL_CACHE[next(iter(_CONTROL_CACHE))]
    return records if tail is None else [*records, tail]


def read_harness_state(run_root: Path, task_id: str, run_id: str) -> dict[str, Any] | None:
    """Live goal turn, review rounds and the last independent review of an acpx build.

    Reads what the harness writes as it goes: ``agent/acpx-state.json`` (current phase)
    and ``agent/acpx-control.jsonl`` (completed turns and reviews). Builds from before
    the live state file existed fall back to the control records alone.
    """
    run = _run_directory(run_root, task_id, run_id)
    if run is None:
        return None
    agent = run / "agent"
    try:
        state = _read_object(agent / "acpx-state.json")
    except (OSError, ValueError):
        state = {}
    records = _control_records(agent / "acpx-control.jsonl")
    if not state and not records:
        return None
    completed_turns = [r["goal_turn"] for r in records
                       if r.get("action") == "goal_turn" and isinstance(r.get("goal_turn"), int)]
    reviews = [r for r in records if r.get("action") == "independent_review"]
    last = reviews[-1] if reviews else None
    phase = str(state.get("phase") or ("finished" if any(r.get("action") == "export" for r in records)
                                       else "unknown"))
    review_progress = None
    if phase == "independent_review":
        from bench_builder.independent_review import review_round_status
        review_progress = review_round_status(run)
    return {
        "phase": phase,
        "status": state.get("status"),
        "goalMode": state.get("goal_mode"),
        "goalTurn": state.get("goal_turn") or max(completed_turns, default=None),
        "completedGoalTurns": len(completed_turns),
        "minGoalTurns": state.get("min_goal_turns"),
        "mandatoryReviewRounds": sum(r.get("action") == "review_round" for r in records),
        "reviewRound": state.get("review_round") or len(reviews) or None,
        "reviewRounds": state.get("review_rounds"),
        "lastIndependentReview": None if last is None else {
            "round": last.get("review_round"),
            "goalTurn": last.get("goal_turn"),
            "state": "error" if last.get("error") else "confirmed" if last.get("confirmed") else "unconfirmed",
            "summary": last.get("summary") if isinstance(last.get("summary"), dict) else {},
            "error": last.get("error"),
            **({"stopReason": last["stop_reason"]} if last.get("stop_reason") else {}),
        },
        "reviewProgress": review_progress,
        "retries": sum(r.get("action") == "retry" for r in records),
        "snapshots": state.get("snapshots"),
        "lastSnapshot": state.get("last_snapshot"),
        "snapshotError": state.get("snapshot_error"),
        "turnStartedAt": state.get("turn_started_at"),
        "updatedAt": state.get("updated_at"),
    }


def _reviewed(run: Path) -> bool:
    """Independent reviewers grade this build, so their verdicts are its score (no self-check ledger)."""
    try:
        options = json.loads((run / "result.json").read_text(encoding="utf-8-sig"))["build"]["harness_options"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return str((options or {}).get("independent_review", "")).casefold() == "on"


def read_build_progress(
    run_root: Path, task_id: str, run_id: str, target_percent: int = 100,
) -> dict[str, Any] | None:
    """Count canonical IDs, not the agent's claimed totals or completion percentage.

    The retained public handoff fixes the denominator. The candidate copy supports
    older runs without that snapshot. Missing/duplicate checks cannot earn passes.
    An incomplete file write is unavailable, rather than a spurious zero or 100%.
    """
    run = _run_directory(run_root, task_id, run_id)
    if run is None:
        return None
    if (run / "agent/progress/snapshots.jsonl").is_file():
        from bench_builder.builder_progress import BuilderProgressService
        from bench_builder.independent_review import latest_review_summary
        try:
            progress = BuilderProgressService(run, target_percent).get_progress()["progress"]
            review, audit = latest_review_summary(run), run_contract_audit_summary(run)
            return {**progress, "scoredBy": "independent_review" if _reviewed(run) else "self_checks",
                    **({"independentReview": review} if review else {}),
                    **({"contractAudit": audit} if audit else {})}
        except (OSError, ValueError) as exc:
            return {"state": "unavailable", "scoredBy": "independent_review" if _reviewed(run) else "self_checks",
                    "total": None, "passed": None, "partial": None,
                    "failed": None, "pending": None, "percentage": None, "targetPercent": target_percent,
                    "requiredPassed": None, "targetSatisfied": False, "runtimeSatisfied": False,
                    "runtimeChecks": [], "updatedAt": None,
                    "warnings": [f"Progress history is unavailable ({type(exc).__name__})."]}
    target = max(1, min(100, target_percent))
    result: dict[str, Any] = {
        "state": "waiting", "total": None, "passed": None, "partial": None,
        "failed": None, "pending": None, "percentage": None,
        "targetPercent": target, "requiredPassed": None, "targetSatisfied": False,
        "updatedAt": None, "runtimeChecks": [], "runtimeSatisfied": False,
        "warnings": [], "scoredBy": "independent_review" if _reviewed(run) else "self_checks",
    }
    paths = [run / "public-inputs/video_agent/analysis/game_design.json",
             run / "progress-contract.json", run / "candidate/game_design.json"]
    checks_path = run / "candidate/builder_checks.json"
    if any(not path.resolve().is_relative_to(run) for path in (*paths, checks_path)):
        return None
    contract_path = next((path for path in paths if path.exists()), None)
    if contract_path is None:
        result["warnings"].append("Waiting for the requirement list.")
        return result
    try:
        contract = _read_object(contract_path)
        requirements = contract.get("observable_requirements", contract.get("requirements"))
        if not isinstance(requirements, list) or not requirements:
            raise ValueError("No requirement list")
        ids = [row.get("id", row.get("requirement_id")) if isinstance(row, dict) else None
               for row in requirements]
        if any(not isinstance(key, str) or not key.strip() for key in ids):
            raise ValueError("Missing requirement ID")
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate canonical IDs")
    except (OSError, ValueError):
        result["state"] = "unavailable"
        result["warnings"].append("The requirement list is unreadable or has missing/duplicate IDs.")
        return result
    from bench_builder.builder_progress import strict_scoring

    # Strict completion gates passes on prerequisites and weights them; rows the contract audit
    # found not visible in the reference then stay outside the target. Otherwise every pass counts once.
    strict = strict_scoring(run)
    informational = {row.get("id") for row in requirements
                     if strict and isinstance(row, dict) and is_informational(row)}
    audit = run_contract_audit_summary(run)
    if audit:
        result["contractAudit"] = audit
    total = len(ids) - len(informational)
    result.update(total=total, requiredPassed=(total * target + 99) // 100)
    if not checks_path.exists():
        result.update(passed=0, partial=0, failed=0, pending=total, percentage=0)
        result["warnings"].append("Builder has not reported requirement checks yet.")
        return result
    try:
        ledger = _read_object(checks_path)
        rows = ledger.get("requirement_checks")
        if not isinstance(rows, list):
            raise ValueError("Missing requirement checks")
        updated = datetime.fromtimestamp(checks_path.stat().st_mtime, timezone.utc).isoformat()
    except (OSError, ValueError):
        result["state"] = "unavailable"
        result["warnings"].append("Check report is temporarily unreadable; waiting for a complete update.")
        return result
    by_id: dict[str, list[dict[str, Any]]] = {key: [] for key in ids if key not in informational}
    unknown = 0
    for row in rows:
        key = row.get("requirement_id", row.get("id")) if isinstance(row, dict) else None
        if key in informational:
            continue
        if isinstance(key, str) and key in by_id:
            by_id[key].append(row)
        else:
            unknown += 1
    counts: Counter[str] = Counter()
    reported: set[str] = set()
    graded: list[dict[str, Any]] = []
    duplicate = unsupported_pass = 0
    for key, matches in by_id.items():
        check_status = "pending"
        if len(matches) > 1:
            duplicate += 1
        elif matches:
            row = matches[0]
            check_status = _status(row)
            if check_status == "passed" and not (row.get("evidence") or row.get("evidence_refs")):
                check_status = "pending"
                unsupported_pass += 1
        counts["pending" if check_status == "unavailable" else check_status] += 1
        if check_status == "passed":
            reported.add(key)
        graded.append({"requirement_id": key, "status": check_status,
                       "times": matches[0].get("times") if len(matches) == 1 else None})
    # Passes whose prerequisites did not happen do not count (contract requirement_dependencies).
    dependencies, dependency_warnings = dependency_map(
        contract.get("requirement_dependencies") if strict else None, ids)
    # An informational prerequisite cannot be confirmed either way, so it never holds back the rows after it.
    graded += [{"requirement_id": key, "status": "passed", "times": None} for key in informational]
    passed, blocked = gate_self_checks(graded, dict(zip(ids, requirements)), dependencies)
    passed -= informational
    weighted = weighted_percentage((row for row in requirements if isinstance(row, dict)
                                    and row.get("id") not in informational), passed)
    result["warnings"].extend(dependency_warnings)
    if unknown:
        result["warnings"].append(f"Ignored {unknown} checks without a canonical requirement ID.")
    if duplicate:
        result["warnings"].append(f"{duplicate} duplicate requirement checks count as pending.")
    if unsupported_pass:
        result["warnings"].append(f"{unsupported_pass} reported passes lack evidence references and count as pending.")
    runtime = ledger.get("runtime_checks")
    runtime = runtime if isinstance(runtime, dict) else {}
    runtime_checks = [{"id": key, "status": _status(runtime.get(key))} for key in _RUNTIME_CHECKS]
    if "public_input_trace" in runtime:
        runtime_checks.append({"id": "public_input_trace", "status": _status(runtime["public_input_trace"])})
    result.update(
        state="available", updatedAt=updated,
        **{key: counts[key] for key in ("partial", "failed", "pending")},
        passed=len(passed), percentage=(len(passed) * 1000 // total) / 10,
        # Strict completion has one gate, the weighted share; otherwise the plain count as before.
        targetSatisfied=weighted >= target if strict else len(passed) >= result["requiredPassed"],
        runtimeChecks=runtime_checks,
        runtimeSatisfied=all(check["status"] == "passed" for check in runtime_checks[:4]),
    )
    if strict:
        result.update(
            reportedPassed=len(reported), blockedByDependencies=len(blocked),
            blockedRequirementIds=sorted(blocked),
            blockedBy={key: [blocker.to_json() for blocker in blocked[key]] for key in sorted(blocked)},
            weightedPercentage=weighted,
        )
    return result
