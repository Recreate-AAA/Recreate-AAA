from __future__ import annotations

from typing import Protocol

from .config import GameGymConfig
from .process import run_and_stream


class AgentBackend(Protocol):
    def run_command(
        self, cmd: list[str], cwd: str | None = None
    ) -> tuple[list[str], int]: ...


class CodexAgentBackend:
    """Small adapter around the Codex CLI used by the video judge."""

    def __init__(self, config: GameGymConfig):
        self.config = config

    def run_command(
        self, cmd: list[str], cwd: str | None = None
    ) -> tuple[list[str], int]:
        return run_and_stream(cmd, cwd=cwd)
