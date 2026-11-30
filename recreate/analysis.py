"""The Video Agent's part, done by the agent that runs these commands: no agent is started here.

    python -m recreate analyze NAME [--wiki] [--game-name TEXT] [--tripo] [--audit]
    python -m recreate handoff NAME

``analyze`` prepares what the pipeline prepares for a Video Agent it starts (the package's Wiki research, the asset
list and Wiki table it owes, the skill as this job gets it, the job's record) and writes ``work/NAME/ANALYZE.md``:
what to do, with the pipeline's tools as commands. Whoever reads that file writes the contract. ``handoff`` is
the pipeline's own completion check; when nothing is pending it marks the contract ready for the build.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from recreate.project import emit, folder, load, save

INSTRUCTIONS = "ANALYZE.md"


def _job(project):
    from bench_builder import video_agent
    from recreate import pipeline

    job_id = pipeline._video_agent_job_id(project.task_id)
    try:
        return video_agent.load_video_agent_job(job_id)
    except Exception:  # noqa: BLE001 - no job yet
        return None


def _skill(job) -> Path:
    record = json.loads((job.run_dir / "instructions.json").read_text(encoding="utf-8"))
    return Path(record["skill_directory"])


def instructions(name: str, job, package) -> str:
    """What the reader of ANALYZE.md does: the Video Agent's task, with its tools as commands."""
    from bench_builder.asset_manifest import asset_manifest_pinned

    skill = _skill(job)
    wiki = bool(job.wiki.get("enabled"))
    tool = f"uv run python -m recreate tool {name}"
    sources = (
        f"Wiki research is on, and its results are part of the handoff: `wiki_research.systems` and "
        f"`wiki_research.maps` in `game_design.json` (the skill's Wiki research section; `get_wiki_status` returns "
        f"their coverage). Its settings are in `{package.package_dir / 'wiki' / 'config.json'}`. What you know about "
        f"the game from anywhere else is not evidence: outside knowledge comes in only through `search_wiki`, "
        f"`read_wiki_page` and `read_wiki_image`, which keep what they read."
        if wiki else
        "Only the footage, its overview frames and the samples you take are evidence. Do not bring in what you know "
        "about the game from anywhere else, and do not look it up.")
    return f"""# Analyze {name}: write the contract

You do the Video Agent's part yourself: study the footage and write the contract the game is built from. Nothing
else runs in the background, so the contract exists when you have written it.

## The instructions

Read `{skill / 'SKILL.md'}` and its `references/contract.md`, and follow them. They are the pipeline's own, written
for an agent a harness starts, so read three things your way:

- **Tools.** Where they name a tool (`sample_frames`, `get_inventory_status`, `measure_view`, ...), it is a command:
  `{tool} TOOL '{{"json": "arguments"}}'`. `{tool}` alone lists every tool with its arguments.
  {"`draft_asset_manifest` is among them: this analysis owes the asset list for Tripo models. " if asset_manifest_pinned(package.package_dir) else ""}Paths in an answer are relative to the package; open the images to look at them.
- **Goals and sessions.** Where they speak of a goal, of continuing a session or of Codex, that is you working
  until the status below is ready. There is no goal to create or update.
- **Helpers.** Where they suggest delegating, use subagents of your own if you have them, or do it yourself.

## Where things are

- Package: `{package.package_dir}`
- Input manifest (video ids, the overview frames there are): `{package.manifest_path}`
- Overview frames: `{package.overview_dir}`
- Write the documents here: `{package.analysis_dir}`

Do not change the source videos or the records the tools keep (`samples/`, `wiki/`).

## What counts as evidence

{sources}

## Done

`{tool} get_inventory_status` lists what the contract still owes under `pending`. Work until it is empty, then:

    uv run python -m recreate handoff {name}

It runs the same check, and marks the contract ready for the build.
"""


def analyze(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate analyze")
    parser.add_argument("name")
    parser.add_argument("--wiki", action="store_true", help="Wiki research: the game's documented rules into the contract")
    parser.add_argument("--game-name", default="", help="the game's name, for Wiki research")
    parser.add_argument("--tripo", action="store_true", help="the contract comes with an asset list for Tripo models")
    parser.add_argument("--audit", action="store_true", help="contract audit at the handoff: the camera the inputs can reach")
    args = parser.parse_args(argv)
    from bench_builder import video_agent
    from recreate import pipeline

    data, project = pipeline._project(args.name)
    package = pipeline._package(project)
    features = tuple(f for f, on in (("contract_audit", args.audit), ("tripo_assets", args.tripo)) if on)
    wiki = {"enabled": True, **({"game_name": args.game_name} if args.game_name else {})} if args.wiki else None
    job = _job(project)
    if job is None:                                   # the record and the package's settings, and nothing started
        from recreate.building import LOCAL_TOOLS

        job = video_agent._new_video_agent_job(
            package, job_id=pipeline._video_agent_job_id(project.task_id), run_root=video_agent.VIDEO_AGENT_RUN_ROOT,
            model="", timeout_seconds=3600, wiki=wiki, features=features,
            harness_config={"id": "", "name": "the agent that runs the skill", "plugin_id": LOCAL_TOOLS, "model": None,
                            "options": {}, "goal_mode": True, "timeout_seconds": 3600})
    file = folder(args.name) / INSTRUCTIONS
    file.write_text(instructions(args.name, job, package), encoding="utf-8")
    if data.get("status") in (None, "prepared"):
        data.update(status="analyzing")
    data["analysis"] = {"job_id": job.job_id, "wiki": dict(job.wiki) if job.wiki.get("enabled") else None,
                        "features": list(job.features)}
    save(args.name, data)
    emit({"instructions": str(file), "contract": str(package.analysis_dir),
          "features": list(job.features), "wiki": bool(job.wiki.get("enabled")),
          "next": f"read {file.name} and write the contract, then python -m recreate handoff {args.name}"})
    return 0


def pending(name: str) -> list[str]:
    """What the contract still owes, as the pipeline checks it before a build may start."""
    from bench_builder.program_bench import TASK_ROOT
    from bench_builder.video_agent_inventory import inventory_status

    package = TASK_ROOT / load(name)["task_id"] / "video_agent"
    return [str(item) for item in inventory_status(package / "samples", package / "analysis")["pending"]]


def handoff(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        raise SystemExit("python -m recreate handoff NAME")
    name = argv[0]
    from bench_builder import video_agent
    from recreate import pipeline

    data, project = pipeline._project(name)
    job = _job(project)
    if job is None:
        raise SystemExit(f"{name} has no analysis yet: python -m recreate analyze {name}")
    owed = pending(name)
    if owed:
        emit({"handoff": False, "pending": owed[:30], "more": max(0, len(owed) - 30),
              "next": "finish what is pending, then hand off again"})
        return 1
    if job.status != "completed":
        if "contract_audit" in job.features:
            os.environ["GBB_CONTRACT_AUDIT"] = "checks"          # what is measured; reviewers are not started here
            video_agent._audit_contract(job, job.job_id, job.run_dir.parent)
        job = video_agent._replace_job(job, status="completed", goal_status="complete", worker_pid=None,
                                       updated_at=video_agent._now(), message="The contract is written and checked")
        video_agent._save_video_agent_job(job)
    video_agent.sync_video_agent_task_binding(job)
    if not (data.get("build") or {}).get("run"):
        data.update(status="analyzed")
        save(name, data)
    emit({"handoff": True, "contract": str(job.analysis_dir), "next": f"python -m recreate build {name}"})
    return 0
