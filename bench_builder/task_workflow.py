"""Task workflow configurations for tasks recreated from gameplay footage.

A configuration is a plain-text file in ``task_workflows/``: an optional ``# Label`` first
line, then one option name per line. Choosing a configuration checks its options. The
shipped Video to Game and Recording to Game configurations reproduce the two original
workflows; builds still choose their inputs only through the presence of a development
draft, so every option combination maps onto an existing Build path.

Recording footage after video footage adds GameGym sessions to the video task itself:
its ``recordings/`` folder, entrances and evaluation cases. Without it the video task is
exactly the original Video to Game task.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
import re
from typing import Any

CONFIGURATION_DIR = Path(__file__).with_name("task_workflows")
FOOTAGE = "footage"

# name -> (label, description, group, stage, required option). At least one footage
# option is chosen when a task is created; build options apply to new builds.
OPTIONS: dict[str, dict[str, str]] = {
    "video_footage": {
        "label": "Video footage",
        "description": "A video from a URL or a local file: one clip, reference frames and Video Agent analysis.",
        "group": FOOTAGE, "stage": "create", "requires": "",
    },
    "recording_footage": {
        "label": "Recording footage",
        "description": "GameGym sessions with input traces, entrances and evaluation cases. "
                       "With video footage they follow the video steps in the same task.",
        "group": FOOTAGE, "stage": "create", "requires": "",
    },
    "task_inputs": {
        "label": "Build from task inputs",
        "description": "Builder receives the frames, clip, GAMEPLAY.md and Video Agent documents, and waits "
                       "for the analysis to finish. Off: Builder receives the development input package.",
        "group": "", "stage": "build", "requires": "video_footage",
    },
}
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")


class TaskWorkflowError(ValueError):
    """Raised when a task workflow configuration is malformed."""


def normalize_options(value: Iterable[str]) -> tuple[str, ...]:
    """Options in canonical order; unknown names, missing footage and unmet requirements are rejected."""
    names = set()
    for item in value:
        if item not in OPTIONS:
            raise TaskWorkflowError(f"Unknown task workflow option: {item}")
        names.add(item)
    if not any(OPTIONS[name]["group"] == FOOTAGE for name in names):
        raise TaskWorkflowError("Choose at least one footage option")
    for name in names:
        required = OPTIONS[name]["requires"]
        if required and required not in names:
            raise TaskWorkflowError(f"{name} requires {required}")
    return tuple(name for name in OPTIONS if name in names)


def parse_configuration(text: str, *, configuration_id: str) -> dict[str, Any]:
    lines = [line.strip() for line in text.splitlines()]
    label = configuration_id
    if lines and lines[0].startswith("#"):
        label = lines[0].lstrip("#").strip() or configuration_id
    options = [line for line in lines if line and not line.startswith("#")]
    return {"id": configuration_id, "label": label, "options": list(normalize_options(options))}


def load_configurations(root: Path = CONFIGURATION_DIR) -> list[dict[str, Any]]:
    """Every configuration, grouped by footage in option order, then by file name."""
    configurations = []
    for path in sorted(root.glob("*.txt")):
        if path.is_symlink() or not _ID.match(path.stem):
            raise TaskWorkflowError(f"Invalid task workflow configuration file: {path.name}")
        try:
            configurations.append(parse_configuration(path.read_text(encoding="utf-8"), configuration_id=path.stem))
        except TaskWorkflowError as exc:
            raise TaskWorkflowError(f"{path.name}: {exc}") from exc
    order = list(OPTIONS)
    return sorted(configurations, key=lambda item: (order.index(item["options"][0]), item["id"]))


def task_footage(package_dir: Path, source: Mapping[str, Any]) -> list[str]:
    """The footage a task was created from; repository tasks have none."""
    video = source.get("origin") == "gameplay_video" or (package_dir / "reference_video" / "video-source.json").is_file()
    recordings = source.get("kind") == "recordings" or (video and (package_dir / "recordings").is_dir())
    return [name for name, present in (("video_footage", video), ("recording_footage", recordings)) if present]


def catalog(root: Path = CONFIGURATION_DIR) -> dict[str, Any]:
    return {
        "options": [{"id": name, **spec} for name, spec in OPTIONS.items()],
        "configurations": load_configurations(root),
    }
