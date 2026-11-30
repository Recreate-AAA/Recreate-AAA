"""Built-in URL and upload gameplay-video providers."""

from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Mapping
from urllib.parse import urlparse

from bench_builder.video_plugin_options import PluginOptionSpec
from bench_builder.video_source_plugins.base import (
    ResolvedVideo,
    VideoClipArtifact,
    VideoClipSelection,
    VideoSourceCapability,
    VideoSourceInput,
    VideoSourcePluginDescriptor,
    VideoSourcePluginError,
)


# Keep the upload_mp4 plugin ID for existing projects; uploads support these containers.
UPLOAD_VIDEO_SUFFIXES = frozenset({
    ".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi", ".wmv", ".flv",
    ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".ogv", ".3gp",
})


def _ffmpeg() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _duration(path: Path) -> float:
    import imageio_ffmpeg

    try:
        _frames, seconds = imageio_ffmpeg.count_frames_and_secs(str(path))
        value = float(seconds)
    except (OSError, RuntimeError, ValueError) as exc:
        raise VideoSourcePluginError("video duration could not be read") from exc
    if not math.isfinite(value) or value <= 0:
        raise VideoSourcePluginError("video duration must be positive")
    return value


def _selection(video: ResolvedVideo, selection: VideoClipSelection) -> None:
    values = (
        selection.start_seconds,
        selection.end_seconds,
        selection.duration_seconds,
    )
    if (
        not all(math.isfinite(value) for value in values)
        or selection.start_seconds < 0
        or selection.end_seconds > video.duration_seconds + 0.25
        or selection.duration_seconds < 0.5
    ):
        raise VideoSourcePluginError("selected clip range is invalid")


def _run_ffmpeg(input_source: str | Path, selection: VideoClipSelection, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    completed = subprocess.run(
        (
            _ffmpeg(),
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{selection.start_seconds:.3f}",
            "-i",
            str(input_source),
            "-t",
            f"{selection.duration_seconds:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            "-y",
            str(output),
        ),
        capture_output=True,
        timeout=600,
        check=False,
        creationflags=creationflags,
    )
    if completed.returncode != 0 or not output.is_file():
        detail = completed.stderr.decode("utf-8", errors="replace").strip()[-1200:]
        raise VideoSourcePluginError(
            "FFmpeg could not create the selected clip" + (f": {detail}" if detail else "")
        )


def _clip_artifact(
    plugin_id: str, destination: Path, selection: VideoClipSelection
) -> VideoClipArtifact:
    actual = _duration(destination)
    return VideoClipArtifact(
        plugin_id=plugin_id,
        path=destination.resolve(),
        start_seconds=selection.start_seconds,
        end_seconds=selection.end_seconds,
        duration_seconds=actual,
    )


# Best adaptive video up to 1080p merged with the best audio, preferring H.264/AAC (decoded by every
# browser and ffmpeg build) over AV1/VP9; reference frames are rendered at 720p.
DEFAULT_YTDLP_FORMAT = ("bestvideo*[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]"
                        "/bestvideo*[height<=1080]+bestaudio/best[height<=1080]/best")


class YtDlpVideoSourcePlugin:
    def __init__(
        self,
        *,
        plugin_id: str,
        display_name: str,
        host_suffixes: tuple[str, ...],
        preview_page: bool,
    ) -> None:
        self.descriptor = VideoSourcePluginDescriptor(
            plugin_id=plugin_id,
            display_name=display_name,
            input_kinds=("url",),
            options=(
                PluginOptionSpec(
                    "format",
                    "yt-dlp format",
                    "text",
                    DEFAULT_YTDLP_FORMAT,
                    help="Optional yt-dlp format expression used when reading the selected clip.",
                ),
            ),
        )
        self._host_suffixes = host_suffixes
        self._preview_page = preview_page

    def validate_options(self, options: Mapping[str, Any] | None) -> dict[str, Any]:
        raw = dict(options or {})
        return {"format": str(raw.get("format") or DEFAULT_YTDLP_FORMAT)}

    def _youtube_access_options(self) -> dict[str, Any]:
        """Use yt-dlp's supported JS path for current public YouTube media URLs."""

        if self.descriptor.plugin_id != "youtube":
            return {}
        node = shutil.which("node")
        if not node:
            return {}
        return {
            # The default client exposes the adaptive (up to 4K) streams; tv_simply alone offers only
            # the 360p muxed format, so it stays as the fallback for when the default client fails.
            "extractor_args": {"youtube": {"player_client": ["default", "tv_simply"]}},
            "js_runtimes": {"node": {"path": node}},
            "remote_components": {"ejs:github"},
        }

    def supports(self, source: VideoSourceInput) -> bool:
        if source.kind != "url" or not source.url:
            return False
        host = (urlparse(source.url).hostname or "").casefold()
        return any(host == suffix or host.endswith("." + suffix) for suffix in self._host_suffixes)

    def probe(
        self, source: VideoSourceInput, options: Mapping[str, Any]
    ) -> VideoSourceCapability:
        try:
            import yt_dlp  # noqa: F401

            _ffmpeg()
        except (ImportError, OSError, RuntimeError) as exc:
            return VideoSourceCapability(False, str(exc))
        return VideoSourceCapability(
            True,
            f"{self.descriptor.display_name} source is ready.",
            remote_preview=True,
        )

    def resolve(
        self, source: VideoSourceInput, options: Mapping[str, Any]
    ) -> ResolvedVideo:
        if not self.supports(source):
            raise VideoSourcePluginError(
                f"{self.descriptor.display_name} does not support this URL"
            )
        import yt_dlp

        settings = self.validate_options(options)
        try:
            with yt_dlp.YoutubeDL(
                {
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                    "skip_download": True,
                    "format": settings["format"],
                    "socket_timeout": 20,
                    "retries": 1,
                    "extractor_retries": 1,
                    **self._youtube_access_options(),
                }
            ) as client:
                info = client.extract_info(source.url, download=False)
        except Exception as exc:
            raise VideoSourcePluginError(
                f"{self.descriptor.display_name} video could not be opened: {exc}"
            ) from exc
        duration = float(info.get("duration") or 0.0)
        if not math.isfinite(duration) or duration <= 0:
            raise VideoSourcePluginError("live streams and videos without a duration are unsupported")
        preview = source.url if self._preview_page else str(info.get("url") or source.url)
        return ResolvedVideo(
            plugin_id=self.descriptor.plugin_id,
            source=source,
            title=str(info.get("title") or source.url),
            duration_seconds=duration,
            preview_source=preview,
            metadata={"webpage_url": str(info.get("webpage_url") or source.url)},
        )

    def materialize_clip(
        self,
        video: ResolvedVideo,
        selection: VideoClipSelection,
        destination: Path,
        options: Mapping[str, Any],
    ) -> VideoClipArtifact:
        _selection(video, selection)
        import yt_dlp

        destination = destination.resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        settings = self.validate_options(options)
        with tempfile.TemporaryDirectory(prefix="gbb-video-clip-") as temporary:
            root = Path(temporary)
            try:
                with yt_dlp.YoutubeDL(
                    {
                        "quiet": True,
                        "no_warnings": True,
                        "noplaylist": True,
                        "format": settings["format"],
                        "download_sections": [
                            f"*{selection.start_seconds:.3f}-{selection.end_seconds:.3f}"
                        ],
                        "force_keyframes_at_cuts": True,
                        "ffmpeg_location": _ffmpeg(),
                        "merge_output_format": "mp4",
                        "outtmpl": str(root / "clip.%(ext)s"),
                        "socket_timeout": 20,
                        "retries": 1,
                        "fragment_retries": 1,
                        **self._youtube_access_options(),
                    }
                ) as client:
                    client.download([video.source.url])
            except Exception as exc:
                raise VideoSourcePluginError(
                    f"{self.descriptor.display_name} clip could not be read: {exc}"
                ) from exc
            candidates = sorted(
                path
                for path in root.iterdir()
                if path.is_file() and path.suffix.casefold() in {".mp4", ".webm", ".mkv"}
            )
            if not candidates:
                raise VideoSourcePluginError("selected clip was not produced")
            source_clip = candidates[0]
            if source_clip.suffix.casefold() == ".mp4":
                shutil.copy2(source_clip, destination)
            else:
                _run_ffmpeg(source_clip, VideoClipSelection(0.0, _duration(source_clip)), destination)
        return _clip_artifact(self.descriptor.plugin_id, destination, selection)


class DirectHttpVideoSourcePlugin(YtDlpVideoSourcePlugin):
    _MEDIA_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}

    def __init__(self) -> None:
        super().__init__(
            plugin_id="direct_http",
            display_name="Direct video URL",
            host_suffixes=(),
            preview_page=False,
        )

    def supports(self, source: VideoSourceInput) -> bool:
        parsed = urlparse(source.url)
        return (
            source.kind == "url"
            and parsed.scheme in {"http", "https"}
            and Path(parsed.path).suffix.casefold() in self._MEDIA_SUFFIXES
        )

    def materialize_clip(
        self,
        video: ResolvedVideo,
        selection: VideoClipSelection,
        destination: Path,
        options: Mapping[str, Any],
    ) -> VideoClipArtifact:
        _selection(video, selection)
        try:
            _run_ffmpeg(video.source.url, selection, destination.resolve())
        except VideoSourcePluginError:
            return super().materialize_clip(video, selection, destination, options)
        return _clip_artifact(self.descriptor.plugin_id, destination.resolve(), selection)


class UploadMp4VideoSourcePlugin:
    descriptor = VideoSourcePluginDescriptor(
        plugin_id="upload_mp4",
        display_name="Uploaded video",
        input_kinds=("upload",),
    )

    def validate_options(self, options: Mapping[str, Any] | None) -> dict[str, Any]:
        return {}

    def supports(self, source: VideoSourceInput) -> bool:
        return bool(
            source.kind == "upload"
            and source.path is not None
            and source.path.suffix.casefold() in UPLOAD_VIDEO_SUFFIXES
        )

    def probe(
        self, source: VideoSourceInput, options: Mapping[str, Any]
    ) -> VideoSourceCapability:
        try:
            _ffmpeg()
        except (OSError, RuntimeError) as exc:
            return VideoSourceCapability(False, str(exc))
        return VideoSourceCapability(True, "Uploaded video source is ready.")

    def resolve(
        self, source: VideoSourceInput, options: Mapping[str, Any]
    ) -> ResolvedVideo:
        if not self.supports(source) or source.path is None or not source.path.is_file():
            raise VideoSourcePluginError("uploaded video is unavailable")
        duration = _duration(source.path)
        preview = source.path.resolve()
        if source.path.suffix.casefold() != ".mp4":
            preview = source.path.with_name("source-preview.mp4").resolve()
            _run_ffmpeg(source.path, VideoClipSelection(0.0, duration), preview)
        return ResolvedVideo(
            plugin_id=self.descriptor.plugin_id,
            source=source,
            title=source.filename or source.path.name,
            duration_seconds=duration,
            preview_source=preview,
        )

    def materialize_clip(
        self,
        video: ResolvedVideo,
        selection: VideoClipSelection,
        destination: Path,
        options: Mapping[str, Any],
    ) -> VideoClipArtifact:
        _selection(video, selection)
        if video.source.path is None:
            raise VideoSourcePluginError("uploaded video is unavailable")
        _run_ffmpeg(video.source.path, selection, destination.resolve())
        return _clip_artifact(self.descriptor.plugin_id, destination.resolve(), selection)


YOUTUBE_PLUGIN = YtDlpVideoSourcePlugin(
    plugin_id="youtube",
    display_name="YouTube",
    host_suffixes=("youtube.com", "youtu.be"),
    preview_page=True,
)
BILIBILI_PLUGIN = YtDlpVideoSourcePlugin(
    plugin_id="bilibili",
    display_name="Bilibili",
    host_suffixes=("bilibili.com", "b23.tv"),
    preview_page=False,
)
DIRECT_HTTP_PLUGIN = DirectHttpVideoSourcePlugin()
UPLOAD_MP4_PLUGIN = UploadMp4VideoSourcePlugin()


__all__ = [
    "BILIBILI_PLUGIN",
    "DIRECT_HTTP_PLUGIN",
    "UPLOAD_MP4_PLUGIN",
    "YOUTUBE_PLUGIN",
    "DirectHttpVideoSourcePlugin",
    "UploadMp4VideoSourcePlugin",
    "YtDlpVideoSourcePlugin",
]
