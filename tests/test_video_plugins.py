from __future__ import annotations

from types import SimpleNamespace

import pytest

from bench_builder.video_reference_processors import (
    VideoReferenceProcessorError,
    get_video_reference_processor,
    register_video_reference_processor,
    unregister_video_reference_processor,
    video_reference_processors,
)
from bench_builder.video_source_plugins import (
    VideoSourceInput,
    VideoSourcePluginError,
    register_video_source_plugin,
    select_video_source_plugin,
    unregister_video_source_plugin,
    video_source_plugins,
)


def test_builtin_video_source_plugins_route_supported_inputs() -> None:
    assert {plugin.descriptor.plugin_id for plugin in video_source_plugins()} >= {
        "youtube",
        "bilibili",
        "direct_http",
        "upload_mp4",
    }
    assert any(
        option.key == "format"
        for option in next(
            plugin
            for plugin in video_source_plugins()
            if plugin.descriptor.plugin_id == "youtube"
        ).descriptor.options
    )
    assert (
        select_video_source_plugin(
            VideoSourceInput(kind="url", url="https://youtu.be/example")
        ).descriptor.plugin_id
        == "youtube"
    )
    assert (
        select_video_source_plugin(
            VideoSourceInput(kind="url", url="https://www.bilibili.com/video/BV1xx")
        ).descriptor.plugin_id
        == "bilibili"
    )
    assert (
        select_video_source_plugin(
            VideoSourceInput(kind="url", url="https://media.example/game.mp4?token=x")
        ).descriptor.plugin_id
        == "direct_http"
    )


def test_video_source_registry_accepts_an_external_plugin() -> None:
    plugin = SimpleNamespace(
        descriptor=SimpleNamespace(plugin_id="test_source"),
        validate_options=lambda options: dict(options or {}),
        supports=lambda source: source.url.startswith("test://"),
        probe=lambda source, options: None,
        resolve=lambda source, options: None,
        materialize_clip=lambda video, selection, destination, options: None,
    )
    register_video_source_plugin(plugin)
    try:
        assert (
            select_video_source_plugin(
                VideoSourceInput(kind="url", url="test://game")
            )
            is plugin
        )
        with pytest.raises(VideoSourcePluginError, match="already registered"):
            register_video_source_plugin(plugin)
    finally:
        unregister_video_source_plugin("test_source")


def test_reference_processor_registry_exposes_uniform_ffmpeg_processor() -> None:
    processor = get_video_reference_processor("ffmpeg_frames_v1")

    assert processor.descriptor.sampling_strategies == ("uniform",)
    assert {item.descriptor.plugin_id for item in video_reference_processors()} >= {
        "ffmpeg_frames_v1"
    }


def test_reference_processor_registry_accepts_an_external_processor() -> None:
    processor = SimpleNamespace(
        descriptor=SimpleNamespace(plugin_id="test_processor"),
        validate_options=lambda options: dict(options or {}),
        prepare=lambda clip, destination, options: None,
    )
    register_video_reference_processor(processor)
    try:
        assert get_video_reference_processor("test_processor") is processor
        with pytest.raises(VideoReferenceProcessorError, match="already registered"):
            register_video_reference_processor(processor)
    finally:
        unregister_video_reference_processor("test_processor")
