"""Independent completion review for recordings-backed web builds.

The builder's progress ledger is a self-assessment: the agent that wrote the game picks
its own evidence and grades its own requirements. When the agent declares completion,
this module replays the public input trace through GameGym (the evaluator's path), pairs
every replay frame with the reference recording, and asks fresh read-only reviewers, who
never see the builder's notes, to grade each requirement and each replay window from the
frames alone. The goal is accepted only when the reviewers confirm it.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from bench_builder.contract_audit import (
    audit_fields, evidence_indexes, evidence_time, fidelity_pass_mark, fidelity_policy_for_run, is_informational,
    run_fidelity_policy,
)
from bench_builder.game_scope import in_intervals, non_game_intervals
from bench_builder.spatial_compare import spatial_feedback
from bench_builder.usage_policy import REVIEWER_DISCIPLINE, review_effort, split_effort
from bench_builder.requirement_scoring import (
    dependency_map, gate_passes, parse_time_verdicts, requirement_weight, time_key, weighted_percentage,
)

SCHEMA = "gamedevbench.independent-review.v1"
HARNESS_REVISION_ID = "harness-replay-fidelity-v1"
FIDELITY_PREFIX = "fidelity.replay."
# Candidate-relative directory written by the replay_compare tool (the evaluator's replay path).
REPLAY_EVIDENCE_PREFIX = "verification/replay-compare/"
VERDICTS = ("pass", "partial", "fail")
DEFAULT_TARGET_PERCENT = 90
DEFAULT_MIN_FIDELITY = 2.0
SAMPLE_STEP_SECONDS = 5  # a review grades one replay moment every this many seconds
# Reviews stop when the score has stopped rising. Neighbouring reviews often differ by about five points from reviewer
# variance alone, so the rule compares the means of this many reviews and never a single score.
DEFAULT_REVIEW_STOP_WINDOW = 8
# Points the newest window must gain over the best earlier window to count as still rising.
REVIEW_STOP_MIN_GAIN = 1.0
_PAIR_SIZE = (640, 360)
_TIME_REF = re.compile(r"\.t(\d+(?:\.\d+)?)$")
PACKET_QUEUE_LIMIT_SECONDS = 3600
STATUS_NAME = "status.json"
DETECT_LAYOUT_ENV = "GBB_DETECT_LAYOUT"  # "on" adds the object-detector comparison (slow and patchy: opt-in)
CONTROLS_PROBE_ENV = "GBB_CONTROLS_PROBE"  # "off" skips the scripted hands-on test of the build's controls
DEPTH_LAYOUT_ENV = "GBB_DEPTH_LAYOUT"  # "off" skips the depth-layout metric (tests, machines without the CV env)


class IndependentReviewError(RuntimeError):
    """The review could not be produced; the Harness records it and keeps the agent's result."""


def write_review_status(round_dir: Path, state: str, message: str = "") -> None:
    """Where a running review round is (queued, replaying, reviewing, done), for live displays."""
    payload = {"state": state, "message": message, "updated_at": datetime.now(timezone.utc).isoformat()}
    temporary = round_dir / f".{STATUS_NAME}.tmp"
    try:
        temporary.write_text(json.dumps(payload) + "\n", encoding="utf-8")
        temporary.replace(round_dir / STATUS_NAME)
    except OSError:
        pass


# Replay-fidelity windows ------------------------------------------------------------------

def fidelity_requirement_rows(duration_seconds: float, window_seconds: float = 30.0,
                              policy: Mapping[str, Any] | None = None, *, offset: int = 0,
                              recording: str | None = None) -> list[dict[str, Any]]:
    """One "does the replay look like the reference here" requirement per window.

    ``policy`` (from the contract audit) sets the pass mark and says why in the acceptance text.
    ``recording`` and ``offset`` place the windows of one of several recordings on the review timeline.
    A tail shorter than one sample step joins the window before it: on its own it had no sampled moment
    (a 60.3 s recording made a 060-060 window nothing could grade).
    """
    mark = float((policy or {}).get("fidelity_target") or DEFAULT_MIN_FIDELITY)
    rows, start = [], 0.0
    while start < duration_seconds - 1e-6:
        end = min(duration_seconds, start + window_seconds)
        if duration_seconds - end < SAMPLE_STEP_SECONDS:
            end = duration_seconds
        a, b = int(start), int(round(end))
        source = ("Replaying the public input trace from the evaluator's checkpoint, the build looks like the "
                  "reference recording" if recording is None else
                  f"Replaying recording {recording} from its own checkpoint, the build looks like that recording")
        span = f"{a} s and {b} s" + ("" if recording is None else f" of it (review timeline {offset + a}-{offset + b} s)")
        rows.append({
            "id": f"{FIDELITY_PREFIX}{offset + a:03d}-{offset + b:03d}",
            "category": "fidelity",
            "attribute": f"replay frame fidelity {a}-{b} s" if recording is None
            else f"replay frame fidelity {recording} {a}-{b} s",
            "acceptance": (
                f"{source} at the same timestamps between {span}: averaged over the sampled "
                f"moments, independent reviewers score it at least {mark:g}/3 for the same place and story beat, a "
                "comparable view, the same major objects and characters, comparable clutter, materials and "
                "lighting, and the same HUD and prompt state. Placeholder stand-ins, empty spaces where the "
                "reference is dressed, and blank or broken frames lower the score."
                + (f" {policy['reason']}" if policy and policy.get("reason") else "")),
            "required_evidence": ["artifact"],
            "fidelity_window": [offset + a, offset + b],
            "evidence_refs": [],
            "target_instance_ids": [],
            **({"fidelity_scoring": policy.get("fidelity_scoring", "moment_similarity"), "fidelity_target": mark}
               if policy else {}),
        })
        start = end
    return rows


@dataclass(frozen=True)
class ReviewSegment:
    """One public recording on the review timeline, replayed from its own checkpoint.

    With several recordings the review lays them end to end, 1 s apart, so pair names, reviewer
    windows and fidelity windows keep using one time axis; ``start`` is the recording's 0 s on it.
    """

    session: Path
    start: int
    duration: float  # replayed and calibrated length (capped at the replay limit)
    seconds: int  # whole seconds replayed
    last: float  # latest sampled moment: the reference has no frame at its very end

    @property
    def name(self) -> str:
        return self.session.name


def review_segments(run_dir: Path) -> list[ReviewSegment]:
    """Every public recording of the run on the review timeline (one, at 0 s, for a single recording)."""
    from bench_builder.replay_compare_tools import MAX_SECONDS, recording_sessions

    segments, start = [], 0
    for session in recording_sessions(run_dir):
        recorded = recording_duration(session)
        duration = min(float(MAX_SECONDS), recorded)
        seconds = max(5, int(math.floor(duration)))
        segments.append(ReviewSegment(session, start, duration, seconds, max(0.0, min(float(seconds), recorded - 0.5))))
        start += math.ceil(duration) + 1
    return segments


def segment_fidelity_rows(segments: Sequence[ReviewSegment], window_seconds: float = 30.0,
                          policy: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The fidelity windows of every recording, each recording's windows on its own span."""
    return [row for segment in segments for row in fidelity_requirement_rows(
        segment.duration, window_seconds, policy, offset=segment.start, recording=segment.name)]


def _base_contract(run_dir: Path) -> Path | None:
    # Same precedence as BuilderProgressService._contract_with_lineage.
    for relative in ("public-inputs/video_agent/analysis/game_design.json", "progress-contract.json",
                     "candidate/game_design.json"):
        path = run_dir / relative
        if path.is_file():
            return path
    return None


def ensure_fidelity_additions(run_dir: Path, duration_seconds: float, window_seconds: float = 30.0, *,
                              segments: Sequence[ReviewSegment] | None = None) -> int:
    """Append the replay-fidelity windows to the run's requirement additions (idempotent).

    With ``segments`` (several recordings) the windows cover each recording on the review timeline."""
    import hashlib

    base = _base_contract(run_dir)
    if base is None or (duration_seconds <= 0 and not segments):
        return 0
    digest = hashlib.sha256(base.read_bytes()).hexdigest()
    path = run_dir / "requirement_additions.json"
    if path.is_file():
        additions = json.loads(path.read_text(encoding="utf-8-sig"))
        if additions.get("base_contract_sha256") != digest:
            return 0
    else:
        additions = {"schema_version": 1, "base_contract_sha256": digest, "revisions": []}
    if any(revision.get("id") == HARNESS_REVISION_ID for revision in additions["revisions"]):
        return 0
    contract = json.loads(base.read_text(encoding="utf-8-sig"))
    known = {row.get("id") for row in contract.get("observable_requirements", [])}
    for revision in additions["revisions"]:
        known.update(row.get("id") for row in revision.get("requirements", []))
    # How far replayed frames can line up with the reference decides the windows' pass mark.
    policy = fidelity_policy_for_run(run_dir, contract, DEFAULT_MIN_FIDELITY)
    windows = (segment_fidelity_rows(segments, window_seconds, policy) if segments
               else fidelity_requirement_rows(duration_seconds, window_seconds, policy))
    rows = [row for row in windows if row["id"] not in known]
    restyle = contract.get("restyle")
    for row in rows if restyle else []:
        row["acceptance"] += (f" This is a restyle in the look of {restyle['style']}: the same moment means the same "
                              "place, camera, action and HUD state; characters, vehicles, materials and lighting follow "
                              "the style references instead of the recording.")
    if not rows:
        return 0
    additions["revisions"].append({
        "id": HARNESS_REVISION_ID,
        "authorization": "Harness policy: recordings-backed builds are judged on whether the official replay "
                         "looks like the reference, not only on element presence.",
        "reason": "The base checklist verifies that elements and events exist; these windows require the replay "
                  "to look like the reference footage at the same timestamps.",
        "requirements": rows,
        **({"fidelity_policy": policy} if policy else {}),
    })
    path.write_text(json.dumps(additions, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(rows)


def is_fidelity_requirement(row: dict[str, Any]) -> bool:
    return str(row.get("id", "")).startswith(FIDELITY_PREFIX) or "fidelity_window" in row


# Review packet ----------------------------------------------------------------------------

def requirement_times(row: dict[str, Any], contract: Mapping[str, Any] | None = None) -> list[float]:
    """Reference timestamps cited by a requirement's evidence refs (``ev.r12.t31.5``).

    Given the contract, a ref without a time in its id (``ev.ov.design``) takes its evidence's
    ``timestamp_seconds``, and a row citing no evidence takes its target instances' evidence.
    """
    evidence, instances = evidence_indexes(contract)

    def cited(ref: Any) -> float | None:
        match = _TIME_REF.search(str(ref))
        return float(match.group(1)) if match else evidence_time(evidence.get(str(ref)))

    times = {t for ref in row.get("evidence_refs") or [] if (t := cited(ref)) is not None}
    if not times:
        times = {t for key in row.get("target_instance_ids") or []
                 if (t := cited((instances.get(str(key)) or {}).get("evidence_ref"))) is not None}
    window = row.get("fidelity_window")
    if isinstance(window, list) and len(window) == 2:
        times.update(float(t) for t in range(int(window[0]), int(window[1]) + 1, 5))
    return sorted(times)


def recording_duration(session: Path) -> float:
    """Length of the reference input trace in seconds."""
    metadata = json.loads((session / "session_metadata.json").read_text(encoding="utf-8"))
    for section in ("timing", "video"):
        value = (metadata.get(section) or {}).get("duration_seconds")
        if value:
            return float(value)
    last = 0
    for line in (session / "input.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            last = max(last, int(json.loads(line).get("time_ns", 0)))
    return last / 1e9


def pair_name(t: float) -> str:
    """The pair image of a moment: tenths of a second, or milliseconds for a time off that grid, so two
    evidence frames 0.033 s apart (50.833 and 50.867) never share one file."""
    return f"pair_{t:06.1f}.jpg" if abs(t - round(t, 1)) < 1e-6 else f"pair_{t:08.3f}.jpg"


def _render_pair(reference: Path, candidate: Path, at: float, offset: float, output: Path,
                 caption: str = "") -> tuple[Any, Any]:
    """Write the side-by-side pair; return both frames as metric thumbnails (None if undecodable).

    ``caption`` (the recording's name when a review covers several) goes before the time."""
    from PIL import Image, ImageDraw, ImageFont

    from bench_builder.replay_fidelity import grab, thumbnail

    frames = (grab(reference, at, _PAIR_SIZE), grab(candidate, at + offset, _PAIR_SIZE))
    width, height = _PAIR_SIZE
    image = Image.new("RGB", (2 * width + 6, height + 26), (14, 16, 20))
    for frame, x in zip(frames, (0, width + 6)):
        image.paste(Image.fromarray(frame) if frame is not None else Image.new("RGB", _PAIR_SIZE, (60, 0, 0)), (x, 26))
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=16)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    draw.text((8, 4), f"REFERENCE  {caption + '  ' if caption else ''}t={at:g}s", fill=(230, 232, 236), font=font)
    draw.text((width + 14, 4), f"BUILD (official replay)  t={at:g}s", fill=(252, 238, 10), font=font)
    image.save(output, quality=86)
    return tuple(thumbnail(frame) if frame is not None else None for frame in frames)


def _frame_metric(session: Path, reference: Path, duration: float, samples: Sequence[float],
                  frames: Mapping[float, tuple[Any, Any]]) -> dict[str, Any]:
    """Deterministic frame similarity of every sample pair, recorded beside the reviewers' scores."""
    from bench_builder import replay_fidelity

    try:
        scorer = replay_fidelity.reference_scorer(reference, session, duration,
                                                  {t: pair[0] for t, pair in frames.items()})
        scores = {}
        for t in samples:
            first, second = frames.get(t, (None, None))
            if first is not None and second is not None:
                scores[t] = round(scorer.compare(first, second)["score"], 3)
        return {**scorer.describe(), "samples": scores}
    except Exception as exc:  # noqa: BLE001 - the reviewers never depend on the metric
        return {"id": replay_fidelity.METRIC_ID, "error": f"{type(exc).__name__}: {exc}"[:300], "samples": {}}


def _segment_metric(segments: Sequence[ReviewSegment], references: Mapping[str, Path], samples: Sequence[float],
                    frames: Mapping[float, tuple[Any, Any]]) -> dict[str, Any]:
    """The frame metric per recording, each calibrated on its own reference, on the review timeline."""
    from bench_builder import replay_fidelity

    scores, recordings = {}, {}
    for segment in segments:
        end = segment.start + segment.seconds
        result = _frame_metric(segment.session, references[segment.name], segment.duration,
                               [t - segment.start for t in samples if segment.start <= t <= end],
                               {t - segment.start: pair for t, pair in frames.items() if segment.start <= t <= end})
        scores.update({segment.start + t: score for t, score in result.pop("samples").items()})
        recordings[segment.name] = result
    return {"id": replay_fidelity.METRIC_ID, "calibration": "reference per recording", "recordings": recordings,
            "samples": scores}


REPLAY_ATTEMPTS = 2
REPLAY_STALL_MS = 300  # healthy review replays dispatch inputs at most ~220 ms late


@dataclass(frozen=True)
class ReviewPacket:
    root: Path
    duration: float
    samples: tuple[float, ...]
    requirements: tuple[dict[str, Any], ...]
    fidelity_metric: Mapping[str, Any] | None = None
    context: str = ""
    # Set when the review covers several recordings; empty for one recording at 0 s.
    segments: tuple[ReviewSegment, ...] = ()
    # True when the build's look deliberately differs from the reference (an original-look brief or a
    # restyle): a moment's fidelity is then its space score alone.
    look_excused: bool = False
    # Build-versus-reference spatial measurements (spatial_compare), shown beside the reviews.
    spatial: Mapping[str, Any] | None = None


def build_review_packet(run_dir: Path, candidate: Path, output: Path, contract_rows: Sequence[dict[str, Any]],
                        *, sample_seconds: int = 5, align_videos: bool = False, desktop_browser: bool = False) -> ReviewPacket:
    """Replay the build like the evaluator does and pre-render every frame pair a reviewer needs."""
    from bench_builder.heavy_jobs import HeavyJobQueueTimeout, heavy_job

    def queued(message: str) -> None:
        print(message, file=sys.stderr, flush=True)
        write_review_status(output, "queued", message)

    # A round that failed after its replay (the reviewers broke) is run again by the Harness in the same
    # round folder: the finished replay and pairs are used again while the build has not changed.
    fingerprint = _packet_fingerprint(run_dir, candidate, contract_rows, sample_seconds)
    saved = _saved_packet(run_dir, output, fingerprint)
    if saved is not None:
        write_review_status(output, "replaying", "the build has not changed: using this round's finished replay")
        return saved
    try:
        with heavy_job(f"independent review packet {run_dir.parent.name}/{run_dir.name}", on_wait=queued,
                       max_wait_seconds=PACKET_QUEUE_LIMIT_SECONDS):
            write_review_status(output, "replaying")
            packet = _build_review_packet(run_dir, candidate, output, contract_rows, sample_seconds=sample_seconds,
                                          **({"align_videos": True} if align_videos else {}),
                                          **({"desktop_browser": True} if desktop_browser else {}))
    except HeavyJobQueueTimeout as exc:
        raise IndependentReviewError(str(exc)) from None
    try:
        (output / PACKET_NAME).write_text(json.dumps({
            "fingerprint": fingerprint, "duration": packet.duration, "samples": list(packet.samples),
            "context": packet.context, "look_excused": packet.look_excused}) + "\n", encoding="utf-8")
    except OSError:
        pass
    return packet


PACKET_NAME = "packet.json"


def _packet_fingerprint(run_dir: Path, candidate: Path, contract_rows: Sequence[dict[str, Any]],
                        sample_seconds: int) -> str:
    """What a packet is built from: the build's files (path, size, modification time; evidence folders
    and .git aside), the requirement rows and the recordings."""
    digest = hashlib.sha256(json.dumps(
        [list(contract_rows), [(s.name, s.start, s.seconds) for s in review_segments(run_dir)], sample_seconds],
        sort_keys=True, default=str).encode("utf-8"))
    for path in sorted(candidate.rglob("*")):
        relative = path.relative_to(candidate)
        if relative.parts[0] in ("verification", ".git", "node_modules") or not path.is_file():
            continue
        stat = path.stat()
        digest.update(f"{relative.as_posix()}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode("utf-8"))
    return digest.hexdigest()


def _saved_packet(run_dir: Path, output: Path, fingerprint: str) -> ReviewPacket | None:
    """The packet a failed attempt at this round left in ``output``, when it was built from the same things."""
    try:
        saved = json.loads((output / PACKET_NAME).read_text(encoding="utf-8"))
        if saved.get("fingerprint") != fingerprint or not (output / "replay.json").is_file():
            return None
        requirements = json.loads((output / "requirements.json").read_text(encoding="utf-8"))
        metric = json.loads((output / "fidelity_metric.json").read_text(encoding="utf-8"))
        spatial = (json.loads((output / "spatial.json").read_text(encoding="utf-8"))
                   if (output / "spatial.json").is_file() else None)
        samples = tuple(float(t) for t in saved["samples"])
        if not all((output / "pairs" / pair_name(t)).is_file()
                   for t in {*samples, *(t for row in requirements for t in row["times"])}):
            return None
        segments = review_segments(run_dir)
        return ReviewPacket(output, float(saved["duration"]), samples, tuple(requirements), metric,
                            str(saved.get("context") or ""), tuple(segments) if len(segments) > 1 else (),
                            look_excused=bool(saved.get("look_excused")), spatial=spatial)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _build_review_packet(run_dir: Path, candidate: Path, output: Path, contract_rows: Sequence[dict[str, Any]],
                         *, sample_seconds: int, align_videos: bool = False, desktop_browser: bool = False) -> ReviewPacket:
    from bench_builder.replay_compare_tools import ReplayCompareService, reference_video

    segments = review_segments(run_dir)
    if not segments:
        raise IndependentReviewError("no public recording session with an input trace is bound to this run")
    project = candidate / "index.html"
    if not project.is_file():
        raise IndependentReviewError("the build has no index.html to replay")
    several = len(segments) > 1
    service = ReplayCompareService(run_dir, candidate, align_videos=align_videos,
                                   **({"desktop_browser": True} if desktop_browser else {}))
    replays = {}
    # A replay_to that takes ``stall_ms`` answers a stalled replay right after it, before its comparisons.
    early = ({"stall_ms": REPLAY_STALL_MS}
             if "stall_ms" in inspect.signature(service.replay_to).parameters else {})
    for segment in segments:
        # Each recording replays its own trace from its own evaluator checkpoint.
        for attempt in range(1, REPLAY_ATTEMPTS + 1):
            report = service.replay_to(
                output / "replay" / segment.name if several else output / "replay", seconds=segment.seconds,
                every_seconds=max(sample_seconds, math.ceil(segment.seconds / 40)),
                **({"recording_id": segment.name} if several else {}), **early)
            lateness = report.get("max_input_lateness_ms")
            if lateness is None or float(lateness) <= REPLAY_STALL_MS:
                break
            at = report.get("worst_input_time_seconds")
            when = f" at recording time {at} s" if at is not None else ""
            if attempt == REPLAY_ATTEMPTS:
                raise IndependentReviewError(f"{segment.name}: inputs still {lateness} ms late after "
                                             f"{attempt} replays (limit {REPLAY_STALL_MS} ms){when}")
            # A host stall shifts the replay: GTA V review 31 (inputs up to 476 ms late while a test suite
            # ran) failed 23 rows that passed in the reviews either side of it.
            print(f"replay inputs ran up to {lateness} ms late{when}; replaying again", file=sys.stderr, flush=True)
            write_review_status(output, "replaying", f"inputs ran up to {lateness} ms late{when}; replaying again")
        video = Path(report["candidate_video"])
        if not video.is_absolute():
            video = candidate / video
        replays[segment.name] = (report, video, float(report.get("video_offset_seconds") or 0.0))
    references = {segment.name: reference_video(segment.session) or segment.session / "recording.mp4"
                  for segment in segments}
    pairs = output / "pairs"
    pairs.mkdir(parents=True, exist_ok=True)

    def locate(t: float) -> ReviewSegment:
        return next(segment for segment in reversed(segments) if segment.start <= t)

    def place(t: float, segment: ReviewSegment) -> float | None:
        # The reference has no frame at its very end (frame i starts at i / rate): a pair at the clip
        # length showed reviewers the red decode-failure placeholder, which they graded as a real frame.
        # Keep every pair inside the clip, as replay_compare does.
        local = t - segment.start
        return None if local > segment.seconds else segment.start + min(local, segment.last)

    # Evidence ids without a time in them (overview frames, design stills) resolve through the contract.
    base = _base_contract(run_dir)
    try:
        contract = json.loads(base.read_text(encoding="utf-8-sig")) if base else {}
    except (OSError, ValueError):
        contract = {}
    # Non-game stretches (title and logo cards) are not built, so no moment there is graded.
    excluded = non_game_intervals(contract)
    samples = tuple(sorted({t for segment in segments for t in (
        place(segment.start + float(local), segment) for local in range(0, segment.seconds + 1, sample_seconds))
        if not in_intervals(t, excluded)}))
    wanted = set(samples)
    requirements = []
    for row in contract_rows:
        if is_informational(row):
            continue  # the contract audit found it not visible in the reference: outside the completion gate
        bounds = _window_bounds(str(row["id"]))
        if bounds and not any(bounds[0] <= t <= bounds[1] for t in samples):
            # A window without a gradable moment (all of it non-game, or an old contract's sub-step tail)
            # is informational too: counted as missing, it kept every review from confirming.
            continue
        # Fidelity windows sit on their recording's span; other evidence times cite the first recording.
        own = None if several and is_fidelity_requirement(row) else segments[0]
        placed = (place(t, own or locate(t)) for t in requirement_times(row, contract))
        times = sorted({t for t in placed if t is not None and not in_intervals(t, excluded)})
        if row.get("style_refs") and not times:
            # A restyle row is judged across the clip: the build's frame every 30 s beside its references.
            times = [t for t in samples if t % 30 == 0] or list(samples[:1])
        for ref in row.get("style_refs") or []:
            source, target = run_dir / "public-inputs" / ref, output / ref
            if source.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        wanted.update(times)
        requirements.append({
            "id": row["id"], "category": row.get("category") or "uncategorized",
            "attribute": row.get("attribute") or row["id"], "acceptance": row.get("acceptance") or "",
            "times": times, "pairs": [f"pairs/{pair_name(t)}" for t in times], **audit_fields(row),
            **({"style_refs": list(row["style_refs"])} if row.get("style_refs") else {}),
        })

    def render(t: float) -> tuple[Any, Any]:
        segment = locate(t)
        _report, video, offset = replays[segment.name]
        return _render_pair(references[segment.name], video, t - segment.start, offset,
                            pairs / pair_name(t), segment.name if several else "")

    times = sorted(wanted)
    with ThreadPoolExecutor(max_workers=6) as pool:
        frames = dict(zip(times, pool.map(render, times)))
    if several:
        metric = _segment_metric(segments, references, samples, frames)
        duration = segments[-1].start + segments[-1].duration
        replay = {name: {k: v for k, v in report.items() if k != "how_to_read"}
                  for name, (report, _video, _offset) in replays.items()}
    else:
        metric = _frame_metric(segments[0].session, references[segments[0].name], segments[0].duration, samples, frames)
        duration = segments[0].duration
        replay = {k: v for k, v in replays[segments[0].name][0].items() if k != "how_to_read"}
    # Coarse, style-invariant 3D shape agreement per moment (depth maps); beside the reviewers, never a gate.
    if not metric.get("error") and os.environ.get(DEPTH_LAYOUT_ENV, "on").casefold() != "off":
        from bench_builder.layout_metric import depth_layout
        from bench_builder.spatial_compare import view_camera

        try:
            metric["depth_layout"] = depth_layout({t: pairs / pair_name(t) for t in samples},
                                                  output / "depth-layout",
                                                  camera=lambda t: view_camera(contract, t))
        except Exception as exc:  # noqa: BLE001 - the reviewers never depend on the metric
            metric["depth_layout"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}
        # An object detector on both halves: where things are and how they move, and whether the build's own
        # probe tells the truth. Detection on dark or stylised frames is patchy, so this is advisory too.
        try:
            from bench_builder.detect_compare import catalog_classes, detection_layout
            from bench_builder.spatial_compare import PROBE_NAME, load_probe_log

            classes = (catalog_classes(contract, base.parent.parent if base else None)
                       if os.environ.get(DETECT_LAYOUT_ENV, "off").casefold() == "on" else [])
            if classes and not several:
                probe_file = output / "replay" / PROBE_NAME
                metric["detect_layout"] = detection_layout(
                    {t: pairs / pair_name(t) for t in samples}, output / "detect-layout", classes,
                    probe_samples=load_probe_log(probe_file, replays[segments[0].name][2]) or None)
        except Exception as exc:  # noqa: BLE001
            metric["detect_layout"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}
    (output / "requirements.json").write_text(json.dumps(requirements, indent=1, ensure_ascii=False) + "\n",
                                              encoding="utf-8")
    (output / "replay.json").write_text(json.dumps(replay, indent=1) + "\n", encoding="utf-8")
    (output / "fidelity_metric.json").write_text(json.dumps(metric, indent=1) + "\n", encoding="utf-8")
    context = " ".join(part for part in (source_context(contract), timeline_context(segments) if several else "")
                       if part)
    for name, (report, _, _) in replays.items():
        scan = report.get("scene_frame_check")
        if scan and scan["unexpected_dark_frames"]:
            context += (f" In {name}, the replay scene was near black while the reference stayed lit in "
                        f"{scan['unexpected_dark_frames']} sampled frames. Inspect local recording windows "
                        f"{scan['windows']} (seconds) for missing or flickering geometry.")
    return ReviewPacket(output, duration, samples, tuple(requirements), metric, context,
                        tuple(segments) if several else (), look_excused=look_excused(contract),
                        spatial=_spatial_beside(run_dir, contract, replays, segments, output))


def look_excused(contract: Mapping[str, Any]) -> bool:
    """The build's look is deliberately its own (original-look brief) or another game's (restyle)."""
    return bool(contract.get("original_look") or contract.get("restyle"))


def _spatial_beside(run_dir: Path, contract: Mapping[str, Any], replays: Mapping[str, tuple[dict, Path, float]],
                    segments: Sequence[ReviewSegment], output: Path) -> dict[str, Any] | None:
    """Measured space (the build's scene probe against the contract's boxes and camera rigs) for the first
    recording; reported beside the reviews, never a gate. None when the build publishes no probe."""
    from bench_builder.spatial_compare import compare_run

    try:
        report, _video, _offset = replays[segments[0].name]
        probe = Path(report.get("probe_log") or "")
        from bench_builder.feel_track import run_feel_track

        result = compare_run(contract, probe if probe.is_file() else None, feel=run_feel_track(run_dir))
    except Exception as exc:  # noqa: BLE001 - the reviewers never depend on the measurement
        result = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    if result is not None:
        (output / "spatial.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return result


# Reviewers --------------------------------------------------------------------------------

REVIEWER_ATTEMPTS = 2  # an unreadable reply is asked again, a partial one again for the rows it skipped

def split_windows(packet: ReviewPacket, count: int) -> list[tuple[float, float, list[dict[str, Any]]]]:
    """Contiguous time windows, each grading an equal share of the requirements (ordered by time)."""
    timed = sorted((r for r in packet.requirements if r["times"]), key=lambda r: r["times"][0])
    untimed = [r for r in packet.requirements if not r["times"]]
    count = max(1, min(count, len(timed) or 1))
    # Chunk by count, not by time: many requirements share one timestamp, and time cuts
    # would pile them into a single reviewer.
    chunks = [timed[index * len(timed) // count:(index + 1) * len(timed) // count] for index in range(count)]
    chunks = [chunk for chunk in chunks if chunk] or [[]]
    starts = [0.0] + [chunk[0]["times"][0] for chunk in chunks[1:]]
    ends = starts[1:] + [packet.duration + 1]
    return [(start, max(end, start), chunk + (untimed if index == 0 else []))
            for index, (start, end, chunk) in enumerate(zip(starts, ends, chunks))]


def source_context(contract: Mapping[str, Any]) -> str:
    """What reviewers must know about the source beyond "same input trace, same moment"."""
    parts = []
    if contract.get("source_mode") == "cinematic":
        parts.append("The reference is an edited trailer, not a play session: the build's trailer mode plays the "
                     "same shots with scripted cameras and no input, so at each timestamp it should show that shot.")
    if contract.get("restyle"):
        parts.append(f"{contract['restyle']['reason']} So the left half of a pair says where and when: grade place, "
                     "camera, action, timing and HUD against it, and grade looks (characters, vehicles, buildings, "
                     "materials, grade) against the style references a requirement lists in style_refs, not against "
                     "the left frame.")
    original = contract.get("original_look")
    if isinstance(original, Mapping):
        parts.append("The build deliberately has its own look: " + str(original.get("reason") or "")
                     + " So the left half of a pair says where, when and how it is seen: grade place, layout, "
                     "camera, framing, the position, size and motion of things, timing, action and HUD against it. "
                     "Do not mark the build down because its characters, vehicles, buildings, signage or materials "
                     "look different from the reference's; a requirement about such a look passes when the build "
                     "shows its own equivalent in the same role, place and size.")
    intervals = non_game_intervals(contract)
    if intervals:
        spans = ", ".join(f"{a:g}-{b:g} s" for a, b in intervals)
        parts.append("Only the game itself is built from the video. Publisher, title and logo cards, platform marks, rating "
                     "badges, release dates and slogans are out of scope: never mark the build down for leaving "
                     "them out" + (f", and no frames are graded during the non-game shots ({spans})" if spans else "")
                     + ". Where a requirement mentions such content, grade only the game part.")
    return " ".join(parts)


def timeline_context(segments: Sequence[ReviewSegment]) -> str:
    """How several recordings share the review timeline, for the reviewers."""
    spans = "; ".join(f"{segment.name} {segment.start}-{segment.start + segment.seconds} s" for segment in segments)
    return ("This review covers several recordings. Each was replayed from its own checkpoint with its own input "
            "trace, and they are laid end to end on one review timeline, 1 s apart: pair file names give "
            "review-timeline seconds, and the REFERENCE label on each image names the recording and its own "
            "time. Compare every moment only with its own recording. Recordings on the timeline: " + spans + ".")


def _cross_window_evidence(row: Mapping[str, Any], start: float, end: float) -> bool:
    times = row.get("times") or []
    return len(times) > 1 and any(not start <= t < end for t in times)


RUBRIC_VERSION = "space-look-scores-scene-critic-2026-11-12"

# Moment anchors. Space and look are scored apart: one mixed score let a reviewer turn "simplified models in
# the right place" into a 1 (gpt-6-astra scored 31 of 49 GTA V moments 1 where Claude scored 2, same frames).
# The graders only score; what to change about the look is the scene critic's report (critic_prompt.md),
# which has no number of its own, so without this score looks would stop counting toward completion.
_MOMENT_RUBRIC = (
    "Give each sample two scores, 0-3, and score them independently. "
    "space (where, and seen how): 3 = the same place, camera position and direction, with the same subjects at "
    "the same screen positions and sizes doing the same thing; 2 = the same place and beat, with the camera and "
    "subjects roughly where the reference has them (an offset in angle, distance or position a viewer would "
    "forgive, or a simplified layout); 1 = the same area, but the camera, framing, layout or placement of "
    "subjects is clearly different, or a major subject is missing; 0 = a different place, blank or broken. "
    "look (what things are made of): 3 = models, materials, lighting and colour would pass for the reference; "
    "2 = recognisably the same kinds of things lit the same way, but simplified (low-poly, flat or tiled "
    "textures); 1 = placeholder shapes, surfaces with no identifiable material, or clearly different lighting "
    "or kinds of things; 0 = unreadable. Simplified models in the right place are space 3, look 2: never lower "
    "space for a look difference, nor look for a space difference.")


def _moment_rubric(packet: ReviewPacket) -> str:
    if not packet.look_excused:
        return _MOMENT_RUBRIC
    return (_MOMENT_RUBRIC + " This build's look deliberately differs from the reference (see above): score look "
            "for finish and for lighting that matches the reference's time of day and light direction, not for "
            "resemblance. Only space decides the moment's fidelity.")


def reviewer_prompt(packet: ReviewPacket, start: float, end: float, rows: list[dict[str, Any]], *,
                    samples: Sequence[float] | None = None, note: str = "") -> str:
    if samples is None:
        samples = [t for t in packet.samples if start <= t < end]
    return (
        "You are an independent QA reviewer for a AAA-quality web game built from a recorded game clip. You did not "
        "build it and have no stake in it. Be strict and concrete.\n\n"
        + REVIEWER_DISCIPLINE
        + (packet.context + "\n\n" if packet.context else "")
        + "The reference footage and the build's replay are driven by the same input trace, so at the same "
        "timestamp the build should show the same place, camera direction, objects and characters, similar "
        "lighting and clutter, and the same HUD state. Every image in pairs/ shows REFERENCE on the left and "
        "the BUILD (official replay) on the right at the time in its file name. Black rectangles in the "
        "reference are privacy masks; ignore them. Use the read-only file or image viewer to open the listed image "
        "paths directly; shell commands are denied.\n\n"
        f"YOUR WINDOW: {start:g} s to {end:g} s.\n"
        "This window limits only the sample scores in step 1. Each requirement "
        "in step 2 is assigned to you in FULL, including ALL its listed times and pair images outside "
        "this window. Those images are available and mandatory evidence, not out of scope. Do not "
        "grade a whole sequence from only its local portion.\n"
        f"1. Score every sample in your window: {', '.join('pairs/' + pair_name(t) for t in samples)}. "
        + _moment_rubric(packet) + " Name the single biggest gap.\n"
        "2. Grade each requirement below by opening its listed pair images. Read its acceptance text as a list "
        "of clauses (each claim it makes) and grade only those clauses. pass = every clause is true of the "
        "build at its listed times as the reference shows it. A difference the acceptance text does not "
        "mention (finer surface detail, exact shape or lettering, other objects, the surrounding scene, the "
        "spacing of things it does not position) never turns a pass into a partial: it belongs to other "
        "requirements and to the moment scores. partial = a clause is present or happening but crude, "
        "placeholder geometry, wrong in pose, value or position, late, barely visible, or right only at some "
        "times; fail = absent, or it never happens (something else happens instead). Requirements that depend "
        "on an earlier one count only if it happened, so do not use fail for something that happens "
        "imperfectly. Give a one-line reason citing what you saw and when. For every partial or fail, put the "
        'clause that is not met, quoted from the acceptance text, in "unmet". When a requirement lists several '
        'times and its verdict differs between them, add "times" with a verdict for each of its times (fail at '
        "a time = absent or not happening then). Do not excuse wrong framing, pose or detail when the "
        "requirement itself asks for it. A local requirement pass never implies that the whole scene matches.\n\n"
        + (note + "\n\n" if note else "")
        + "Reply with only one JSON object, no prose:\n"
        '{"samples":[{"t":0,"space":2,"look":1,"gap":"..."}],"requirements":[{"id":"...",'
        '"verdict":"pass|partial|fail","reason":"...","unmet":"quoted clause (partial/fail only)",'
        '"times":{"283.5":"fail","337.5":"pass"}}]}\n'
        'Every requirement id below must appear exactly once. For rows with "require_all_times": true, '
        'return a "times" verdict for EVERY listed time, even when all verdicts agree. For other rows '
        '"times" is optional unless verdicts differ.\n\n'
        "## Requirements\n\n"
        + json.dumps([{**{k: r[k] for k in ("id", "category", "attribute", "acceptance", "times", "pairs", "style_refs", "note")
                         if k in r},
                       **({"require_all_times": True} if _cross_window_evidence(r, start, end) else {})}
                      for r in rows if _window_bounds(r["id"]) is None],
                     ensure_ascii=False, indent=1)
    )


def parse_reviewer_reply(text: str) -> dict[str, Any]:
    """The last JSON object in the reviewer's reply (fenced or bare)."""
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    if not candidates and "{" in text:
        candidates = [text[text.find("{"):text.rfind("}") + 1]]
    for raw in reversed(candidates):
        # Reviewers sometimes leave a trailing comma in a long reply; that alone must not void it.
        for text_variant in (raw, re.sub(r",(\s*[}\]])", r"\1", raw)):
            try:
                data = json.loads(text_variant)
            except ValueError:
                continue
            if isinstance(data, dict) and ("requirements" in data or "samples" in data):
                return data
    for raw in reversed(candidates):
        salvaged = _salvage_reply(raw)
        if salvaged:
            return salvaged
    raise IndependentReviewError("reviewer reply did not contain the review JSON")


def _objects(text: str, start: int) -> list[str]:
    """The top-level {...} items of the JSON array opening at ``text[start]``, string-aware."""
    items, depth, begin, quoted, escaped = [], 0, -1, False, False
    for index in range(start + 1, len(text)):
        char = text[index]
        if quoted:
            escaped, quoted = (False, quoted) if escaped else (char == "\\", char != '"')
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth, begin = depth + 1, index if depth == 0 else begin
        elif char == "}":
            depth -= 1
            if depth == 0:
                items.append(text[begin:index + 1])
        elif char == "]" and depth == 0:
            break
    return items


def _salvage_reply(raw: str) -> dict[str, Any] | None:
    """A reply with one malformed item (``{"id":"x":"",...}``) keeps every item that does parse."""
    reply: dict[str, Any] = {}
    for key in ("samples", "requirements", "top_gaps"):
        match = re.search(rf'"{key}"\s*:\s*\[', raw)
        if not match:
            continue
        kept = []
        for item in _objects(raw, match.end() - 1):
            try:
                kept.append(json.loads(item))
            except ValueError:
                continue
        reply[key] = kept
    return reply if reply.get("requirements") or reply.get("samples") else None


@dataclass(frozen=True)
class ReviewerCommand:
    """How to start one fresh, read-only reviewer agent (acpx one-shot exec).

    ``model`` may carry an effort suffix such as ``claude-opus-5-5[max]``. ``acpx exec`` has no effort
    flag, so ``prepare`` writes it as the Claude adapter's project setting in the reviewer's directory.
    """

    acpx: tuple[str, ...]
    agent: str
    model: str | None = None
    timeout_seconds: int = 1800
    subscription_only: bool = False
    # Chosen per review by bench_builder.usage_policy; it overrides the model's effort suffix, which
    # then acts as the ceiling ("dynamic") or the exact value ("fixed").
    reasoning_effort: str = ""
    effort_policy: str = "dynamic"

    def argv(self, cwd: Path) -> tuple[str, ...]:
        model = (self.model or "").split("[", 1)[0].strip()
        return (*self.acpx, "--cwd", str(cwd), "--approve-reads", "--non-interactive-permissions", "deny",
                "--allowed-tools", "Read", "--format", "json", "--json-strict",
                *(("--model", model) if model else ()), self.agent, "exec", "--file", "-")

    def effort(self) -> str:
        if self.reasoning_effort:
            return self.reasoning_effort
        match = re.fullmatch(r"[^\[\]]+\[([a-z]+)\]", (self.model or "").strip())
        return match.group(1) if match else ""

    def session_argv(self, cwd: Path, *action: str) -> tuple[str, ...]:
        """``acpx <agent> <action>`` with this reviewer's flags, for the session-based Codex review."""
        model = (self.model or "").split("[", 1)[0].strip()
        return (*self.acpx, "--cwd", str(cwd), "--approve-reads", "--non-interactive-permissions", "deny",
                "--allowed-tools", "Read", "--format", "json", "--json-strict",
                *(("--model", model) if model else ()), self.agent, *action)

    def prepare(self, cwd: Path) -> None:
        if self.subscription_only:
            from bench_builder.harness_plugins.base import HarnessPluginError
            from bench_builder.subscription_auth import require_chatgpt_subscription

            if self.agent != "codex":
                raise IndependentReviewError("Subscription-only reviews require the Codex agent")
            try:
                require_chatgpt_subscription(cwd)
            except HarnessPluginError as exc:
                raise IndependentReviewError(str(exc)) from exc
        effort = self.effort()
        if not effort or self.agent != "claude":
            return
        settings = cwd / ".claude" / "settings.json"
        text = json.dumps({"effortLevel": effort}) + "\n"
        if settings.is_file() and settings.read_text(encoding="utf-8") == text:
            return
        settings.parent.mkdir(parents=True, exist_ok=True)
        # Parallel reviewers share one directory: replace atomically so none reads a partial file.
        temporary = settings.with_name(f".settings-{time.monotonic_ns()}.json")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(settings)


def _run_reviewer_process(argv: list[str], *, input: str, timeout: float, cwd: str,
                          env: Mapping[str, str] | None = None,
                          **_subprocess_run_options: Any) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` for reviewer agents, but a timeout stops the whole agent process tree."""
    from bench_builder.util.process import run_isolated

    return run_isolated(argv, timeout, input=input, cwd=cwd, env=env, check=False)


def _run_codex_reviewer_session(command: ReviewerCommand, cwd: Path, prompt: str,
                                runner: Callable[..., subprocess.CompletedProcess[str]],
                                process_options: Mapping[str, Any]) -> subprocess.CompletedProcess[str]:
    """``acpx exec`` cannot set an effort and Codex then uses its default (seen: "ultra"), so a Codex
    reviewer runs in a named one-off session whose effort is set before the prompt."""
    name = f"review-{uuid.uuid4().hex[:16]}"

    def control(*action: str) -> subprocess.CompletedProcess[str]:
        return runner(list(command.session_argv(cwd, *action)), input="", capture_output=True, text=True,
                      timeout=120, cwd=str(cwd), check=False, **process_options)

    created = control("sessions", "new", "--name", name)
    if created.returncode != 0:
        raise IndependentReviewError(f"reviewer session could not start: {(created.stderr or created.stdout)[-300:]}")
    try:
        effort = control("set", "reasoning_effort", command.effort(), "-s", name)
        if effort.returncode != 0:
            raise IndependentReviewError(
                f"reviewer effort {command.effort()} was refused: {(effort.stderr or effort.stdout)[-300:]}")
        return runner(list(command.session_argv(cwd, "prompt", "-s", name, "--file", "-")), input=prompt,
                      capture_output=True, text=True, timeout=command.timeout_seconds, cwd=str(cwd), check=False,
                      **process_options)
    finally:
        try:
            control("sessions", "close", name)
        except (OSError, subprocess.SubprocessError):
            pass


def run_reviewer(command: ReviewerCommand, cwd: Path, prompt: str,
                 runner: Callable[..., subprocess.CompletedProcess[str]] = _run_reviewer_process) -> dict[str, Any]:
    return parse_reviewer_reply(reviewer_reply(command, cwd, prompt, runner))


def reviewer_reply(command: ReviewerCommand, cwd: Path, prompt: str,
                   runner: Callable[..., subprocess.CompletedProcess[str]] = _run_reviewer_process) -> str:
    """One fresh reviewer's reply as text (graders answer JSON, the scene critic a Markdown report)."""
    from bench_builder.harness_plugins.acpx import _agent_message_text

    command.prepare(cwd)
    process_options = {}
    if command.subscription_only:
        from bench_builder.subscription_auth import subscription_environment
        process_options['env'] = subscription_environment(cwd)
    try:
        if command.agent == "codex" and command.effort():
            completed = _run_codex_reviewer_session(command, cwd, prompt, runner, process_options)
        else:
            completed = runner(list(command.argv(cwd)), input=prompt, capture_output=True, text=True,
                               timeout=command.timeout_seconds, cwd=str(cwd), check=False, **process_options)
    except subprocess.TimeoutExpired:
        raise IndependentReviewError(
            f"reviewer did not finish within {command.timeout_seconds} s and was stopped with its agent "
            "processes; the review round counts as failed") from None
    # acpx exits non-zero after any denied permission (reviewers sometimes try `ls`), even when
    # the turn ended normally; a finished turn with a valid review still counts.
    ended = '"stopReason":"end_turn"' in completed.stdout.replace(" ", "")
    reply = _agent_message_text(completed.stdout) or completed.stdout
    replies = cwd / "replies"
    replies.mkdir(exist_ok=True)
    (replies / f"{hashlib.sha256(prompt.encode()).hexdigest()[:10]}-{time.strftime('%H%M%S')}.txt").write_text(
        reply + (f"\n\n--- exit {completed.returncode}\n{completed.stderr[-2000:]}" if completed.returncode else ""),
        encoding="utf-8")
    if completed.returncode != 0 and not ended:
        raise IndependentReviewError(f"reviewer exited with {completed.returncode}: {completed.stderr[-300:]}")
    return reply


# Scene critic ------------------------------------------------------------------------------

CRITIC_PROMPT_FILE = Path(__file__).with_name("critic_prompt.md")
CRITIQUE_NAME = "CRITIQUE.md"
from bench_builder.usage_policy import DETAILS_MARK  # noqa: E402 - what follows it stays in the file
_FIRST_SECTION = re.compile(r"^[^\w\n]*modeling and materials[^\w\n]*$", re.I | re.M)


def critic_prompt(sheets: Sequence[str], asset_generator: bool = True) -> str:
    """The critic brief, word for word, followed by this review's facts: the sheets in order, and which
    lever is missing when the build has no asset generator (a fix it cannot carry out is no fix)."""
    return (CRITIC_PROMPT_FILE.read_text(encoding="utf-8").rstrip()
            + "\n\n---\n\n## This review\n\nThe comparison sheets, in order (open each with the read-only image "
            "viewer; shell commands are denied):\n\n"
            + "\n".join(f"{number}. `{path}`" for number, path in enumerate(sheets, 1))
            + ("" if asset_generator else "\n\nThis build has no asset generator: the asset lever is switched off. "
               "Give every [FIX] with the code lever.")
            + "\n\nReply with the report only, as Markdown.\n")


def scene_critique(output: Path, command: ReviewerCommand,
                   runner: Callable[[ReviewerCommand, Path, str], str] = reviewer_reply,
                   asset_generator: bool = True) -> str:
    """One reviewer reads every comparison sheet of this review's replay as two worlds and reports what
    differs (critic_prompt.md). Saved as CRITIQUE.md; raises when there are no sheets or no report."""
    sheets = [path.relative_to(output).as_posix() for path in sorted((output / "replay").glob("**/sheet-*.jpg"))]
    if not sheets:
        raise IndependentReviewError("the review's replay produced no comparison sheets")
    report = runner(command, output, critic_prompt(sheets, asset_generator)).strip()
    if len(report) < 200:
        raise IndependentReviewError("the scene critic returned no report")
    (output / CRITIQUE_NAME).write_text(report + "\n", encoding="utf-8")
    return report


def split_critique(report: str) -> tuple[str, str]:
    """(priorities, sections): the report up to its first lens section, and the rest."""
    match = _FIRST_SECTION.search(report)
    if match is None or match.start() < 40:
        return report[:3000], report[3000:]
    return report[:match.start()].rstrip(), report[match.start():]


# Verdicts ---------------------------------------------------------------------------------

def _score(value: Any) -> float | None:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    return score if 0 <= score <= 3 else None


def moment_score(space: float | None, look: float | None, look_excused: bool) -> float | None:
    """A moment's fidelity: its space score where the look is deliberately the build's own, otherwise the
    lower of space and look (simplified models in the right place stay a 2, as before the split)."""
    if space is None:
        return None
    return space if look_excused or look is None else min(space, look)


def _review_samples(reply: Mapping[str, Any], requested: Sequence[float],
                    look_excused: bool = False) -> dict[float, dict[str, Any]]:
    # Pair filenames and the reviewer prompt print timestamps to one decimal place (three off that grid).
    times = {round(t, 1): t for t in requested}
    times.update((round(t, 3), t) for t in requested)
    times.update((t, t) for t in requested)
    result = {}
    for item in reply.get("samples") or []:
        if not isinstance(item, Mapping):
            continue
        try:
            t = float(item["t"])
        except (KeyError, ValueError, TypeError):
            continue
        space, look = _score(item.get("space")), _score(item.get("look"))
        # A reply in the single-score form (older reviews, a reviewer ignoring the split) still counts.
        score = moment_score(space, look, look_excused) if space is not None else _score(item.get("score"))
        if t in times and score is not None:
            result[times[t]] = {"t": times[t], "score": score, "gap": str(item.get("gap", ""))[:300],
                                **({"space": space} if space is not None else {}),
                                **({"look": look} if look is not None else {})}
    return result


_WORD = re.compile(r"[a-z0-9]+")


def unscoped_downgrade(item: Mapping[str, Any], acceptance: str) -> bool:
    """A partial whose ``unmet`` clause is not (mostly) words of the requirement's acceptance text.

    Reviewers that grade the whole frame instead of the requirement downgrade passes to partial for details
    the text never asks for (gpt-6-astra did so for 104 of 254 GTA V rows Claude passed on the same frames,
    while fails agreed); naming the unmet clause makes that visible and lets the review ask again. A fail
    means the thing is absent, so the whole text is unmet and it is not checked."""
    if str(item.get("verdict", "")).lower() != "partial":
        return False
    words = [w for w in _WORD.findall(str(item.get("unmet") or "").casefold()) if len(w) > 2]
    if not words:
        return True
    known = set(_WORD.findall(acceptance.casefold()))
    return sum(w in known for w in words) / len(words) < 0.6


def _gap(gap: Mapping[str, Any]) -> dict[str, Any]:
    """A reviewer's top gap in the shape the feedback prints: text fields, and only times that are numbers
    (one "12-15" among them raised while the feedback was written and lost the whole graded round)."""
    times = gap.get("times")
    seconds = []
    for value in times if isinstance(times, (list, tuple)) else [times]:
        try:
            if isinstance(value, (int, float, str)) and not isinstance(value, bool) and math.isfinite(float(value)):
                seconds.append(float(value))
        except (ValueError, OverflowError):
            continue
    return {"title": str(gap.get("title") or "Gap")[:200], "times": seconds, "fix": str(gap.get("fix") or "")[:600]}


def merge_reviews(packet: ReviewPacket, replies: Sequence[dict[str, Any]], *, target_percent: int,
                  min_fidelity: float, dependencies: Mapping[str, Sequence[str]] | None = None) -> dict[str, Any]:
    known = {r["id"] for r in packet.requirements}
    times = {r["id"]: r["times"] for r in packet.requirements}
    acceptance = {r["id"]: str(r.get("acceptance") or "") for r in packet.requirements}
    metric = {round(float(t), 1): value for t, value in ((packet.fidelity_metric or {}).get("samples") or {}).items()}
    verdicts: dict[str, dict[str, Any]] = {}
    time_verdicts: dict[str, dict[float, str]] = {}
    samples: dict[float, dict[str, Any]] = {}
    gaps: list[dict[str, Any]] = []
    for reply in replies:
        for item in reply.get("requirements") or []:
            key, verdict = item.get("id"), str(item.get("verdict", "")).lower()
            if isinstance(key, str) and key in known and verdict in VERDICTS:
                verdicts[key] = {"verdict": verdict, "reason": str(item.get("reason", ""))[:400]}
                if verdict != "pass" and item.get("unmet"):
                    verdicts[key]["unmet"] = str(item["unmet"])[:300]
                if unscoped_downgrade(item, acceptance[key]):
                    verdicts[key]["unscoped"] = True
                time_verdicts[key] = parse_time_verdicts(item.get("times"), times[key])
                if time_verdicts[key]:
                    verdicts[key]["times"] = {time_key(t): value for t, value in sorted(time_verdicts[key].items())}
        for t, item in _review_samples(reply, packet.samples, packet.look_excused).items():
            samples[t] = item
            if metric.get(round(t, 1)) is not None:
                item["fidelity_metric"] = metric[round(t, 1)]
        gaps.extend(_gap(g) for g in reply.get("top_gaps") or [] if isinstance(g, dict))
    _derive_window_verdicts(packet, verdicts, samples, min_fidelity)
    counts = {verdict: sum(v["verdict"] == verdict for v in verdicts.values()) for verdict in VERDICTS}
    # A reviewer pass counts only when the prerequisite instances it relies on happened.
    passed, blocked = gate_passes({key: value["verdict"] for key, value in verdicts.items()}, dependencies or {},
                                  times, time_verdicts)
    for key, blockers in blocked.items():
        verdicts[key]["blocked_by"] = list(dict.fromkeys(blocker.requirement_id for blocker in blockers))
        verdicts[key]["blockers"] = [blocker.to_json() for blocker in blockers]
    counts["pass"] = len(passed)
    counts["blocked"] = len(blocked)
    counts["missing"] = len(known) - len(verdicts)
    confirmed_percent = round(100 * len(passed) / len(known), 1) if known else 0.0
    weighted_percent = weighted_percentage(packet.requirements, passed)
    categories = {}
    for row in packet.requirements:
        group = categories.setdefault(row.get("category") or "uncategorized",
                                      {"passed": 0, "total": 0, "unconfirmed_weight": 0.0})
        group["total"] += 1
        if row["id"] in passed:
            group["passed"] += 1
        else:
            group["unconfirmed_weight"] += requirement_weight(row)
    missing_samples = sorted(set(packet.samples) - samples.keys())
    scores = [s["score"] for s in samples.values()]
    fidelity_mean = round(sum(scores) / len(scores), 2) if scores else 0.0

    def mean_of(key: str) -> float | None:
        values = [s[key] for s in samples.values() if key in s]
        return round(sum(values) / len(values), 2) if values else None

    return {
        # Space (place, camera, layout, placement) and look (models, materials, light) apart; the
        # fidelity mean is space alone where the look is excused, otherwise the lower of the two per moment.
        "space_mean": mean_of("space"), "look_mean": mean_of("look"), "look_excused": packet.look_excused,
        "unscoped_downgrades": sorted(key for key, value in verdicts.items() if value.get("unscoped")),
        "schema": SCHEMA, "created_at": datetime.now(timezone.utc).isoformat(),
        "requirements": verdicts, "samples": sorted(samples.values(), key=lambda s: s["t"]), "top_gaps": gaps,
        "counts": counts, "categories": categories, "total": len(known), "confirmed_percent": confirmed_percent,
        # Rows no reviewer graded: they count as not confirmed and keep completion open, so the builder is told.
        "missing_requirements": sorted(known - verdicts.keys()),
        "weighted_confirmed_percent": weighted_percent,
        "fidelity_mean": fidelity_mean, "target_percent": target_percent, "min_fidelity": min_fidelity,
        # One gate: the weighted share (the plain percentage is reported beside it).
        "missing_samples": missing_samples,
        "confirmed": (weighted_percent >= target_percent and fidelity_mean >= min_fidelity
                      and bool(scores) and not missing_samples and not counts["missing"]),
        "fidelity_metric": _metric_beside_reviews(packet, metric, samples, verdicts)
        if packet.fidelity_metric is not None else None,
        **({"spatial": dict(packet.spatial)} if packet.spatial else {}),
    }


def _window_bounds(requirement_id: str) -> tuple[float, float] | None:
    match = re.fullmatch(re.escape(FIDELITY_PREFIX) + r"(\d+)-(\d+)", requirement_id)
    return (float(match.group(1)), float(match.group(2))) if match else None


def _derive_window_verdicts(packet: ReviewPacket, verdicts: dict[str, dict[str, Any]],
                            samples: Mapping[float, dict], min_fidelity: float) -> None:
    """A replay-fidelity window is the reviewers' moment scores averaged over it.

    Grading every window as "each frame must match" is unreachable for input-driven
    recreations (the recorded inputs do not determine the camera exactly), so the window
    passes when its mean moment score reaches ``min_fidelity`` and is partial from half of it.
    """
    for row in packet.requirements:
        bounds = _window_bounds(row["id"])
        if bounds is None:
            continue
        start, end = bounds
        scores = [s["score"] for s in samples.values() if start <= s["t"] <= end]
        if not scores:
            continue
        mean = sum(scores) / len(scores)
        # The contract audit may lower a window's pass mark to what replayed framing can reach.
        target = float(row.get("fidelity_target") or min_fidelity)
        verdict = "pass" if mean >= target else "partial" if mean >= target / 2 else "fail"
        previous = verdicts.get(row["id"], {}).get("verdict")
        verdicts[row["id"]] = {
            "verdict": verdict,
            "reason": f"Derived from the reviewers' {len(scores)} moment scores in {start:g}-{end:g} s: "
                      f"mean {mean:.2f}/3 (pass at {target:g}).",
            **({"reviewer_verdict": previous} if previous else {}),
        }


def _metric_beside_reviews(packet: ReviewPacket, metric: Mapping[float, float], samples: Mapping[float, dict],
                           verdicts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The deterministic frame metric beside the reviewers' grades; it never decides completion."""
    from bench_builder.replay_fidelity import spearman, window_summary

    rows = [{"t": t, "fidelity_metric": value} for t, value in sorted(metric.items())]
    windows = window_summary(rows, segment_fidelity_rows(packet.segments) if packet.segments
                             else fidelity_requirement_rows(packet.duration))
    for window in windows:
        start, end = window["window"]
        scores = [s["score"] for s in samples.values() if start <= s["t"] <= end]
        window["reviewer_mean"] = round(sum(scores) / len(scores), 2) if scores else None
        if window["id"] in verdicts:
            verdicts[window["id"]]["fidelity_metric"] = window["mean"]
            window["verdict"] = verdicts[window["id"]]["verdict"]
    paired = [(s["fidelity_metric"], s["score"]) for s in samples.values() if s.get("fidelity_metric") is not None]
    rho = spearman([m for m, _ in paired], [s for _, s in paired])
    depth = (packet.fidelity_metric or {}).get("depth_layout")
    if isinstance(depth, dict) and depth.get("samples"):
        from bench_builder.layout_metric import correlation_with

        depth = {**depth, "spearman_vs_space": correlation_with(depth["samples"], list(samples.values()))}
    return {**{k: v for k, v in (packet.fidelity_metric or {}).items() if k != "samples"},
            **({"depth_layout": depth} if isinstance(depth, dict) else {}),
            "mean": round(sum(metric.values()) / len(metric), 3) if metric else None, "windows": windows,
            "paired_samples": len(paired), "spearman_vs_reviewers": round(rho, 3) if rho is not None else None}


def _self_assessment(run_dir: Path) -> dict[str, str]:
    history = run_dir / "agent" / "progress" / "snapshots.jsonl"
    if not history.is_file():
        return {}
    lines = [line for line in history.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        return {}
    return {row["requirement_id"]: row["status"] for row in json.loads(lines[-1]).get("checks", [])}


def _blocker_text(blocker: Mapping[str, Any]) -> str:
    """One prerequisite instance that kept a pass from counting, for the builder's feedback."""
    at = f" at {float(blocker['time']):g} s" if blocker.get("time") is not None else ""
    if blocker.get("verdict") == "blocked" and blocker.get("because"):
        return f"`{blocker['id']}`{at}, which needs " + ", ".join(map(_blocker_text, blocker["because"]))
    state = {"fail": " (did not happen)", "ungraded": " (not graded)",
             "blocked": " (held back by its own prerequisites)"}.get(blocker.get("verdict"), "")
    return f"`{blocker['id']}`{at}{state}"


# Source footage inside a build ------------------------------------------------------------

_VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mkv", ".m4v", ".ogv", ".avi"}
_CODE_SUFFIXES = {".js", ".mjs", ".ts", ".html", ".htm", ".css"}
# Agent workspaces for evidence, not game content; third-party libraries define VideoTexture.
_NOT_GAME_CONTENT = {"node_modules", "verification", "candidate_screenshots", "reference_screenshots", "tools", ".git"}
_VENDOR_FILES = re.compile(r"^three(\.core|\.module|\.webgpu)?(\.min)?\.js$")
_FOOTAGE_PATTERNS = (
    (re.compile(r"<video\b", re.I), "a <video> element"),
    (re.compile(r"createElement\(\s*['\"]video['\"]", re.I), "a created <video> element"),
    (re.compile(r"\bVideoTexture\b"), "a VideoTexture"),
    (re.compile(r"reference_screenshots/|recording\.mp4|public-inputs/recordings"), "a path into the reference footage"),
    # Game code loading from the folders skipped above would hide footage there.
    # (inside a string literal: comments naming the tool that generated a file are fine).
    (re.compile(r"""['"`](?:\.{0,2}/)*(?:tools|verification|candidate_screenshots)/[^'"`\n]*['"`]"""),
     "files from an evidence or tools folder"),
)


def source_footage_findings(candidate: Path, limit: int = 10) -> list[str]:
    """Signs that a build shows reference footage instead of rendering it (a hard review failure).

    A recreation is rendered in real time; a video file, a <video> element or a VideoTexture in
    the game, or game code reading the reference recording or its frames, would let a build
    match the replayed frames without recreating anything. Evidence folders and vendored
    libraries are not game content.
    """
    findings: list[str] = []
    for path in sorted(candidate.rglob("*")):
        relative = path.relative_to(candidate)
        if not path.is_file() or path.is_symlink() or _NOT_GAME_CONTENT & set(relative.parts):
            continue
        suffix = path.suffix.casefold()
        if suffix in _VIDEO_SUFFIXES:
            findings.append(f"`{relative.as_posix()}` is a video file")
        elif suffix in _CODE_SUFFIXES and not _VENDOR_FILES.match(path.name) and "addons" not in relative.parts:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            findings.extend(f"`{relative.as_posix()}` uses {label}" for pattern, label in _FOOTAGE_PATTERNS
                            if pattern.search(text))
        if len(findings) >= limit:
            break
    return findings[:limit]


def review_history(reviews: Path, round_number: int, count: int = 2) -> list[dict[str, Any]]:
    """The requirement verdicts of the ``count`` reviews before ``round_number``, newest first."""
    history = []
    for number in range(round_number - 1, max(0, round_number - 1 - count), -1):
        try:
            history.append(json.loads((reviews / f"review-{number:03d}.json").read_text(encoding="utf-8"))["requirements"])
        except (OSError, ValueError, KeyError):
            continue
    return history


def requirement_sections(review: Mapping[str, Any], history: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every requirement the review did not confirm, with the reviewer's reason.

    The top gaps are a dozen summaries, but the rows are the score: shown only the summaries,
    builders left a missing sign or a wrong item description failing for many reviews. With two
    earlier reviews, rows none of them passed come first as real gaps. A row that passed in some
    of them is mostly reviewer or replay-timing variance, so it is named for checking, not rework.
    """
    current = review["requirements"]
    open_rows = [key for key, value in current.items() if value["verdict"] != "pass" and not value.get("blocked_by")]

    def row(key: str) -> str:
        return f"- `{key}` ({current[key]['verdict']}): {current[key]['reason']}"

    if len(history) < 2:
        return ["", "### Every requirement not confirmed in this review", "", *map(row, open_rows)] if open_rows else []
    earlier = {key: [past.get(key, {}).get("verdict") for past in history] for key in current}
    persistent = [key for key in open_rows if "pass" not in earlier[key]]
    regressed = [key for key in open_rows if "pass" in earlier[key]]
    steadied = [key for key, value in current.items()
                if value["verdict"] == "pass" and any(v not in (None, "pass") for v in earlier[key])]
    lines = []
    if persistent:
        lines += ["", f"### Not passing in any of the last {len(history) + 1} reviews (fix these first)", "",
                  *map(row, persistent)]
    if regressed:
        lines += ["", "### Not passing now but passed in an earlier review", "",
                  "Check each with replay_compare before changing it: it may have regressed, or this reviewer "
                  "judged it differently.", "", *map(row, regressed)]
    if steadied:
        lines += ["", "### Passing now but not in every earlier review", "",
                  "Leave these working; a feature should not be rebuilt because one reviewer marked it down: "
                  + ", ".join(f"`{key}`" for key in steadied)]
    return lines


def render_feedback(review: dict[str, Any], self_assessment: dict[str, str] | None = None,
                    history: Sequence[Mapping[str, Any]] = (), critique: str = "") -> str:
    """Markdown findings for the builder's next turn (``history``: earlier reviews' verdicts).

    With a scene ``critique`` its priorities follow the headline and ``DETAILS_MARK``: what comes after
    the mark (the critic's sections, every open requirement, the measurements) is read from the file."""
    # The frames' place-and-camera score is only spoken of when it is what keeps completion open.
    short = float(review.get("fidelity_mean") or 0) < float(review.get("min_fidelity") or 0)
    lines = [
        f"Reviewer confirmed {review['counts']['pass']} of {review['total']} requirements: weighted "
        f"{review['weighted_confirmed_percent']}% (target {review['target_percent']}%; "
        f"{review['confirmed_percent']}% unweighted)."
        + (f" The sampled moments score {review['fidelity_mean']}/3 against the reference (the lower of place "
           f"and look at each) and need {review['min_fidelity']}." if short else ""), "",
    ]
    priorities, sections = split_critique(critique) if critique else ("", "")
    if priorities:
        lines += ["### Scene: what the independent critic says to fix first", "", priorities, "", DETAILS_MARK, "",
                  "### Scene: the critic's findings", "", sections, ""]
    if review["top_gaps"]:
        lines += ["### Biggest gaps", ""]
    if review.get("missing_samples"):
        lines.insert(1, f"Review incomplete: {len(review['missing_samples'])} replay moments still have no grade.")
    if review.get("missing_requirements"):
        ungraded = review["missing_requirements"]
        lines.insert(1, f"Not graded by the reviewers (harness side, not your build): "
                        + ", ".join(f"`{key}`" for key in ungraded[:40])
                        + (f" and {len(ungraded) - 40} more" if len(ungraded) > 40 else "")
                        + ". They count as not confirmed and keep completion open until a review grades them; "
                        "nothing in the build needs to change for them.")
    if review.get("source_footage"):
        lines[1:1] = ["", "**Completion is refused: the build shows reference footage instead of rendering it.** "
                      "Remove every video file, <video> element, VideoTexture and read of the reference recording "
                      "or its frames; render those shots with models, materials, lights and cameras.",
                      *[f"- {item}" for item in review["source_footage"]]]
    categories = sorted(review.get("categories", {}).items(), key=lambda item: -item[1]["unconfirmed_weight"])
    open_counts = [
        f"{key} {group['total'] - group['passed']}/{group['total']} open ({group['unconfirmed_weight']:g} weight)"
        for key, group in categories if group["unconfirmed_weight"]
    ]
    if open_counts:
        lines.insert(1, "Open requirements by category, largest weighted gap first: " + ", ".join(open_counts))
    for gap in review["top_gaps"]:
        times = ", ".join(f"{float(t):g} s" for t in gap.get("times") or [])
        lines.append(f"- **{gap.get('title', 'Gap')}**" + (f" ({times})" if times else "") + f": {gap.get('fix', '')}")
    lines += requirement_sections(review, history)
    weak = [s for s in review["samples"] if s["score"] <= 1]
    if weak:
        lines += ["", "### Replay moments that do not look like the reference", ""]
        lines += [f"- {s['t']:g} s (score {s['score']:g}/3"
                  + (f": space {s['space']:g}, look {s['look']:g}" if "space" in s and "look" in s else "")
                  + f"): {s['gap']}" for s in weak]
    gate = review.get("space_gate") or {}
    if gate.get("status") == "fail":
        lines[1:1] = ["", "**Space first.** The measurements below say the build's space is not the source's yet: "
                      + "; ".join(gate["reasons"]) + ". Fix walls, room sizes, cameras and routes before models, "
                      "materials or lighting: every frame after a wrong wall is graded from the wrong spot."]
    lines[1:1] = play_feedback(review)
    lines += spatial_feedback(review.get("spatial"))
    lines += channel_feedback(review.get("channels"))
    if (review.get("replay_clock") or {}).get("note"):
        lines += ["", "### Frame rate", "", review["replay_clock"]["note"]]
    from bench_builder.controls_probe import controls_feedback

    lines += controls_feedback(review.get("controls"))
    from bench_builder.layout_metric import room_feedback

    lines += room_feedback((review.get("fidelity_metric") or {}).get("depth_layout"))
    from bench_builder.detect_compare import detection_feedback

    lines += _sure_detections(detection_feedback, (review.get("fidelity_metric") or {}).get("detect_layout"))
    from bench_builder.rule_probes import probe_feedback

    probes = (review.get("rule_probes") or {}).get("probes") or []
    if probes:
        lines += ["", "### Documented rules tested by script", "", *probe_feedback(probes)]
    blocked = [(key, v) for key, v in review["requirements"].items() if v.get("blocked_by")]
    if blocked:
        lines += ["", "### Passed on screen but not counted: a prerequisite did not happen", ""]
        lines += [f"- `{key}` needs " + ", ".join(
            map(_blocker_text, v.get("blockers") or [{"id": p} for p in v["blocked_by"]]))
            for key, v in blocked]
    disputed = [(key, v) for key, v in review["requirements"].items()
                if v["verdict"] != "pass" and (self_assessment or {}).get(key) == "passed"]
    if disputed:
        lines += ["", "### You reported these as passed; the reviewer did not", ""]
        lines += [f"- `{key}` ({v['verdict']}): {v['reason']}" for key, v in disputed]
    lines += ["", "Fix the gaps and verify against the reference with replay_compare before declaring completion "
              "again."]
    return "\n".join(lines)


CHANNELS = {"motion": "motion_check", "audio": "audio_check", "feedback": "feedback_check",
            "response": "response_check"}
_CHANNEL_WEAK = 0.7   # below this a channel is listed in the feedback. 1 is identical; an unrelated moment of
                      # the same source scores about 0.5, and half a second of lag alone costs about 0.25


def replay_channels(replay_json: Path) -> dict[str, dict[str, Any]]:
    """The motion and sound comparisons of the review's own replay (one recording, or the weakest of several)."""
    try:
        replay = json.loads(replay_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    reports = [replay] if "replayed_seconds" in replay else [r for r in replay.values() if isinstance(r, dict)]
    channels: dict[str, dict[str, Any]] = {}
    for name, key in CHANNELS.items():
        checks = [r[key] for r in reports if isinstance(r.get(key), dict)]
        scored = [c for c in checks if isinstance(c.get("score"), (int, float))]
        if scored:
            channels[name] = min(scored, key=lambda c: c["score"])
        elif checks:
            channels[name] = checks[0]
    return channels


PLAY_SHARE = 0.3   # of the completion percentage: how the build plays, measured, beside how it looks
PLAY_CEILINGS_FILE = Path(__file__).with_name("play_ceilings.json")


def play_ceilings() -> dict[str, float] | None:
    """What a known-answer (perfect) build scores on each play part, from ``play_ceilings.json``.

    ``{"motion": 0.9, "response": 0.95, ...}``: the raw number as the channel reports it (its ``score``; the
    share of passing checks for ``controls`` and ``rules``). Measured, never guessed: a recreation cannot
    reach 1 against film of another renderer, so without ceilings a perfect build's play score is unknown.
    None while the file is missing or unreadable: parts are then not rescaled and the play score is
    reported but does not decide completion."""
    try:
        data = json.loads(PLAY_CEILINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {str(name): float(value) for name, value in data.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 1}


def play_score(result: Mapping[str, Any]) -> dict[str, Any] | None:
    """How the build plays, from measurements alone, as parts in 0-1 and their mean.

    ``response`` (the picture's answer to each input), ``feedback`` (reactions to presses), ``motion`` and
    ``audio`` come from the review's replay; ``controls`` is the share of hands-on checks that pass and
    ``rules`` the share of scripted rule probes. A part the source sets no target for is left out. A part
    the source does set a target for but the build could not be measured on (the channel says
    ``build_unmeasured``; the controls probe ended in an error) counts as 0 and is named in ``unmeasured``:
    left out, a build scored higher for being unmeasurable. With ``play_ceilings`` each part is divided by
    what a perfect build scores on it. None when no part was measured."""
    from bench_builder.replay_compare_tools import PLAY_CHANNELS, play_parts

    channels = result.get("channels") or {}
    parts: dict[str, float] = play_parts({key: channels.get(name) for name, key in PLAY_CHANNELS.items()})
    unmeasured = [name for name in PLAY_CHANNELS if (channels.get(name) or {}).get("build_unmeasured") is True
                  and not isinstance(channels[name].get("score"), (int, float))]
    # The probe only runs for a contract whose player camera expects hands-on controls.
    controls = result.get("controls") or {}
    if controls.get("status") == "measured" and (controls.get("passed", 0) + controls.get("failed", 0)):
        parts["controls"] = controls.get("passed", 0) / (controls.get("passed", 0) + controls.get("failed", 0))
    elif controls.get("status") == "error":
        unmeasured.append("controls")
    parts.update(dict.fromkeys(unmeasured, 0.0))
    rules = result.get("rule_probes") or {}
    counts = rules.get("counts") or {}
    # A probe that could not be read because the build exposes no state is the build's omission, not a pass.
    blind = sum(1 for probe in rules.get("probes") or [] if probe.get("verdict") == "inconclusive"
                and "no window.__gameState" in str(probe.get("reason")))
    if counts.get("pass", 0) + counts.get("fail", 0) + blind:
        parts["rules"] = counts.get("pass", 0) / (counts.get("pass", 0) + counts.get("fail", 0) + blind)
    if not parts:
        return None
    ceilings = play_ceilings()
    if ceilings:
        # Channel ceilings are raw channel scores; play_parts puts them on the parts' own 0-1 scale.
        top = {**ceilings, **play_parts({key: {"score": ceilings[name]} for name, key in PLAY_CHANNELS.items()
                                         if name in ceilings})}
        parts = {name: min(1.0, value / top[name]) if top.get(name, 0) > 0 else value
                 for name, value in parts.items()}
    return {"score": round(sum(parts.values()) / len(parts), 3), "share": PLAY_SHARE,
            "parts": {name: round(value, 3) for name, value in sorted(parts.items(), key=lambda item: item[1])},
            "calibrated": ceilings is not None, **({"unmeasured": unmeasured} if unmeasured else {})}


def apply_play_score(result: dict[str, Any]) -> dict[str, Any]:
    """Count how the build plays in its completion percentage.

    The requirement list is written from frames, so almost all of it is about how the game looks (one
    contract: 267 rows, 2 about play). The measured play score takes ``PLAY_SHARE`` of the weighted
    percentage, so a build nobody can steer no longer completes on its pictures. Until the play score is
    calibrated (``play_ceilings``) the blended number is reported and the requirement percentage alone
    decides completion: uncalibrated, the blend kept the target out of reach of any build."""
    play = play_score(result)
    if play is None:
        return result
    looks = float(result.get("weighted_confirmed_percent") or 0.0)
    blended = round((1 - PLAY_SHARE) * looks + PLAY_SHARE * 100 * play["score"], 1)
    result.update(play=play, requirements_weighted_percent=looks, weighted_confirmed_percent=blended)
    result["confirmed"] = bool(
        (blended if play["calibrated"] else looks) >= float(result.get("target_percent") or 100)
        and float(result.get("fidelity_mean") or 0) >= float(result.get("min_fidelity") or 0)
        and result.get("samples") and not result.get("missing_samples")
        and not (result.get("counts") or {}).get("missing") and not result.get("source_footage"))
    return result


def three_scores(result: Mapping[str, Any]) -> dict[str, float | None]:
    """What a review reports: scene (the requirement list graded from frames, percent), control (how the
    build answers inputs and hands-on checks, 0-1) and audio (0-1, when the source has sound)."""
    parts = dict((result.get("play") or {}).get("parts") or {})
    audio = parts.pop("audio", None)
    return {"scene": result.get("requirements_weighted_percent", result.get("weighted_confirmed_percent")),
            "control": round(sum(parts.values()) / len(parts), 3) if parts else None, "audio": audio}


def play_feedback(result: Mapping[str, Any]) -> list[str]:
    """The headline: scene, control and audio, and how they make the completion percentage."""
    play = result.get("play")
    if not play:
        return []
    scores = three_scores(result)
    parts = ", ".join(f"{name} {value:.2f}" for name, value in play["parts"].items() if name != "audio")
    return ["", f"**Scene {scores['scene']:g}% · Control "
                + (f"{scores['control']:.2f}" if scores["control"] is not None else "not measured")
                + (f" · Audio {scores['audio']:.2f}" if scores["audio"] is not None else "")
                + f"** make completion {result['weighted_confirmed_percent']:g}% (scene counts "
                f"{round(100 * (1 - play['share']))}%, control and audio {round(100 * play['share'])}%). "
                + (f"Control, weakest first: {parts}. " if parts else "")
                + ("" if play.get("calibrated", True) else
                   "The control score is not calibrated against a known-answer build yet, so this review decides "
                   "completion on the scene alone. ")
                + ("Counted as 0 because the build could not be measured there: " + ", ".join(play["unmeasured"])
                   + ". " if play.get("unmeasured") else "")]


def replay_clock_of(replay_report: Path) -> dict | None:
    """How the review's replay was timed (see ``replay_compare_tools.replay_clock``); None without a report."""
    try:
        report = json.loads(replay_report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    reports = [report] if "replayed_seconds" in report else [r for r in report.values() if isinstance(r, dict)]
    clocks = [item["replay_clock"] for item in reports if isinstance(item, dict) and item.get("replay_clock")]
    if not clocks:
        return None
    return min(clocks, key=lambda clock: (clock.get("completed", True), clock.get("speed") or 0))


def channel_feedback(channels: Mapping[str, Any] | None) -> list[str]:
    """What the reviewers cannot see in still frames: how the picture moves and what the build sounds like."""
    lines: list[str] = []
    titles = {"motion": "How the picture moves (measured on both videos, six times a second)",
              "audio": "Sound (the source's sound track against what the page played)",
              "feedback": "Reactions to button presses (the picture right after each press, averaged per button)",
              "response": "Feel: how the picture answers each input (same inputs, measured on both videos)"}
    for name, check in (channels or {}).items():
        score = check.get("score")
        if name == "response":
            if check.get("worst"):
                lines += ["", f"### {titles[name]}", "",
                          f"Agreement {score:.2f} (1 = the same speeds and directions). Speeds are frame-widths "
                          "per second:" if isinstance(score, (int, float)) else "Speeds are frame-widths per second:",
                          ""] + [f"- {line}" for line in check["worst"][:8]]
            continue
        if name == "feedback":
            if check.get("missing"):
                lines += ["", f"### {titles[name]}", "",
                          "The source's picture answers these buttons; the build's does not, or far less often. "
                          "Give each press its visible reaction (a panel, a prompt, an animation, a flash) at the "
                          "moment of the press:", ""] + [f"- {line}" for line in check["missing"][:8]]
            continue
        if not isinstance(score, (int, float)):
            if name == "audio" and check.get("reason"):
                lines += ["", f"### {titles[name]}", "", f"- Not measured: {check['reason']}"]
            continue
        if score >= _CHANNEL_WEAK:
            continue
        lines += ["", f"### {titles[name]}", "", f"- Match {score:.2f} (1 = the same, about 0.5 = no more alike than an unrelated moment of the source)."]
        if name == "audio" and check.get("silent_build"):
            lines.append("- The build is silent; the source is not. " + str(check.get("reference") or "").split("\n")[0])
        lines += [f"- {row['start']:g}-{row['end']:g} s: {row['reason']}" for row in (check.get("worst") or [])[:6]
                  if isinstance(row, dict) and "reason" in row]
    return lines


def _sure_detections(feedback: Any, detected: Mapping[str, Any] | None, floor: float = 0.4) -> list[str]:
    """Detector feedback limited to rows found with confidence on both sides (and the probe audit and
    tracks): weaker detections are as likely to be the detector's mistake as the build's."""
    if not isinstance(detected, Mapping) or detected.get("status") != "measured":
        return []
    moments = {t: [row for row in rows if row.get("status") == "off"
                   and min(row.get("reference_confidence") or 0, row.get("build_confidence") or 0) >= floor]
               for t, rows in (detected.get("moments") or {}).items()}
    kept = {t: rows for t, rows in moments.items() if rows}
    flagged = [track for track in detected.get("tracks") or [] if track.get("flags")]
    audit = (detected.get("summary") or {}).get("probe")
    if not kept and not flagged and not (audit and audit.get("checked")):
        return []
    lines = feedback({**detected, "moments": kept, "tracks": flagged}, 6)
    # The detector's totals count its own misses as the build's; say what the list is instead.
    return [("Only objects the detector found with confidence in both frames are listed. Screen coordinates run "
             "0-1 from the top-left.") if line.startswith("Reference objects the build shows in place") else line
            for line in lines]


def grade_packet(packet: ReviewPacket, command: ReviewerCommand, reviewers: int,
                 reviewer_runner: Callable[[ReviewerCommand, Path, str], dict[str, Any]] | None = None,
                 ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[float, float, list[dict[str, Any]]]]]:
    """Fresh reviewers grade a packet in parallel time windows: (replies, failures, windows).

    Each window is asked again for rows and moments its reply skipped, and once more for partials that
    name no clause of their acceptance text; what is still ungraded after that is reported as missing."""
    reviewer_runner = reviewer_runner or run_reviewer
    windows = split_windows(packet, reviewers)
    failures: list[dict[str, Any]] = []

    def grade(indexed: tuple[int, tuple[float, float, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
        index, (start, end, rows) = indexed
        moments = [t for t in packet.samples if start <= t < end]
        replies: list[dict[str, Any]] = []
        note = ""
        asked_again: dict[str, dict[str, Any]] = {}
        for attempt in range(1, REVIEWER_ATTEMPTS + 1):
            try:
                reply = reviewer_runner(command, packet.root,
                                        reviewer_prompt(packet, start, end, rows, samples=moments, note=note))
            except IndependentReviewError as exc:
                failures.append({"window": index, "attempt": attempt, "error": str(exc)[:300]})
                continue
            note = ""
            sampled = _review_samples(reply, moments, packet.look_excused)
            asked = {row["id"] for row in rows if _window_bounds(row["id"]) is None}
            graded_items = [item for item in reply.get("requirements") or []
                            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in asked]
            required_times = {
                row["id"]: row["times"] for row in rows
                if _cross_window_evidence(row, start, end)
            }
            incomplete = {}
            for item in graded_items:
                times = required_times.get(item["id"])
                if times:
                    covered = parse_time_verdicts(item.get("times"), times)
                    missing = [time_key(t) for t in times if t not in covered]
                    if missing:
                        incomplete[item["id"]] = missing
            if incomplete:
                failures.append({"window": index, "attempt": attempt,
                                 "error": "cross-window evidence was not fully graded",
                                 "missing_times": incomplete})
                graded_items = [item for item in graded_items if item["id"] not in incomplete]
            # A downgrade that names no clause of its acceptance text is asked once more, with the rule
            # restated; on the last attempt it stands and is reported as unscoped.
            if attempt < REVIEWER_ATTEMPTS:
                acceptance = {row["id"]: str(row.get("acceptance") or "") for row in rows}
                unscoped = [item for item in graded_items
                            if unscoped_downgrade(item, acceptance.get(item["id"], ""))]
                if unscoped:
                    failures.append({"window": index, "attempt": attempt,
                                     "error": "downgrades without an unmet clause of the acceptance text",
                                     "ids": [item["id"] for item in unscoped]})
                    note = ("Re-grade these requirements. Your previous verdicts did not name a clause of "
                            "their acceptance text that the build fails; a requirement passes when every "
                            "clause of its own text holds, whatever else differs:\n" + "\n".join(
                                f"- {item['id']} ({item.get('verdict')}): you wrote unmet = "
                                f"{json.dumps(str(item.get('unmet') or ''))}" for item in unscoped))
                    graded_items = [item for item in graded_items if item not in unscoped]
                    asked_again.update((item["id"], item) for item in unscoped)
            replies.append({**reply, "samples": list(sampled.values()), "requirements": graded_items})
            moments = [t for t in moments if t not in sampled]
            # A reply that skips rows is asked again for just those (one skipped 16 rows, mostly passing ones).
            # Replay-fidelity windows are derived from the moment scores, never graded directly.
            graded = {item["id"] for item in graded_items if str(item.get("verdict", "")).lower() in VERDICTS}
            rows = [row for row in rows if row["id"] not in graded and _window_bounds(row["id"]) is None]
            if not rows and not moments:
                break
            failures.append({"window": index, "attempt": attempt,
                             "error": f"{len(rows)} requirements and {len(moments)} samples ungraded"})
        # A verdict that was asked again stands when the second ask failed or left the row out: an unscoped
        # partial is still a grade, and dropping it left the row missing, which no build could fix.
        graded = {item["id"] for reply in replies for item in reply["requirements"]
                  if str(item.get("verdict", "")).lower() in VERDICTS}
        kept = [item for key, item in asked_again.items() if key not in graded]
        if kept:
            replies.append({"samples": [], "requirements": kept})
        return replies

    with ThreadPoolExecutor(max_workers=len(windows)) as pool:
        graded = list(pool.map(grade, enumerate(windows)))
    return [reply for window_replies in graded for reply in window_replies], failures, windows


@dataclass(frozen=True)
class CandidateReviewHook:
    """``for_snapshot(goal_turn, commit, scene_only=False)``: a full review, or only the scene critic's
    (what the Harness asks for when it interrupts a turn whose scene has stopped improving)."""

    candidate: Path
    for_snapshot: Callable[..., Any]

    def __call__(self, goal_turn: int) -> Any:
        return self.for_snapshot(goal_turn, None)


def review_stop_reason(records: Sequence[Mapping[str, Any]], window: int) -> str:
    """Why reviewing should stop, given every review of the run, oldest first; "" while the score is still rising.

    The newest ``window`` reviews must average at least REVIEW_STOP_MIN_GAIN above the best earlier stretch of
    ``window``, the stretches counted back from the newest. It is checked once per ``window``, since checking after
    every review gives noise that many more chances to stop a build that is still rising. After a stop, a person's
    Continue gets ``window`` new reviews before the rule can stop the build again. A ``window`` of 0 switches it off.
    """
    if window < 1 or len(records) < 2 * window:
        return ""
    last_stop = max((index for index, record in enumerate(records) if record.get("stop_reason")), default=-1)
    fresh = len(records) - 1 - last_stop
    if fresh < window or fresh % window:
        return ""
    # Reviews from before the weighted score existed report only the plain one, and the two are not comparable.
    weighted = all(record.get("weighted_confirmed_percent") is not None for record in records)
    key = "weighted_confirmed_percent" if weighted else "confirmed_percent"
    scores = [float(record.get(key) or 0.0) for record in records]
    earlier = scores[:-window]
    best = max(sum(earlier[end - window:end]) / window for end in range(len(earlier), window - 1, -window))
    recent = sum(scores[-window:]) / window
    if recent >= best + REVIEW_STOP_MIN_GAIN:
        return ""
    return (f"the score stopped rising: the last {window} reviews average {recent:.1f}% "
            f"{'weighted' if weighted else 'confirmed'}, the best earlier {window} averaged {best:.1f}%")


def _review_history(reviews: Path) -> list[Mapping[str, Any]]:
    """Every retained review of the run, oldest first; an unreadable one is skipped."""
    records: list[Mapping[str, Any]] = []
    for path in sorted(reviews.glob("review-*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def make_completion_review(run_dir: Path, candidate: Path, command: ReviewerCommand, *,
                           target_percent: int = DEFAULT_TARGET_PERCENT,
                           min_fidelity: float = DEFAULT_MIN_FIDELITY, reviewers: int = 4,
                           sample_seconds: int = 5, align_videos: bool = False, desktop_browser: bool = False,
                           review_stop_window: int = DEFAULT_REVIEW_STOP_WINDOW,
                           reviewer_runner: Callable[[ReviewerCommand, Path, str], dict[str, Any]] = run_reviewer,
                           packet_builder: Callable[..., ReviewPacket] = build_review_packet,
                           critic_runner: Callable[[ReviewerCommand, Path, str], str] | None = None,
                           asset_generator: bool = True) -> CandidateReviewHook:
    """The Harness hook: replay, grade with fresh reviewers, and decide whether completion stands.

    Of the ``reviewers``, one is the scene critic (it needs every frame in one head, see critic_prompt.md)
    and the others grade the requirement list in time windows. ``scene_only`` runs the replay and the
    critic alone: no verdicts, no completion decision, a report in minutes."""
    # Injected graders (tests) do not start a real critic unless one is injected too.
    critic = critic_runner or (reviewer_reply if reviewer_runner is run_reviewer else None)
    from bench_builder.builder_progress import BuilderProgressService
    from gamedev_bench_harness import CompletionReview

    run_dir, candidate = run_dir.resolve(), candidate.resolve()
    # A pinned reviewer effort (model suffix or the review_effort option) is the dynamic policy's ceiling.
    review_pin = split_effort(command.model or "")[1] or command.reasoning_effort

    def review(goal_turn: int, snapshot_commit: str | None, scene_only: bool = False) -> Any:
        reviews = run_dir / "agent" / "reviews"
        if scene_only:
            number = len(list(reviews.glob("scene-*"))) + 1 if reviews.is_dir() else 1
            output = reviews / f"scene-{number:03d}"
        else:
            number = len(list(reviews.glob("review-*.json"))) + 1 if reviews.is_dir() else 1
            output = reviews / f"round-{number:03d}"
        output.mkdir(parents=True, exist_ok=True)
        try:
            if scene_only:
                return scene_round(goal_turn, number, output)
            return review_round(goal_turn, number, reviews, output, snapshot_commit)
        except BaseException as exc:
            write_review_status(output, "error", f"{type(exc).__name__}: {exc}"[:500])
            raise

    def build_packet(output: Path, rows: Sequence[dict[str, Any]]) -> ReviewPacket:
        return packet_builder(run_dir, candidate, output, rows, sample_seconds=sample_seconds,
                              **({"align_videos": True} if align_videos else {}),
                              **({"desktop_browser": True} if desktop_browser else {}))

    def scene_round(goal_turn: int, number: int, output: Path) -> Any:
        """The replay and the scene critic alone."""
        if critic is None:
            raise IndependentReviewError("no scene critic is configured")
        build_packet(output, [])
        write_review_status(output, "reviewing", "the scene critic is reading the comparison sheets")
        priorities, sections = split_critique(scene_critique(output, command, critic, asset_generator))
        feedback = "\n".join(["### Scene: what the independent critic says to fix first", "", priorities, "",
                              DETAILS_MARK, "", "### Scene: the critic's findings", "", sections])
        (output / "FEEDBACK.md").write_text(feedback + "\n", encoding="utf-8")
        write_review_status(output, "done", "scene critique")
        card = _scorecard_values(output / "replay.json")
        return CompletionReview(False, feedback, {"scene_only": True, "round": number, "goal_turn": goal_turn, **card})

    def review_round(goal_turn: int, round_number: int, reviews: Path, output: Path, snapshot_commit: str | None) -> Any:
        nonlocal command
        # Effort by distance to the target: cheap while far below it, careful when it can decide completion.
        effort = review_effort(reviews, target_percent, pinned=review_pin, policy=command.effort_policy)
        command = replace(command, reasoning_effort=effort.effort)
        contract, contract_digest = BuilderProgressService(run_dir).contract()
        started = time.monotonic()
        packet = build_packet(output, contract["observable_requirements"])
        graders = max(1, reviewers - 1) if critic else reviewers
        write_review_status(output, "reviewing", f"{min(graders, len(packet.requirements)) or 1} reviewers grading "
                                                 f"{len(packet.requirements)} requirements"
                                                 + (", one reading the scene" if critic else ""))
        critique, critic_error = "", ""
        with ThreadPoolExecutor(max_workers=1) as pool:   # the critic reads while the graders grade
            reading = pool.submit(scene_critique, output, command, critic, asset_generator) if critic else None
            replies, failures, windows = grade_packet(packet, command, graders, reviewer_runner)
            if reading is not None:
                try:
                    critique = reading.result()
                except Exception as exc:  # noqa: BLE001 - the verdicts stand without the critique
                    critic_error = f"{type(exc).__name__}: {exc}"[:300]
        if not replies:
            raise IndependentReviewError(f"every reviewer failed: {failures[-1]['error'] if failures else 'no reply'}")
        dependencies, _ = dependency_map(contract.get("requirement_dependencies"),
                                         (row["id"] for row in packet.requirements))
        result = merge_reviews(packet, replies, target_percent=target_percent,
                               min_fidelity=fidelity_pass_mark(contract["observable_requirements"], min_fidelity),
                               dependencies=dependencies)
        result.update(round=round_number, goal_turn=goal_turn, snapshot_commit=snapshot_commit,
                      contract_sha256=contract_digest, metric_revisions=contract.get("metric_revisions", []),
                      wall_seconds=round(time.monotonic() - started, 1),
                      reviewer={"agent": command.agent, "model": command.model, "windows": len(windows),
                                "effort": effort.effort, "effort_reason": effort.reason,
                                "rubric_version": RUBRIC_VERSION},
                      # Rows still ungraded after the second ask are counted as missing.
                      **({"reviewer_failures": failures} if failures else {}),
                      **({"scene_critique": CRITIQUE_NAME} if critique else {}),
                      **({"scene_critic_error": critic_error} if critic_error else {}))
        footage = source_footage_findings(candidate)
        if footage:
            result.update(source_footage=footage, confirmed=False)
        from bench_builder.spatial_compare import space_gate

        result["space_gate"] = space_gate(result.get("spatial"), (result.get("fidelity_metric") or {}).get("depth_layout"),
                                          reconstructed=(candidate / "splats.bin").is_file())
        channels = replay_channels(output / "replay.json")
        if channels:
            result["channels"] = channels
        clock = replay_clock_of(output / "replay.json")
        if clock:
            result["replay_clock"] = clock
        if os.environ.get(CONTROLS_PROBE_ENV, "on").casefold() != "off":
            # What a person at the mouse, keyboard or gamepad runs into; the replay only presses keys.
            from bench_builder import controls_probe

            mode, speed = controls_probe.camera_mode(contract)
            if mode is not None:
                try:
                    from bench_builder.feel_track import look_against_source, run_feel_track

                    result["controls"] = look_against_source(
                        controls_probe.run_controls_probe(candidate, output / "controls", mode=mode,
                                                          walk_speed_mps=speed), run_feel_track(run_dir))
                except Exception as exc:  # noqa: BLE001 - the probe never takes the review down with it
                    result["controls"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}
        if contract.get("rule_probes"):
            # Documented rules the recording never plays: scripted inputs from a checkpoint, judged on state.
            from bench_builder.rule_probes import merge_probe_results, run_probes

            try:
                result = merge_probe_results(result, run_probes(contract, candidate, output / "rule-probes"))
            except Exception as exc:  # noqa: BLE001 - probes never take the frame review down with them
                result["rule_probes"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        result = apply_play_score(result)
        if not result["confirmed"]:
            stop_reason = review_stop_reason([*_review_history(reviews), result], review_stop_window)
            if stop_reason:
                result["stop_reason"] = stop_reason
        # The graded review is saved before its feedback is written: a line that cannot be rendered must not
        # lose the round (and have the Harness replay and grade it all again).
        for name in (f"review-{round_number:03d}.json", "latest.json"):
            (reviews / name).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            feedback = render_feedback(result, _self_assessment(run_dir), review_history(reviews, round_number),
                                       critique)
        except Exception as exc:  # noqa: BLE001 - the verdicts stand; only their write-up is short
            feedback = (f"Reviewer confirmed {result['counts']['pass']} of {result['total']} requirements: weighted "
                        f"{result['weighted_confirmed_percent']}% (target {result['target_percent']}%). The detailed "
                        f"findings could not be written ({type(exc).__name__}: {exc}); every verdict and reason is in "
                        f"agent/reviews/review-{round_number:03d}.json.")
        (output / "FEEDBACK.md").write_text(feedback + "\n", encoding="utf-8")
        write_review_status(output, "done", "confirmed" if result["confirmed"] else "not confirmed")
        summary = {"round": round_number, **three_scores(result), "confirmed_percent": result["confirmed_percent"],
                   "contract_sha256": contract_digest, "metric_revisions": contract.get("metric_revisions", []),
                   "weighted_confirmed_percent": result["weighted_confirmed_percent"],
                   "fidelity_mean": result["fidelity_mean"], "counts": result["counts"],
                   "space_mean": result.get("space_mean"), "look_mean": result.get("look_mean"),
                   "space_gate": (result.get("space_gate") or {}).get("status"),
                   **({"play_score": result["play"]["score"],
                       "requirements_weighted_percent": result["requirements_weighted_percent"]}
                      if result.get("play") else {}),
                   **{f"{name}_score": check.get("score") for name, check in (result.get("channels") or {}).items()},
                   **({"controls_failed": result["controls"].get("failed")}
                      if (result.get("controls") or {}).get("status") == "measured" else {}),
                   "fidelity_metric_mean": (result["fidelity_metric"] or {}).get("mean")}
        return CompletionReview(bool(result["confirmed"]), "" if result["confirmed"] else feedback, summary,
                                stop_reason=str(result.get("stop_reason") or ""))

    return CandidateReviewHook(candidate, review)


def _scorecard_values(replay_report: Path) -> dict[str, float]:
    """The replay's own scene, control and audio numbers (replay_compare_tools.scorecard)."""
    try:
        replay = json.loads(replay_report.read_text(encoding="utf-8"))
        reports = [replay] if "replayed_seconds" in replay else [r for r in replay.values() if isinstance(r, dict)]
        values = reports[0]["scorecard"]["values"]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return {}
    return {name: values[name] for name in ("scene", "control", "audio") if isinstance(values.get(name), (int, float))}


def independent_review_enabled(options: Mapping[str, str], engine: str, run_dir: Path) -> bool:
    from bench_builder.replay_compare_tools import recording_sessions

    from bench_builder.workflow_features import option_on

    return (option_on(options, "independent_review")
            and engine.casefold() == "webgame" and bool(recording_sessions(run_dir)))


def prepare_independent_review(prompt: str, *, run_dir: Path, target_percent: int,
                               min_fidelity: float = DEFAULT_MIN_FIDELITY) -> str:
    """Add the replay-fidelity windows to the contract and tell the builder how completion is judged."""
    segments = review_segments(run_dir)
    several = len(segments) > 1
    ensure_fidelity_additions(run_dir, recording_duration(segments[0].session), segments=segments if several else None)
    policy = run_fidelity_policy(run_dir)
    min_fidelity = min(min_fidelity, float(policy["fidelity_target"])) if policy else min_fidelity
    return prompt + (
        "\n\n## Independent completion review\n\n"
        "When you declare the goal complete, the Harness replays your build with the public input trace (the "
        "evaluator's path) and fresh reviewers, who never see your notes, judge it. One reads every "
        "reference-versus-build comparison sheet as two worlds and reports what differs in models and materials, "
        "layout, lighting, motion and UI, with the cause and the fix for each; the others grade every requirement "
        "from frame pairs. The review reports three numbers: scene (the requirement list as graded), control (how "
        "the build answers the recorded inputs and hands-on checks) and audio. "
        + (f"The review replays all {len(segments)} public recordings, each from its own checkpoint, and lays them "
           "end to end on one review timeline (1 s apart); each `fidelity.replay.*` window names its recording and "
           "the seconds of it that it covers. " if several else "")
        + f"Completion is accepted only when scene and control together reach {target_percent}% and the sampled "
        f"moments score at least {min_fidelity:g}/3 on average (each moment is the lower of its place and its "
        "look: placeholder geometry and surfaces with no real material hold it down wherever they appear). "
        "Otherwise the findings come back to you and the goal continues; the critic's priorities are in your next "
        "prompt and everything else in `verification/latest-review.md`. Declaring the goal blocked starts the "
        "same review. You do not have to ask: while you work the Harness watches your replays, and when the "
        "scene score stops rising over several of them (or two hours pass unreviewed) it interrupts your turn "
        "with the critic's report." + (f" {policy['reason']}" if policy else "") + "\n"
        "\nProgress scoring under this review: a pass counts only when its prerequisites (game_design.json "
        "requirement_dependencies) happened: passed or partial. A failed or unreported prerequisite blocks it, "
        "and progress.blockedBy names the prerequisite and reference time it waits on. Report failed only when "
        "something did not happen; a present but imperfect one is partial. A check citing several reference "
        "times may add times, e.g. {\"337.5\": \"passed\", \"283.5\": \"failed\"}: requirements after 337.5 s then "
        "rely on the 337.5 s instance. progress.weightedPercentage weights story flow, controls and replay "
        "fidelity above HUD details; the completion target applies to both percentages.\n"
    )


def review_round_status(run_dir: Path) -> dict[str, Any] | None:
    """Progress of the newest review round: queued, replaying, reviewing, done or error."""
    for directory in sorted((run_dir / "agent" / "reviews").glob("round-*"), reverse=True):
        try:
            data = json.loads((directory / STATUS_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return {"round": int(directory.name.rsplit("-", 1)[-1]), "state": data.get("state"),
                    "message": data.get("message") or "", "updatedAt": data.get("updated_at")}
    return None


def latest_review_summary(run_dir: Path) -> dict[str, Any] | None:
    """Compact view of the newest independent review for progress displays."""
    path = run_dir / "agent" / "reviews" / "latest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    summary = {key: data.get(key) for key in ("round", "created_at", "confirmed", "confirmed_percent",
                                               "weighted_confirmed_percent", "fidelity_mean", "target_percent",
                                               "min_fidelity", "counts", "total")}
    summary["fidelity_metric_mean"] = (data.get("fidelity_metric") or {}).get("mean")
    summary["contract_sha256"] = data.get("contract_sha256")
    summary["metric_revisions"] = data.get("metric_revisions", [])
    from bench_builder.builder_progress import BuilderProgressService
    try:
        contract, digest = BuilderProgressService(run_dir).contract()
        if contract.get("metric_revisions") and data.get("contract_sha256") != digest:
            summary.update(confirmed=False, stale_metric=True, current_contract_sha256=digest)
    except (OSError, ValueError):
        summary.update(confirmed=False, contract_unavailable=True)
    return summary
