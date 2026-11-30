from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .browser import (
    DEFAULT_VIEWPORT,
    BrowserArtifacts,
    BrowserHTTPServer,
    BrowserLog,
    BrowserRunOptions,
    GodotWebExporter,
    load_browser_session,
    parse_viewport,
    record_browser_url,
    replay_browser_url,
)
from .config import DEFAULT_CONFIG, GameGymConfig


DEFAULT_SESSIONS_PATH = DEFAULT_CONFIG.root / "recordings" / "sessions"


@dataclass(frozen=True)
class RecordingOptions:
    duration: float
    sessions_path: Path = DEFAULT_SESSIONS_PATH
    session_prefix: str = "record"
    viewport: tuple[int, int] = DEFAULT_VIEWPORT
    headed: bool = False
    click_to_start: bool = False
    startup_timeout: float = 60.0
    browser: str = "chromium"
    web_threads: bool = False
    verbose: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "viewport", parse_viewport(self.viewport))
        if self.duration <= 0:
            raise ValueError("duration must be greater than zero")
        if self.click_to_start and not self.headed:
            raise ValueError("click-to-start requires headed mode")

    def browser_options(self) -> BrowserRunOptions:
        return BrowserRunOptions(
            viewport=self.viewport,
            headed=self.headed,
            click_to_start=self.click_to_start,
            startup_timeout=self.startup_timeout,
            browser=self.browser,
        )


@dataclass(frozen=True)
class ReplayRecordingOptions:
    sessions_path: Path = DEFAULT_SESSIONS_PATH
    session_prefix: str = "replay_record"
    viewport: tuple[int, int] | None = None
    headed: bool = False
    click_to_start: bool = False
    startup_timeout: float = 60.0
    browser: str = "chromium"
    web_threads: bool = False
    verbose: bool = False

    def __post_init__(self) -> None:
        if self.click_to_start and not self.headed:
            raise ValueError("click-to-start requires headed mode")

    def browser_options(self, source_metadata: dict) -> BrowserRunOptions:
        source_viewport = source_metadata.get("viewport", {})
        viewport = self.viewport
        if viewport is None:
            viewport = (
                int(source_viewport.get("width", DEFAULT_VIEWPORT[0])),
                int(source_viewport.get("height", DEFAULT_VIEWPORT[1])),
            )
        return BrowserRunOptions(
            viewport=parse_viewport(viewport),
            headed=self.headed,
            click_to_start=self.click_to_start,
            startup_timeout=self.startup_timeout,
            browser=self.browser,
        )


def _project_source(
    project: Path,
    *,
    scene: str | None,
    seed: int | None,
    milestone: str | None,
    web_threads: bool,
) -> dict:
    return {
        "kind": "godot-project",
        "project": str(project.expanduser().resolve()),
        "scene": scene,
        "seed": seed,
        "milestone": milestone,
        "web_threads": web_threads,
    }


def record_project(
    project: str | Path | None,
    scene: str | None,
    options: RecordingOptions,
    *,
    seed: int | None = None,
    milestone: str | None = None,
    config: GameGymConfig | None = None,
) -> Path:
    # An omitted project intentionally means the current working directory;
    # Godot then uses that project's configured default scene when scene is
    # also omitted.
    project_path = Path(project or ".").expanduser().resolve()
    artifacts = BrowserArtifacts.create(options.sessions_path, options.session_prefix)
    log = BrowserLog(artifacts.browser_log)
    source = _project_source(
        project_path,
        scene=scene,
        seed=seed,
        milestone=milestone,
        web_threads=options.web_threads,
    )
    try:
        with GodotWebExporter(
            project_path,
            scene=scene,
            seed=seed,
            milestone=milestone,
            viewport=options.viewport,
            web_threads=options.web_threads,
            verbose=options.verbose,
            log=log,
        ) as build:
            with BrowserHTTPServer(build.web_root, log=log) as server:
                assert server.url is not None
                return record_browser_url(
                    url=server.url + build.url_path,
                    duration=options.duration,
                    sessions_path=options.sessions_path,
                    session_prefix=options.session_prefix,
                    options=options.browser_options(),
                    source=source,
                    godot_scene=scene,
                    require_godot_bridge=True,
                    artifacts=artifacts,
                )
    except BaseException as exc:
        metadata = json.loads(artifacts.metadata.read_text(encoding="utf-8"))
        if metadata.get("status") == "initializing":
            metadata["status"] = "failed"
            metadata["error"] = {"type": type(exc).__name__, "message": str(exc)}
            artifacts.metadata.write_text(
                json.dumps(metadata, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        log.write("record-project", f"{type(exc).__name__}: {exc}")
        raise


def record_url(
    url: str,
    options: RecordingOptions,
    *,
    config: GameGymConfig | None = None,
) -> Path:
    if not url.startswith(("http://", "https://")):
        raise ValueError("record-url requires an http:// or https:// URL")
    return record_browser_url(
        url=url,
        duration=options.duration,
        sessions_path=options.sessions_path,
        session_prefix=options.session_prefix,
        options=options.browser_options(),
    )


def replay_record_url(
    url: str,
    options: ReplayRecordingOptions,
    replay_source: str | Path,
    *,
    config: GameGymConfig | None = None,
) -> Path:
    if not url.startswith(("http://", "https://")):
        raise ValueError("replay-record-url requires an http:// or https:// URL")

    source_dir, source_metadata, _events = load_browser_session(replay_source)
    source = {
        "kind": "url",
        "url": url,
        "replay_source": str(source_dir),
    }
    return replay_browser_url(
        url=url,
        replay_source=source_dir,
        sessions_path=options.sessions_path,
        session_prefix=options.session_prefix,
        options=options.browser_options(source_metadata),
        source=source,
    )


def replay_record_project(
    project: str | Path,
    scene: str | None,
    options: ReplayRecordingOptions,
    replay_source: str | Path,
    *,
    seed: int | None = None,
    milestone: str | None = None,
    config: GameGymConfig | None = None,
) -> Path:
    source_dir, source_metadata, _events = load_browser_session(replay_source)
    source_spec = source_metadata.get("source", {})
    if seed is None:
        raw_seed = source_spec.get("seed")
        seed = int(raw_seed) if raw_seed is not None else None
    if scene is None:
        scene = source_spec.get("scene")
    if milestone is None:
        milestone = source_spec.get("milestone")

    project_path = Path(project).expanduser().resolve()
    browser_options = options.browser_options(source_metadata)
    artifacts = BrowserArtifacts.create(options.sessions_path, options.session_prefix)
    log = BrowserLog(artifacts.browser_log)
    source = _project_source(
        project_path,
        scene=scene,
        seed=seed,
        milestone=milestone,
        web_threads=options.web_threads,
    )
    source["replay_source"] = str(source_dir)
    try:
        with GodotWebExporter(
            project_path,
            scene=scene,
            seed=seed,
            milestone=milestone,
            viewport=browser_options.viewport,
            web_threads=options.web_threads,
            verbose=options.verbose,
            log=log,
        ) as build:
            with BrowserHTTPServer(build.web_root, log=log) as server:
                assert server.url is not None
                return replay_browser_url(
                    url=server.url + build.url_path,
                    replay_source=source_dir,
                    sessions_path=options.sessions_path,
                    session_prefix=options.session_prefix,
                    options=browser_options,
                    source=source,
                    godot_scene=scene,
                    use_godot_bridge=True,
                    artifacts=artifacts,
                )
    except BaseException as exc:
        metadata = json.loads(artifacts.metadata.read_text(encoding="utf-8"))
        if metadata.get("status") == "initializing":
            metadata["status"] = "failed"
            metadata["error"] = {"type": type(exc).__name__, "message": str(exc)}
            artifacts.metadata.write_text(
                json.dumps(metadata, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        log.write("replay-project", f"{type(exc).__name__}: {exc}")
        raise
