"""What a replayed build sounds like, logged from inside its page.

A headless replay records video only, so until now nothing in the workflow could tell a silent build
from one with sound. ``AUDIO_METER_SCRIPT`` is installed into the replay page before the game's own
scripts. It taps every node the game connects to an ``AudioContext`` destination into an
``AnalyserNode`` and, ten times a second, logs the loudness and the energy in the same eight frequency
bands ``bench_builder.audio_track`` measures on the reference video's sound track. Both sides are then
one representation (``{t, db, bands}`` rows) and ``audio_track.compare_audio`` compares their shape.

What it does not hear: an ``<audio>``/``<video>`` element that plays straight to the speakers without
going through WebAudio. Those are counted (``media``) so a build that uses them is reported as
unmeasured instead of silent; route sound through an AudioContext to have it measured.

Levels are relative. An analyser's decibels and a decoded file's differ by a constant, which is why the
comparison looks at shape (when it is loud, when something starts, how the spectrum is balanced) and
never at absolute level.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LOG_SCHEMA = "gamedevbench.audio-log.v1"
BAND_EDGES_HZ = (0, 60, 150, 400, 1000, 2500, 6000, 12000, 24000)   # the same bands as audio_track
FLOOR_DB = -90.0

AUDIO_METER_SCRIPT = r"""
(() => {
  if (window.__gbbAudioLog || typeof AudioNode === "undefined") return;
  const EDGES = __EDGES__, FLOOR = __FLOOR__;
  const log = [], taps = new Map(), media = new Set();
  Object.defineProperty(window, "__gbbAudioLog", {value: log});
  const live = ctx => typeof OfflineAudioContext === "undefined" || !(ctx instanceof OfflineAudioContext);
  const tapFor = ctx => {
    let tap = taps.get(ctx);
    if (!tap) {
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 2048;
      analyser.smoothingTimeConstant = 0;
      tap = {analyser, bins: new Float32Array(analyser.frequencyBinCount)};
      taps.set(ctx, tap);
    }
    return tap;
  };
  const connect = AudioNode.prototype.connect, disconnect = AudioNode.prototype.disconnect;
  AudioNode.prototype.connect = function (target, ...rest) {
    const result = connect.call(this, target, ...rest);
    try {
      if (target instanceof AudioDestinationNode && live(target.context))
        connect.call(this, tapFor(target.context).analyser, rest[0] || 0);
    } catch (error) {}
    return result;
  };
  AudioNode.prototype.disconnect = function (...args) {
    try {
      if (args[0] instanceof AudioDestinationNode && taps.has(args[0].context))
        disconnect.call(this, taps.get(args[0].context).analyser);
    } catch (error) {}
    return disconnect.apply(this, args);
  };
  if (typeof HTMLMediaElement !== "undefined") {
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) { media.add(this); return play.apply(this, args); };
  }
  const poll = () => {
    const now = performance.now(), power = new Array(EDGES.length - 1).fill(0);
    let contexts = 0;
    for (const [ctx, tap] of taps) {
      if (ctx.state !== "running") continue;
      contexts++;
      tap.analyser.getFloatFrequencyData(tap.bins);
      const hz = ctx.sampleRate / tap.analyser.fftSize;
      for (let bin = 0, band = 0; bin < tap.bins.length; bin++) {
        while (band < power.length - 1 && bin * hz >= EDGES[band + 1]) band++;
        const db = tap.bins[bin];
        if (Number.isFinite(db)) power[band] += Math.pow(10, db / 10);
      }
    }
    const toDb = value => value > 0 ? Math.max(FLOOR, Math.round(100 * Math.log10(value)) / 10) : FLOOR;
    let playing = 0;
    for (const element of media) if (!element.paused && !element.muted && element.volume > 0 && !element.ended) playing++;
    const row = {performance_ms: now, db: toDb(power.reduce((a, b) => a + b, 0)), bands: power.map(toDb),
                 contexts, media: playing};
    if (!window.__gamegymReplayState && log.length) log[log.length - 1] = row;
    else if (log.length < 6000) log.push(row);
  };
  setInterval(poll, 100);
})();
""".replace("__EDGES__", json.dumps(list(BAND_EDGES_HZ))).replace("__FLOOR__", str(FLOOR_DB))


def write_audio_log(page: Any, path: Path) -> None:
    """Save what the replay page's meter logged, in seconds since the replay started (never raises)."""
    try:
        data = page.evaluate("""() => ({
          start: window.__gamegymReplayState ? window.__gamegymReplayState.start : null,
          rows: (window.__gbbAudioLog || []).slice()})""")
        start = data.get("start")
        rows = data.get("rows") or []
        first = float(rows[0]["performance_ms"]) if rows else 0.0
        origin = first if start is None else float(start)
        payload = {
            "schema": LOG_SCHEMA, "replay_started": start is not None, "band_edges_hz": list(BAND_EDGES_HZ),
            "contexts": max((int(row.get("contexts") or 0) for row in rows), default=0),
            "media_elements_playing": max((int(row.get("media") or 0) for row in rows), default=0),
            "rows": [{"t": round((float(row["performance_ms"]) - origin) / 1000, 3), "db": row["db"],
                      "bands": row["bands"]} for row in rows],
        }
    except Exception as exc:  # collecting sound must never fail the replay itself
        payload = {"schema": LOG_SCHEMA, "replay_started": False, "rows": [], "error": str(exc)[:500]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def load_audio_log(path: Path | None) -> dict[str, Any] | None:
    """The saved log, or None without one or when the replay never started."""
    if path is None or not Path(path).is_file():
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("schema") != LOG_SCHEMA or not data.get("replay_started"):
        return None
    data["rows"] = [row for row in data.get("rows") or [] if isinstance(row, dict) and row.get("t", -1) >= 0]
    return data
