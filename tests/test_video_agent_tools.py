from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import subprocess

import pytest

from bench_builder.video_agent_tools import (
    VideoAgentToolError,
    VideoAgentToolService,
    builder_video_mcp_servers,
    create_video_agent_mcp_server,
)


def _synthetic_mp4(path: Path, *, seconds: int = 3, size: str = "320x180") -> Path:
    import imageio_ffmpeg

    path.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        (
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={size}:rate=10:duration={seconds}",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(path),
        ),
        capture_output=True,
        timeout=180,
        check=False,
    )
    if completed.returncode != 0 or not path.is_file():
        pytest.skip("the bundled FFmpeg build could not render a synthetic MP4")
    return path


def _service(tmp_path: Path) -> VideoAgentToolService:
    package = tmp_path / "package"
    input_dir = package / "input"
    overview_dir = package / "overview"
    samples_dir = package / "samples"
    _synthetic_mp4(input_dir / "video-0001.mp4", seconds=3)
    _synthetic_mp4(input_dir / "video-0002.mp4", seconds=4)
    (package / "input-manifest.json").write_text(
        json.dumps(
            {
                "input_videos": [
                    {
                        "id": "video-0001",
                        "path": "input/video-0001.mp4",
                        "duration_seconds": 3.0,
                    },
                    {
                        "id": "video-0002",
                        "path": "input/video-0002.mp4",
                        "duration_seconds": 4.0,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    for video_id in ("video-0001", "video-0002"):
        target = overview_dir / video_id / "frame-0000.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"overview")
    return VideoAgentToolService(input_dir, overview_dir, samples_dir)


def test_metadata_enumerates_normalized_videos_and_overviews(tmp_path: Path) -> None:
    service = _service(tmp_path)

    metadata = service.get_video_metadata()

    assert metadata["package_directory"] == str((tmp_path / "package").resolve())
    assert [video["id"] for video in metadata["videos"]] == [
        "video-0001",
        "video-0002",
    ]
    assert [video["path"] for video in metadata["videos"]] == [
        "input/video-0001.mp4",
        "input/video-0002.mp4",
    ]
    assert all(
        math.isfinite(video["duration_seconds"]) and video["duration_seconds"] > 0
        for video in metadata["videos"]
    )
    assert metadata["videos"][0]["overview_frames"] == [
        "overview/video-0001/frame-0000.png"
    ]
    assert service.get_video_metadata("video-0002")["video"]["id"] == "video-0002"
    assert metadata["videos"][0]["source_image_size"] == [320, 180]
    assert metadata["videos"][0]["fps"] == 10


def test_metadata_uses_prepared_manifest_without_rescanning_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import imageio_ffmpeg

    package = tmp_path / "package"
    input_dir = package / "input"
    input_dir.mkdir(parents=True)
    _synthetic_mp4(input_dir / "video-0001.mp4")
    (package / "input-manifest.json").write_text(
        json.dumps(
            {
                "input_videos": [
                    {
                        "id": "video-0001",
                        "path": "input/video-0001.mp4",
                        "duration_seconds": 574.86,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        imageio_ffmpeg,
        "count_frames_and_secs",
        lambda _path: (_ for _ in ()).throw(AssertionError("video was rescanned")),
    )

    service = VideoAgentToolService(
        input_dir, package / "overview", package / "samples"
    )

    assert service.get_video_metadata("video-0001")["video"]["duration_seconds"] == 574.86


def test_sampling_is_range_directed_timestamped_and_non_overwriting(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)

    first = service.sample_frames("video-0001", 0.5, 2.5, count=4)
    second = service.sample_frames("video-0001", 0.5, 2.5, count=2)

    assert first["requested_timestamps"] == pytest.approx([0.75, 1.25, 1.75, 2.25])
    assert first["package_directory"] == str((tmp_path / "package").resolve())
    assert first["request_id"] != second["request_id"]
    assert len(first["frames"]) == 4
    package = tmp_path / "package"
    for frame in first["frames"]:
        assert 0.5 <= frame["timestamp_seconds"] <= 2.5
        assert frame["timestamp_seconds"] == pytest.approx([0.8, 1.3, 1.8, 2.3][frame["index"]])
        assert frame["requested_timestamp_seconds"] == first["requested_timestamps"][frame["index"]]
        manifest = json.loads((package / frame["path"]).with_name("frames.json").read_text())
        assert manifest["frames"][frame["index"]] == frame
        relative = Path(frame["path"])
        assert "t" in relative.name
        assert (package / relative).is_file()
        assert (package / relative).resolve().is_relative_to(
            (package / "samples").resolve()
        )
    assert all((package / Path(frame["path"])).is_file() for frame in first["frames"])
    assert first["frames"][0]["image_size"] == [320, 180]


def test_sampling_crops_source_pixels_without_upscaling(tmp_path: Path) -> None:
    from PIL import Image, ImageChops

    service = _service(tmp_path)
    whole = service.sample_frames("video-0001", 0, 1, count=1)["frames"][0]
    crop = service.sample_frames("video-0001", 0, 1, count=1,
                                 crop_box=[.25, 0, .75, 1])["frames"][0]
    assert crop["image_size"] == [160, 180]
    assert crop["timestamp_seconds"] == whole["timestamp_seconds"]
    with Image.open(service.package_dir / whole["path"]) as full:
        with Image.open(service.package_dir / crop["path"]) as local:
            assert ImageChops.difference(full.crop((80, 0, 240, 180)), local).getbbox() is None


@pytest.mark.parametrize(
    ("options", "expected_size", "expected_native", "expected_bounds", "upscaled"),
    [
        ({"width": 160}, [160, 90], [320, 180], [0, 0, 320, 180], False),
        ({"height": 90}, [160, 90], [320, 180], [0, 0, 320, 180], False),
        ({"width": 160, "height": 160}, [160, 90], [320, 180], [0, 0, 320, 180], False),
        ({"height": 720}, [320, 180], [320, 180], [0, 0, 320, 180], False),
        ({"height": 360, "allow_upscale": True}, [640, 360], [320, 180], [0, 0, 320, 180], True),
        ({"height": 90, "crop_box": [.25, 0, .75, 1]}, [80, 90], [160, 180], [80, 0, 240, 180], False),
    ],
)
def test_resolution_preserves_aspect_and_source_coordinates(
    tmp_path: Path, options, expected_size, expected_native, expected_bounds, upscaled
) -> None:
    from PIL import Image

    service = _service(tmp_path)
    result = service.sample_frames("video-0001", 0, 1, count=1, **options)
    frame = result["frames"][0]
    assert frame["image_size"] == expected_size
    assert frame["native_image_size"] == expected_native
    assert frame["source_image_size"] == [320, 180]
    assert frame["source_bbox_xyxy"] == expected_bounds
    assert frame["upscaled"] is upscaled
    assert frame["scale_xy"] == [a / b for a, b in zip(expected_size, expected_native)]
    with Image.open(service.package_dir / frame["path"]) as image:
        assert list(image.size) == expected_size


def test_native_hd_input_is_not_implicitly_downsampled(tmp_path: Path) -> None:
    package = tmp_path / "package"
    _synthetic_mp4(package / "input" / "video-0001.mp4", seconds=1, size="1280x720")
    service = VideoAgentToolService(package / "input", package / "overview", package / "samples")
    native = service.sample_frames("video-0001", 0, 1, count=1)["frames"][0]
    survey = service.sample_frames("video-0001", 0, 1, count=1, height=360)["frames"][0]
    assert native["image_size"] == [1280, 720]
    assert survey["image_size"] == [640, 360]
    assert survey["source_image_size"] == [1280, 720]


@pytest.mark.parametrize("options", [
    {"width": 0}, {"height": -1}, {"width": True}, {"height": 1.5},
    {"width": 8193}, {"allow_upscale": "true"}, {"height": 8192, "allow_upscale": True},
])
def test_invalid_resolution_does_not_create_sample_requests(tmp_path: Path, options) -> None:
    service = _service(tmp_path)
    with pytest.raises(VideoAgentToolError):
        service.sample_frames("video-0001", 0, 1, count=1, **options)
    assert not list(service.samples_dir.rglob("request-*"))


@pytest.mark.parametrize(
    ("start", "end", "count"),
    [
        (1.0, 1.0, 8),
        (2.0, 1.0, 8),
        (-0.1, 1.0, 8),
        (0.0, 3.1, 8),
        (float("nan"), 1.0, 8),
        (0.0, float("inf"), 8),
        (0.0, 1.0, 0),
        (0.0, 1.0, 25),
    ],
)
def test_sampling_rejects_invalid_ranges_and_counts(
    tmp_path: Path, start: float, end: float, count: int
) -> None:
    service = _service(tmp_path)

    with pytest.raises(VideoAgentToolError):
        service.sample_frames("video-0001", start, end, count=count)


def test_unknown_ids_and_symlinked_input_are_rejected(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with pytest.raises(VideoAgentToolError, match="unknown video"):
        service.get_video_metadata("../video-0001.mp4")

    linked_root = tmp_path / "linked-package"
    linked_input = linked_root / "input"
    linked_input.mkdir(parents=True)
    outside = _synthetic_mp4(tmp_path / "outside.mp4")
    try:
        (linked_input / "video-0001.mp4").symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(VideoAgentToolError, match="symlink"):
        VideoAgentToolService(
            linked_input, linked_root / "overview", linked_root / "samples"
        )


def test_mcp_server_registers_only_the_two_video_tools(tmp_path: Path) -> None:
    service = _service(tmp_path)
    server = create_video_agent_mcp_server(service)

    tools = asyncio.run(server.list_tools())

    assert [tool.name for tool in tools] == ["get_video_metadata", "sample_frames"]
    schema = next(tool for tool in tools if tool.name == "sample_frames").input_schema
    assert {"width", "height", "allow_upscale", "crop_box"} <= schema["properties"].keys()
    assert schema["properties"]["allow_upscale"]["default"] is False


@pytest.mark.parametrize("enabled", [False, True])
def test_analysis_server_registers_wiki_only_for_enabled_package(tmp_path: Path, enabled) -> None:
    from bench_builder.wiki_research import prepare_wiki_research

    service = _service(tmp_path)
    analysis = service.package_dir / "analysis"
    analysis.mkdir()
    prepare_wiki_research(service.package_dir, {"enabled": enabled, "game_name": "Celeste"})
    server = create_video_agent_mcp_server(service, analysis)
    tools = {tool.name for tool in asyncio.run(server.list_tools())}
    baseline = {"get_video_metadata", "sample_frames", "get_inventory_status",
                "inspect_checkpoint", "detect_objects", "measure_view", "measure_camera_motion", "measure_room", "scan_walkthrough"}
    wiki_tools = {"search_wiki", "read_wiki_page", "read_wiki_image", "get_wiki_status"}
    assert tools == baseline | (wiki_tools if enabled else set())
    builder_server = create_video_agent_mcp_server(service)
    assert {tool.name for tool in asyncio.run(builder_server.list_tools())} == {
        "get_video_metadata", "sample_frames"}
    listed = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    view_schema = listed["measure_view"].input_schema["properties"]
    assert {"video", "timestamps", "boxes", "height", "depth"} <= view_schema.keys()
    assert "horizon_y" in listed["measure_view"].description
    motion_schema = listed["measure_camera_motion"].input_schema["properties"]
    assert {"video", "start_seconds", "end_seconds", "hfov_deg"} <= motion_schema.keys()


@pytest.mark.parametrize("analysis", [False, True])
def test_video_tools_work_over_the_configured_stdio_transport(tmp_path: Path, monkeypatch, analysis) -> None:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from PIL import Image

    candidate = tmp_path / "candidate"
    public = candidate / "reference_screenshots"
    _synthetic_mp4(public / "source_clip.mp4", seconds=1, size="1280x720")
    samples = candidate / "verification" / "reference-frames"
    spec = builder_video_mcp_servers(public, samples)[0]
    expected_tools = {"get_video_metadata", "sample_frames"}
    if analysis:
        from bench_builder.wiki_research import prepare_wiki_research

        analysis_dir = candidate / "analysis"
        analysis_dir.mkdir()
        prepare_wiki_research(candidate, {"enabled": True})
        spec["args"].extend(["--analysis-dir", str(analysis_dir)])
        expected_tools.update({"get_inventory_status", "inspect_checkpoint", "detect_objects",
                               "measure_view", "measure_camera_motion", "measure_room", "scan_walkthrough",
                               "search_wiki", "read_wiki_page", "read_wiki_image", "get_wiki_status"})
    monkeypatch.chdir(tmp_path)

    async def exercise():
        params = StdioServerParameters(command=spec["command"], args=spec["args"], env={"PYTHONPATH": ""})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=30) as session:
                await session.initialize()
                listed = await session.list_tools()
                assert {t.name for t in listed.tools} == expected_tools
                if analysis:
                    status = await session.call_tool("get_wiki_status", {})
                    assert not status.is_error
                    assert json.loads(status.content[0].text)["enabled"] is True
                metadata = await session.call_tool("get_video_metadata", {})
                assert not metadata.is_error
                video = metadata.structured_content["videos"][0]
                assert video["id"] == "source_clip"
                assert video["source_image_size"] == [1280, 720]
                result = await session.call_tool("sample_frames", {
                    "video": video["id"], "start_seconds": 0, "end_seconds": 1,
                    "count": 1, "crop_box": [.25, 0, .75, 1], "height": 360,
                })
                assert not result.is_error
                return result.structured_content

    result = asyncio.run(exercise())
    assert result["package_directory"] == str(candidate.resolve())
    frame = result["frames"][0]
    assert frame["source_bbox_xyxy"] == [320, 0, 960, 720]
    assert frame["image_size"] == [320, 360]
    assert not frame["upscaled"]
    path = candidate / frame["path"]
    assert path.resolve().is_relative_to(samples.resolve())
    with Image.open(path) as image:
        assert image.size == (320, 360)
