from __future__ import annotations

import shutil
from pathlib import Path

from .browser import DEFAULT_VIEWPORT, GodotWebExporter, parse_viewport


def export_project_web(
    project: str | Path | None,
    output_dir: str | Path,
    *,
    scene: str | None = None,
    seed: int | None = None,
    milestone: str | None = None,
    viewport: tuple[int, int] = DEFAULT_VIEWPORT,
    web_threads: bool = False,
    verbose: bool = False,
    godot_binary: str = "godot",
) -> Path:
    """Export an arbitrary Godot project to a persistent Web directory."""
    project_path = Path(project or ".").expanduser().resolve()
    target = Path(output_dir).expanduser().resolve()
    if target == project_path or target == Path(target.anchor):
        raise ValueError("Web export output must not replace the project or filesystem root")
    with GodotWebExporter(
        project_path,
        scene=scene,
        seed=seed,
        milestone=milestone,
        viewport=parse_viewport(viewport),
        web_threads=web_threads,
        verbose=verbose,
        godot_binary=godot_binary,
    ) as build:
        if target.exists():
            if not target.is_dir():
                raise ValueError(f"Web export output is not a directory: {target}")
            shutil.rmtree(target)
        shutil.copytree(build.web_root, target)
    return target
