"""Token budget: which reasoning effort each agent role gets, and when a session starts fresh.

Measured on the Codex builds of 2026-11-04..06 (one weekly limit gone in 10-23 hours):
- Every model call re-reads the whole session. Builder sessions sat at ~150k tokens of context for
  ~15k calls; images (2.7k of them, ~1.1k tokens each at 1280x720) and polling (~2k wait/sleep
  calls) kept them there.
- Reviewers and sub-agents ran at the provider's default effort ("ultra") because nothing set it:
  ``acpx exec`` has no effort flag and an unsuffixed model left the adapter default.
- ~560 calls to the pipeline's own MCP tools went through the provider's approval reviewer.

So effort is always set explicitly and chosen per role from the run's state, sessions roll over
once their context passes a budget, and builders get concrete rules that keep context small.
Pinned efforts (a model suffix such as ``gpt-6-astra[high]`` or ``review_effort``) act as ceilings
under the dynamic policy and as exact values under ``effort_policy: fixed``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

EFFORT_LADDER = ("low", "medium", "high", "xhigh", "max", "ultra")
EFFORT_POLICIES = ("dynamic", "fixed")
DEFAULT_BUILDER_FLOOR = "high"
DEFAULT_BUILDER_CEILING = "xhigh"
DEFAULT_REVIEW_CEILING = "high"
DEFAULT_CONTEXT_BUDGET = 100_000
CONTEXT_BUDGET_RANGE = (20_000, 250_000)
# A review that gains less than this over the best earlier score counts as no progress.
PROGRESS_POINTS = 1.5
# Reviews this close to the completion target decide completion: grade them carefully.
CONFIRM_BAND = 5.0
# Diagnostic reviews need careful reasoning even far below the target. Explicit caller pins
# remain supported; the default must not trade useful findings for cheaper weak verdicts.
REVIEW_FLOOR = "high"


def _rank(effort: str) -> int:
    return EFFORT_LADDER.index(effort) if effort in EFFORT_LADDER else EFFORT_LADDER.index("medium")


def _cap(effort: str, ceiling: str | None) -> str:
    return EFFORT_LADDER[min(_rank(effort), _rank(ceiling))] if ceiling else effort


def review_scores(reviews: Path) -> list[float]:
    """Comparable weighted scores, oldest first, using the latest review's rubric cohort."""
    records: list[tuple[tuple[str, ...], float]] = []
    if not reviews.is_dir():
        return []
    for path in sorted(reviews.glob("review-*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            value = row.get("weighted_confirmed_percent")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            reviewer = row.get("reviewer") or {}
            cohort = (str(row.get("contract_sha256") or ""), str(reviewer.get("agent") or ""),
                      split_effort(str(reviewer.get("model") or ""))[0],
                      str(reviewer.get("rubric_version") or ""))
            records.append((cohort, float(value)))
    return [score for cohort, score in records if cohort == records[-1][0]] if records else []


def stalled_reviews(scores: Iterable[float], *, points: float = PROGRESS_POINTS) -> int:
    """How many of the latest reviews in a row failed to beat the best score before them by ``points``."""
    values = list(scores)
    stalled = 0
    for index in range(len(values) - 1, 0, -1):
        if values[index] - max(values[:index]) >= points:
            break
        stalled += 1
    return stalled


@dataclass(frozen=True)
class EffortChoice:
    effort: str
    reason: str

    def as_record(self) -> dict[str, str]:
        return {"effort": self.effort, "reason": self.reason}


def builder_effort(reviews: Path, *, pinned: str = "", policy: str = "dynamic",
                   floor: str = DEFAULT_BUILDER_FLOOR, ceiling: str = DEFAULT_BUILDER_CEILING) -> EffortChoice:
    """High while reviews keep improving; escalate stalled work up to the ceiling.

    Effort is spent where it buys progress: a builder that keeps gaining does not need more
    reasoning, one that stopped gaining gets it until the scores move again.
    """
    if policy == "fixed":
        return EffortChoice(pinned or floor, "fixed effort" + ("" if pinned else " (default)"))
    top = pinned or ceiling
    scores = review_scores(reviews)
    stalled = stalled_reviews(scores)
    effort = _cap(EFFORT_LADDER[min(len(EFFORT_LADDER) - 1, _rank(floor) + stalled)], top)
    if not scores:
        return EffortChoice(_cap(floor, top), "no review yet")
    if stalled:
        return EffortChoice(effort, f"{stalled} review(s) without a {PROGRESS_POINTS:g}-point gain "
                                    f"(latest {scores[-1]:.1f}); capped at {top}")
    return EffortChoice(effort, f"improving (latest {scores[-1]:.1f})")


def review_effort(reviews: Path, target_percent: float, *, pinned: str = "", policy: str = "dynamic",
                  ceiling: str = DEFAULT_REVIEW_CEILING) -> EffortChoice:
    """High for diagnostic and completion reviews; explicit pins remain configurable."""
    if policy == "fixed":
        return EffortChoice(pinned or REVIEW_FLOOR, "fixed effort" + ("" if pinned else " (default)"))
    top = pinned or ceiling
    scores = review_scores(reviews)
    if scores and scores[-1] >= target_percent - CONFIRM_BAND:
        return EffortChoice(_cap("high", top), f"latest {scores[-1]:.1f} is within {CONFIRM_BAND:g} of the target")
    return EffortChoice(_cap(REVIEW_FLOOR, top), f"latest {scores[-1]:.1f}" if scores else "first review")


def split_effort(model: str) -> tuple[str, str]:
    """``("gpt-6-astra", "high")`` from ``gpt-6-astra[high]``; no suffix gives an empty effort."""
    model = (model or "").strip()
    if model.endswith("]") and "[" in model:
        base, _, effort = model[:-1].partition("[")
        return base, effort
    return model, ""


@dataclass
class SessionUsage:
    """Context size reported by the provider (ACP ``usage_update``) for one session."""

    session_id: str = ""
    last_used: int = 0
    peak_used: int = 0
    size: int = 0
    updates: int = 0

    def consume(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        params = event.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict) or update.get("sessionUpdate") != "usage_update":
            return
        session = str(params.get("sessionId") or "")
        if session and session != self.session_id:
            # A new provider session: its context starts over.
            self.session_id, self.peak_used, self.updates = session, 0, 0
        used = update.get("used")
        if isinstance(used, (int, float)):
            self.last_used = int(used)
            self.peak_used = max(self.peak_used, self.last_used)
            self.updates += 1
        size = update.get("size")
        if isinstance(size, (int, float)):
            self.size = int(size)


def session_usage(events: Path) -> SessionUsage:
    """Usage of the last session in an acpx event log (``agent/acpx-events.jsonl``)."""
    usage = SessionUsage()
    try:
        with events.open(encoding="utf-8") as stream:
            for line in stream:
                if '"usage_update"' not in line:
                    continue
                try:
                    usage.consume(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return usage


def context_budget(value: object) -> int:
    try:
        budget = int(str(value).strip()) if value not in (None, "") else DEFAULT_CONTEXT_BUDGET
    except ValueError as exc:
        raise ValueError("context_budget must be a whole number of tokens") from exc
    low, high = CONTEXT_BUDGET_RANGE
    if not low <= budget <= high:
        raise ValueError(f"context_budget must be from {low} to {high} tokens")
    return budget


# Where the Harness keeps the newest independent review's findings inside the candidate, so a fresh
# session (which has none of the turns that received them) can read them.
LATEST_REVIEW = "verification/latest-review.md"
# In a review's findings, what comes before this line goes into the builder's next prompt; the rest stays
# in LATEST_REVIEW, which the prompt names, so a long report does not fill the builder's context.
DETAILS_MARK = "<!-- details -->"


def findings_for_prompt(findings: str) -> str:
    """The part of a review's findings that is sent in the prompt, with where the rest is."""
    head, mark, _rest = findings.partition(DETAILS_MARK)
    if not mark:
        return findings
    return (head.rstrip() + f"\n\nEvery finding, section by section, and each open requirement are in "
            f"`{LATEST_REVIEW}`: read the part you are working on before you change it.")

ROLLOVER_NOTE = (
    "This is a fresh session: the previous one was closed because its context passed the token budget. "
    "The candidate workspace, its verification notes and your builder progress are unchanged, and the "
    "setup steps in the instructions below (such as copying a starting game into the workspace) are already "
    "done: do not repeat them or overwrite existing work. "
    f"`{LATEST_REVIEW}` holds the findings of the latest independent review whenever one has run: read it "
    "first if it exists. Then read "
    "your progress (get_progress) and only the files the next step needs; do not reread "
    "everything or re-run checks whose results are already recorded.\n\n"
)

def round_budget_note(time_limit: int, minutes_left: float, token_limit: int, tokens_left: int) -> str:
    """One line telling the builder its round limits and what is left of them; "" when none is set."""
    parts = [f"{time_limit} minutes of wall-clock time (about {max(0, round(minutes_left))} left)"] if time_limit else []
    if token_limit:
        parts.append(f"{token_limit:,} tokens (about {max(0, tokens_left):,} left)")
    if not parts:
        return ""
    return ("Round budget: this build round ends once it has used " + " or ".join(parts) + ". The Harness stops "
            "it between turns and keeps your work, so plan for it and leave the game runnable when a turn ends.\n\n")


BUILDER_DISCIPLINE = """

## Token budget (applies to every step)

Each tool call re-sends this whole session to the model, so the context you accumulate is paid for
again on every later call. Keep it small:
- Do not spawn or delegate to sub-agents; do the work in this session.
- Wait efficiently: collect a running replay with `replay_result` and `wait_seconds` 240, not short
  sleep/poll loops. Prefer one long wait to many short ones.
- Inspect contact sheets first, then relevant full-resolution crops. Resize only inspection copies,
  never the game viewport, drawing buffer, source evidence, textures or models to save tokens.
  Avoid reopening unchanged images unless a new comparison or unresolved detail requires it.
- Prioritize reproduced interaction failures, then the largest weighted scene/model gaps. Finish a
  coherent batch with matched evidence before requesting a full review; do not spend a review on
  unchanged source or repeatedly polish minor details while major topology errors remain.
- For procedural scenery or actors, isolate seeded randomness by stable region/entity keys.
  Check that a local edit does not reshuffle unrelated geometry, traffic or pedestrians; preserve
  established layouts when introducing seed isolation rather than reseeding the whole world.
- Use reference evidence to calibrate camera, world, collision and interaction placement together.
  Preserve recorded inputs and normal player-control semantics; candidate coordinates and paths
  remain revisable. Verify reachability and timed requirements after recalibration, without
  replay-only teleports, automatic interactions or weakened acceptance conditions.
- Spatial edits invalidate affected interaction-prompt and actor-visibility evidence even when
  input handlers are unchanged. Compare reference, retained baseline and trial at approach,
  prompt onset, action and departure; verify target visibility and timed UI as well as the event.
  A later successful simulated interaction does not establish the earlier visible sequence.
  Correct or restore the regressing part before further polish, preserving verified gains.
- For animation and rendering changes, inspect actual mesh placement and appearance across
  motion, reloads and distance boundaries; logical collision roots alone do not prove clearance.
- Before retaining an isolated trial, compare its original baseline with the current candidate.
  If current files changed meanwhile, merge the trial's edits rather than copying stale whole
  files over them. Preserve intervening verified fixes, record the merged source identity and
  recheck affected behavior; a passing ancestor trial is not validation of the merged result.
- Before ending a work batch, record a concise durable checkpoint: changed files, frozen source
  identity, verified results, rejected approaches and the next concrete task. If two trials fail
  for the same cause, revise the diagnosis instead of repeating small parameter changes. A fresh
  session must read this checkpoint and the latest review (`verification/latest-review.md`, kept
  by the Harness) before modifying the candidate.
  Keep the current checkpoint short; link to older detailed evidence instead of appending the
  entire history to the resume summary.
- Read compact progress on resume, then fetch complete requirements only for the next work batch.
  Do not repeatedly concatenate the full requirement catalog, current review and prior reviews.
- Keep command output short: use jq/Python to select JSON fields and bounded line ranges for text.
  Generated checkpoints and minified data can contain tens of thousands of characters on one line:
  head/tail do not bound that output. Use filename-only search or rg --max-columns 240 first,
  then parse the relevant state fields. Preserve full source and evidence files on disk.
- Batch related edits and checks into one step instead of many tiny ones.
"""

REVIEWER_DISCIPLINE = (
    "Grade everything yourself in this session: do not spawn or delegate to sub-agents. Open each listed "
    "image first at overview scale, then use original-resolution crops where needed. Keep concise notes "
    "and avoid redundant reads, but never omit evidence needed for a verdict.\n\n"
)
