"""Audio track: loudness and band energies over time, one representation for a reference video and a build.

A track is one row per 0.1 s hop: the overall level and the level in eight frequency bands, in dB relative
to full scale. The reference side is measured here from the video's audio (ffmpeg decodes to mono 48 kHz;
each hop is five Hann windows of 2048 samples, averaged). The build side logs a WebAudio AnalyserNode during
the replay, and ``rows_from_spectra`` folds those spectra into the same rows. Everything else works on rows:

    onsets       hops where the level or the spectrum jumps: shots, impacts, crashes, UI blips
    segments     stretches of a second or more, cut at silence and where loudness or tone changes, labelled
                 ``silence``, ``sustained`` (steady level and spectrum: a music bed, an engine, ambience),
                 ``eventful`` (many onsets: gunfire, impacts, crashes) or ``mixed``
    comparison   whether the build makes sound where and when the reference does

What it cannot do. The labels come from level and onset statistics only. They do NOT tell speech from music
or music from an engine; that needs a trained model and is out of scope. Dialogue produces about one onset
a second and can land on either side of the ``eventful`` threshold. Time resolution is one hop: a shot is
much shorter, so under a loud music bed it barely lifts the hop and is missed (a gunfight in a trailer mix
reads as ``sustained``), and automatic fire reads as one noise with a single onset. Percussive music
produces onsets like any other hit. The lowest band (below 60 Hz) holds two FFT bins and is coarse. The
comparison scores the SHAPE of the sound over time and its rough tone; a build that plays the wrong sounds
at the right moments with a similar spectrum scores well, and nothing here hears a melody or a word.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

TRACK_SCHEMA = "gamedevbench.audio-track.v1"
HOP_SECONDS = 0.1
BAND_EDGES_HZ = (0, 60, 150, 400, 1000, 2500, 6000, 12000, 24000)
SILENCE_DB = -60.0
FLOOR_DB = -90.0
_BANDS = len(BAND_EDGES_HZ) - 1
_RATE = 48000
_HOP = round(_RATE * HOP_SECONDS)
_WINDOW = 2048
_FRAMES_PER_HOP = 5              # Hann windows spread evenly inside one hop (two thirds overlap)
_BLOCK_HOPS = 300                # decode 30 s at a time: a few megabytes whatever the file length
# An AnalyserNode applies a Blackman window and divides by the FFT size, so the sum of its bin powers
# under-reads the signal's mean square by 2 / mean(blackman^2). Adding this makes a sine read the same
# level on both sides; the comparison never relies on it.
_ANALYSER_GAIN_DB = 8.2
_BAND_FLOOR_DB = SILENCE_DB - 20.0   # band changes below this are noise, not events
_ONSET_RISE_DB = 6.0             # rise of the level, or of the band average, that starts an onset
_ONSET_LOOKBACK = 2              # hops
_ONSET_MATCH_SECONDS = 0.25
_MIN_SEGMENT_HOPS = 10           # 1 s
_CHANGE_WINDOW = 30              # hops on each side of a possible cut (3 s)
_CHANGE_DB = 5.0                 # RMS change of the mean band levels across a cut
_EVENTFUL_ONSETS = 3             # at least this many onsets in a segment ...
_EVENTFUL_PER_SECOND = 1.0       # ... and this many per second
_STEADY_LEVEL_DB = 3.0           # standard deviation of the level inside a segment
_STEADY_SPECTRUM_DB = 4.0        # the same for the bands relative to the level, weighted by energy
_SMOOTH_HOPS = 5                 # 0.5 s loudness envelope
_WORST_GAP_DB = 6.0              # loudness curves this far apart are a disagreement worth listing
_WEIGHTS = {"envelope": 0.4, "onsets": 0.25, "band_balance": 0.2, "silence": 0.15}
_BALANCE_ZERO_DB = 18.0          # mean band-balance difference that scores 0
_MIN_COMPARE_SECONDS = 2.0


def has_audio(video: Path) -> bool:
    """Whether the file has at least one audio stream (ffprobe)."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
         str(video)], capture_output=True, text=True, check=False)
    return probe.returncode == 0 and bool(probe.stdout.strip())


def _decode(video: Path, start: float, end: float | None):
    """Mono float32 PCM at 48 kHz from ffmpeg, in blocks of whole hops (the last one may be shorter)."""
    import numpy as np

    command = ["ffmpeg", "-v", "error", "-nostdin"]
    if start > 0:
        command += ["-ss", f"{start:.3f}"]
    if end is not None:
        command += ["-t", f"{max(0.0, end - start):.3f}"]
    # first_pts=0 pads a late-starting audio stream with silence, so row times stay on the video clock.
    command += ["-i", str(video), "-map", "0:a:0", "-ac", "1", "-af", f"aresample={_RATE}:first_pts=0",
                "-f", "f32le", "-"]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors)
        try:
            while data := process.stdout.read(_BLOCK_HOPS * _HOP * 4):
                yield np.frombuffer(data[: len(data) // 4 * 4], dtype="<f4")
        finally:
            process.stdout.close()
            status = process.wait()
        if status != 0:
            errors.seek(0)
            raise RuntimeError(f"ffmpeg could not decode the audio of {video}: "
                               f"{errors.read().decode(errors='replace').strip()[-400:]}")


def _band_bins(bins: int, sample_rate: float, fft_size: int):
    """First bin of each band plus the end: bin k sits at k * sample_rate / fft_size; the DC bin is left out."""
    import numpy as np

    edges = np.searchsorted(np.arange(bins) * sample_rate / fft_size, BAND_EDGES_HZ, side="left")
    edges[0], edges[-1] = min(1, bins), bins
    return edges


def _band_power(spectrum, edges):
    """Per-band sums of a (rows, bins) power spectrum."""
    import numpy as np

    total = np.concatenate([np.zeros((len(spectrum), 1)), np.cumsum(spectrum, axis=1)], axis=1)
    return total[:, edges[1:]] - total[:, edges[:-1]]


def _decibels(power):
    import numpy as np

    return np.maximum(10.0 * np.log10(np.maximum(power, 1e-12)), FLOOR_DB)


def _as_rows(times, level_db, bands_db) -> list[dict[str, Any]]:
    return [{"t": round(float(t), 3), "db": round(float(level), 1), "bands": [round(float(b), 1) for b in bands]}
            for t, level, bands in zip(times, level_db, bands_db)]


def measure_audio(video: Path, start: float = 0.0, end: float | None = None) -> dict[str, Any] | None:
    """The audio track of ``video`` between ``start`` and ``end`` seconds, or None without an audio stream.

    Row times count from ``start``. ``db`` is the RMS level of the hop; ``bands`` add up to it in power.
    ``loudness.mean_db`` is the RMS level of the whole range, ``peak_db`` its loudest hop (not the sample
    peak) and ``silent_share`` the share of hops below SILENCE_DB."""
    if not has_audio(video):
        return None
    import numpy as np

    window = np.hanning(_WINDOW)
    step = (_HOP - _WINDOW) // (_FRAMES_PER_HOP - 1)
    edges = _band_bins(_WINDOW // 2 + 1, _RATE, _WINDOW)
    levels, bands, samples = [], [], 0
    for block in _decode(Path(video), start, end):
        samples += len(block)
        hops = len(block) // _HOP
        if len(block) - hops * _HOP >= _HOP // 2:      # keep a last hop that is at least half there
            block, hops = np.concatenate([block, np.zeros((hops + 1) * _HOP - len(block), block.dtype)]), hops + 1
        if not hops:
            continue
        hop_samples = block[: hops * _HOP].reshape(hops, _HOP).astype(np.float64)
        levels.append((hop_samples ** 2).mean(axis=1))
        frames = np.stack([hop_samples[:, k * step: k * step + _WINDOW] for k in range(_FRAMES_PER_HOP)], axis=1)
        spectrum = np.abs(np.fft.rfft(frames * window, axis=2)) ** 2
        spectrum[:, :, 1:-1] *= 2.0                    # one-sided: fold the negative frequencies in
        spectrum = spectrum.mean(axis=1) / (_WINDOW * (window ** 2).sum())
        bands.append(_band_power(spectrum, edges))
    level = np.concatenate(levels) if levels else np.zeros(0)
    level_db = _decibels(level)
    rows = _as_rows(np.arange(len(level)) * HOP_SECONDS, level_db,
                    _decibels(np.concatenate(bands)) if bands else np.zeros((0, _BANDS)))
    return {
        "schema": TRACK_SCHEMA,
        "hop_seconds": HOP_SECONDS,
        "band_edges_hz": list(BAND_EDGES_HZ),
        "duration": round(samples / _RATE, 3),
        "rows": rows,
        "onsets": onsets(rows),
        "segments": segment_audio(rows),
        "loudness": {
            "mean_db": round(float(_decibels(level.mean())), 1) if len(level) else FLOOR_DB,
            "peak_db": round(float(level_db.max()), 1) if len(level) else FLOOR_DB,
            "silent_share": round(float((level_db < SILENCE_DB).mean()), 3) if len(level) else 1.0,
        },
    }


def rows_from_spectra(times: Sequence[float], spectra_db: Sequence[Sequence[float]], sample_rate: float,
                      fft_size: int) -> list[dict[str, Any]]:
    """Rows from AnalyserNode spectra: one ``getFloatFrequencyData`` array (fft_size / 2 dB values) per time.

    None, NaN and -Infinity (what the node reports for digital silence) count as no energy. Log with
    ``smoothingTimeConstant = 0`` and ``fftSize >= 2048``: the default smoothing of 0.8 hides two onsets in
    three, and a smaller FFT leaves the lowest band without a bin. Log every rendered frame rather than
    every 0.1 s: one spectrum sees only the last 43 ms, and several per hop average out to what the
    reference side measures. One row comes back per input time; onsets, segments and the comparison put
    rows on the 0.1 s grid themselves (rows that share a hop are averaged in power)."""
    import numpy as np

    spectra = np.array(spectra_db, dtype=float)
    if spectra.size == 0:
        return []
    if spectra.ndim != 2 or len(spectra) != len(times):
        raise ValueError("spectra_db needs one equally long list of dB values per time")
    heard = np.isfinite(spectra)
    power = np.where(heard, 10.0 ** ((np.where(heard, spectra, FLOOR_DB) + _ANALYSER_GAIN_DB) / 10.0), 0.0)
    bands = _band_power(power, _band_bins(spectra.shape[1], sample_rate, fft_size))
    return _as_rows(times, _decibels(bands.sum(axis=1)), _decibels(bands))


def _grid(rows: Sequence[dict], offset: float = 0.0):
    """Rows on the hop grid that starts at t=0: (level dB, band dB), NaN outside the span the rows cover.

    Rows that share a hop are averaged in power; hops without a row are interpolated from their neighbours."""
    import numpy as np

    index = np.array([math.floor((row["t"] + offset) / HOP_SECONDS + 1e-6) for row in rows], dtype=int)
    values = np.array([[row["db"], *row["bands"]] for row in rows], dtype=float).reshape(len(rows), _BANDS + 1)
    index, values = index[index >= 0], values[index >= 0]
    if not len(index):
        return np.zeros(0), np.zeros((0, _BANDS))
    count = np.bincount(index)
    power = np.zeros((len(count), _BANDS + 1))
    np.add.at(power, index, 10.0 ** (values / 10.0))
    filled, cells = count > 0, np.arange(len(count))
    grid = np.full(power.shape, np.nan)
    inside = cells >= index.min()
    for column in range(_BANDS + 1):
        grid[inside, column] = np.interp(cells[inside], cells[filled],
                                         10.0 * np.log10(power[filled, column] / count[filled]))
    return grid[:, 0], grid[:, 1:]


def _onset_hops(level, bands):
    """Hops where a rise starts, measured against the loudest of the two hops before."""
    import numpy as np

    if len(level) < 2:
        return np.zeros(0, dtype=int)
    level = np.nan_to_num(level, nan=FLOOR_DB)
    # Column 0 is the overall level, the rest the bands; both floored so that noise near silence cannot rise.
    values = np.column_stack([np.maximum(level, SILENCE_DB),
                              np.maximum(np.nan_to_num(bands, nan=FLOOR_DB), _BAND_FLOOR_DB)])
    before = np.full(values.shape, -np.inf)
    for back in range(1, _ONSET_LOOKBACK + 1):
        before[back:] = np.maximum(before[back:], values[:-back])
    before[0] = values[0]                               # a track that starts loud has not risen
    rise = np.maximum(values - before, 0.0)
    rising = (np.maximum(rise[:, 0], rise[:, 1:].mean(axis=1)) >= _ONSET_RISE_DB) & (level >= SILENCE_DB)
    return np.flatnonzero(rising & ~np.concatenate([[False], rising[:-1]]))


def onsets(rows: Sequence[dict]) -> list[float]:
    """Times of sudden rises: the first hop of each jump of 6 dB or more over the two hops before it.

    The jump is taken in the overall level (anything that suddenly dominates, a tonal blip included) and
    in the average over the eight bands (a broadband hit on top of a loud bed, which hardly moves the
    overall level). Resolution is one hop (0.1 s); the time is the start of the hop."""
    level, bands = _grid(rows)
    return [round(float(hop) * HOP_SECONDS, 3) for hop in _onset_hops(level, bands)]


def _band_name(band: int) -> str:
    low, high = BAND_EDGES_HZ[band], BAND_EDGES_HZ[band + 1]
    if band == 0:
        return f"below {high} Hz"
    return f"{low}-{high} Hz" if high <= 1000 else f"{low / 1000:g}-{high / 1000:g} kHz"


def _runs(flags) -> list[list]:
    """Runs [flag, first, end) of equal neighbours."""
    runs: list[list] = []
    for hop, flag in enumerate(flags):
        if runs and runs[-1][0] == flag:
            runs[-1][2] = hop + 1
        else:
            runs.append([flag, hop, hop + 1])
    return runs


def _merge_short(runs: list[list], least: int) -> list[list]:
    """Flip runs of a two-valued flag shorter than ``least`` hops, shortest first, into their neighbours."""
    while len(runs) > 1:
        size, at = min((run[2] - run[1], position) for position, run in enumerate(runs))
        if size >= least:
            break
        low, high = max(0, at - 1), min(len(runs), at + 2)
        runs[low:high] = [[not runs[at][0], runs[low][1], runs[high - 1][2]]]
    return runs


def _change_points(bands, first: int, end: int) -> list[int]:
    """Hops in [first, end) where the 3 s before and the 3 s after differ by _CHANGE_DB or more.

    The difference is the RMS over the eight bands of the change in mean band level, so it reacts to a
    change of loudness and to a change of tone. Strongest first, no two closer than 3 s."""
    import numpy as np

    size = end - first
    at = np.arange(_MIN_SEGMENT_HOPS, size - _MIN_SEGMENT_HOPS + 1)
    if not len(at):
        return []
    total = np.concatenate([np.zeros((1, _BANDS)), np.cumsum(bands[first:end], axis=0)])
    low, high = np.maximum(at - _CHANGE_WINDOW, 0), np.minimum(at + _CHANGE_WINDOW, size)
    before = (total[at] - total[low]) / (at - low)[:, None]
    after = (total[high] - total[at]) / (high - at)[:, None]
    change = np.sqrt(((after - before) ** 2).mean(axis=1))
    cuts = []
    while change.max() >= _CHANGE_DB:
        peak = int(change.argmax())
        cuts.append(first + int(at[peak]))
        change[max(0, peak - _CHANGE_WINDOW + 1): peak + _CHANGE_WINDOW] = 0.0
    return sorted(cuts)


def segment_audio(rows: Sequence[dict]) -> list[dict[str, Any]]:
    """Stretches of at least a second with one character: silence, sustained, eventful or mixed.

    Silence is a second or more below SILENCE_DB. The rest is cut where the sound changes character:
    where the mean band levels of the 3 s before and the 3 s after differ by 5 dB or more (a jump in
    loudness or in tone, as at most scene changes). Each stretch is then labelled as a whole:
    ``eventful`` with three or more onsets and at least one a second, ``sustained`` when the level stays
    within about 3 dB and the spectrum keeps its shape, ``mixed`` otherwise. ``db`` is the RMS level of
    the stretch. The labels describe behaviour over time, not the source: an engine and a music bed are
    both ``sustained``, dialogue usually reads as ``mixed`` and lively dialogue can read as ``eventful``."""
    import numpy as np

    level, bands = _grid(rows)
    if not len(level):
        return []
    level, bands = np.nan_to_num(level, nan=FLOOR_DB), np.nan_to_num(bands, nan=FLOOR_DB)
    onset_hops = _onset_hops(level, bands)
    floored = np.maximum(bands, _BAND_FLOOR_DB)
    pieces = []
    for silent, first, end in _merge_short(_runs(level < SILENCE_DB), _MIN_SEGMENT_HOPS):
        cuts = [first, end] if silent else [first, *_change_points(floored, first, end), end]
        pieces += [(silent, low, high) for low, high in zip(cuts, cuts[1:])]
    segments = []
    for silent, first, end in pieces:
        seconds = (end - first) * HOP_SECONDS
        events = int(((onset_hops >= first) & (onset_hops < end)).sum())
        audible = level[first:end] >= SILENCE_DB
        spread = float(level[first:end][audible].std()) if audible.any() else 0.0
        share = (10.0 ** (bands[first:end] / 10.0)).mean(axis=0)
        share = share / max(float(share.sum()), 1e-12)
        # How much each band moves against the overall level, weighted by the energy the band carries.
        shape = (floored[first:end] - level[first:end, None])[audible]
        wobble = float((shape.std(axis=0) * share).sum()) if len(shape) else 0.0
        loudest = int(np.argmax(share))
        if silent:
            kind, note = "silence", f"below {SILENCE_DB:g} dB"
        else:
            kind = ("eventful" if events >= _EVENTFUL_ONSETS and events >= _EVENTFUL_PER_SECOND * seconds
                    else "sustained" if spread <= _STEADY_LEVEL_DB and wobble <= _STEADY_SPECTRUM_DB else "mixed")
            note = (f"most energy {_band_name(loudest)}, level varies +-{spread:.0f} dB, "
                    f"{events} onset{'' if events == 1 else 's'}"
                    + (f" ({events / seconds:.1f} per second)" if events > 1 else ""))
        power = 10.0 ** (level[first:end] / 10.0)
        segments.append({"start": round(first * HOP_SECONDS, 3), "end": round(end * HOP_SECONDS, 3), "kind": kind,
                         "db": round(float(_decibels(power.mean())), 1), "note": note})
    return segments


def _smooth(values):
    import numpy as np

    padded = np.pad(values, _SMOOTH_HOPS // 2, mode="edge")
    return np.convolve(padded, np.ones(_SMOOTH_HOPS) / _SMOOTH_HOPS, mode="valid")


def _matched(reference: Sequence[int], build: Sequence[int], reach: int) -> tuple[set[int], set[int]]:
    """Pair onsets (in hops) one to one, nearest first, no further apart than ``reach``."""
    pairs = sorted((abs(a - b), a, b) for a in reference for b in build if abs(a - b) <= reach)
    used_reference: set[int] = set()
    used_build: set[int] = set()
    for _distance, a, b in pairs:
        if a not in used_reference and b not in used_build:
            used_reference.add(a)
            used_build.add(b)
    return used_reference, used_build


def _worst(ref_silent, build_silent, ref_curve, build_curve, lost: list[int], added: list[int]) -> list[tuple]:
    """Up to eight stretches (first hop, end hop, reason) that disagree most, worst first.

    A stretch is a run of hops with one kind of disagreement; its cost grows with its length (2 per second
    where one side is silent, a tenth of the dB gap per second where the loudness curves part) or with the
    number of unmatched onsets (0.4 each, onsets less than a second apart share a stretch)."""
    import numpy as np

    gap = ref_curve - build_curve
    kind = np.where(gap >= _WORST_GAP_DB, 3, np.where(gap <= -_WORST_GAP_DB, 4, 0))
    kind[~ref_silent & build_silent] = 1
    kind[ref_silent & ~build_silent] = 2
    found = []
    for code, low, high in _runs(kind.tolist()):
        seconds = (high - low) * HOP_SECONDS
        if code == 1:
            burst = ref_curve[low:high].max() >= _WORST_GAP_DB
            found.append((2.0 * seconds, low, high, "reference has a loud burst here, the build is silent" if burst
                          else "reference has sound here, the build is silent"))
        elif code == 2:
            found.append((2.0 * seconds, low, high, "the build makes sound here, the reference is silent"))
        elif code:
            size = float(np.abs(gap[low:high]).mean())
            found.append((size / 10.0 * seconds, low, high,
                          f"the {'reference' if code == 3 else 'build'} is about {size:.0f} dB louder here than the "
                          f"{'build' if code == 3 else 'reference'}, each against its own usual level"))
    for hops, text in ((lost, "reference has {} here that the build lacks"),
                       (added, "the build has {} here that the reference lacks")):
        groups: list[list[int]] = []
        for hop in hops:
            if groups and hop - groups[-1][-1] < _MIN_SEGMENT_HOPS:
                groups[-1].append(hop)
            else:
                groups.append([hop])
        for group in groups:
            what = "a sudden sound (hit, shot or blip)" if len(group) == 1 else f"{len(group)} sudden sounds"
            found.append((0.4 * len(group), group[0], group[-1] + 1, text.format(what)))
    found.sort(key=lambda item: (-item[0], item[1]))
    return [(low, high, reason) for _cost, low, high, reason in found[:8]]


HOW_TO_READ = (
    "score (0..1) compares the SHAPE of the sound over time, not its absolute level: "
    f"{_WEIGHTS['envelope']:g} x envelope_correlation (0.5 s loudness curves, each around its own median, "
    f"negative counts as 0) + {_WEIGHTS['onsets']:g} x onset F1 (reference and build onsets paired within "
    f"{_ONSET_MATCH_SECONDS:g} s, which is two hops; recall = reference onsets the build has, precision = "
    f"build onsets the reference has; none on either side counts as 1) + {_WEIGHTS['band_balance']:g} x band balance "
    f"(1 at 0 dB mean difference, 0 at {_BALANCE_ZERO_DB:g} dB) + {_WEIGHTS['silence']:g} x "
    "(1 - silence_mismatch_share). A build with no sound scores 0. band_balance_db is build minus "
    "reference per band, each relative to its own overall level: positive means the build is too heavy "
    "in that band. The last two terms give any build with sound about 0.3: on a real clip a steady drone "
    "scored 0.32, unrelated game audio 0.4-0.5 and the same sound read through an AnalyserNode 0.92, "
    "so read anything below 0.5 as unrelated. worst lists the stretches that disagree "
    "most, on the reference clock. The score says nothing about whether the sounds are the right ones."
)


def compare_audio(reference: dict, build_rows: Sequence[dict], offset: float = 0.0) -> dict[str, Any]:
    """How well the build's sound follows the reference track over the time both cover.

    ``build_rows`` are on the replay clock; ``offset`` is added to their times to put them on the
    reference clock. See HOW_TO_READ (returned as ``how_to_read``) for the composition of the score."""
    import numpy as np

    ref_level, ref_bands = _grid(reference.get("rows") or [])
    build_level, build_bands = _grid(build_rows, offset)
    covered = np.flatnonzero(np.isfinite(build_level[: len(ref_level)])) if len(build_level) else np.zeros(0, int)
    if len(covered) * HOP_SECONDS < _MIN_COMPARE_SECONDS:
        return {"score": None, "reason": f"the build has {len(covered) * HOP_SECONDS:.1f} s of audio rows inside "
                                         f"the reference's time range; at least {_MIN_COMPARE_SECONDS:g} s are needed"}
    first, end = int(covered[0]), int(covered[-1]) + 1
    ref_level, ref_bands = ref_level[first:end], ref_bands[first:end]
    build_level, build_bands = build_level[first:end], build_bands[first:end]
    ref_silent, build_silent = ref_level < SILENCE_DB, build_level < SILENCE_DB
    result: dict[str, Any] = {"compared": {"start": round(first * HOP_SECONDS, 3), "end": round(end * HOP_SECONDS, 3)},
                              "how_to_read": HOW_TO_READ}
    if build_silent.all():
        return {"score": 0.0, "silent_build": True, "envelope_correlation": 0.0, "onset_recall": 0.0,
                "onset_precision": 0.0, "band_balance_db": [0.0] * _BANDS,
                "silence_mismatch_share": round(float((~ref_silent).mean()), 3),
                "worst": [{**result["compared"], "reason": "the build makes no sound at all"}], **result}

    ref_curve = _smooth(np.maximum(ref_level, SILENCE_DB))
    build_curve = _smooth(np.maximum(build_level, SILENCE_DB))
    ref_curve, build_curve = ref_curve - np.median(ref_curve), build_curve - np.median(build_curve)
    flat_ref, flat_build = ref_curve.std() < 0.5, build_curve.std() < 0.5
    if flat_ref or flat_build:
        correlation = 1.0 if flat_ref and flat_build else 0.0   # two steady sounds agree; one steady does not
    else:
        correlation = float(np.corrcoef(ref_curve, build_curve)[0, 1])

    ref_onsets, build_onsets = _onset_hops(ref_level, ref_bands), _onset_hops(build_level, build_bands)
    hit_ref, hit_build = _matched(ref_onsets.tolist(), build_onsets.tolist(),
                                  int(_ONSET_MATCH_SECONDS / HOP_SECONDS + 1e-6))
    recall = len(hit_ref) / len(ref_onsets) if len(ref_onsets) else None
    precision = len(hit_build) / len(build_onsets) if len(build_onsets) else None
    if recall is None and precision is None:
        onset_score = 1.0
    elif not recall or not precision:
        onset_score = 0.0
    else:
        onset_score = 2 * recall * precision / (recall + precision)

    def balance(bands, silent):
        power = (10.0 ** (bands[~silent] / 10.0)).mean(axis=0) if (~silent).any() else np.full(_BANDS, 1e-9)
        return 10.0 * np.log10(np.maximum(power, 1e-12) / max(power.sum(), 1e-12))

    ref_balance, build_balance = balance(ref_bands, ref_silent), balance(build_bands, build_silent)
    balance_db = build_balance - ref_balance
    heard = (ref_balance > -30.0) | (build_balance > -30.0)     # bands that matter on either side
    balance_miss = float(np.abs(np.clip(balance_db[heard], -40.0, 40.0)).mean()) if heard.any() else 0.0
    mismatch = float((ref_silent != build_silent).mean())

    score = (_WEIGHTS["envelope"] * max(0.0, correlation) + _WEIGHTS["onsets"] * onset_score
             + _WEIGHTS["band_balance"] * max(0.0, 1.0 - balance_miss / _BALANCE_ZERO_DB)
             + _WEIGHTS["silence"] * (1.0 - mismatch))

    worst = _worst(ref_silent, build_silent, ref_curve, build_curve,
                   [hop for hop in ref_onsets.tolist() if hop not in hit_ref],
                   [hop for hop in build_onsets.tolist() if hop not in hit_build])
    return {
        "score": round(float(min(1.0, max(0.0, score))), 3),
        "silent_build": False,
        "envelope_correlation": round(correlation, 3),
        "onset_recall": None if recall is None else round(recall, 3),
        "onset_precision": None if precision is None else round(precision, 3),
        "band_balance_db": [round(float(value), 1) + 0.0 for value in balance_db],
        "silence_mismatch_share": round(mismatch, 3),
        "worst": [{"start": round((first + low) * HOP_SECONDS, 3), "end": round((first + high) * HOP_SECONDS, 3),
                   "reason": reason} for low, high, reason in worst],
        **result,
    }


def describe(track: dict) -> str:
    """A few plain lines about a track for an agent that cannot listen to it."""
    import numpy as np

    rows = track.get("rows") or []
    if not rows:
        return "Audio: the track has no rows."
    loudness, events, segments = track.get("loudness") or {}, track.get("onsets") or [], track.get("segments") or []
    duration = float(track.get("duration") or len(rows) * HOP_SECONDS)
    lines = [f"Audio, {duration:.1f} s: overall level {loudness.get('mean_db')} dB, loudest 0.1 s "
             f"{loudness.get('peak_db')} dB, silent {100 * float(loudness.get('silent_share') or 0):.0f}% of the time "
             f"(silent means below {SILENCE_DB:g} dB)."]
    power = (10.0 ** (np.array([row["bands"] for row in rows], dtype=float) / 10.0)).mean(axis=0)
    share = power / max(float(power.sum()), 1e-12)
    strongest = sorted(range(_BANDS), key=lambda band: -share[band])[:3]
    lines.append("Energy by band: " + ", ".join(f"{_band_name(band)} {100 * share[band]:.0f}%" for band in strongest)
                 + ".")
    lines.append(f"{len(events)} onsets (sudden rises such as shots, impacts or UI blips), "
                 f"{len(events) / max(duration, HOP_SECONDS) * 60:.0f} per minute"
                 + (": " + ", ".join(f"{time:g}" for time in events[:40]) + (" ..." if len(events) > 40 else "") + " s."
                    if events else "."))
    seconds = {kind: sum(s["end"] - s["start"] for s in segments if s["kind"] == kind)
               for kind in ("silence", "sustained", "eventful", "mixed")}
    lines.append(f"{len(segments)} segments: " + ", ".join(f"{kind} {value:.0f} s" for kind, value in seconds.items()
                                                           if value) + ".")
    for segment in segments[:40]:
        lines.append(f"  {segment['start']:g}-{segment['end']:g} s  {segment['kind']}  {segment['db']} dB  "
                     f"{segment['note']}")
    if len(segments) > 40:
        lines.append(f"  ... {len(segments) - 40} more segments")
    lines.append("Labels come from level and onset statistics only: sustained = steady level and spectrum (music "
                 "bed, engine, ambience), eventful = many onsets, mixed = neither. They do not tell speech from "
                 "music or name the source.")
    return "\n".join(lines)
