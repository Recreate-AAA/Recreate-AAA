"""Registry and entry-point discovery for gameplay-video sources."""

from __future__ import annotations

from functools import lru_cache
import importlib.metadata
import re
from typing import Any

from bench_builder.video_source_plugins.base import (
    VideoSourceInput,
    VideoSourcePlugin,
    VideoSourcePluginError,
)
from bench_builder.video_source_plugins.providers import (
    BILIBILI_PLUGIN,
    DIRECT_HTTP_PLUGIN,
    UPLOAD_MP4_PLUGIN,
    YOUTUBE_PLUGIN,
)


ENTRY_POINT_GROUP = "gamedev_bench.video_source_plugins"
_PLUGIN_ID = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_BUILTINS: tuple[VideoSourcePlugin, ...] = (
    YOUTUBE_PLUGIN,
    BILIBILI_PLUGIN,
    DIRECT_HTTP_PLUGIN,
    UPLOAD_MP4_PLUGIN,
)
_REGISTERED: dict[str, VideoSourcePlugin] = {}


def _checked(plugin: Any) -> VideoSourcePlugin:
    candidate = plugin() if isinstance(plugin, type) else plugin
    plugin_id = str(getattr(getattr(candidate, "descriptor", None), "plugin_id", ""))
    if not _PLUGIN_ID.fullmatch(plugin_id):
        raise VideoSourcePluginError("video source plugin id is invalid")
    for method in ("validate_options", "supports", "probe", "resolve", "materialize_clip"):
        if not callable(getattr(candidate, method, None)):
            raise VideoSourcePluginError(
                f"video source plugin {plugin_id} is missing {method}()"
            )
    return candidate


@lru_cache(maxsize=1)
def _entry_point_plugins() -> tuple[VideoSourcePlugin, ...]:
    discovered: list[VideoSourcePlugin] = []
    for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        try:
            discovered.append(_checked(entry_point.load()))
        except (ImportError, AttributeError, TypeError, VideoSourcePluginError) as exc:
            raise VideoSourcePluginError(
                f"could not load video source plugin {entry_point.name}: {exc}"
            ) from exc
    return tuple(discovered)


def register_video_source_plugin(
    plugin: VideoSourcePlugin, *, replace: bool = False
) -> None:
    candidate = _checked(plugin)
    plugin_id = candidate.descriptor.plugin_id
    existing = {item.descriptor.plugin_id for item in (*_BUILTINS, *_entry_point_plugins())}
    if (plugin_id in existing or plugin_id in _REGISTERED) and not replace:
        raise VideoSourcePluginError(f"video source plugin is already registered: {plugin_id}")
    _REGISTERED[plugin_id] = candidate


def unregister_video_source_plugin(plugin_id: str) -> None:
    _REGISTERED.pop(str(plugin_id), None)


def video_source_plugins() -> tuple[VideoSourcePlugin, ...]:
    ordered: dict[str, VideoSourcePlugin] = {}
    for plugin in (*_BUILTINS, *_entry_point_plugins()):
        candidate = _checked(plugin)
        plugin_id = candidate.descriptor.plugin_id
        if plugin_id in ordered and ordered[plugin_id] is not candidate:
            raise VideoSourcePluginError(f"duplicate video source plugin id: {plugin_id}")
        ordered[plugin_id] = candidate
    for plugin in _REGISTERED.values():
        candidate = _checked(plugin)
        ordered[candidate.descriptor.plugin_id] = candidate
    return tuple(ordered.values())


def get_video_source_plugin(plugin_id: str) -> VideoSourcePlugin:
    identifier = str(plugin_id).strip().casefold()
    for plugin in video_source_plugins():
        if plugin.descriptor.plugin_id == identifier:
            return plugin
    raise VideoSourcePluginError(f"unknown video source plugin: {identifier or '<empty>'}")


def select_video_source_plugin(source: VideoSourceInput) -> VideoSourcePlugin:
    matches = [plugin for plugin in video_source_plugins() if plugin.supports(source)]
    if not matches:
        raise VideoSourcePluginError("no installed video source plugin supports this input")
    return matches[0]


__all__ = [
    "ENTRY_POINT_GROUP",
    "get_video_source_plugin",
    "register_video_source_plugin",
    "select_video_source_plugin",
    "unregister_video_source_plugin",
    "video_source_plugins",
]
