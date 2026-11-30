"""Validate Wiki citations and expose frozen article excerpts and images to evaluators."""

from __future__ import annotations

from pathlib import Path
import re

from .wiki_storage import read_json, read_snapshot, snapshot_bytes


def citation_rows(design: dict):
    """Requirements, places and lifecycle statements that may cite archived articles or images."""
    yield from design.get("observable_requirements", [])
    places = design.get("places")
    for place in places if isinstance(places, list) else []:
        if isinstance(place, dict):
            yield place
    lifecycle = design.get("lifecycle", {})
    for key in ("victory_conditions", "failure_conditions", "restart"):
        value = lifecycle.get(key, [])
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                yield {"id": f"lifecycle.{key}", **item}


def _normalize(text: str) -> str:
    return " ".join(text.split())


def load_cited_sources(package: Path, design: dict) -> dict[str, dict]:
    """Read tool-owned, fully read, hash-checked articles for explicit citations.

    A citation may instead name an image saved by read_wiki_image; it carries a
    claim and no quote. The presence of a URL or a search result never establishes
    evidence. Semantic agreement between a quoted passage or image and a
    requirement is reviewed by the LLM.
    """
    package = Path(package)
    rows = list(citation_rows(design))
    uses_wiki = any(row.get("source_refs") or row.get("evidence_status") == "documented" for row in rows)
    if not uses_wiki:
        return {}
    if read_json(package / "wiki/config.json", {}).get("enabled") is not True:
        raise ValueError("Wiki citations require Wiki research enabled for this analysis")
    manifest = read_json(package / "wiki/manifest.json", {})
    records = manifest.get("sources", [])
    if not isinstance(records, list) or any(not isinstance(s, dict) for s in records):
        raise ValueError("Invalid Wiki source manifest")
    ids = [s.get("id") for s in records]
    if any(not isinstance(s, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", s) for s in ids) or len(set(ids)) != len(ids):
        raise ValueError("Wiki source IDs must be nonempty and unique")
    available = {s["id"]: s for s in records}
    images = manifest.get("images", [])
    if not isinstance(images, list) or any(not isinstance(i, dict) for i in images):
        raise ValueError("Invalid Wiki image manifest")
    pictures = {i.get("id"): i for i in images}
    loaded = {}
    for row in rows:
        rid = row.get("id", "requirement")
        refs = row.get("source_refs", [])
        if not isinstance(refs, list):
            raise ValueError(f"{rid}: source_refs must be a list")
        if row.get("evidence_status") == "documented" and not refs:
            raise ValueError(f"{rid}: documented claims need source_refs")
        for ref in refs:
            if isinstance(ref, dict) and ref.get("source_id") in pictures:
                sid, claim = ref["source_id"], ref.get("claim")
                if sid not in loaded:
                    if not pictures[sid].get("path"):
                        raise ValueError(f"{rid}: Wiki image {sid} has not been downloaded with read_wiki_image")
                    snapshot_bytes(package, pictures[sid], directory="wiki/images")
                    loaded[sid] = dict(pictures[sid])
                if not isinstance(claim, str) or not claim.strip() or ref.get("quote"):
                    raise ValueError(f"{rid}: Wiki image citations need a claim and no quote")
                continue
            if not isinstance(ref, dict) or ref.get("source_id") not in available:
                raise ValueError(f"{rid}: unknown Wiki source_id")
            sid = ref["source_id"]
            if sid not in loaded:
                record = available[sid]
                if record.get("read_complete") is not True:
                    raise ValueError(f"{rid}: Wiki article {sid} has not been read completely")
                loaded[sid] = {**record, "text": read_snapshot(package, record)}
            quote, claim = ref.get("quote"), ref.get("claim")
            if not isinstance(quote, str) or not 1 <= len(quote.strip()) <= 1000 or not isinstance(claim, str) or not claim.strip():
                raise ValueError(f"{rid}: Wiki citations need a short exact quote and a claim")
            if _normalize(quote) not in _normalize(loaded[sid]["text"]):
                raise ValueError(f"{rid}: quoted Wiki text is absent from snapshot {sid}")
    return loaded


def validate_wiki_evidence(package: Path, design: dict) -> list[str]:
    try:
        load_cited_sources(package, design)
        config = read_json(package / "wiki/config.json", {})
        if not config.get("enabled"):
            if design.get("wiki_research", {}).get("enabled"):
                return ["Wiki research was not enabled for this analysis"]
            return []
        report = design.get("wiki_research", {})
        if not isinstance(report, dict) or report.get("enabled") is not True or not report.get("scope"):
            return ["Record wiki_research.enabled, scope and limitations in game_design.json"]
        manifest = read_json(package / "wiki/manifest.json", {})
        sources, failures = manifest.get("sources", []), manifest.get("failures", [])
        if not sources and not failures:
            return ["Wiki research is enabled: read relevant articles or record tool access failures"]
        incomplete = not sources or failures or any(not source.get("read_complete") for source in sources)
        limitations = report.get("limitations", [])
        if not isinstance(limitations, list) or (incomplete and not any(isinstance(s, str) and s.strip() for s in limitations)):
            return ["Record Wiki access failures and incomplete coverage in wiki_research.limitations"]
        return []
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return [f"Repair Wiki evidence: {exc}"]


