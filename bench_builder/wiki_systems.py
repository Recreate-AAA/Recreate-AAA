"""What Wiki research has to deliver: the systems table, the maps item, and their coverage.

Reading articles is not the result of Wiki research; rules a builder implements and a review tests are.
A job that enables research pins ``wiki_systems_version`` in its input manifest, and its
``game_design.json.wiki_research`` then carries two deliverables:

``systems``  One row per game system the recording uses. A row names what in the recording belongs to
             it (``inputs`` from the input trace, ``type_ids`` of HUD elements and other catalog types),
             what the Wiki says about it (``wiki_says``: the rule, numbers, timing, costs) and its
             outcome: ``requirement_ids`` (requirements that cite the Wiki, with a rule probe), or
             ``not_adopted: {reason, detail}``. A reason is checked against the research record:
             ``not_documented`` names searches that were run for the system, ``version_conflict`` quotes
             the conflicting passage, ``out_of_scope`` names pages read or searches run, ``no_access``
             needs a recorded failure or a reached page limit.
``maps``     ``{status: "found"}`` with a saved Wiki image cited by a place or a requirement, or
             ``{status: "none_found", pages: [...]}`` naming the read pages that were searched.
``subjects`` One row per character (catalog types of an actor category) and place the recording shows,
             with the fully read articles about it (``pages``) and the sections of them that do not bear on
             the recording (``skip``, with a reason), or ``not_adopted`` (not_documented with its searches).
``checklist`` One row per list item on the subjects' articles: a move, an attack, a phase, an AI habit, a
             number, quoted in ``source_refs``, and carried by ``requirement_ids`` (one of which has a scored
             rule probe, or says why it cannot) or ``not_adopted: {reason, detail}``. A list item outside
             the skipped sections that no row quotes keeps the analysis pending, so a move list cannot be
             summed up in one sentence.

``coverage`` reports both: rows by outcome, inputs and HUD types without a row, pages read against the
limit, systems with no page read, probes, and what is still open. Open items are ``pending`` for the
Video Agent's status check; judgement calls (nothing adopted, unused pages) are ``advice`` and never
block. Whether a quoted passage supports a rule is left to source review, as for every Wiki citation.

Packages without the pin (older analyses, rubric authoring) are not checked.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence
from urllib.parse import unquote, urlsplit

from .wiki_storage import read_json

VERSION = 1
PIN = "wiki_systems_version"
REASONS = ("not_documented", "version_conflict", "out_of_scope", "no_access")
MAP_STATUSES = ("found", "none_found")
# Listed images whose caption, alt text, section or file name says one of these are map candidates.
_MAP_WORDS = re.compile(r"(?i)(?<![a-z])(?:mini-?map|maps?|floor[ _-]?plans?|layouts?|blueprints?|schematics?|diagrams?)(?![a-z])")
_ROW_LINES = 12   # open rows listed one per line; the rest are counted
_LISTED = 30      # ids listed in a report before "…"
# Catalog categories of the game's characters: each needs a checklist subject.
ACTOR_CATEGORIES = ("character", "enemy", "boss", "npc", "creature", "animal", "player")
SKIP_REASONS = ("out_of_scope", "version_conflict")
_ITEM_CHARS = 12      # list items shorter than this are navigation
_QUOTE_CHARS = 40     # a quote inside a longer list item covers it from this length on
_ITEM_LINES = 10      # uncovered list items listed in pending before "…"


def required(package: Path | str) -> bool:
    """Whether this package's analysis owes the systems table: research enabled and the version pinned."""
    package = Path(package)
    try:
        manifest = json.loads((package / "input-manifest.json").read_text(encoding="utf-8"))
        config = read_json(package / "wiki" / "config.json", {})
    except (OSError, ValueError):
        return False
    return (isinstance(manifest, dict) and PIN in manifest
            and isinstance(config, dict) and config.get("enabled") is True)


# Inputs the recording uses ------------------------------------------------------------------

def recordings_root(package: Path | str) -> Path:
    """The folder whose ``recordings/`` holds the input traces: the package itself, or the task folder
    it sits in (a video task keeps ``recordings/`` beside ``video_agent/``)."""
    package = Path(package)
    return next((root for root in (package, package.parent) if (root / "recordings").is_dir()), package)


def _recordings(package: Path) -> Iterator[Path]:
    folder = recordings_root(package) / "recordings"
    if folder.is_dir():
        yield from (path for path in sorted(folder.iterdir()) if (path / "input.jsonl").is_file())


def _trace_inputs(folder: Path) -> list[dict[str, Any]]:
    labels: dict[str, Mapping[str, Any]] = {}
    try:
        controls = json.loads((folder / "nitrogen" / "controls.json").read_text(encoding="utf-8"))
        labels = {str(item.get("code")): item for item in controls.get("inputs") or [] if isinstance(item, dict)}
    except (OSError, ValueError, AttributeError):
        pass
    found: dict[str, dict[str, Any]] = {}
    down: dict[str, float] = {}
    with (folder / "input.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind, at = str(event.get("event") or ""), float(event.get("time_ns") or 0) / 1e9
            if kind in ("key_press", "key_release"):
                name = str(event.get("code") or event.get("key") or "")
            elif kind in ("mouse_press", "mouse_release"):
                name = f"Mouse{event.get('button', 0)}"
            elif kind in ("mouse_move", "wheel"):
                name = kind
            else:
                continue
            if not name or event.get("repeat"):
                continue
            if kind.endswith("_release"):
                if name in down and name in found:
                    found[name]["held_seconds"] += max(0.0, at - down.pop(name))
                continue
            entry = found.setdefault(name, {"input": name, "count": 0, "held_seconds": 0.0, "first_seconds": []})
            entry["count"] += 1
            if kind.endswith("_press"):
                down[name] = at
                key = str(event.get("key") or "")
                if key and key != name:
                    entry["key"] = key
            if len(entry["first_seconds"]) < 3:
                entry["first_seconds"].append(round(at, 1))
    for name, entry in found.items():
        label = labels.get(name) or {}
        if label.get("id"):
            entry["pad"] = str(label["id"])
        if label.get("label"):
            entry["label"] = str(label["label"])
        if name in ("mouse_move", "wheel"):
            entry.pop("held_seconds")
        else:
            entry["held_seconds"] = round(entry["held_seconds"], 1)
    return sorted(found.values(), key=lambda entry: -entry["count"])


def used_inputs(package: Path | str) -> list[dict[str, Any]]:
    """Every input the recording's trace uses, most used first: ``{input, key?, pad?, label?, count,
    held_seconds?, first_seconds}``. ``input`` is the key's ``code`` (``KeyR``), ``Mouse<button>``,
    ``mouse_move`` or ``wheel``; ``pad`` and ``label`` name the gamepad input a key stands for when the
    trace was made from a gamepad. Times are seconds of the recording. ``[]`` without a trace."""
    for folder in _recordings(Path(package)):
        try:
            entries = _trace_inputs(folder)
        except (OSError, ValueError, TypeError):
            continue
        if entries:
            return entries
    return []


def _covers(token: str, entry: Mapping[str, Any]) -> bool:
    """Whether a row's input name stands for a used input: its code, key, pad id or label, or a prefix
    of one of them (``left_stick`` covers ``left_stick_up``)."""
    token = " ".join(token.replace("_", " ").casefold().split())
    names = {" ".join(str(entry.get(key) or "").replace("_", " ").casefold().split())
             for key in ("input", "key", "pad", "label")} - {""}
    return bool(token) and (token in names or any(name.startswith(token + " ") for name in names))


def _input_names(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    """Short names with use counts for a list of inputs; a stick's four directions become one name."""
    groups: dict[str, list[Any]] = {}
    for entry in entries:
        stick = re.fullmatch(r"(.+_stick)_(?:up|down|left|right)", str(entry.get("pad") or ""))
        name = stick.group(1) if stick else str(entry["input"]) + (f" ({entry['label']})" if entry.get("label") else "")
        groups.setdefault(name, [name, 0])[1] += entry["count"]
    return [f"{name} x{count}" for name, count in groups.values()]


# Coverage -----------------------------------------------------------------------------------

def _strings(value: Any) -> list[str]:
    return [item.strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def _listed(items: Sequence[Any], limit: int = _LISTED) -> str:
    return ", ".join(str(item) for item in items[:limit]) + (f" … ({len(items)} in all)" if len(items) > limit else "")


def _source_ids(refs: Any) -> list[str]:
    return [str(ref["source_id"]) for ref in refs if isinstance(ref, dict) and ref.get("source_id")] \
        if isinstance(refs, list) else []


def _hud_types(design: Mapping[str, Any]) -> list[str]:
    """Catalog types of the game's own interface (category ``ui…`` / ``hud…``), in catalog order."""
    return [str(entry["type_id"]) for entry in design.get("object_catalog") or []
            if isinstance(entry, dict) and entry.get("type_id")
            and str(entry.get("category") or "").casefold().startswith(("ui", "hud"))
            and not entry.get("reference_only") and not entry.get("non_game")]


def _map_candidates(manifest: Mapping[str, Any]) -> list[str]:
    """Listed images that look like maps and were neither saved nor tried."""
    tried = {item.get("image_id") for item in manifest.get("failures") or [] if isinstance(item, dict)}
    candidates = []
    for image in manifest.get("images") or []:
        if not isinstance(image, dict) or image.get("path") or image.get("id") in tried:
            continue
        name = unquote(urlsplit(str(image.get("url") or "")).path.rsplit("/revision/", 1)[0].rsplit("/", 1)[-1])
        if _MAP_WORDS.search(" | ".join(str(image.get(key) or "") for key in ("caption", "alt", "section")) + " | " + name):
            candidates.append(str(image.get("id")))
    return candidates


def _quote_problem(package: Path, label: str, refs: Any) -> str | None:
    """What is wrong with a quoted Wiki passage, by the same checks as a requirement's citation."""
    from .wiki_evidence import load_cited_sources

    if not isinstance(refs, list) or not refs:
        return "no source_refs"
    try:
        load_cited_sources(package, {"observable_requirements": [{"id": label, "source_refs": refs}]})
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return str(exc)
    return None


# The checklist ------------------------------------------------------------------------------
# A systems row may close with one requirement, so a boss's whole move list could hide behind one line. The
# checklist goes item by item instead: every character and place the recording shows is a subject with the
# articles about it, and every list item on those articles (a move, an attack, a phase, an AI habit, a number)
# is a checklist row carried by requirements with a scored probe, or not adopted with a reason. Whole sections
# that do not bear on the recording (another boss on the same page, the item list of a region) are skipped
# with a reason instead of row by row.

def _words(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _actor_types(design: Mapping[str, Any]) -> list[str]:
    """Catalog types that are characters of the game (player, bosses, enemies, people), in catalog order."""
    return [str(entry["type_id"]) for entry in design.get("object_catalog") or []
            if isinstance(entry, dict) and entry.get("type_id")
            and str(entry.get("category") or "").casefold().startswith(ACTOR_CATEGORIES)
            and not entry.get("reference_only") and not entry.get("non_game")]


def _place_ids(design: Mapping[str, Any]) -> list[str]:
    return [str(place["id"]) for place in design.get("places") or [] if isinstance(place, dict) and place.get("id")]


def page_items(text: str) -> list[tuple[int, str]]:
    """The documented items of a saved article: its list items (``- …`` lines) with their line numbers.
    Shorter items are navigation, not documentation."""
    return [(index, line[2:].strip()) for index, line in enumerate(text.splitlines())
            if line.startswith("- ") and len(line[2:].strip()) >= _ITEM_CHARS]


def _covered(item: str, quotes: Sequence[str]) -> bool:
    """A quote covers a list item when it contains the item, or is a long enough part of it."""
    item = _words(item)
    return any(item in quote or (quote in item and len(quote) >= min(len(item), _QUOTE_CHARS)) for quote in quotes)


def _span(lines: Sequence[str], skip: Mapping[str, Any]) -> tuple[range | None, str | None]:
    """The lines a skip covers: from the line equal to ``from`` up to the next line equal to ``to`` (or the
    end of the article)."""
    words = [_words(line) for line in lines]
    start_text, end_text = _words(skip.get("from")), _words(skip.get("to"))
    if not start_text or start_text not in words:
        return None, f"`from` is a whole line of the article ({str(skip.get('from'))[:60]!r} is not)"
    start = words.index(start_text)
    if not end_text:
        return range(start, len(lines)), None
    if end_text not in words[start + 1:]:
        return None, f"`to` is a whole line after `from` ({str(skip.get('to'))[:60]!r} is not)"
    return range(start, words.index(end_text, start + 1)), None


def _searched(skip: Mapping[str, Any], queries: Sequence[str]) -> bool:
    return any(len(query) >= 3 and query.casefold() in recorded
               for query in _strings(skip.get("searched")) for recorded in queries)


def _checklist(package: Path, design: Mapping[str, Any], report: Mapping[str, Any],
               requirements: Mapping[str, Mapping[str, Any]], probes: Sequence[Mapping[str, Any]],
               sources: Sequence[Mapping[str, Any]], queries: Sequence[str], blocked: bool) -> dict[str, Any]:
    """Subjects and checklist rows: their problems, the list items no row covers, and counts."""
    subjects = [row for row in report.get("subjects") or [] if isinstance(row, dict)] \
        if isinstance(report.get("subjects"), list) else []
    rows = [row for row in report.get("checklist") or [] if isinstance(row, dict)] \
        if isinstance(report.get("checklist"), list) else []
    catalog = {str(entry.get("type_id")) for entry in design.get("object_catalog") or [] if isinstance(entry, dict)}
    actors, places = _actor_types(design), _place_ids(design)
    by_id = {str(source.get("id")): source for source in sources}
    read = {key for key, source in by_id.items() if source.get("read_complete")}
    scored = {str(probe.get("requirement_id")) for probe in probes if probe.get("expect")}
    open_rows: list[str] = []

    # Subjects: which articles document which characters and places, and the sections left out.
    subject_ids: set[str] = set()
    named: set[str] = set()
    pages_of: list[tuple[str, str, list[range]]] = []   # (subject, source id, skipped spans)
    for index, row in enumerate(subjects):
        key = str(row.get("id") or "").strip()
        label = f"wiki_research.subjects.{key}" if key else f"wiki_research.subjects[{index}]"
        problems = []
        if not key or key in subject_ids:
            problems.append("needs a unique id")
        subject_ids.add(key)
        types, place_ids = _strings(row.get("type_ids")), _strings(row.get("place_ids"))
        named.update(types + place_ids)
        if not types and not place_ids:
            problems.append("names the characters (`type_ids`) or places (`place_ids`) it covers")
        unknown = [item for item in types if item not in catalog] + [item for item in place_ids if item not in places]
        if unknown:
            problems.append(f"not in object_catalog or places: {_listed(unknown, 5)}")
        pages, skip = _strings(row.get("pages")), row.get("not_adopted")
        if skip is not None:
            reason = skip.get("reason") if isinstance(skip, dict) else None
            if reason not in ("not_documented", "no_access"):
                problems.append("a subject's not_adopted is not_documented (with `searched`) or no_access")
            elif not str(skip.get("detail") or "").strip():
                problems.append("not_adopted.detail says why in one sentence")
            elif reason == "not_documented" and not _searched(skip, queries):
                problems.append("not_documented names the search_wiki queries run for it in not_adopted.searched; "
                                "none of them is in the research record")
            elif reason == "no_access" and not blocked:
                problems.append("no_access applies after a failed request or at the page limit; neither is recorded")
        elif not pages:
            problems.append("`pages` lists the fully read articles about it (search_wiki its name and read them), "
                            "or not_adopted: {reason: not_documented, detail, searched}")
        else:
            unread = [item for item in pages if item not in read]
            if unread:
                problems.append(f"pages not fully read: {_listed(unread, 5)} (read every chunk)")
            spans: dict[str, list[range]] = {item: [] for item in pages if item in read}
            for number, item in enumerate(row.get("skip") or []):
                where = f"skip[{number}]"
                if not isinstance(item, dict) or str(item.get("source_id")) not in spans:
                    problems.append(f"{where}.source_id names one of its read `pages`")
                    continue
                if item.get("reason") not in SKIP_REASONS or not str(item.get("detail") or "").strip():
                    problems.append(f"{where} gives reason ({' | '.join(SKIP_REASONS)}) and detail")
                    continue
                path = package / str(by_id[str(item["source_id"])].get("path") or "")
                span, problem = _span(path.read_text(encoding="utf-8").splitlines(), item)
                if problem:
                    problems.append(f"{where}: {problem}")
                else:
                    spans[str(item["source_id"])].append(span)
            pages_of += [(key, source_id, ranges) for source_id, ranges in spans.items()]
        if problems:
            open_rows.append(f"{label}: " + "; ".join(problems))
    actors_without = [item for item in actors if item not in named]
    places_without = [item for item in places if item not in named]

    # Checklist rows: each quotes the item and carries it, or says why not.
    counts = {"rows": len(rows), "adopted": 0, "not_adopted": 0, "open": 0}
    quotes: dict[str, list[str]] = {}
    seen: set[str] = set()
    for index, row in enumerate(rows):
        key = str(row.get("id") or "").strip()
        label = f"wiki_research.checklist.{key}" if key else f"wiki_research.checklist[{index}]"
        problems = []
        if not key or key in seen:
            problems.append("needs a unique id")
        seen.add(key)
        if str(row.get("subject") or "") not in subject_ids:
            problems.append("`subject` names a wiki_research.subjects id")
        refs = row.get("source_refs")
        problem = _quote_problem(package, label, refs)
        if problem:
            problems.append(f"source_refs quote the item exactly ({problem})")
        else:
            for ref in refs:
                quotes.setdefault(str(ref.get("source_id")), []).append(_words(ref.get("quote")))
        ids, skip = _strings(row.get("requirement_ids")), row.get("not_adopted")
        outcome = "open"
        if ids and skip is not None:
            problems.append("has both requirement_ids and not_adopted; keep one")
        elif ids:
            missing = [item for item in ids if item not in requirements]
            cited = [item for item in ids if item in requirements and _source_ids(requirements[item].get("source_refs"))]
            if missing:
                problems.append(f"requirement_ids not in observable_requirements: {_listed(missing, 5)}")
            elif not cited:
                problems.append("none of its requirement_ids cites the Wiki: put the item's rule, timing or numbers "
                                "in a requirement's acceptance text and the passage in its source_refs")
            elif not scored & set(ids) and not any(str(requirements[item].get("unprobeable") or "").strip()
                                                   for item in cited):
                problems.append(f"no scored rule probe: add a rule_probes entry with a state `expect` for {cited[0]} "
                                '(the builder exposes the state it reads), or "unprobeable": "<reason>" on it')
            else:
                outcome = "adopted"
        elif not isinstance(skip, dict) or skip.get("reason") not in REASONS:
            problems.append("is neither adopted nor explained: give requirement_ids or "
                            f"not_adopted {{reason: {' | '.join(REASONS)}, detail}}")
        elif not str(skip.get("detail") or "").strip():
            problems.append("not_adopted.detail says why in one sentence")
        else:
            outcome = "not_adopted"
        if problems:
            outcome = "open"
            open_rows.append(f"{label}: " + "; ".join(problems))
        counts[outcome] += 1

    # The items of every subject's articles, outside its skipped sections, that no row quotes.
    uncovered: list[str] = []
    listed: set[tuple[str, int]] = set()
    for _, source_id, spans in pages_of:
        source = by_id[source_id]
        for line, item in page_items((package / str(source.get("path") or "")).read_text(encoding="utf-8")):
            if (source_id, line) in listed or any(line in span for span in spans):
                continue
            listed.add((source_id, line))
            if not _covered(item, quotes.get(source_id, [])):
                uncovered.append(f"{source.get('title') or source_id} ({source_id}): \"{item[:90]}\"")
    return {"subjects": subjects, "rows": rows, "counts": counts, "open_rows": open_rows,
            "actors_without": actors_without, "places_without": places_without, "uncovered": uncovered,
            "items": len(listed)}


def coverage(package: Path | str, design: Mapping[str, Any]) -> dict[str, Any]:
    """Coverage of the systems table and the maps item for one analysis (see the module text).

    ``pending`` lists what the analysis still owes, a few consolidated lines first and one line per
    open row; ``advice`` never blocks. Call it only when ``required(package)``."""
    package = Path(package)
    manifest = read_json(package / "wiki" / "manifest.json", {}) or {}
    config = read_json(package / "wiki" / "config.json", {}) or {}
    report = design.get("wiki_research") if isinstance(design.get("wiki_research"), dict) else {}
    rows = [row for row in report.get("systems") or [] if isinstance(row, dict)] \
        if isinstance(report.get("systems"), list) else []
    requirements = {str(row.get("id")): row for row in design.get("observable_requirements") or []
                    if isinstance(row, dict)}
    probes = [probe for probe in design.get("rule_probes") or [] if isinstance(probe, dict)] \
        if isinstance(design.get("rule_probes"), list) else []
    probed = {str(probe.get("requirement_id")) for probe in probes}
    sources = [source for source in manifest.get("sources") or [] if isinstance(source, dict)]
    read = {str(source.get("id")) for source in sources if source.get("read_complete")}
    queries = [str(item.get("query") or "").casefold() for item in manifest.get("searches") or [] if isinstance(item, dict)]
    queries += [str(item.get("url"))[7:].casefold() for item in manifest.get("failures") or []
                if isinstance(item, dict) and str(item.get("url") or "").startswith("search:")]
    limit = int(config.get("max_pages") or 0)
    blocked = bool(manifest.get("failures")) or bool(limit and len(sources) >= limit)
    catalog = {str(entry.get("type_id")) for entry in design.get("object_catalog") or [] if isinstance(entry, dict)}

    counts = dict.fromkeys(("adopted", *REASONS, "open"), 0)
    open_rows: list[str] = []
    without_page: list[str] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        key = str(row.get("id") or "").strip()
        label = f"wiki_research.systems.{key}" if key else f"wiki_research.systems[{index}]"
        problems = []
        if not key or key in seen:
            problems.append("needs a unique id")
        seen.add(key)
        if not str(row.get("system") or "").strip():
            problems.append("`system` names the game system")
        types = _strings(row.get("type_ids"))
        if not _strings(row.get("inputs")) and not types:
            problems.append("names what in the recording belongs to it (`inputs` and/or `type_ids`)")
        unknown = [item for item in types if item not in catalog]
        if unknown:
            problems.append(f"type_ids not in object_catalog: {_listed(unknown, 5)}")
        ids, skip = _strings(row.get("requirement_ids")), row.get("not_adopted")
        outcome = "open"
        pages = set(_strings(row.get("pages")))
        if ids and skip is not None:
            problems.append("has both requirement_ids and not_adopted; keep one")
        elif ids:
            missing = [item for item in ids if item not in requirements]
            cited = [item for item in ids if item in requirements and _source_ids(requirements[item].get("source_refs"))]
            if missing:
                problems.append(f"requirement_ids not in observable_requirements: {_listed(missing, 5)}")
            elif not cited:
                problems.append("none of its requirement_ids cites the Wiki: put the documented rule in a "
                                "requirement's acceptance text and its passage in that requirement's source_refs")
            else:
                if not str(row.get("wiki_says") or "").strip():
                    problems.append("`wiki_says` states the rule, numbers, timing or costs the Wiki gives")
                if not probed & set(ids) and not any(str(requirements[item].get("unprobeable") or "").strip()
                                                     for item in cited):
                    problems.append(f"adopted without a rule probe: add a rule_probes entry for {cited[0]}, or "
                                    '"unprobeable": "<reason>" on that requirement')
                for item in cited:
                    pages.update(_source_ids(requirements[item].get("source_refs")))
                outcome = "adopted"
        elif not isinstance(skip, dict) or skip.get("reason") not in REASONS:
            problems.append("is neither adopted nor explained: give requirement_ids (requirements citing the Wiki) "
                            f"or not_adopted {{reason: {' | '.join(REASONS)}, detail}}")
        else:
            reason = skip["reason"]
            pages.update(_source_ids(skip.get("source_refs")))
            if not str(skip.get("detail") or "").strip():
                problems.append("not_adopted.detail says why in one sentence")
            searched = any(len(query) >= 3 and query.casefold() in recorded
                           for query in _strings(skip.get("searched")) for recorded in queries)
            if reason == "not_documented" and not searched:
                problems.append("not_documented names the search_wiki queries run for this system in "
                                "not_adopted.searched; none of them is in the research record (a page read for "
                                "something else does not show this system is undocumented)")
            elif reason == "out_of_scope" and not searched and not pages & read:
                problems.append("out_of_scope names what was read or searched before ruling the system out: "
                                "`pages` (ids of fully read pages) or not_adopted.searched")
            elif reason == "version_conflict" and (
                    problem := _quote_problem(package, label, skip.get("source_refs"))):
                problems.append("version_conflict quotes the passage that conflicts with the recording in "
                                f"not_adopted.source_refs ({problem})")
            elif reason == "no_access" and not blocked:
                problems.append("no_access applies after a failed request or at the page limit; neither is recorded")
            outcome = reason
        if problems:
            outcome = "open"
            open_rows.append(f"{label}: " + "; ".join(problems))
        counts[outcome] += 1
        if key and outcome != "out_of_scope" and not pages & {str(source.get("id")) for source in sources}:
            without_page.append(key)

    inputs = used_inputs(package)
    named = [token for row in rows for token in _strings(row.get("inputs"))]
    inputs_without = [entry for entry in inputs if not any(_covers(token, entry) for token in named)]
    hud = _hud_types(design)
    typed = {item for row in rows for item in _strings(row.get("type_ids"))}
    hud_without = [item for item in hud if item not in typed]

    # Maps ---------------------------------------------------------------------------------
    from .wiki_evidence import citation_rows

    images = {str(image.get("id")) for image in manifest.get("images") or []
              if isinstance(image, dict) and image.get("path")}
    cited_maps = sorted({sid for row in citation_rows(dict(design)) if isinstance(row, dict)
                         for sid in _source_ids(row.get("source_refs")) if sid in images})
    maps = report.get("maps") if isinstance(report.get("maps"), dict) else {}
    from .wiki_research import DEFAULT_MAX_IMAGES

    max_images = int(config.get("max_images") or DEFAULT_MAX_IMAGES)
    candidates = _map_candidates(manifest) if len(images) < max_images else []
    map_problem = None
    if maps.get("status") not in MAP_STATUSES:
        map_problem = ("say whether the Wiki has a map or floor plan of the recording's places: {status: \"found\"} "
                       "with the saved image cited in a place's source_refs, or {status: \"none_found\", pages: "
                       "[ids of the read pages searched]}")
    elif maps["status"] == "found" and not cited_maps:
        map_problem = ("status is found, but no place or requirement cites a saved Wiki image "
                       "(source_refs: [{source_id: \"wiki-img-…\", claim}])")
    elif maps["status"] == "none_found" and not set(_strings(maps.get("pages"))) & read and (read or not blocked):
        # With no page readable at all (every request failed), there is nothing to name.
        map_problem = "none_found names the fully read pages that were searched for one (`pages`)"
    elif maps["status"] == "none_found" and candidates:
        map_problem = (f"none_found, but {len(candidates)} listed image(s) look like maps and were not opened: "
                       f"read_wiki_image {_listed(candidates, 6)}")

    # Pending and advice -------------------------------------------------------------------
    pending: list[str] = []
    if not rows:
        pending.append(
            "wiki_research.systems: missing. Write one row per game system the recording uses: {id, system, "
            "inputs, type_ids, observed, pages, wiki_says, requirement_ids} or, instead of requirement_ids, "
            f"not_adopted: {{reason: {' | '.join(REASONS)}, detail}}. get_wiki_status lists the inputs and HUD "
            "types to cover.")
    if inputs_without:
        pending.append("wiki_research.systems: inputs the recording uses that no row names: "
                       + _listed(_input_names(inputs_without), 16))
    if hud_without:
        pending.append("wiki_research.systems: HUD types no row names in type_ids: " + _listed(hud_without, 16))
    pending += open_rows[:_ROW_LINES]
    if len(open_rows) > _ROW_LINES:
        pending.append(f"wiki_research.systems: {len(open_rows) - _ROW_LINES} more rows are open (get_wiki_status)")
    checklist = _checklist(package, design, report, requirements, probes, sources, queries, blocked)
    if not checklist["subjects"] and (_actor_types(design) or _place_ids(design)):
        pending.append(
            "wiki_research.subjects: missing. One row per character and place the recording shows: {id, type_ids "
            "and/or place_ids, pages: [fully read articles about it], skip: [{source_id, from, to, reason: "
            f"{' | '.join(SKIP_REASONS)}, detail}}] for sections that do not bear on the recording}}, or not_adopted: "
            "{reason: not_documented, detail, searched}. Then wiki_research.checklist: one row per list item of those "
            "articles (each move, attack, phase, AI habit, number): {id, subject, kind, source_refs: [the item quoted], "
            "requirement_ids (with a scored rule probe)} or not_adopted: {reason, detail}.")
    else:
        if checklist["actors_without"]:
            pending.append("wiki_research.subjects: characters no subject names in type_ids: "
                           + _listed(checklist["actors_without"], 16))
        if checklist["places_without"]:
            pending.append("wiki_research.subjects: places no subject names in place_ids: "
                           + _listed(checklist["places_without"], 16))
    pending += checklist["open_rows"][:_ROW_LINES]
    if len(checklist["open_rows"]) > _ROW_LINES:
        pending.append(f"wiki_research: {len(checklist['open_rows']) - _ROW_LINES} more subject or checklist rows "
                       "are open (get_wiki_status)")
    if checklist["uncovered"]:
        missing = checklist["uncovered"]
        pending.append(f"wiki_research.checklist: {len(missing)} of {checklist['items']} documented items on the "
                       "subjects' articles have no row; quote each in a row's source_refs and adopt it or say why "
                       "not, or skip its whole section on the subject: " + "; ".join(missing[:_ITEM_LINES])
                       + (f" … ({len(missing)} in all)" if len(missing) > _ITEM_LINES else ""))

    if map_problem:
        pending.append("wiki_research.maps: " + map_problem)

    observe_only = [str(probe.get("id")) for probe in probes if not probe.get("expect")]
    unused = max(0, limit - len(sources))
    advice: list[str] = []
    if rows and not counts["adopted"]:
        advice.append("No system is adopted from the Wiki, so the research changes nothing a builder implements "
                      "or a review scores.")
    if without_page and unused:
        advice.append(f"{unused} of {limit} pages are unused and {len(without_page)} system(s) have no page read: "
                      f"{_listed(without_page, 12)}. Search the Wiki for each by name.")
    if observe_only:
        advice.append("Rule probes with only `observe` are replayed but not scored; add a state `expect`: "
                      + _listed(observe_only, 8))
    return {
        "version": VERSION, "ready": not pending,
        "systems": {"rows": len(rows), **counts},
        "inputs": {"used": len(inputs), "without_row": inputs_without[:_LISTED]},
        "hud_types": {"total": len(hud), "without_row": hud_without[:_LISTED]},
        "pages": {"read": len(read), "partially_read": len(sources) - len(read), "limit": limit, "unused": unused,
                  "systems_without_page": without_page[:_LISTED]},
        "rule_probes": {"total": len(probes), "observe_only": observe_only[:_LISTED]},
        "maps": {"status": maps.get("status") if maps.get("status") in MAP_STATUSES else "missing",
                 "cited_images": cited_maps, "candidates_not_opened": candidates[:_LISTED]},
        "subjects": {"rows": len(checklist["subjects"]), "characters_without": checklist["actors_without"][:_LISTED],
                     "places_without": checklist["places_without"][:_LISTED]},
        "checklist": {**checklist["counts"], "items": checklist["items"], "uncovered": len(checklist["uncovered"]),
                      "uncovered_items": checklist["uncovered"][:_LISTED]},
        "open_rows": (open_rows + checklist["open_rows"])[:_LISTED], "pending": pending, "advice": advice,
    }


def package_coverage(package: Path | str, design: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """``coverage`` for a package that owes the systems table, reading its contract when none is given;
    None for any other package. Never raises: a contract that cannot be read yet counts as empty."""
    package = Path(package)
    if not required(package):
        return None
    if design is None:
        try:
            manifest = json.loads((package / "input-manifest.json").read_text(encoding="utf-8"))
            design = json.loads((package / str(manifest.get("analysis_dir") or "analysis")
                                 / "game_design.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            design = {}
    try:
        return coverage(package, design if isinstance(design, dict) else {})
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"version": VERSION, "ready": False, "advice": [],
                "pending": [f"wiki_research: coverage could not be computed ({type(exc).__name__}: {exc})"]}


def summary(report: Mapping[str, Any] | None) -> str:
    """One line for logs, the contract audit and the panel; '' without a coverage report."""
    systems = (report or {}).get("systems")
    if not isinstance(systems, Mapping):
        return ""
    pages, maps = report.get("pages") or {}, report.get("maps") or {}
    skipped = sum(systems.get(reason, 0) for reason in REASONS)
    checklist = report.get("checklist") or {}
    return (f"Wiki: {systems.get('adopted', 0)} of {systems.get('rows', 0)} systems adopted, {skipped} explained, "
            f"{systems.get('open', 0)} open; {(report.get('rule_probes') or {}).get('total', 0)} rule probes; "
            f"{pages.get('read', 0)} of {pages.get('limit', 0)} pages read; maps {maps.get('status', 'missing')}"
            + (f"; checklist {checklist.get('adopted', 0)} adopted, {checklist.get('not_adopted', 0)} explained, "
               f"{checklist.get('open', 0)} open, {checklist.get('uncovered', 0)} of {checklist.get('items', 0)} items "
               "uncovered" if checklist.get("rows") or checklist.get("items") else ""))


# Builder handoff ----------------------------------------------------------------------------

def adopted_rules(contract: Mapping[str, Any], limit: int = 16) -> list[str]:
    """One line per adopted system for the Builder's instructions: the system, what the Wiki says and
    the requirements that carry it. ``[]`` for a contract without a systems table."""
    report = contract.get("wiki_research") if isinstance(contract.get("wiki_research"), dict) else {}
    rows = [row for row in report.get("systems") or [] if isinstance(row, dict)
            and _strings(row.get("requirement_ids")) and str(row.get("wiki_says") or "").strip()] \
        if isinstance(report.get("systems"), list) else []
    lines = []
    for row in rows[:limit]:
        says = " ".join(str(row["wiki_says"]).split())
        lines.append(f"- {row.get('system') or row.get('id')}: {says[:300]}"
                     + (" (keys " + ", ".join(_strings(row.get("inputs"))[:6]) + ")" if _strings(row.get("inputs")) else "")
                     + " → " + ", ".join(f"`{item}`" for item in _strings(row["requirement_ids"])[:6]))
    if len(rows) > limit:
        lines.append(f"- … and {len(rows) - limit} more in `wiki_research.systems`")
    return lines


def checklist_rules(contract: Mapping[str, Any], limit: int = 60) -> list[str]:
    """One line per adopted checklist item for the Builder's instructions: the subject, the quoted item and
    the requirements that carry it. ``[]`` for a contract without a checklist."""
    report = contract.get("wiki_research") if isinstance(contract.get("wiki_research"), dict) else {}
    rows = [row for row in report.get("checklist") or [] if isinstance(row, dict) and _strings(row.get("requirement_ids"))] \
        if isinstance(report.get("checklist"), list) else []
    lines = []
    for row in rows[:limit]:
        quote = " / ".join(" ".join(str(ref.get("quote") or "").split())
                           for ref in row.get("source_refs") or [] if isinstance(ref, dict))
        lines.append(f"- {row.get('subject')}{' (' + str(row['kind']) + ')' if row.get('kind') else ''}: "
                     f"{quote[:260]} → " + ", ".join(f"`{item}`" for item in _strings(row["requirement_ids"])[:6]))
    if len(rows) > limit:
        lines.append(f"- … and {len(rows) - limit} more in `wiki_research.checklist`")
    return lines
