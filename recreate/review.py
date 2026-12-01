"""Strict completion: fresh reviewers decide whether the build is complete, and they are your subagents.

    python -m recreate review NAME [--reviewers 4] [--scene-only]

The pipeline's independent review (``bench_builder.independent_review.make_completion_review``) replays the build
with the footage's inputs as the judge does, cuts the reference-versus-build comparison sheets and frame pairs, and
asks fresh read-only reviewers who never saw the builder's notes: one scene critic reads every sheet, the others
grade the requirements in time windows. It merges their verdicts with the hands-on controls test and the rule
probes and decides whether completion stands. ``review`` runs that function as it is, except for who the reviewers
are. The pipeline started agents; here each reviewer's brief goes to a file and a line starting with ``REVIEWER``
names it. Give the file to a fresh subagent of yours (the file alone; it only reads), save its whole reply where
the line says, then create the ``.done`` file. One review's briefs come at once, one per time window and the
critic's: run the command in the background and answer them as they come.

The review's record is the pipeline's: ``agent/reviews/`` in the run (``latest.json``, ``round-NNN/FEEDBACK.md``),
and the findings in the workspace's ``verification/latest-review.md``. With strict completion on, ``status`` reads
the newest review: the build is complete when it confirmed the build as it stands.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import threading
import time
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from recreate.footage import log
from recreate.project import emit, load

DEFAULT_REVIEWERS = 4         # the pipeline's: the scene critic and three graders
REPLY_MINUTES = 30            # a reviewer's time, as the pipeline gives one (ReviewerCommand.timeout_seconds)
REPLY_POLL_SECONDS = 5
REVIEWERS = "subagents of the agent that ran `recreate review`"
ASK = re.compile(r"ask-(\d+)\.md")
# Not the build: the workspace's own checks and records, its toolchain and modules, and hidden folders.
NOT_THE_BUILD = ("verification", "node_modules")


def brief_header(folder: Path) -> str:
    return (f"You are a fresh reviewer of a game build. Your folder is `{folder}`: every path below is relative to it. "
            "Read files and look at images only; change nothing and run nothing. Your whole reply is the review.\n\n"
            "---\n\n")


def handover(timeout_seconds: int = REPLY_MINUTES * 60, poll: float = REPLY_POLL_SECONDS) -> Callable[[Any, Path, str], str]:
    """A reviewer runner of ``independent_review.reviewer_reply``'s shape that starts no agent: it writes the brief
    to ``asks/ask-NN.md`` in the reviewer's folder, says so on a ``REVIEWER`` line, waits for ``ask-NN.done`` and
    returns ``ask-NN.reply.md``. Graders' briefs come from several threads at once."""
    lock = threading.Lock()

    def ask(command: Any, folder: Path, prompt: str) -> str:
        from bench_builder.independent_review import IndependentReviewError

        asks = folder / "asks"
        with lock:
            asks.mkdir(parents=True, exist_ok=True)
            number = 1 + max((int(m.group(1)) for p in asks.iterdir() if (m := ASK.fullmatch(p.name))), default=0)
            brief = asks / f"ask-{number:02d}.md"
            brief.write_text(brief_header(folder) + prompt, encoding="utf-8")
        reply, done = brief.with_suffix(".reply.md"), brief.with_suffix(".done")
        effort = getattr(command, "reasoning_effort", "")
        log(f"REVIEWER: give {brief} to a fresh subagent of yours (the file alone; it only reads"
            + (f"; effort {effort}" if effort else "") + f"). Save its whole reply to {reply}, then create {done}.")
        deadline = time.monotonic() + timeout_seconds
        while not done.exists():
            if time.monotonic() > deadline:
                raise IndependentReviewError(f"no reply to {brief} within {timeout_seconds // 60} minutes")
            time.sleep(poll)
        if not reply.is_file():
            raise IndependentReviewError(f"{done.name} is there but {reply.name} is not")
        return reply.read_text(encoding="utf-8")

    return ask


def completion_record() -> None:
    """``make_completion_review`` returns the harness's CompletionReview, a plain record of four fields, and imports it
    when it is called. Recreate-AAA carries no harness package (tools/sync_from_bench.py, DROPPED), so the record is
    given under the name it is imported by. Nothing else of the harness is: importing any more of it still fails."""
    if "gamedev_bench_harness" in sys.modules:
        return

    @dataclass(frozen=True)
    class CompletionReview:
        confirmed: bool
        feedback: str = ""
        summary: Mapping[str, Any] = field(default_factory=dict)
        stop_reason: str = ""

    module = types.ModuleType("gamedev_bench_harness", "Recreate-AAA: only the review's record (recreate/review.py)")
    module.CompletionReview = CompletionReview
    sys.modules["gamedev_bench_harness"] = module


def _options(run: Path) -> dict[str, Any]:
    import json

    try:
        return json.loads((run / "result.json").read_text(encoding="utf-8-sig"))["build"]["harness_options"] or {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def review_build(run: Path, *, reviewers: int = DEFAULT_REVIEWERS, scene_only: bool = False,
                 runner: Callable[[Any, Path, str], str] | None = None, **review_options: Any) -> tuple[Any, Path]:
    """One review of the build as it stands: the pipeline's round with ``runner`` as every reviewer. Returns the
    outcome (CompletionReview) and the round's folder; the findings are also put in ``verification/latest-review.md``."""
    from bench_builder.builder_progress import BuilderProgressService
    from bench_builder.independent_review import ReviewerCommand, make_completion_review, parse_reviewer_reply
    from bench_builder.usage_policy import LATEST_REVIEW
    from bench_builder.workflow_features import option_on

    completion_record()
    run, candidate, options = run.resolve(), (run / "candidate").resolve(), _options(run)
    runner = runner or handover()
    command = ReviewerCommand(acpx=(), agent=REVIEWERS, timeout_seconds=REPLY_MINUTES * 60)
    hook = make_completion_review(
        run, candidate, command, target_percent=BuilderProgressService(run).target(), reviewers=reviewers,
        align_videos=option_on(options, "align_videos"), asset_generator=option_on(options, "tripo_assets"),
        reviewer_runner=lambda c, folder, prompt: parse_reviewer_reply(runner(c, folder, prompt)),
        critic_runner=runner, **review_options)
    reviews = run / "agent" / "reviews"
    # The round's folder, numbered as make_completion_review numbers it.
    kind, record = ("scene", "scene-*") if scene_only else ("round", "review-*.json")
    output = reviews / f"{kind}-{len(list(reviews.glob(record))) + 1 if reviews.is_dir() else 1:03d}"
    outcome = hook.for_snapshot(0, None, scene_only)
    feedback = output / "FEEDBACK.md"
    if feedback.is_file():
        latest = candidate / LATEST_REVIEW
        latest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(feedback, latest)
    return outcome, output


def changed_since(candidate: Path, moment: float) -> bool:
    """Whether a file of the build itself is newer than ``moment`` (a review then judged an older build)."""
    for root, folders, files in os.walk(candidate):
        if Path(root) == candidate:
            folders[:] = [f for f in folders if f not in NOT_THE_BUILD]
        folders[:] = [f for f in folders if not f.startswith(".") and f != "node_modules"]
        for name in files:
            try:
                if (Path(root) / name).stat().st_mtime > moment:
                    return True
            except OSError:
                continue
    return False


def standing(run: Path, summary: Mapping[str, Any] | None) -> dict[str, Any]:
    """The newest review as ``status`` shows it under strict completion: did it confirm the build as it stands."""
    latest = run / "agent" / "reviews" / "latest.json"
    if not summary or not latest.is_file():
        return {"confirmed": False, "current": False, "note": "no review yet"}
    current = not changed_since(run / "candidate", latest.stat().st_mtime)
    return {"round": summary.get("round"), "confirmed": bool(summary.get("confirmed")) and current, "current": current,
            "weighted_confirmed_percent": summary.get("weighted_confirmed_percent"),
            "fidelity_mean": summary.get("fidelity_mean"), "target_percent": summary.get("target_percent"),
            **({} if current else {"note": "the build changed after this review: review it again"})}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate review")
    parser.add_argument("name")
    parser.add_argument("--reviewers", type=int, default=DEFAULT_REVIEWERS,
                        help=f"subagents per review, the scene critic among them (default {DEFAULT_REVIEWERS})")
    parser.add_argument("--scene-only", action="store_true",
                        help="the replay and the scene critic alone: no verdicts and no completion decision")
    args = parser.parse_args(argv)
    from bench_builder.builder_progress import strict_scoring
    from bench_builder.independent_review import IndependentReviewError
    from bench_builder.replay_compare_tools import recording_sessions

    run = (load(args.name).get("build") or {}).get("run")
    if not run:
        raise SystemExit(f"{args.name} has no build yet: python -m recreate build {args.name}")
    run = Path(run)
    if not recording_sessions(run):
        raise SystemExit("this build has no recording to replay, and a review judges replays")
    if not args.scene_only and not strict_scoring(run):
        raise SystemExit(f"{args.name}'s build was made without strict completion, so a review would not decide it: "
                         f"build with --review (options.review in recreate.toml), or ask for --scene-only")
    try:
        outcome, output = review_build(run, reviewers=args.reviewers, scene_only=args.scene_only)
    except IndependentReviewError as exc:
        raise SystemExit(f"the review did not finish: {exc}") from exc
    latest = run / "candidate" / "verification" / "latest-review.md"
    emit({"confirmed": bool(outcome.confirmed), "scene_only": args.scene_only, "round": str(output),
          "summary": dict(outcome.summary), **({"stop_reason": outcome.stop_reason} if outcome.stop_reason else {}),
          "findings": str(latest),
          "next": (f"python -m recreate status {args.name}, then deliver" if outcome.confirmed else
                   f"fix what {latest.name} says, then review again")})
    return 0
