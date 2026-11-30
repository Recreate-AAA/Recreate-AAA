from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from bench_builder import recording_clip


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _recording_session(tmp_path, *, seconds: int = 4):
    import imageio_ffmpeg

    session_id = "20260820-120000-000001-main-loop"
    session = tmp_path / session_id
    session.mkdir()
    video = session / "recording.webm"
    rendered = subprocess.run(
        (
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x180:rate=10:duration={seconds}",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(video),
        ),
        capture_output=True,
        timeout=180,
        check=False,
    )
    if rendered.returncode != 0 or not video.is_file():
        pytest.skip("the bundled FFmpeg build could not render a synthetic recording")
    (session / "input.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "event": "key_press" if index % 2 == 0 else "key_release",
                    "key": "ArrowRight",
                    "time_ns": timestamp,
                    "seq": index,
                },
                separators=(",", ":"),
            )
            + "\n"
            for index, timestamp in enumerate(
                (500_000_000, 1_500_000_000, 2_500_000_000, 3_500_000_000)
            )
        ),
        encoding="utf-8",
    )
    (session / "session_metadata.json").write_text(
        json.dumps(
            {
                "schema": "gamegym.browser.session.v1",
                "status": "complete",
                "video": {"duration_seconds": float(seconds)},
                "timing": {"duration_seconds": float(seconds)},
            }
        ),
        encoding="utf-8",
    )
    (session / "program_bench_session.json").write_text(
        json.dumps(
            {
                "session_id": session_id,
                "track_id": "main-loop",
                "status": "complete",
            }
        ),
        encoding="utf-8",
    )
    (session / "reference-browser-attestation.json").write_text(
        json.dumps({"schema": "fixture.attestation.v1"}),
        encoding="utf-8",
    )
    return session, session_id


def test_recording_clip_is_non_destructive_and_synchronizes_input_log(tmp_path):
    session, session_id = _recording_session(tmp_path)
    original_hashes = {
        name: _sha256(session / name)
        for name in ("recording.webm", "input.jsonl", "session_metadata.json")
    }

    clip = recording_clip.create_clip(
        session,
        session_id=session_id,
        start_seconds=1.0,
        end_seconds=3.0,
    )

    assert clip.start_seconds == 1.0
    assert clip.end_seconds == 3.0
    assert clip.duration_seconds == 2.0
    assert abs(recording_clip.video_duration_seconds(clip.video_path) - 2.0) < 0.25
    assert clip.screenshot_path.is_file()
    assert all(_sha256(session / name) == digest for name, digest in original_hashes.items())
    clipped_events = [
        json.loads(line)
        for line in clip.input_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [event["time_ns"] for event in clipped_events] == [500_000_000, 1_500_000_000]
    assert [event["seq"] for event in clipped_events] == [0, 1]
    metadata = json.loads(clip.metadata_path.read_text(encoding="utf-8"))
    assert metadata["clip"]["duration_seconds"] == 2.0
    assert metadata["video"]["duration_seconds"] == 2.0
    assert recording_clip.effective_artifacts(session, session_id=session_id)[
        "recording.webm"
    ] == clip.video_path

    assert recording_clip.clear_active_clip(session, session_id=session_id) is True
    assert recording_clip.effective_artifacts(session, session_id=session_id)[
        "recording.webm"
    ] == session / "recording.webm"
    assert clip.clip_dir.is_dir()


def test_recording_clip_rejects_a_noop_range(tmp_path):
    session, session_id = _recording_session(tmp_path)

    with pytest.raises(recording_clip.RecordingClipError, match="does not remove"):
        recording_clip.create_clip(
            session,
            session_id=session_id,
            start_seconds=0.0,
            end_seconds=4.0,
        )


def test_recording_clip_fails_closed_after_derived_video_tampering(tmp_path):
    session, session_id = _recording_session(tmp_path)
    clip = recording_clip.create_clip(
        session,
        session_id=session_id,
        start_seconds=0.5,
        end_seconds=2.5,
    )
    clip.video_path.write_bytes(clip.video_path.read_bytes() + b"tampered")

    with pytest.raises(recording_clip.RecordingClipError, match="integrity"):
        recording_clip.load_active_clip(session, session_id=session_id)
