"""Pluggable gameplay-video reference processor API."""

from bench_builder.video_reference_processors.base import (
    VideoReferenceArtifacts,
    VideoReferenceProcessor,
    VideoReferenceProcessorDescriptor,
    VideoReferenceProcessorError,
)
from bench_builder.video_reference_processors.registry import (
    ENTRY_POINT_GROUP,
    get_video_reference_processor,
    register_video_reference_processor,
    unregister_video_reference_processor,
    video_reference_processors,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "VideoReferenceArtifacts",
    "VideoReferenceProcessor",
    "VideoReferenceProcessorDescriptor",
    "VideoReferenceProcessorError",
    "get_video_reference_processor",
    "register_video_reference_processor",
    "unregister_video_reference_processor",
    "video_reference_processors",
]
