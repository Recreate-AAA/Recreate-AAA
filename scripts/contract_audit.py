"""Audit a Video Agent contract before a build: can each row be seen, and can a replay reach it?

Fresh read-only reviewers (acpx) open every row's cited reference frames and label it
clear, weak or not_visible; the camera analysis measures how much of the reference camera the
recorded inputs explain; rows asking for exact frame alignment or exact counts over long spans
are flagged. See ``bench_builder.contract_audit``.

    uv run python -m scripts.contract_audit TARGET (--output DIR | --in-place) [--checks-only]

TARGET is a Video Agent package (``.../video_agent`` with input-manifest.json), a recordings
task whose development draft holds the handoff, or a build run directory. A run's contract is
part of its requirement lineage, so a run is only read: its audit goes to --output. Inputs are
otherwise only read unless --in-place is given.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from bench_builder import contract_audit as audit

DRAFT_ANALYSIS = Path("development/drafts/default/files/video_agent/analysis")


def resolve(target: Path, session: Path | None) -> dict[str, Any]:
    """Contract, reference video, clip length and input-trace session for a target directory."""
    from bench_builder.independent_review import recording_duration
    from bench_builder.recording_media import session_video
    from bench_builder.replay_compare_tools import recording_sessions

    target = target.resolve()
    if (target / "public-inputs/video_agent/analysis/game_design.json").is_file():
        sessions = recording_sessions(target)
        session = session or (sessions[0] if sessions else None)
        if session is None:
            raise ValueError("the run has no public recording with an input trace")
        return {"kind": "run", "contract": target / "public-inputs/video_agent/analysis/game_design.json",
                "video": session_video(session), "duration": recording_duration(session), "session": session}
    if (target / "input-manifest.json").is_file():
        video, duration = audit._package_video(target)
        return {"kind": "package", "contract": target / "analysis/game_design.json", "video": video,
                "duration": duration, "session": session or audit.task_session(target.parent)}
    if (target / DRAFT_ANALYSIS / "game_design.json").is_file():
        session = session or audit.task_session(target)
        if session is None:
            raise ValueError("the task has no recording with an input trace to take the reference from")
        return {"kind": "task", "contract": target / DRAFT_ANALYSIS / "game_design.json",
                "video": session_video(session), "duration": recording_duration(session), "session": session}
    raise ValueError(f"{target} is not a Video Agent package, a recordings task with a handoff draft, or a run")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    result.add_argument("target", type=Path)
    where = result.add_mutually_exclusive_group(required=True)
    where.add_argument("--output", type=Path, help="Write the audited contract and the audit files here")
    where.add_argument("--in-place", action="store_true", help="Annotate the target's contract (not for runs)")
    result.add_argument("--session", type=Path, help="Recording with the input trace (default: the target's)")
    result.add_argument("--checks-only", action="store_true", help="Skip the reviewers; run only the measurements")
    result.add_argument("--reviewers", type=int, default=audit.DEFAULT_REVIEWERS)
    result.add_argument("--model", help="Reviewer model (defaults to the agent default, or Astra in subscription mode)")
    result.add_argument("--subscription-only", action="store_true", help="Use the signed-in local ChatGPT subscription")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        inputs = resolve(args.target, args.session)
        if args.in_place and inputs["kind"] == "run":
            raise ValueError("a run's contract is fixed by its requirement lineage; use --output")
        command = None
        if not args.checks_only:
            from bench_builder.harness_plugins.acpx import _resolve_acpx_command
            from bench_builder.independent_review import ReviewerCommand

            acpx = _resolve_acpx_command()
            if acpx is None:
                raise RuntimeError("acpx is unavailable; install Node.js or set GBB_ACPX_BINARY")
            agent = "codex" if args.subscription_only else "claude"
            model = args.model or ("gpt-6-astra" if args.subscription_only else None)
            command = ReviewerCommand(acpx=acpx, agent=agent, model=model, subscription_only=args.subscription_only)
        contract_path: Path = inputs["contract"]
        if args.output:
            output = args.output.resolve() / audit.AUDIT_DIR
        elif inputs["kind"] == "task":  # beside the draft, so the frames are not copied into every build
            output = args.target.resolve() / "development" / audit.AUDIT_DIR
        else:
            output = contract_path.parent.parent / audit.AUDIT_DIR
        contract = json.loads(contract_path.read_text(encoding="utf-8-sig"))
        annotated, report = audit.audit_contract(
            contract, video=inputs["video"], duration=inputs["duration"], output=output, session=inputs["session"],
            command=command, reviewers=args.reviewers, progress=lambda message: print(message, flush=True),
            skipped_reason="--checks-only" if args.checks_only else "")
        destination = contract_path if args.in_place else args.output.resolve() / "game_design.json"
        destination.write_text(json.dumps(annotated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if inputs["kind"] == "run":
            fragile_additions(args.target.resolve(), contract, report, output)
        print_summary(report, destination)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", flush=True)
        return 1


def fragile_additions(run: Path, contract: dict[str, Any], report: dict[str, Any], output: Path) -> None:
    """The run's requirement additions through the same exact-alignment check (report only)."""
    try:
        additions = json.loads((run / "requirement_additions.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    rows = [row for revision in additions.get("revisions") or [] for row in revision.get("requirements") or []]
    attainability = report.get("attainability") or {}
    determined = attainability.get("camera_determined") if attainability.get("status") == "measured" else None
    flagged = audit.fragile_rows(rows, contract, determined)
    report["fragile_additions"] = [{"id": key, **value} for key, value in flagged.items()]
    (output / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def print_summary(report: dict[str, Any], destination: Path) -> None:
    observability = report["observability"]
    print(f"\n{audit.summary_line(report)}")
    print(f"Rows: {len(report['rows'])} · " + ", ".join(f"{key} {value}" for key, value in observability["counts"].items()))
    reasons = {row["id"]: row.get("reason", "") for row in report["rows"]}
    for key in observability["not_visible"]:
        print(f"  not_visible  {key}: {reasons[key]}")
    camera = report.get("attainability") or {}
    if camera.get("status") == "measured":
        yaw = camera["yaw"]
        print(f"Camera: inputs explain R² {camera['camera_explained_r2']:.3f} of 5 s heading changes "
              f"({yaw['best_model']}); {yaw.get('idle_turning_share')} of turning with no camera input")
        for model in yaw["models"]:
            print(f"  {model['model']}: R² {model['r2']:.3f} (per frame {model['r2_per_frame']:.3f}), "
                  f"drift {model['drift_deg_median_10s']}° median / {model['drift_deg_p90_10s']}° p90 over 10 s")
    else:
        print(f"Camera: {camera.get('status')} {camera.get('reason') or camera.get('error') or ''}")
    if report.get("fidelity_policy"):
        print(f"Fidelity windows: {report['fidelity_policy']['reason']}")
    for item in report.get("fragile_rows") or []:
        print(f"  fragile ({item['kind']})  {item['id']}")
    for item in report.get("fragile_additions") or []:
        print(f"  fragile addition ({item['kind']})  {item['id']}")
    print(f"Audited contract: {destination}")


if __name__ == "__main__":
    raise SystemExit(main())
