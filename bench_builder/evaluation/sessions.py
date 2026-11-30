"""GameGym sessions with Builder-owned hosting and browser configuration.

Only the planned-input compatibility boundary understands ProgramBench JSONL.
Capture and replay always use GameGym, including its full canonical event stream.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .optional_backend import backend_callable

load_browser_session = backend_callable("load_browser_session")
BrowserArtifacts = backend_callable("BrowserArtifacts", "gamegym.browser")
BrowserRunOptions = backend_callable("BrowserRunOptions", "gamegym.browser")
record_browser_url = backend_callable("record_browser_url", "gamegym.browser")
replay_browser_url = backend_callable("replay_browser_url", "gamegym.browser")

# GameGym starts a replay once the canvas exists and two animation frames have passed, which can be
# before a game has fetched and decoded its models. An aligned replay (``args.align_videos``, the one
# option every replay shares: evaluations, replay_compare and the completion review) first holds until
# no request has been in flight for 500 ms and gives the game a few seconds to decode what it fetched.
# Worker fetches count: Playwright reports them on the page. It then steps a fake clock one video
# frame at a time, so both videos show the same input moment at every second.
LOADING_LIMIT_SECONDS = 30
LOADING_SETTLE_SECONDS = 2.0


def wait_until_loaded(page, *, limit: float = LOADING_LIMIT_SECONDS, settle: float = LOADING_SETTLE_SECONDS) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=round(limit * 1000))
    except Exception:  # noqa: BLE001 - a page that keeps fetching still replays, after the limit
        pass
    page.wait_for_timeout(round(settle * 1000))


def artifacts_at(root: Path) -> BrowserArtifacts:
    root.mkdir(parents=True, exist_ok=True)
    artifacts = BrowserArtifacts(
        root,
        root / "recording.webm",
        root / "input.jsonl",
        root / "session_metadata.json",
        root / "frame_timestamps.jsonl",
        root / "browser.log",
    )
    for path in (artifacts.input, artifacts.frame_timestamps, artifacts.browser_log):
        path.touch(exist_ok=True)
    return artifacts


@contextmanager
def _replay_session(path: Path, *, validate_plan: bool = False) -> Iterator[tuple[Path, dict]]:
    """Resolve complete sessions or explicitly authored legacy input plans.

    A bare canonical trace has no reliable duration or initial conditions. It
    must have its session metadata; we never infer those from its last event.
    """
    candidates = (path,) if path.is_dir() else (path.parent, path.with_suffix(""))
    for candidate in candidates:
        if (candidate / "session_metadata.json").is_file():
            # Discard the parsed events before yielding; GameGym reads them for
            # replay, while Builder needs only the validated session metadata.
            metadata = load_browser_session(candidate)[1]
            yield candidate, metadata
            return
    from bench_builder.webgame_playwright import (
        _load_trajectory,
        write_gamegym_trajectory,
    )

    events, stop_ms = _load_trajectory(path)
    if stop_ms is None or stop_ms <= 0:
        raise ValueError(
            "Replay needs a complete GameGym session or a plan with an explicit duration; re-record this legacy take."
        )
    with tempfile.TemporaryDirectory(prefix="gbb-input-plan-") as temporary:
        root = Path(temporary)
        write_gamegym_trajectory(root / "input.jsonl", events=events)
        del events
        metadata = {
            "schema": "gamegym.browser.session.v1",
            "status": "complete",
            "source": {"kind": "authored-input-plan"},
            "viewport": {"width": 1280, "height": 720},
            "timing": {"duration_seconds": stop_ms / 1000},
        }
        (root / "session_metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        if validate_plan:
            metadata = load_browser_session(root)[1]
        yield root, metadata


@contextmanager
def replay_source(path: Path) -> Iterator[Path]:
    """Resolve a replay source while retaining the path-only compatibility API."""
    with _replay_session(path) as (source, _metadata):
        yield source


def legacy_view(session: Path, target: Path, *, url: str, determinism: dict) -> None:
    """Derived keyboard/pointer view for existing authoring manifests, never replay input."""
    from bench_builder.webgame_playwright import write_trajectory

    _, metadata, canonical = load_browser_session(session)
    events = []
    actions = {
        "key_press": ("keyboard", "down"),
        "key_release": ("keyboard", "up"),
        "mouse_press": ("pointer", "down"),
        "mouse_release": ("pointer", "up"),
        "mouse_move": ("pointer", "move"),
    }
    for event in canonical:
        if event["event"] not in actions:
            continue
        kind, action = actions[event["event"]]
        value = {
            "type": kind,
            "action": action,
            "timestamp_ms": event["time_ns"] / 1_000_000,
        }
        if kind == "keyboard":
            value["key"] = event.get("key") or event.get("code", "")
        else:
            value.update(
                x=event.get("canvas_x", 0),
                y=event.get("canvas_y", 0),
                button=event.get("button", 0),
            )
        events.append(value)
    duration = (
        metadata["timing"].get("source_duration_seconds")
        or metadata["timing"]["duration_seconds"]
    )
    write_trajectory(
        target,
        url=url,
        events=events,
        stop_timestamp_ms=duration * 1000,
        random_seed=determinism.get("math_random_seed"),
        policy_version=determinism.get("policy_version"),
    )


REPLAY_CLOCK_ENV = "GBB_REPLAY_CLOCK"
REPLAY_CLOCK_HZ = 30


def replay_clock_hz(environ: dict[str, str] | None = None) -> int:
    """Steps per second of the web replay clock; 0 replays on the wall clock (``GBB_REPLAY_CLOCK=off``).

    A web replay used to follow real time: an input was sent when its moment came and the game moved by
    however long each frame took. One long frame then put the player somewhere else, and six minutes of
    recorded inputs ended in a different place on every run. On the fixed-step clock the page's time moves
    one step per rendered frame instead, so a slow machine plays in slow motion and the result is the same.
    The recorded inputs sit on a 30 Hz grid, hence one step per input sample by default."""
    value = (os.environ if environ is None else environ).get(REPLAY_CLOCK_ENV, "").strip().casefold()
    if value in {"off", "wall", "0", "false", "no"}:
        return 0
    try:
        return max(10, min(240, int(value))) if value else REPLAY_CLOCK_HZ
    except ValueError:
        return REPLAY_CLOCK_HZ


def run_browser(args, *, recording: bool, godot: bool = False) -> Path:
    from bench_builder import webgame_playwright as runtime

    project = runtime._project(args.project)
    root = (getattr(args, "video", None) or args.screenshot).parent.resolve()
    artifacts = artifacts_at(root)
    diagnostics = []
    diagnostics_path = (
        getattr(args, "diagnostics", None) or root / "recording.diagnostics.json"
    )
    determinism = {}
    if not recording and args.trajectory.is_file():
        try:
            determinism = runtime.read_trajectory_determinism(args.trajectory)
        except ValueError:
            pass  # Canonical sessions carry Builder configuration in metadata.
    if getattr(args, "random_seed", None) is not None:
        determinism = {
            "math_random_seed": args.random_seed,
            "policy_version": "builder-random-v1",
        }
    if getattr(args, "display", None):
        os.environ["DISPLAY"] = args.display
    stop = getattr(args, "stop_signal", None)
    if recording and stop and not args.signal_precleared:
        stop.unlink(missing_ok=True)
    # Builder replays (replay_compare) also collect the story beats the page reports.
    beats_path = getattr(args, "beats", None)
    # ... and the build's scene probe (window.__gbbSceneProbe), for measured camera and object placement.
    probe_path = getattr(args, "probe", None)
    # ... and window.__gameState over time, for scripted rule probes (bench_builder.rule_probes).
    state_path = getattr(args, "state", None)
    # ... and what the build sounds like: loudness and band energies ten times a second (bench_builder.audio_meter).
    audio_path = getattr(args, "audio", None)
    # ... and the recording's analog sticks, played back through the Gamepad API (bench_builder.gamepad_replay).
    gamepad_path = getattr(args, "gamepad", None)
    completed = False
    recover_screenshot = False
    with runtime._serve(project) as url:
        from bench_builder.checkpoints import launch_url
        url = launch_url(url, getattr(args, "checkpoint", None))

        def configure(context):
            runtime._install_network_guard(context, origin=url, diagnostics=diagnostics)
            runtime._install_context_diagnostics(context, diagnostics)
            runtime._install_deterministic_random(
                context, determinism.get("math_random_seed")
            )
            if beats_path:
                from bench_builder.story_beats import BEAT_RECORDER_SCRIPT

                context.add_init_script(BEAT_RECORDER_SCRIPT)
            if probe_path:
                from bench_builder.spatial_compare import PROBE_RECORDER_SCRIPT

                context.add_init_script(PROBE_RECORDER_SCRIPT)
            if state_path:
                from bench_builder.rule_probes import STATE_RECORDER_SCRIPT

                context.add_init_script(STATE_RECORDER_SCRIPT)
            if audio_path:
                from bench_builder.audio_meter import AUDIO_METER_SCRIPT

                context.add_init_script(AUDIO_METER_SCRIPT)
            if gamepad_path:
                from bench_builder.gamepad_replay import playback_script

                script = playback_script(gamepad_path, float(getattr(args, "gamepad_start", 0.0) or 0.0))
                if script:
                    context.add_init_script(script)
            context.tracing.start(screenshots=False, snapshots=False, sources=False)

        def ready(page):
            runtime._install_page_diagnostics(page, diagnostics)
            # rule_probes waits for loading without aligning to a reference video.
            if getattr(args, "align_videos", False) or getattr(args, "wait_until_loaded", False):
                wait_until_loaded(page)
            signal = getattr(args, "start_signal", None)
            if signal:
                runtime._wait_for_signal(
                    signal, args.timeout_seconds, action="replay start"
                )

        def finished(page):
            nonlocal recover_screenshot
            from playwright.sync_api import TimeoutError as ScreenshotTimeout

            if beats_path:
                from bench_builder.story_beats import write_page_beats

                write_page_beats(page, beats_path)
            if probe_path:
                from bench_builder.spatial_compare import write_probe_log

                write_probe_log(page, probe_path)
            if state_path:
                from bench_builder.rule_probes import write_state_log

                write_state_log(page, state_path)
            if audio_path:
                from bench_builder.audio_meter import write_audio_log

                write_audio_log(page, audio_path)
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            try:
                page.screenshot(path=str(args.screenshot))
            except ScreenshotTimeout:
                if recording or args.headless:
                    raise
                recover_screenshot = True
            args.trace.parent.mkdir(parents=True, exist_ok=True)
            page.context.tracing.stop(path=str(args.trace))

        options = BrowserRunOptions(
            headed=not args.headless,
            startup_timeout=args.timeout_seconds,
            configure_context=configure,
            on_ready=ready,
            on_finished=finished,
            stop_requested=stop.exists
            if recording and stop
            else getattr(args, "cancel_requested", None),
            # Aligned browser-game replays step a fake clock one video frame at a time (Godot follows
            # its physics ticks), so the video matches the reference frame for frame under any load.
            frame_stepped=not recording and not godot and bool(getattr(args, "align_videos", False)),
        )
        common = {
            "url": url,
            "sessions_path": root.parent,
            "session_prefix": root.name,
            "options": options,
            "artifacts": artifacts,
            "source": {
                "kind": getattr(
                    args,
                    "source_kind",
                    "program-bench-reference"
                    if recording
                    else "program-bench-isolated-candidate",
                ),
                "url": url,
            },
        }
        try:
            if recording:
                record_browser_url(
                    **common, duration=args.timeout_seconds, require_godot_bridge=godot
                )
            else:
                with _replay_session(args.trajectory, validate_plan=True) as (source, metadata):
                    determinism.update(metadata.get("determinism") or {})
                    viewport = metadata.get("viewport") or {
                        "width": 1280,
                        "height": 720,
                    }
                    common["options"] = replace(
                        options, viewport=(viewport["width"], viewport["height"]),
                        # Web replays run on a fixed-step clock, so the same inputs give the same game.
                        logical_clock_hz=0 if godot else replay_clock_hz(),
                        logical_clock_auto_hold=not (getattr(args, "align_videos", False)
                                                     or getattr(args, "wait_until_loaded", False)),
                    )
                    common["source"]["replay_source"] = str(source)
                    replay_browser_url(
                        **common, replay_source=source, use_godot_bridge=godot
                    )
            if recover_screenshot:
                # The desktop compositor can stop serving screenshots after the replay.
                # Recover its final recorded frame only after GameGym finalizes the video.
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-abort_on", "empty_output", "-y", "-sseof", "-2", "-i",
                     str(root / "recording.webm"), "-an", "-update", "1", str(args.screenshot)],
                    check=True, timeout=45,
                )
                if not args.screenshot.is_file() or not args.screenshot.stat().st_size:
                    raise RuntimeError("No final video frame for the replay screenshot")
            completed = True
        finally:
            runtime._write_diagnostics(
                diagnostics_path,
                status="complete" if completed else "failed",
                mode="record" if recording else "replay",
                url=url,
                diagnostics=diagnostics,
            )
            if artifacts.metadata.is_file():
                metadata = json.loads(artifacts.metadata.read_text())
                metadata["determinism"] = determinism
                metadata["builder_backend"] = "gamegym"
                if recover_screenshot and completed:
                    metadata["screenshot_source"] = "final_recorded_frame"
                artifacts.metadata.write_text(
                    json.dumps(metadata, indent=2), encoding="utf-8"
                )
        if recording:
            legacy_view(root, args.trajectory, url=url, determinism=determinism)
    return root
