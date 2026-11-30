from __future__ import annotations

import argparse
from pathlib import Path

from gamegym.browser import DEFAULT_VIEWPORT, browser_doctor, parse_viewport
from gamegym.config import DEFAULT_CONFIG, GameGymConfig
from gamegym.evals import judge_video
from gamegym.recording import (
    DEFAULT_SESSIONS_PATH,
    RecordingOptions,
    ReplayRecordingOptions,
    record_project,
    record_url,
    replay_record_project,
    replay_record_url,
)
from gamegym.web_export import export_project_web


def _viewport_argument(value: str) -> tuple[int, int]:
    try:
        return parse_viewport(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_common_recording_options(
    parser: argparse.ArgumentParser,
    *,
    session_prefix: str,
    replay: bool = False,
    godot_export: bool = True,
) -> None:
    parser.add_argument("--sessions-path", type=Path, default=DEFAULT_SESSIONS_PATH)
    parser.add_argument("--session-prefix", default=session_prefix)
    parser.add_argument(
        "--viewport",
        type=_viewport_argument,
        default=None if replay else DEFAULT_VIEWPORT,
        help=(
            "Browser viewport in WIDTHxHEIGHT form"
            + ("; defaults to the replay source viewport" if replay else " (default: 1280x720)")
        ),
    )
    parser.add_argument("--headed", action="store_true")
    parser.add_argument(
        "--click-to-start",
        action="store_true",
        help="With --headed, wait for a visible click before recording",
    )
    parser.add_argument("--startup-timeout", type=float, default=60.0)
    parser.add_argument("--browser", choices=("chromium",), default="chromium")
    if godot_export:
        parser.add_argument("--web-threads", action="store_true")
        parser.add_argument(
            "--verbose",
            action="store_true",
            help="Print Godot import/export output",
        )
    else:
        parser.set_defaults(web_threads=False, verbose=False)


def _add_recording_options(
    parser: argparse.ArgumentParser,
    *,
    session_prefix: str,
    godot_export: bool = True,
) -> None:
    parser.add_argument("--duration", required=True, type=float)
    _add_common_recording_options(
        parser,
        session_prefix=session_prefix,
        godot_export=godot_export,
    )


def _add_context_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--context",
        dest="context_paths",
        type=Path,
        nargs="+",
        action="extend",
        default=[],
        metavar="FILE",
        help="Context files copied into the judge workspace; may be repeated",
    )


def _add_judge_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", help="Judge model override")
    parser.add_argument(
        "--thinking-depth",
        "--thinking-level",
        "--reasoning-effort",
        dest="thinking_depth",
        help="Judge reasoning-effort override",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Record, replay, and evaluate Godot or browser games"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    record_project_parser = subparsers.add_parser(
        "record-project", help="Export and record an arbitrary Godot project"
    )
    record_project_parser.add_argument("--project", type=Path, default=None)
    record_project_parser.add_argument("--scene")
    record_project_parser.add_argument("--seed", type=int)
    record_project_parser.add_argument("--milestone")
    _add_recording_options(record_project_parser, session_prefix="record_project")

    replay_project_parser = subparsers.add_parser(
        "replay-record-project",
        aliases=["replay-record"],
        help="Replay a browser session against an arbitrary Godot project",
    )
    replay_project_parser.add_argument("--project", "-p", type=Path, required=True)
    replay_project_parser.add_argument(
        "--replay-source", "--session", type=Path, required=True
    )
    replay_project_parser.add_argument("--scene")
    replay_project_parser.add_argument("--seed", type=int)
    replay_project_parser.add_argument("--milestone")
    _add_common_recording_options(
        replay_project_parser,
        session_prefix="replay_record_project",
        replay=True,
    )

    record_url_parser = subparsers.add_parser(
        "record-url", help="Record an arbitrary browser-game URL"
    )
    record_url_parser.add_argument("--url", required=True)
    _add_recording_options(
        record_url_parser,
        session_prefix="record_url",
        godot_export=False,
    )

    replay_url_parser = subparsers.add_parser(
        "replay-record-url", help="Replay a browser session against an arbitrary URL"
    )
    replay_url_parser.add_argument("--url", required=True)
    replay_url_parser.add_argument(
        "--replay-source", "--session", type=Path, required=True
    )
    _add_common_recording_options(
        replay_url_parser,
        session_prefix="replay_record_url",
        replay=True,
        godot_export=False,
    )

    doctor_parser = subparsers.add_parser(
        "browser-doctor", help="Check Godot Web, Chromium, Playwright, and FFmpeg"
    )
    doctor_parser.add_argument("--web-threads", action="store_true")

    export_parser = subparsers.add_parser(
        "export-web", help="Export an arbitrary Godot project for Web"
    )
    export_parser.add_argument("--project", type=Path, default=None)
    export_parser.add_argument("--output", type=Path, required=True)
    export_parser.add_argument("--scene")
    export_parser.add_argument("--seed", type=int)
    export_parser.add_argument("--milestone")
    export_parser.add_argument("--viewport", type=_viewport_argument, default=DEFAULT_VIEWPORT)
    export_parser.add_argument("--web-threads", action="store_true")
    export_parser.add_argument("--verbose", action="store_true")

    rate_parser = subparsers.add_parser(
        "rate-vid-sessionless",
        aliases=["sessionless-rate-vid", "judge"],
        help="Threshold-judge a candidate session against a ground-truth session",
    )
    rate_parser.add_argument("--path", "-p", required=True)
    rate_parser.add_argument("--gt-path", required=True)
    rate_parser.add_argument("--clean", "-C", action="store_true")
    rate_parser.add_argument("--output-dir", type=Path)
    rate_parser.add_argument(
        "--schema",
        type=Path,
        help="Evaluation schema directory or schema.json manifest",
    )
    _add_context_argument(rate_parser)
    _add_judge_options(rate_parser)
    return parser


def _recording_options(args: argparse.Namespace) -> RecordingOptions:
    return RecordingOptions(
        duration=args.duration,
        sessions_path=args.sessions_path,
        session_prefix=args.session_prefix,
        viewport=args.viewport,
        headed=args.headed,
        click_to_start=args.click_to_start,
        startup_timeout=args.startup_timeout,
        browser=args.browser,
        web_threads=args.web_threads,
        verbose=args.verbose,
    )


def _replay_options(args: argparse.Namespace) -> ReplayRecordingOptions:
    return ReplayRecordingOptions(
        sessions_path=args.sessions_path,
        session_prefix=args.session_prefix,
        viewport=args.viewport,
        headed=args.headed,
        click_to_start=args.click_to_start,
        startup_timeout=args.startup_timeout,
        browser=args.browser,
        web_threads=args.web_threads,
        verbose=args.verbose,
    )


def dispatch(args: argparse.Namespace, *, config: GameGymConfig = DEFAULT_CONFIG) -> None:
    match args.command:
        case "record-project":
            print(
                record_project(
                    args.project,
                    args.scene,
                    _recording_options(args),
                    seed=args.seed,
                    milestone=args.milestone,
                    config=config,
                )
            )
        case "replay-record-project" | "replay-record":
            print(
                replay_record_project(
                    args.project,
                    args.scene,
                    _replay_options(args),
                    args.replay_source,
                    seed=args.seed,
                    milestone=args.milestone,
                    config=config,
                )
            )
        case "record-url":
            print(record_url(args.url, _recording_options(args), config=config))
        case "replay-record-url":
            print(
                replay_record_url(
                    args.url,
                    _replay_options(args),
                    args.replay_source,
                    config=config,
                )
            )
        case "browser-doctor":
            checks = browser_doctor(
                web_threads=args.web_threads, raise_on_failure=False
            )
            if any(not check.ok for check in checks):
                raise SystemExit(1)
        case "export-web":
            print(
                export_project_web(
                    args.project,
                    args.output,
                    scene=args.scene,
                    seed=args.seed,
                    milestone=args.milestone,
                    viewport=args.viewport,
                    web_threads=args.web_threads,
                    verbose=args.verbose,
                )
            )
        case "rate-vid-sessionless" | "sessionless-rate-vid" | "judge":
            print(
                judge_video(
                    args.path,
                    args.gt_path,
                    args.clean,
                    context_paths=args.context_paths,
                    model=args.model,
                    thinking_depth=args.thinking_depth,
                    output_dir=args.output_dir,
                    schema=args.schema,
                    config=config,
                )
            )


def main(
    argv: list[str] | None = None, *, config: GameGymConfig = DEFAULT_CONFIG
) -> None:
    args = build_parser().parse_args(argv)
    dispatch(args, config=config)
