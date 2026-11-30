"""Agent Build, done by the agent that runs these commands: no agent is started here.

    python -m recreate build NAME [--tripo] [--reconstruct first|third] [--no-render-kit] [--target PERCENT]
    python -m recreate status NAME

``build`` prepares the run exactly as the pipeline prepares it for a builder it starts: the workspace with the
contract, the footage's frames and the toolchain, the Tripo models and the reconstruction when chosen, the render
kit, the pipeline's own build instructions and its tool servers. Then it stops where the pipeline would start an
agent, leaves the workspace open, and writes ``work/NAME/BUILD.md``. Whoever reads that file builds the game, with
the tools as commands (``python -m recreate tool``). ``status`` says how far the build's own record has come.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from recreate.project import emit, folder, load, save
from recreate.tools import SERVERS_FILE

INSTRUCTIONS = "BUILD.md"
CORE_FEATURES = ("replay_tools", "align_videos", "search_gpu")
# The pipeline's name for a build whose tools are local tool servers. It selects that preparation (the progress,
# replay and Tripo tools); nothing of this name is started, and no agent is named anywhere in a build made here.
LOCAL_TOOLS = "acpx"
RUN_LABEL = "own-agent"     # the run folder's suffix, where the pipeline puts the name of the agent it started
MCP_TOOL = re.compile(r"mcp__[a-z0-9]+(?:_[a-z0-9]+)*?__([a-z0-9_]+)")


@contextlib.contextmanager
def _open_workspace(candidate: Path, *, mode: str, engine: str):
    """The pipeline's workspace lifecycle without its end: the footage's frames, the toolchain and the screenshot
    folders stay, because the builder works in the workspace after this command has returned."""
    from bench_builder import program_bench

    state = candidate.parent / "workspace-state.json"
    program_bench._remove_unfinished_round_leftovers(candidate, state)
    program_bench._write_json(state, {"status": "preparing", "pid": os.getpid(),
                                      "started_at": datetime.now(timezone.utc).isoformat()})
    yield
    program_bench._write_json(state, {"status": "open", "opened_at": datetime.now(timezone.utc).isoformat()})


def _hand_over(captured: dict[str, Any]):
    """Stands where the pipeline hands the prepared build to a harness: keeps the tool servers and starts nothing."""
    from bench_builder import program_bench
    from bench_builder.harness_plugins import get_harness_plugin
    from bench_builder.video_agent_tools import builder_video_mcp_servers

    def hand_over(task, *, workspace, prompt_path, agent_dir, mcp_servers=(), **_):
        agent_dir.mkdir(parents=True, exist_ok=True)
        servers = [*builder_video_mcp_servers(workspace.public, workspace.candidate / "verification" / "reference-frames"),
                   *(dict(server) for server in mcp_servers)]
        (agent_dir / SERVERS_FILE).write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n", encoding="utf-8")
        captured.update(candidate=workspace.candidate, prompt=prompt_path, tools=[s["name"] for s in servers])
        outcome = program_bench.ProcessOutcome(command=("prepared for the agent that runs the build",), returncode=0,
                                               stdout="", stderr="", duration_seconds=0.0)
        return outcome, get_harness_plugin(LOCAL_TOOLS).descriptor.events_name, {}

    return hand_over


def prepare(name: str, features: list[str], *, view: str = "", target: int = 100) -> dict[str, Any]:
    """Make the run. Returns ``{"run", "candidate", "prompt", "tools", "gl_backend"}``."""
    from dataclasses import replace

    from bench_builder import program_bench
    from bench_builder.development_inputs import verify
    from bench_builder.gl_backend import searched_gpu
    from bench_builder.harness_plugins import get_harness_plugin
    from bench_builder.workflow_features import builder_options
    from recreate import pipeline

    _data, project = pipeline._project(name)
    task = program_bench.load_task(pipeline._task_root() / project.task_id)
    draft = (getattr(pipeline, "_draft", None) or pipeline._cinematic_draft)(project.task_id)   # which recording the build replays
    if draft:
        inputs = task.package_dir / "development" / "revisions" / pipeline._freeze(task, draft)
        verify(inputs)
        task = replace(task, development_inputs=inputs)
    elif task.manifest.get("requires_video_agent") is True:
        from bench_builder.video_agent import require_video_agent_complete

        require_video_agent_complete(task)
    plugin = get_harness_plugin(LOCAL_TOOLS)
    options = plugin.validate_options({**builder_options({}, features), **({"reconstruction_view": view} if view else {})})
    spec = plugin.profile(runtime_engine=task.engine, model="", options=options)
    profile = program_bench.AgentProfile(profile_id=spec.profile_id, display_name=spec.display_name, image=spec.image,
                                         argv=spec.argv, enabled=True, runtime_engines=spec.runtime_engines)
    captured: dict[str, Any] = {}
    new_run_dir = program_bench._new_run_dir
    patched = {"_run_lite_harness_plugin": _hand_over(captured), "_agent_workspace_lifecycle": _open_workspace,
               "_new_run_dir": lambda root, task_id, _agent: new_run_dir(root, task_id, RUN_LABEL)}
    kept = {key: getattr(program_bench, key) for key in patched}
    try:
        for key, value in patched.items():
            setattr(program_bench, key, value)
        with searched_gpu(True) as gpu:                  # replays and screenshots draw on the card found now
            run = program_bench.run_agent_build(task, profile=profile, mode="lite", goal_mode=True, timeout_seconds=1800,
                                                harness_plugin_id=LOCAL_TOOLS, harness_options=options,
                                                completion_threshold_percent=target)
    finally:
        for key, value in kept.items():
            setattr(program_bench, key, value)
    if run.result.get("status") != "agent_complete" or not captured:
        raise SystemExit("the build could not be prepared: " + "; ".join(map(str, run.result.get("diagnostics") or ["no reason given"])))
    program_bench._write_json(run.result_path, {**run.result, "agent": {
        **run.result["agent"], "name": "the agent that ran `recreate build`", "note": "no agent was started for this build"}})
    return {"run": run.run_dir, "gl_backend": (gpu or {}).get("backend"), **captured}


def instructions(name: str, prepared: dict[str, Any], target: int) -> str:
    """BUILD.md: how to read the pipeline's build instructions when you are the builder, then those instructions."""
    tool = f"uv run python -m recreate tool {name}"
    body = MCP_TOOL.sub(lambda match: match.group(1), Path(prepared["prompt"]).read_text(encoding="utf-8"))
    return f"""# Build {name}

You are the builder. Nothing else runs in the background: the game exists when you have built it.

- **Workspace**: `{prepared['candidate']}`. Build the game there; it starts as the pipeline's starter page with
  the contract, the footage's frames (`reference_screenshots/`), the toolchain (`.runtime/toolchain/`: Node, the
  modules in `node_modules/`, and the Chromium for your own screenshots under `.runtime/toolchain/browsers`).
- **Instructions**: the pipeline's own, below this line of rules. They were written for a builder that a harness
  starts, so read four things your way:
  - **Tools.** A tool they name (`update_progress`, `get_progress`, `sample_frames`, `replay_compare`, ...) is a
    command, run from the repository root: `{tool} TOOL '{{"json": "arguments"}}'`. `{tool}` alone lists the
    tools this build has with their arguments (its tool servers: {', '.join(prepared['tools'])}). A tool the list
    does not have is not part of this build.
  - **Looking at images.** `view_image` means opening the image file with whatever you look at images with.
  - **Goals, turns and rounds.** There is no goal to create or update and no harness that ends a turn. You are
    done when `uv run python -m recreate status {name}` says the target ({target}%) and the runtime checks are
    met; until then, go on. If your session ends first, a later one reads this file and `get_progress` and goes on
    from the workspace as it is.
  - **Network and installs.** The workspace's modules are complete; do not install others into the game.
- **Helpers.** Use subagents of your own for parts of the work if you have them. Keep one builder's record:
  `update_progress` is the only writer of `builder_checks.json`.
- **When it is built**: `uv run python -m recreate deliver {name}`.

---

{body}
"""


def build(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m recreate build")
    parser.add_argument("name")
    parser.add_argument("--tripo", action="store_true", help="Tripo models: pre-generated from the asset list, and the Tripo tools")
    parser.add_argument("--reconstruct", choices=("first", "third"), help="Gaussian-splat reconstruction of the place (a recording with inputs)")
    parser.add_argument("--no-render-kit", action="store_true", help="leave out the physically based render kit and its look fitting (on by default)")
    parser.add_argument("--target", type=int, default=100, help="the requirement pass target in percent (default 100)")
    args = parser.parse_args(argv)
    data = load(args.name)
    if data.get("status") != "analyzed" and not (data.get("build") or {}).get("run"):
        raise SystemExit(f"{args.name} has no contract handed off yet (status: {data.get('status')}): "
                         f"python -m recreate analyze {args.name}, then handoff")
    features = [*CORE_FEATURES, *(f for f, on in (("tripo_assets", args.tripo), ("render_kit", not args.no_render_kit),
                                                  ("reconstruction", bool(args.reconstruct))) if on)]
    prepared = prepare(args.name, features, view=args.reconstruct or "", target=args.target)
    file = folder(args.name) / INSTRUCTIONS
    file.write_text(instructions(args.name, prepared, args.target), encoding="utf-8")
    data = load(args.name)
    data.update(status="building", build={"run": str(prepared["run"]), "features": features, "target": args.target,
                                          "gl_backend": prepared["gl_backend"]})
    save(args.name, data)
    emit({"instructions": str(file), "workspace": str(prepared["candidate"]), "run": str(prepared["run"]),
          "tools": prepared["tools"], "target": args.target,
          "next": f"read {file.name} and build the game, then python -m recreate deliver {args.name}"})
    return 0


def progress(name: str) -> dict[str, Any] | None:
    """The build's own record against its target, as the pipeline reads it; None before there is a build."""
    from bench_builder.build_progress import read_build_progress
    from bench_builder.program_bench import RUN_ROOT

    build = load(name).get("build") or {}
    if not build.get("run"):
        return None
    run = Path(build["run"])
    return read_build_progress(RUN_ROOT, run.parent.name, run.name, int(build.get("target") or 100))


def status(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        raise SystemExit("python -m recreate status NAME")
    name = argv[0]
    data = load(name)
    out: dict[str, Any] = {"name": name, "task_id": data["task_id"], "status": data.get("status")}
    if (data.get("analysis") or {}).get("job_id") and not (data.get("build") or {}).get("run"):
        from recreate import analysis

        owed = analysis.pending(name)
        out["contract"] = {"ready": not owed, "pending": owed[:12], "more": max(0, len(owed) - 12)}
    record = progress(name)
    if record is not None:
        out["build"] = {key: record.get(key) for key in (
            "passed", "partial", "failed", "pending", "total", "percentage", "weightedPercentage", "targetPercent",
            "targetSatisfied", "runtimeChecks", "runtimeSatisfied", "scoredBy", "warnings") if record.get(key) is not None}
        out["build"]["complete"] = bool(record.get("targetSatisfied") and record.get("runtimeSatisfied"))
    emit(out)
    return 0
