"""Registry and entry-point discovery for gameplay-video processors."""

from __future__ import annotations

from functools import lru_cache
import importlib.metadata
import re
from typing import Any

from bench_builder.video_reference_processors.base import (
    VideoReferenceProcessor,
    VideoReferenceProcessorError,
)
from bench_builder.video_reference_processors.ffmpeg_frames import PLUGIN as FFMPEG_PLUGIN


ENTRY_POINT_GROUP = "gamedev_bench.video_reference_processors"
_PLUGIN_ID = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_BUILTINS: tuple[VideoReferenceProcessor, ...] = (FFMPEG_PLUGIN,)
_REGISTERED: dict[str, VideoReferenceProcessor] = {}


def _checked(plugin: Any) -> VideoReferenceProcessor:
    candidate = plugin() if isinstance(plugin, type) else plugin
    plugin_id = str(getattr(getattr(candidate, "descriptor", None), "plugin_id", ""))
    if not _PLUGIN_ID.fullmatch(plugin_id):
        raise VideoReferenceProcessorError("video reference processor id is invalid")
    for method in ("validate_options", "prepare"):
        if not callable(getattr(candidate, method, None)):
            raise VideoReferenceProcessorError(
                f"video reference processor {plugin_id} is missing {method}()"
            )
    return candidate


@lru_cache(maxsize=1)
def _entry_point_plugins() -> tuple[VideoReferenceProcessor, ...]:
    discovered: list[VideoReferenceProcessor] = []
    for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        try:
            discovered.append(_checked(entry_point.load()))
        except (ImportError, AttributeError, TypeError, VideoReferenceProcessorError) as exc:
            raise VideoReferenceProcessorError(
                f"could not load video reference processor {entry_point.name}: {exc}"
            ) from exc
    return tuple(discovered)


def register_video_reference_processor(
    plugin: VideoReferenceProcessor, *, replace: bool = False
) -> None:
    candidate = _checked(plugin)
    plugin_id = candidate.descriptor.plugin_id
    existing = {item.descriptor.plugin_id for item in (*_BUILTINS, *_entry_point_plugins())}
    if (plugin_id in existing or plugin_id in _REGISTERED) and not replace:
        raise VideoReferenceProcessorError(
            f"video reference processor is already registered: {plugin_id}"
        )
    _REGISTERED[plugin_id] = candidate


def unregister_video_reference_processor(plugin_id: str) -> None:
    _REGISTERED.pop(str(plugin_id), None)


def video_reference_processors() -> tuple[VideoReferenceProcessor, ...]:
    ordered: dict[str, VideoReferenceProcessor] = {}
    for plugin in (*_BUILTINS, *_entry_point_plugins()):
        candidate = _checked(plugin)
        plugin_id = candidate.descriptor.plugin_id
        if plugin_id in ordered and ordered[plugin_id] is not candidate:
            raise VideoReferenceProcessorError(
                f"duplicate video reference processor id: {plugin_id}"
            )
        ordered[plugin_id] = candidate
    for plugin in _REGISTERED.values():
        candidate = _checked(plugin)
        ordered[candidate.descriptor.plugin_id] = candidate
    return tuple(ordered.values())


def get_video_reference_processor(plugin_id: str) -> VideoReferenceProcessor:
    identifier = str(plugin_id).strip().casefold()
    for plugin in video_reference_processors():
        if plugin.descriptor.plugin_id == identifier:
            return plugin
    raise VideoReferenceProcessorError(
        f"unknown video reference processor: {identifier or '<empty>'}"
    )


__all__ = [
    "ENTRY_POINT_GROUP",
    "get_video_reference_processor",
    "register_video_reference_processor",
    "unregister_video_reference_processor",
    "video_reference_processors",
]
