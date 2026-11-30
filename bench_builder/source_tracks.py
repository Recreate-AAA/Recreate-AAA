"""Measure a source video once for what still frames cannot show, and save it beside the contract.

``motion_track.json``: how the picture moves (turning, moving forward or back, cuts).
``audio_track.json``: what the source sounds like, when it has a sound track.

Both take seconds and need no model. The Video Agent reads their summaries, the Builder reads the files,
and every replay of a build is measured the same way and compared with them
(``replay_compare_tools.channel_checks``).
"""

from __future__ import annotations

import json
from pathlib import Path

TRACK_FILES = ("motion_track.json", "audio_track.json")


def save_source_tracks(source: Path, directory: Path, video: str = "") -> dict[str, str]:
    """Write the tracks that are missing in ``directory``; returns one summary line per file present.

    A channel that cannot be measured (no sound track, a decode error) is skipped, never raised."""
    from bench_builder import audio_track, motion_track

    channels = (
        ("motion_track.json", motion_track.measure_motion, motion_track.describe),
        ("audio_track.json", lambda path: audio_track.measure_audio(path) if audio_track.has_audio(path) else None,
         audio_track.describe),
    )
    notes: dict[str, str] = {}
    for name, measure, describe in channels:
        path = Path(directory) / name
        try:
            if path.is_file():
                summary = str(json.loads(path.read_text(encoding="utf-8")).get("summary") or "")
            else:
                track = measure(Path(source))
                if track is None:
                    continue
                summary = describe(track)
                # The summary comes first so a reader can stop there; the rows are for the comparison.
                path.write_text(json.dumps({"schema": track.get("schema"), "video": video, "summary": summary,
                                            **{k: v for k, v in track.items() if k != "schema"}},
                                           separators=(",", ":")) + "\n", encoding="utf-8")
            notes[name] = summary.split("\n")[0][:240]
        except Exception:  # noqa: BLE001 - one channel failing leaves the other
            continue
    return notes
