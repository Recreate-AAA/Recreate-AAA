"""The footage analysis tools from the command line: the same calls the video_agent MCP server serves.

    python -m recreate look NAME TOOL ['{"json": "arguments"}']
    python -m recreate look NAME --list

The package is the Video Agent's own (dataset/task/TASK/video_agent/): frames and crops are written under its
samples/, and the paths in the answer are relative to it. Open them as images to look at them.
"""

from __future__ import annotations

import inspect
import json
import sys

from recreate.project import emit, load

SERVICE = ("get_video_metadata", "sample_frames", "measure_view", "measure_camera_motion", "measure_room", "scan_walkthrough")
INVENTORY = ("get_inventory_status", "inspect_checkpoint", "detect_objects", "draft_asset_manifest")


def _tools(name: str):
    from bench_builder.video_agent_inventory import VideoInventoryService
    from bench_builder.video_agent_tools import VideoAgentToolService

    from bench_builder.program_bench import TASK_ROOT

    package = TASK_ROOT / load(name)["task_id"] / "video_agent"
    service = VideoAgentToolService(package / "input", package / "overview", package / "samples")
    service.analysis_dir = package / "analysis"
    inventory = VideoInventoryService(service, package / "analysis")
    return {**{tool: getattr(service, tool) for tool in SERVICE}, **{tool: getattr(inventory, tool) for tool in INVENTORY}}


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    name, rest = argv[0], argv[1:]
    load(name)
    tools = _tools(name)
    if not rest or rest[0] in ("--list", "-l"):
        emit({tool: (inspect.getdoc(call) or "").split("\n\n")[0] + f"  args: {list(inspect.signature(call).parameters)}"
              for tool, call in tools.items()})
        return 0
    tool = rest[0]
    if tool not in tools:
        raise SystemExit(f"unknown tool {tool}; one of: {', '.join(tools)}")
    try:
        arguments = json.loads(rest[1]) if len(rest) > 1 else {}
    except ValueError as exc:
        raise SystemExit(f"the arguments are one JSON object: {exc}")
    try:
        emit(tools[tool](**arguments))
    except TypeError as exc:
        raise SystemExit(f"{tool}{inspect.signature(tools[tool])}: {exc}")
    except Exception as exc:  # noqa: BLE001 - the tools raise their own error types with readable messages
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 1
    return 0
