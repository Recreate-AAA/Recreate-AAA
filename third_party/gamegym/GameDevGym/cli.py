#!/usr/bin/env python3

from __future__ import annotations

from pathlib import Path

from gamegym import evals as _evals
from gamegym import recording as _recording
from gamegym import web_export as _web_export
from gamegym.config import DEFAULT_CONFIG
from gamegym_cli.parser import main

RecordingOptions = _recording.RecordingOptions
ReplayRecordingOptions = _recording.ReplayRecordingOptions

__all__ = [
    "RecordingOptions",
    "ReplayRecordingOptions",
    "eval_and_rate_game_with_gt_video_sessionless",
    "export_project_web",
    "main",
    "record_project",
    "record_url",
    "replay_record_project",
    "replay_record_url",
]


def eval_and_rate_game_with_gt_video_sessionless(
    path: str,
    gt_path: str,
    clean: bool = False,
    context_paths: list[str | Path] | None = None,
    threshold: bool = True,
    model: str | None = None,
    thinking_depth: str | None = None,
    output_dir: str | Path | None = None,
    schema: str | Path | None = None,
) -> Path:
    return _evals.judge_video(
        path,
        gt_path,
        clean,
        context_paths=context_paths or (),
        threshold=threshold,
        model=model,
        thinking_depth=thinking_depth,
        output_dir=output_dir,
        schema=schema,
        config=DEFAULT_CONFIG,
    )


def export_project_web(
    project: str | Path | None,
    output_dir: str | Path,
    **options,
) -> Path:
    return _web_export.export_project_web(project, output_dir, **options)


def record_project(
    project: str | Path | None,
    scene: str | None,
    options: RecordingOptions,
    seed: int | None = None,
    milestone: str | None = None,
) -> Path:
    return _recording.record_project(
        project,
        scene,
        options,
        seed=seed,
        milestone=milestone,
        config=DEFAULT_CONFIG,
    )


def replay_record_project(
    project: str | Path,
    replay_source: str | Path,
    options: ReplayRecordingOptions,
    scene: str | None = None,
    seed: int | None = None,
    milestone: str | None = None,
) -> Path:
    return _recording.replay_record_project(
        project,
        scene,
        options,
        replay_source,
        seed=seed,
        milestone=milestone,
        config=DEFAULT_CONFIG,
    )


def record_url(url: str, options: RecordingOptions) -> Path:
    return _recording.record_url(url, options, config=DEFAULT_CONFIG)


def replay_record_url(
    url: str,
    replay_source: str | Path,
    options: ReplayRecordingOptions,
) -> Path:
    return _recording.replay_record_url(
        url,
        options,
        replay_source,
        config=DEFAULT_CONFIG,
    )


if __name__ == "__main__":
    main()
