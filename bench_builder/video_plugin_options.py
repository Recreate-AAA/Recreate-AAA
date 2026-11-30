"""Small declarative setting schema shared by video plugins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PluginOptionSpec:
    key: str
    label: str
    widget: str
    default: Any = None
    choices: tuple[Any, ...] = ()
    minimum: float | int | None = None
    maximum: float | int | None = None
    step: float | int | None = None
    help: str = ""


__all__ = ["PluginOptionSpec"]
