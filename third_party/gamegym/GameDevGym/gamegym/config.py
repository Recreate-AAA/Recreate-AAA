from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


COPYTREE_TRANSIENT_NAMES = {
    "node_modules",
    "dist",
    "test-results",
    "playwright-report",
    ".vite",
    "dev-server.out.log",
    "dev-server.err.log",
}


@dataclass(frozen=True)
class GameGymConfig:
    root: Path
    runs_directory: Path
    tasks_directory: Path
    webgame_engine_directory: Path
    model_name: str
    codex_sessions_directory: Path
    sandbox_root: Path
    fixed_sandbox_path: Path
    fork_session_wait_seconds: float = 8.0


def default_config(root: Path | None = None) -> GameGymConfig:
    if root is None:
        code_root = Path(__file__).resolve().parent.parent
        root = code_root.parent
    else:
        code_root = root
    sandbox_root = Path("/tmp") / "gamegym_codex_workspaces"
    return GameGymConfig(
        root=root,
        runs_directory=root / "runs",
        tasks_directory=code_root / "tasks",
        webgame_engine_directory=code_root / "webgame-engine",
        model_name="gpt-5.5",
        codex_sessions_directory=Path(os.path.expanduser("~/.codex/sessions")),
        sandbox_root=sandbox_root,
        fixed_sandbox_path=sandbox_root / "workspace",
    )


DEFAULT_CONFIG = default_config()
