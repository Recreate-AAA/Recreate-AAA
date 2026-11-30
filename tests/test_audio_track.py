"""The audio channel: a track measured from a file, and a build's rows compared with it."""

import shutil
import subprocess
import wave

import numpy as np
import pytest

from bench_builder import audio_track as at

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg and ffprobe are not installed")

RATE = 48000
SECONDS = 12.0
BURSTS = (1.2, 2.9, 5.25, 9.9, 11.3)     # 0.15 s of loud noise; no two events are 1 s apart (see the shift test)
GAP = (6.5, 8.5)                         # digital silence; the bed coming back at 8.5 is an onset too
BED_HZ, BED_AMPLITUDE = 220.0, 0.05


def _ffmpeg(*arguments) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, arguments)], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    """A WAV (sine bed, noise bursts, a silent gap), the same sound in an MP4, and a video without sound."""
    folder = tmp_path_factory.mktemp("audio-track")
    time = np.arange(int(RATE * SECONDS)) / RATE
    signal = BED_AMPLITUDE * np.sin(2 * np.pi * BED_HZ * time)
    noise = np.random.default_rng(7).normal(0.0, 0.2, len(time))
    for start in BURSTS:
        burst = (time >= start) & (time < start + 0.15)
        signal[burst] += noise[burst]
    signal[(time >= GAP[0]) & (time < GAP[1])] = 0.0
    wav = folder / "sound.wav"
    with wave.open(str(wav), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((np.clip(signal, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    video = ["-f", "lavfi", "-i", f"testsrc=duration={SECONDS}:size=64x48:rate=5"]
    _ffmpeg(*video, "-i", wav, "-c:v", "mpeg4", "-c:a", "aac", "-b:a", "128k", "-shortest", folder / "sound.mp4")
    _ffmpeg(*video, "-c:v", "mpeg4", "-an", folder / "mute.mp4")
    return {"wav": wav, "mp4": folder / "sound.mp4", "mute": folder / "mute.mp4"}


@pytest.fixture(scope="module")
def track(media):
    return at.measure_audio(media["wav"])


def _shifted(rows, seconds):
    return [{**row, "t": round(row["t"] + seconds, 3)} for row in rows]


@needs_ffmpeg
def test_has_audio_and_no_track_without_a_stream(media):
    assert at.has_audio(media["wav"]) and at.has_audio(media["mp4"])
    assert not at.has_audio(media["mute"])
    assert at.measure_audio(media["mute"]) is None


@needs_ffmpeg
def test_track_shape_levels_and_bands(track):
    assert track["schema"] == at.TRACK_SCHEMA and track["hop_seconds"] == at.HOP_SECONDS
    assert track["band_edges_hz"] == list(at.BAND_EDGES_HZ) and track["duration"] == pytest.approx(SECONDS, abs=0.01)
    rows = track["rows"]
    assert len(rows) == round(SECONDS / at.HOP_SECONDS) and [row["t"] for row in rows[:3]] == [0.0, 0.1, 0.2]
    assert all(len(row["bands"]) == 8 and row["db"] >= at.FLOOR_DB for row in rows)
    bed = rows[40]                                           # 4.0 s: the 220 Hz bed alone
    assert bed["db"] == pytest.approx(20 * np.log10(BED_AMPLITUDE / np.sqrt(2)), abs=0.5)
    assert int(np.argmax(bed["bands"])) == 2 and bed["bands"][2] == pytest.approx(bed["db"], abs=0.5)
    assert rows[70]["db"] == at.FLOOR_DB                     # inside the gap
    loudness = track["loudness"]
    assert loudness["silent_share"] == pytest.approx((GAP[1] - GAP[0]) / SECONDS, abs=0.01)
    assert loudness["peak_db"] > loudness["mean_db"] > bed["db"]


@needs_ffmpeg
def test_onsets_land_on_the_bursts(track):
    expected = [*BURSTS, GAP[1]]
    assert len(track["onsets"]) == len(expected)
    for start in expected:
        assert min(abs(onset - start) for onset in track["onsets"]) <= 0.15
    assert track["onsets"] == at.onsets(track["rows"])


@needs_ffmpeg
def test_the_gap_is_a_silence_segment(track):
    segments = track["segments"]
    silent = [segment for segment in segments if segment["kind"] == "silence"]
    assert len(silent) == 1
    assert silent[0]["start"] == pytest.approx(GAP[0], abs=0.15) and silent[0]["end"] == pytest.approx(GAP[1], abs=0.15)
    assert segments[0]["start"] == 0.0 and segments[-1]["end"] == pytest.approx(SECONDS, abs=0.1)
    assert all(a["end"] == b["start"] for a, b in zip(segments, segments[1:]))
    assert all(segment["end"] - segment["start"] >= 1.0 - 1e-9 for segment in segments)
    assert {segment["kind"] for segment in segments} <= {"silence", "sustained", "eventful", "mixed"}


@needs_ffmpeg
def test_a_window_of_an_mp4_counts_time_from_its_start(media):
    part = at.measure_audio(media["mp4"], start=1.0, end=7.0)
    assert len(part["rows"]) == 60 and part["duration"] == pytest.approx(6.0, abs=0.05)
    for start in (BURSTS[1] - 1.0, BURSTS[2] - 1.0):
        assert min(abs(onset - start) for onset in part["onsets"]) <= 0.15
    assert part["rows"][58]["db"] < at.SILENCE_DB            # 6.8 s here is 7.8 s in the file: the gap


@needs_ffmpeg
def test_a_track_matches_itself_and_a_shift_is_undone_by_the_offset(track):
    same = at.compare_audio(track, track["rows"])
    assert same["score"] > 0.95 and not same["silent_build"] and same["worst"] == []
    assert same["onset_recall"] == 1.0 and same["onset_precision"] == 1.0
    assert same["band_balance_db"] == [0.0] * 8 and same["silence_mismatch_share"] == 0.0

    late = _shifted(track["rows"], 1.0)                      # the build plays everything one second late
    off = at.compare_audio(track, late)
    assert off["score"] < 0.6 and off["onset_recall"] == 0.0 and off["silence_mismatch_share"] > 0.1
    assert 1 <= len(off["worst"]) <= 8 and all(window["reason"] for window in off["worst"])
    reasons = {(window["start"], window["end"]): window["reason"] for window in off["worst"]}
    assert reasons[(GAP[0], GAP[0] + 1.0)] == "the build makes sound here, the reference is silent"
    assert reasons[(GAP[1], GAP[1] + 1.0)] == "reference has sound here, the build is silent"
    fixed = at.compare_audio(track, late, offset=-1.0)
    assert fixed["score"] > 0.95 and fixed["onset_recall"] == 1.0


@needs_ffmpeg
def test_level_alone_does_not_change_the_score(track):
    quieter = [{**row, "db": max(row["db"] - 12.0, at.FLOOR_DB),
                "bands": [max(band - 12.0, at.FLOOR_DB) for band in row["bands"]]} for row in track["rows"]]
    assert at.compare_audio(track, quieter)["score"] > 0.95


@needs_ffmpeg
def test_a_silent_build_scores_zero(track):
    silent = [{"t": row["t"], "db": at.FLOOR_DB, "bands": [at.FLOOR_DB] * 8} for row in track["rows"]]
    result = at.compare_audio(track, silent)
    assert result["score"] == 0.0 and result["silent_build"] is True and result["worst"]


@needs_ffmpeg
def test_a_steady_drone_is_not_the_reference(track):
    drone = [{"t": row["t"], "db": -20.0, "bands": [-29.0] * 8} for row in track["rows"]]
    result = at.compare_audio(track, drone)
    assert result["score"] < 0.4 and result["envelope_correlation"] == 0.0 and result["onset_recall"] == 0.0


def test_too_few_build_rows_cannot_be_judged():
    reference = {"rows": [{"t": round(i * 0.1, 1), "db": -20.0, "bands": [-29.0] * 8} for i in range(100)]}
    result = at.compare_audio(reference, reference["rows"][:15])
    assert result["score"] is None and "2 s" in result["reason"]
    assert at.compare_audio(reference, [])["score"] is None
    assert at.compare_audio(reference, reference["rows"])["score"] == 1.0   # two steady sounds agree


def test_rows_from_spectra_puts_energy_in_the_right_band():
    fft_size, sample_rate = 2048, 48000
    frequency = np.arange(fft_size // 2) * sample_rate / fft_size
    quiet = np.full(fft_size // 2, -120.0)
    tone = np.where(np.abs(frequency - 3000.0) < 60.0, -30.0, quiet)       # a few bins around 3 kHz
    rows = at.rows_from_spectra([0.0, 0.1, 0.2, 0.3], [tone, quiet, [None] * (fft_size // 2),
                                                        [float("-inf")] * (fft_size // 2)], sample_rate, fft_size)
    assert [row["t"] for row in rows] == [0.0, 0.1, 0.2, 0.3]
    assert int(np.argmax(rows[0]["bands"])) == 5                           # 2.5-6 kHz
    assert rows[0]["bands"][5] == pytest.approx(rows[0]["db"], abs=0.1) and rows[0]["db"] > -30.0
    assert all(band < rows[0]["db"] - 40.0 for index, band in enumerate(rows[0]["bands"]) if index != 5)
    assert rows[1]["db"] < at.SILENCE_DB and rows[2]["db"] == rows[3]["db"] == at.FLOOR_DB
    assert at.rows_from_spectra([], [], sample_rate, fft_size) == []
    with pytest.raises(ValueError):
        at.rows_from_spectra([0.0], [tone, quiet], sample_rate, fft_size)


def test_a_full_scale_analyser_sine_reads_like_the_reference_side():
    fft_size, sample_rate, amplitude = 2048, 48000, 0.5
    n = np.arange(fft_size)
    blackman = 0.42 - 0.5 * np.cos(2 * np.pi * n / fft_size) + 0.08 * np.cos(4 * np.pi * n / fft_size)
    samples = amplitude * np.sin(2 * np.pi * 700.0 * n / sample_rate)
    spectrum = 20 * np.log10(np.abs(np.fft.fft(samples * blackman))[: fft_size // 2] / fft_size + 1e-30)
    row = at.rows_from_spectra([0.0], [spectrum], sample_rate, fft_size)[0]
    assert row["db"] == pytest.approx(20 * np.log10(amplitude / np.sqrt(2)), abs=0.3)
    assert int(np.argmax(row["bands"])) == 3                               # 400-1000 Hz


@needs_ffmpeg
def test_describe_reads_as_plain_lines(track):
    text = at.describe(track)
    assert "onsets" in text and "silence" in text and "speech" in text
    assert len(text.splitlines()) < 20
    assert at.describe({"rows": []}).startswith("Audio")
