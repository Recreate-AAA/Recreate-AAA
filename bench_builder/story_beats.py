"""Story beats: a machine-checkable timeline derived from the Video Agent contract.

A beat is a discrete story event visible in the reference recording: an objective change, a
prompt or notification, a subtitle line, or a completed interaction. Each has a reference time
on the recording timeline (the frame that shows it) and a tolerance window: it may start up to
one sampling gap earlier, since the previous inspected frame bounds its onset, plus replay
jitter on both sides. Builds report beats as they happen through a tiny page contract
(``window.__gameBeats``); ``replay_compare`` stamps them with replay time and scores every
expected beat on time, early, late or missing, naming the first missed beat.

Derivation rules, the page contract and the report fields: docs/fast-verification.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

SCHEMA = "gamedevbench.beat-timeline.v1"
BEAT_LOG_SCHEMA = "gamedevbench.beat-log.v1"
CHECKPOINT_KIND = "checkpoint"
BASE_TOLERANCE_SECONDS = 3.0   # replay jitter: input lateness, frame pacing, physics drift
MAX_GAP_SECONDS = 30.0
ONSET_WINDOW_SECONDS = 8.0     # a checkpoint requirement's own frames this far back mark its onset
EVENT_SPAN_SECONDS = 15.0      # an unlisted event cited over a longer span is a state, not a beat
MERGE_SECONDS = 1.0            # text-less beats on the same targets this close are one beat
SHOT_TOLERANCE_SECONDS = 0.5   # a cinematic source's scripted cuts: frame pacing only
MIN_SEGMENT_SECONDS = 20.0     # a replay costs ~8 s of browser startup on top of its slice
TEXT_MATCH_RATIO = 0.75
_MIN_TEXT_CHARACTERS = 3
_UNEXPECTED_LIMIT = 20

_TIME_REF = re.compile(r"\.t(\d+(?:\.\d+)?)$")
_EVERY = re.compile(r"every\s+(\d+(?:\.\d+)?)\s*s\b")
_ARROW = re.compile(r"\s*(?:->|→)\s*")
_BEAT_CATEGORIES = {"gameplay", "ui", "temporal"}
_SUBTITLE_WORDS = {"subtitle", "subtitles", "caption", "captions", "line", "lines", "spoken"}
_PROMPT_WORDS = {"prompt", "prompts", "notification", "notifications", "notice", "banner", "popup", "tutorial",
                 "choice", "choices", "menu", "list", "call", "warning", "toast", "message", "alert", "feed"}
_OBJECTIVE_WORDS = {"objective", "objectives", "obj", "quest", "tracker", "mission", "goal"}
# Requirements about continuous behaviour or appearance are not beats, even when cited as events.
_STATE_WORDS = {"lead", "leads", "wait", "waits", "movement", "traversal", "visibility", "static", "unchanged",
                "persistence", "updates", "layout", "style", "glyph", "dim", "fade", "clock", "distance", "color",
                "colour", "placement", "population", "relocation", "camera", "ctrl", "countdown", "timer",
                "stamina", "navigation"}

# Installed into every replay page before its own scripts. A page reports a beat with
# ``(window.__gameBeats = window.__gameBeats || []).push({kind, text, id})``; the recorder stamps
# each push with performance.now() and survives the page replacing the array with its own.
BEAT_RECORDER_SCRIPT = r"""
(() => {
  if (window.__gameBeatLog) return;
  const log = [];
  const field = (value, limit) => value == null ? "" : String(value).slice(0, limit);
  const record = beat => {
    if (log.length >= 5000) return;
    const item = beat && typeof beat === "object" ? beat : {text: beat};
    log.push({kind: field(item.kind, 40), id: field(item.id, 200), text: field(item.text, 500),
              performance_ms: performance.now()});
  };
  // Entries already in the replaced array (a page copying it with slice()) are not new beats.
  const wrap = (beats, known) => {
    if (!beats.__gameBeatsRecorded) {
      const push = beats.push;
      Object.defineProperty(beats, "push", {configurable: true, writable: true,
        value: function (...items) { items.forEach(record); return push.apply(this, items); }});
      Object.defineProperty(beats, "__gameBeatsRecorded", {value: true});
      beats.forEach(item => { if (!known.has(item)) record(item); });
    }
    return beats;
  };
  let current = wrap([], new Set());
  Object.defineProperty(window, "__gameBeatLog", {value: log});
  Object.defineProperty(window, "__gameBeats", {configurable: true, enumerable: true,
    get: () => current, set: value => { if (Array.isArray(value)) current = wrap(value, new Set(current)); }});
})();
"""


# Contract ---------------------------------------------------------------------------------

def load_contract(run_dir: Path) -> dict[str, Any] | None:
    """The run's contract with requirement additions appended when they extend this base."""
    from bench_builder.independent_review import _base_contract

    base = _base_contract(run_dir)
    if base is None:
        return None
    try:
        raw = base.read_bytes()
        contract = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(contract, dict):
        return None
    rows = contract.get("observable_requirements") or contract.get("requirements") or []
    rows = list(rows) if isinstance(rows, list) else []
    additions_path = run_dir / "requirement_additions.json"
    try:
        additions = json.loads(additions_path.read_text(encoding="utf-8-sig")) if additions_path.is_file() else {}
        if isinstance(additions, dict) and additions.get("base_contract_sha256") == hashlib.sha256(raw).hexdigest():
            for revision in additions.get("revisions") or []:
                extra = revision.get("requirements") if isinstance(revision, dict) else None
                if isinstance(extra, list):
                    rows.extend(row for row in extra if isinstance(row, dict))
                if isinstance(revision, dict) and revision.get("amendments"):
                    from bench_builder.requirement_revisions import apply_amendments
                    apply_amendments(rows, revision["amendments"])
    except (OSError, ValueError):
        pass
    contract["observable_requirements"] = [row for row in rows if isinstance(row, dict) and row.get("id")]
    return contract


def _primary_video(contract: Mapping[str, Any]) -> str | None:
    videos = contract.get("input_videos")
    first = videos[0] if isinstance(videos, list) and videos and isinstance(videos[0], dict) else {}
    return first.get("id")


def _frames(contract: Mapping[str, Any], video: str | None) -> dict[str, dict[str, Any]]:
    """Evidence frames of the replayed video by id (a multi-video contract uses its first video)."""
    frames = {}
    for item in contract.get("evidence") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if video and item.get("video_id") not in (None, video):
            continue
        try:
            frames[item["id"]] = {"t": float(item["timestamp_seconds"]), "description": str(item.get("description") or "")}
        except (KeyError, TypeError, ValueError):
            continue
    return frames


def _ref_time(ref: Any, frames: Mapping[str, dict[str, Any]]) -> float | None:
    if ref in frames:
        return frames[ref]["t"]
    match = _TIME_REF.search(str(ref))
    return float(match.group(1)) if match else None


def _times(row: Mapping[str, Any], frames: Mapping[str, dict[str, Any]]) -> list[float]:
    """Cited frame times in citation order."""
    times = (_ref_time(ref, frames) for ref in row.get("evidence_refs") or [])
    return [t for t in times if t is not None]


class _Sampling:
    """How densely the reference was inspected around a time: the source of a beat's window."""

    def __init__(self, contract: Mapping[str, Any], frames: Mapping[str, dict[str, Any]], video: str | None):
        self.times = sorted({frame["t"] for frame in frames.values()})
        self.declared: list[tuple[float, float, float]] = []
        for interval in contract.get("interval_inventory") or []:
            if not isinstance(interval, dict) or (video and interval.get("video_id") not in (None, video)):
                continue
            steps = [float(match.group(1)) for region in interval.get("reviewed_regions") or []
                     for match in _EVERY.finditer(str(region))]
            try:
                if steps:
                    self.declared.append((float(interval["start_seconds"]), float(interval["end_seconds"]), min(steps)))
            except (KeyError, TypeError, ValueError):
                continue

    def window(self, t: float) -> list[float]:
        """[earliest, latest] reference-consistent time of a beat first seen in the frame at ``t``:
        it began after the previous inspected frame (an interval's declared "every N s" density
        caps that gap) and was visible at ``t``; both sides allow replay jitter."""
        earlier = [frame for frame in self.times if frame < t - 0.05]
        gap = t - earlier[-1] if earlier else t
        for start, end, step in self.declared:
            if start <= t <= end:
                gap = min(gap, step)
        gap = min(max(gap, 0.0), MAX_GAP_SECONDS)
        return [round(max(0.0, t - gap - BASE_TOLERANCE_SECONDS), 2), round(t + BASE_TOLERANCE_SECONDS, 2)]


# Text -----------------------------------------------------------------------------------------

def normalize_text(text: Any) -> str:
    """Casefolded letters and digits of any script, single-spaced ("JACKIE: Make moves!" → "jackie make moves")."""
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return " ".join(re.sub(r"[^\w ]+", "", re.sub(r"[\s\-_/]+", " ", text)).split())


def _text_weight(text: str) -> int:
    """Characters with wide (CJK) glyphs carry about a word each; count them double."""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text if not ch.isspace())


def text_matches(first: Any, second: Any) -> bool:
    a, b = normalize_text(first), normalize_text(second)
    return bool(a and b) and (a == b or SequenceMatcher(None, a, b).ratio() >= TEXT_MATCH_RATIO)


def _quote_spans(text: str) -> list[tuple[int, int]]:
    """Spans of quoted strings: single quotes first, else “…”/「…」/『…』, else straight double quotes.

    A single quote opens after a non-alphanumeric character and closes at the last quote before the
    next opening one, so apostrophes ('Target's', 'Try hackin' the door.') stay inside quotations.
    """
    starts = [i for i, ch in enumerate(text) if ch in "'‘" and (i == 0 or not text[i - 1].isalnum())
              and i + 1 < len(text) and not text[i + 1].isspace()]
    spans = []
    for k, start in enumerate(starts):
        limit = starts[k + 1] if k + 1 < len(starts) else len(text)
        ends = [i for i in range(start + 2, limit) if text[i] in "'’" and not text[i - 1].isspace()
                and (i + 1 == len(text) or not text[i + 1].isalnum())]
        if ends:
            spans.append((start + 1, ends[-1]))
    if spans:
        return spans
    spans = [(match.start() + 1, match.end() - 1) for match in re.finditer(r"“[^”]+”|「[^」]+」|『[^』]+』", text)]
    if spans:
        return spans
    straight = [i for i, ch in enumerate(text) if ch == '"']
    return [(a + 1, b) for a, b in zip(straight[::2], straight[1::2]) if b > a + 1]


def quoted_texts(text: str) -> list[str]:
    """On-screen strings quoted in a contract sentence ("'Follow Jackie.' appears")."""
    values = [text[a:b].strip() for a, b in _quote_spans(text)]
    return [value for value in values if sum(ch.isalnum() for ch in value) >= _MIN_TEXT_CHARACTERS]


def _sequence_items(observation: str) -> list[str | None] | None:
    """Item texts of an ordered list ("'A' -> 'B' -> dialogue choice -> 'C'"); None if not a list.

    Unquoted lists ("Objectives appear in order: A. -> B.") keep the plain item text; in a quoted
    list an unquoted item (a stage, not on-screen text) has no text.
    """
    chunks = [chunk.strip() for chunk in _ARROW.split(observation)]
    if len(chunks) < 2 or not all(chunks):
        return None
    quoted = [_quote_spans(chunk) for chunk in chunks]
    if any(quoted):
        items = [chunk[spans[0][0]:spans[0][1]].strip() if spans else None for chunk, spans in zip(chunks, quoted)]
    else:
        items = []
        for index, chunk in enumerate(chunks):
            if index == 0 and ":" in chunk:
                chunk = chunk.rsplit(":", 1)[1]
            chunk = re.sub(r"\s*\([^)]*\)\s*$", "", chunk).strip()
            letters = sum(ch.isalpha() for ch in chunk)
            items.append(chunk if letters and sum(ch.isalnum() for ch in chunk) >= _MIN_TEXT_CHARACTERS else None)
    # An arrow inside prose ("RAM 4/4 to 2/4 (bars 4 -> 2)") is not a list of on-screen texts.
    return items if sum(item is not None for item in items) >= 2 else None


# Derivation -------------------------------------------------------------------------------------

def _tokens(*values: Any) -> set[str]:
    return {token for value in values for token in re.findall(r"[a-z0-9]+", str(value or "").lower())}


def _kind(row: Mapping[str, Any], type_names: Mapping[str, str]) -> str | None:
    """objective / subtitle / prompt / interaction, from the requirement's own wording first,
    then gameplay category, then the object types it targets."""
    own = _tokens(row.get("id"), row.get("attribute"))
    targets = _tokens(*(f"{type_id} {type_names.get(type_id, '')}" for type_id in row.get("target_type_ids") or []))
    for words, category_fallback in ((own, True), (targets, False)):
        if words & _SUBTITLE_WORDS:
            return "subtitle"
        if words & _PROMPT_WORDS:
            return "prompt"
        if words & _OBJECTIVE_WORDS and "marker" not in words:
            return "objective"
        if category_fallback and row.get("category") == "gameplay":
            return "interaction"
    return None


def checkpoint_times(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Reference checkpoints placed on the recording at their earliest cited frame."""
    video = _primary_video(contract)
    frames = _frames(contract, video)
    placed = []
    for checkpoint in contract.get("reference_checkpoints") or []:
        if not isinstance(checkpoint, dict) or not checkpoint.get("id"):
            continue
        times = _times(checkpoint, frames)
        if times:
            placed.append({"id": str(checkpoint["id"]), "t": round(min(times), 3),
                           "phase": str(checkpoint.get("phase") or ""),
                           "description": str(checkpoint.get("description") or ""),
                           "requirement_ids": [str(r) for r in checkpoint.get("requirement_ids") or []]})
    return sorted(placed, key=lambda item: (item["t"], item["id"]))


def _beat(beat_id: str, kind: str, texts: Sequence[str], t: float, sampling: _Sampling, row: Mapping[str, Any],
          checkpoint_id: str | None = None, span: tuple[float, float] | None = None) -> dict[str, Any]:
    texts = list(dict.fromkeys(texts))
    return {"id": beat_id, "kind": kind, "text": max(texts, key=len) if texts else "", "texts": texts,
            "label": str(row.get("attribute") or row.get("id")), "t_ref": round(t, 3),
            "window_s": sampling.window(t), "requirement_ids": [str(row["id"])],
            "checkpoint_id": checkpoint_id,
            # Derivation-only fields, dropped from the timeline.
            "target_type_ids": [str(x) for x in row.get("target_type_ids") or []], "span": span or (t, t)}


def _sequence_beats(row: Mapping[str, Any], kind: str, frames: Mapping[str, dict[str, Any]], sampling: _Sampling,
                    notes: list[str]) -> list[dict[str, Any]] | None:
    for observation in row.get("expected_observations") or []:
        items = _sequence_items(str(observation))
        if items is not None:
            break
    else:
        return None
    times = _times(row, frames)
    if not times:
        return []
    if len(times) == len(items):
        paired = list(enumerate(times if times == sorted(times) else sorted(times)))
    else:
        # Without one frame per item only the ends are placed reliably.
        paired = [(0, min(times)), (len(items) - 1, max(times))]
        notes.append(f"{row['id']}: {len(times)} timed frames for {len(items)} items; only the first and last "
                     "items are timed")
    beats, previous = [], float("-inf")
    for index, t in paired:
        text = items[index]
        if not text:
            previous = t
            continue
        # The paired frame is when the item was seen; an earlier frame (after the previous item)
        # whose description quotes the same text moves the reference back to its onset.
        needle = normalize_text(text)
        if _text_weight(needle) >= 6:
            seen = [frame["t"] for frame in frames.values()
                    if previous < frame["t"] < t and needle in normalize_text(frame["description"])]
            t = min(seen, default=t)
        beats.append(_beat(f"{row['id']}#{index + 1}", kind, [text], t, sampling, row))
        previous = t
    return beats


def _merge(beats: list[dict[str, Any]], candidate: dict[str, Any]) -> bool:
    """Fold a requirement's beat into an existing beat for the same moment, preferring one of the
    same kind; True if merged. Text matches count anywhere in the requirement's cited span
    ('Hack the door.' is cited from the hint lines at 232.5 s to the change at 238.5 s)."""
    low, high = candidate["span"]
    low -= candidate["t_ref"] - candidate["window_s"][0]
    high += candidate["window_s"][1] - candidate["t_ref"]
    options = []
    for beat in beats:
        close = abs(beat["t_ref"] - candidate["t_ref"])
        same_text = any(text_matches(a, b) for a in beat["texts"] for b in candidate["texts"])
        same_targets = set(beat["target_type_ids"]) & set(candidate["target_type_ids"])
        if (same_text and low <= beat["t_ref"] <= high) or (
                same_targets and close <= MERGE_SECONDS and (not beat["texts"] or not candidate["texts"] or same_text)):
            options.append((beat["kind"] != candidate["kind"], close, len(options), beat))
    if not options:
        return False
    beat = min(options)[3]
    for requirement_id in candidate["requirement_ids"]:
        if requirement_id not in beat["requirement_ids"]:
            beat["requirement_ids"].append(requirement_id)
    if not beat["texts"] and candidate["texts"]:
        beat.update(texts=candidate["texts"], text=candidate["text"])
    return True


def derive_timeline(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Expected story beats and checkpoint times (see docs/fast-verification.md for the rules)."""
    video = _primary_video(contract)
    frames = _frames(contract, video)
    sampling = _Sampling(contract, frames, video)
    type_names = {str(item.get("type_id")): str(item.get("name") or "")
                  for item in contract.get("object_catalog") or [] if isinstance(item, dict)}
    rows = {str(row["id"]): row for row in contract.get("observable_requirements") or []
            if isinstance(row, dict) and row.get("id")}
    checkpoints = checkpoint_times(contract)
    notes: list[str] = []

    sequences: list[dict[str, Any]] = []
    sequence_ids = set()
    for row in rows.values():
        if row.get("category") in ("visual", "fidelity") or row.get("evidence_status", "observed") != "observed":
            continue
        kind = _kind(row, type_names)
        if kind is None:
            continue
        beats = _sequence_beats(row, kind, frames, sampling, notes)
        if beats is not None:
            sequence_ids.add(row["id"])
            sequences.extend(beats)

    def eligible(row: Mapping[str, Any]) -> str | None:
        if (row["id"] in sequence_ids or row.get("category") not in _BEAT_CATEGORIES
                or row.get("evidence_status", "observed") != "observed"
                or _tokens(row.get("id"), row.get("attribute")) & _STATE_WORDS):
            return None
        kind = _kind(row, type_names)
        if kind in ("objective", "subtitle") and not quoted_texts(" ".join(map(str, row.get("expected_observations") or []))):
            return None  # these are matched by their on-screen text
        return kind

    singles: list[dict[str, Any]] = []
    listed: dict[str, list[dict[str, Any]]] = {}
    for checkpoint in checkpoints:
        for requirement_id in checkpoint["requirement_ids"]:
            listed.setdefault(requirement_id, []).append(checkpoint)
    anchored = set()
    for requirement_id, owners in listed.items():
        row = rows.get(requirement_id)
        kind = eligible(row) if row else None
        if kind is None:
            continue
        texts = quoted_texts(" ".join(map(str, row.get("expected_observations") or [])))
        own = _times(row, frames)
        # A requirement's own frames place it near the checkpoints listing it; one cited only far
        # from a checkpoint is part of that state, not an event there (the rule below may time it).
        placed = []
        for checkpoint in owners:
            near = [t for t in own if checkpoint["t"] - ONSET_WINDOW_SECONDS <= t <= checkpoint["t"]]
            if near or not own:
                placed.append((checkpoint, min(near, default=checkpoint["t"])))
        for checkpoint, onset in placed:
            beat_id = requirement_id if len(placed) == 1 else f"{requirement_id}@{checkpoint['id']}"
            singles.append(_beat(beat_id, kind, texts, onset, sampling, row, checkpoint["id"],
                                 (min([onset, *own]), max([checkpoint["t"], *own]))))
            anchored.add(requirement_id)
    for row in rows.values():
        if row["id"] in anchored or row.get("evaluation_unit") != "event" or row.get("priority") not in (
                "critical", "important"):
            continue
        kind = eligible(row)
        times = _times(row, frames)
        if kind is None or not times or max(times) - min(times) > EVENT_SPAN_SECONDS:
            continue
        texts = quoted_texts(" ".join(map(str, row.get("expected_observations") or [])))
        singles.append(_beat(row["id"], kind, texts, min(times), sampling, row, span=(min(times), max(times))))

    beats = sorted(sequences, key=lambda beat: beat["t_ref"])
    for candidate in sorted(singles, key=lambda beat: (beat["t_ref"], beat["id"])):
        if not _merge(beats, candidate):
            beats.append(candidate)
    for beat in beats:
        beat.pop("target_type_ids")
        beat.pop("span")
    beats.extend(shot_beats(contract))
    beats.sort(key=lambda beat: (beat["t_ref"], beat["id"]))
    return {"schema": SCHEMA, "video_id": video, "checkpoints": checkpoints, "beats": beats, "notes": notes}


def shot_beats(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    """For a cinematic source, the cut into each shot: the build reports ``{kind: "shot", id}``.

    Cuts are scripted in trailer mode (no input), so only frame pacing separates them from the
    reference; the window is ``SHOT_TOLERANCE_SECONDS`` on either side.
    """
    if contract.get("source_mode") != "cinematic":
        return []
    beats = []
    for shot in contract.get("shot_list") or []:
        if shot.get("content") == "non_game":
            continue  # not built: the build shows black there (bench_builder.game_scope)
        try:
            t, shot_id = float(shot["start_seconds"]), str(shot["id"])
        except (KeyError, TypeError, ValueError):
            continue
        beats.append({"id": shot_id, "kind": "shot", "text": "", "texts": [], "label": f"cut to {shot_id}",
                      "t_ref": round(t, 3),
                      "window_s": [round(max(0.0, t - SHOT_TOLERANCE_SECONDS), 3), round(t + SHOT_TOLERANCE_SECONDS, 3)],
                      "requirement_ids": [], "checkpoint_id": shot_id})
    return beats


def segment_plan(checkpoints: Sequence[Mapping[str, Any]], beats: Sequence[Mapping[str, Any]], horizon: float,
                 min_segment_seconds: float = MIN_SEGMENT_SECONDS, tail_seconds: float = 2.0) -> list[dict[str, Any]]:
    """Checkpoint-to-checkpoint slices of [0, horizon) and the beats each one grades.

    The first slice starts from the evaluator's own startup; a checkpoint closer than
    ``min_segment_seconds`` to the previous boundary or to the horizon is skipped, so no slice is
    dominated by browser startup. Checkpoints sit at story transitions, so a beat belongs to the
    slice in which its window opens: the transition into a checkpoint's state must be played, not
    restored. Each slice replays past its end until its last beat's window has closed.
    """
    starts: list[tuple[float, str | None]] = [(0.0, None)]
    for checkpoint in sorted(checkpoints, key=lambda item: item["t"]):
        t = float(checkpoint["t"])
        if t - starts[-1][0] >= min_segment_seconds and horizon - t >= min_segment_seconds:
            starts.append((t, str(checkpoint["id"])))
    plan = [{"index": index, "start": start, "end": starts[index + 1][0] if index + 1 < len(starts) else horizon,
             "checkpoint": checkpoint, "beat_ids": []} for index, (start, checkpoint) in enumerate(starts)]
    for beat in beats:
        if beat["t_ref"] >= horizon:
            continue
        segment = next(item for item in reversed(plan) if item["start"] <= beat["window_s"][0])
        segment["beat_ids"].append(beat["id"])
        segment["replay_end"] = max(segment.get("replay_end", 0.0), beat["window_s"][1])
    for segment in plan:
        segment["replay_end"] = round(min(horizon, max(segment["end"], segment.get("replay_end", 0.0)) + tail_seconds), 3)
    return plan


# Page beats -------------------------------------------------------------------------------------

def write_page_beats(page: Any, path: Path) -> None:
    """Save the beats a replay page reported, in seconds since the replay started (never raises)."""
    try:
        data = page.evaluate("""() => ({
          start: window.__gamegymReplayState ? window.__gamegymReplayState.start : null,
          beats: (window.__gameBeatLog || []).slice()})""")
        start = data.get("start")
        beats = [{"kind": str(item.get("kind") or ""), "id": str(item.get("id") or ""), "text": str(item.get("text") or ""),
                  "t": None if start is None else round((float(item["performance_ms"]) - float(start)) / 1000, 3)}
                 for item in data.get("beats") or []]
        payload = {"schema": BEAT_LOG_SCHEMA, "replay_started": start is not None, "beats": beats}
    except Exception as exc:  # beat collection must never fail the replay itself
        payload = {"schema": BEAT_LOG_SCHEMA, "replay_started": False, "beats": [], "error": str(exc)[:500]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")


def load_beat_log(path: Path, offset: float = 0.0) -> list[dict[str, Any]] | None:
    """Reported beats placed on the recording timeline (``offset`` = where the replay started);
    beats reported before the replay started (page load, checkpoint restore) count as at its start.
    None when the replay wrote no beat log."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    beats = []
    for item in payload.get("beats") or []:
        if item.get("t") is None:
            continue
        local = float(item["t"])
        beats.append({"kind": str(item.get("kind") or ""), "id": str(item.get("id") or ""),
                      "text": str(item.get("text") or ""), "t": round(offset + max(0.0, local), 3),
                      "before_start": local <= 0})
    return beats


# Scoring ------------------------------------------------------------------------------------------

def _compatible(beat: Mapping[str, Any], emitted: Mapping[str, Any]) -> bool:
    if emitted["id"] and (emitted["id"] == beat["id"] or emitted["id"] in beat["requirement_ids"]):
        return True
    for text in beat["texts"]:
        if text_matches(emitted["text"], text):
            return True
        # Contracts sometimes quote just the opening clause of a long subtitle.
        if beat["kind"] == emitted["kind"] == "subtitle" and text.rstrip().endswith(("...", "…")):
            prefix = normalize_text(text)
            if len(prefix.split()) >= 3 and normalize_text(emitted["text"]).startswith(prefix + " "):
                return True
    return False


def _components(edges: Iterable[tuple[int, int]], expected: int) -> list[tuple[list[int], list[int]]]:
    parent = list(range(expected + max((j for _, j in edges), default=-1) + 1))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for i, j in edges:
        parent[find(i)] = find(expected + j)
    groups: dict[int, tuple[list[int], list[int]]] = {}
    for i, j in edges:
        group = groups.setdefault(find(i), ([], []))
        if i not in group[0]:
            group[0].append(i)
        if j not in group[1]:
            group[1].append(j)
    return list(groups.values())


def _align(beats: Sequence[Mapping[str, Any]], emitted: Sequence[Mapping[str, Any]], rows: list[int], cols: list[int],
           allowed: set[tuple[int, int]]) -> list[tuple[int, int]]:
    """Order-preserving matching that reaches the most beats, then minimises total time error.

    Repeated texts ('Follow Jackie.' three times) are matched in story order, so one late
    report cannot be credited to an earlier beat while a later one goes missing."""
    rows = sorted(rows, key=lambda i: beats[i]["t_ref"])
    cols = sorted(cols, key=lambda j: emitted[j]["t"])
    n, m = len(rows), len(cols)
    best = [[(0, 0.0)] * (m + 1) for _ in range(n + 1)]
    step = [[""] * (m + 1) for _ in range(n + 1)]
    for a in range(n + 1):
        for b in range(m + 1):
            if a == 0 and b == 0:
                continue
            options = []
            if a:
                options.append(((best[a - 1][b][0] + 1, best[a - 1][b][1]), "miss"))
            if b:
                options.append((best[a][b - 1], "skip"))
            if a and b and (rows[a - 1], cols[b - 1]) in allowed:
                error = abs(emitted[cols[b - 1]]["t"] - beats[rows[a - 1]]["t_ref"])
                options.append(((best[a - 1][b - 1][0], best[a - 1][b - 1][1] + error), "match"))
            best[a][b], step[a][b] = min(options, key=lambda option: option[0])
    pairs, a, b = [], n, m
    while a or b:
        move = step[a][b]
        if move == "match":
            pairs.append((rows[a - 1], cols[b - 1]))
            a, b = a - 1, b - 1
        elif move == "miss":
            a -= 1
        else:
            b -= 1
    return pairs


def _public(beat: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    item = {"id": beat["id"], "kind": beat["kind"], "text": beat["text"], "t_ref": beat["t_ref"],
            "window_s": beat["window_s"]}
    if not beat["text"]:
        item["label"] = beat["label"]
    item.update(extra)
    item["requirement_ids"] = beat["requirement_ids"]
    return item


def score_beats(expected: Sequence[Mapping[str, Any]], emitted: Sequence[Mapping[str, Any]] | None, *,
                horizon: float, unchecked_reason: str = "", unexpected_before: float | None = None,
                timeline: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Grade each expected beat (t_ref < horizon) against the beats a replay reported.

    Statuses: on_time (inside the beat's window), early, late, missing, and unchecked when the beat
    could not be judged: its window extends past the replayed horizon, or ``unchecked_reason``.
    Unmatched reports are listed as unexpected unless they match some beat of the whole
    ``timeline`` (a segment replaying a neighbour's beat), were made before the replay started
    (restored state), or at/after ``unexpected_before`` (a segment's tail belongs to the next one).
    """
    beats = [beat for beat in expected if beat["t_ref"] < horizon]
    reported = [item for item in emitted or [] if item.get("kind") != CHECKPOINT_KIND]
    instrumented = bool(emitted)
    matched: dict[int, int] = {}
    if instrumented and not unchecked_reason:
        allowed = {(i, j) for i, beat in enumerate(beats) for j, item in enumerate(reported) if _compatible(beat, item)}
        for rows, cols in _components(allowed, len(beats)):
            matched.update(_align(beats, reported, rows, cols, allowed))
    items = []
    for i, beat in enumerate(beats):
        if unchecked_reason or not instrumented:
            items.append(_public(beat, status="unchecked", reason=unchecked_reason or "the build reported no beats"))
            continue
        if i not in matched:
            if beat["window_s"][1] > horizon:
                items.append(_public(beat, status="unchecked", reason="its window extends past the replayed horizon"))
            else:
                items.append(_public(beat, status="missing", t_actual=None))
            continue
        t = reported[matched[i]]["t"]
        low, high = beat["window_s"]
        status = "on_time" if low <= t <= high else ("late" if t > high else "early")
        items.append(_public(beat, status=status, t_actual=t, delta_s=round(t - beat["t_ref"], 2)))
    used = set(matched.values())
    unexpected = [{"t": item["t"], "kind": item["kind"], "id": item["id"], "text": item["text"]}
                  for j, item in enumerate(reported) if j not in used and not item.get("before_start")
                  and (unexpected_before is None or item["t"] < unexpected_before)
                  and not any(_compatible(beat, item) for beat in timeline or ())]
    return summarize(items, instrumented=instrumented, unexpected=unexpected,
                     beats_after_horizon=sum(1 for beat in expected if beat["t_ref"] >= horizon))


def summarize(items: list[dict[str, Any]], *, instrumented: bool, unexpected: list[dict[str, Any]],
              beats_after_horizon: int = 0) -> dict[str, Any]:
    counts = {status: 0 for status in ("on_time", "early", "late", "missing", "unchecked")}
    for item in items:
        counts[item["status"]] += 1
    first = {status: next((item for item in items if item["status"] == status), None) for status in ("missing", "late")}
    return {"instrumented": instrumented, "summary": {"expected": len(items), **counts},
            "first_missed": first["missing"], "first_late": first["late"], "items": items,
            "unexpected": unexpected[:_UNEXPECTED_LIMIT], "unexpected_count": len(unexpected),
            "beats_after_horizon": beats_after_horizon}
