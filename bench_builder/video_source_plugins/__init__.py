"""Pluggable gameplay-video source API."""

from bench_builder.video_source_plugins.base import (
    ResolvedVideo,
    VideoClipArtifact,
    VideoClipSelection,
    VideoSourceCapability,
    VideoSourceInput,
    VideoSourcePlugin,
    VideoSourcePluginDescriptor,
    VideoSourcePluginError,
)
from bench_builder.video_source_plugins.registry import (
    ENTRY_POINT_GROUP,
    get_video_source_plugin,
    register_video_source_plugin,
    select_video_source_plugin,
    unregister_video_source_plugin,
    video_source_plugins,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "ResolvedVideo",
    "VideoClipArtifact",
    "VideoClipSelection",
    "VideoSourceCapability",
    "VideoSourceInput",
    "VideoSourcePlugin",
    "VideoSourcePluginDescriptor",
    "VideoSourcePluginError",
    "get_video_source_plugin",
    "register_video_source_plugin",
    "select_video_source_plugin",
    "unregister_video_source_plugin",
    "video_source_plugins",
]
