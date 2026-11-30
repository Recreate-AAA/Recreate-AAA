"""Replay a build exactly as the judge does and say how it differs from the recording.

    uv run python -m scripts.mirror <build folder> [seconds]

Prints the three scores (scene, control, audio; 1 = like the recording), the weakest moments and inputs,
and the paths of side-by-side sheets (recording on the left, the build on the right, same input moment)."""
import json, os, sys, time
from pathlib import Path

os.environ.setdefault("GBB_GL_BACKEND", "auto")   # the judge renders on the graphics card when there is one

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bench_builder import replay_compare_tools as rct  # noqa: E402

build = Path(sys.argv[1]).resolve()
run = Path((build / ".run").read_text().strip())      # which recording this build is judged against (direct_build writes it)
run = run if run.is_absolute() else ROOT / run
session = next(p for p in sorted((run / "public-inputs" / "recordings").iterdir()) if p.is_dir())
total = int(json.loads((session / "session_metadata.json").read_text())["timing"]["duration_seconds"])
seconds = min(total, int(sys.argv[2])) if len(sys.argv) > 2 and sys.argv[2].isdigit() else total
out = build / "verification" / "mirror" / time.strftime("%H%M%S")     # with the other evidence: a replay's video beside the game reads as reference footage to the pipeline's review
started = time.time()
report = rct.ReplayCompareService(run, build)._run(session, build, seconds, 1, out)      # every second, as the judge samples it
(out / "report.json").write_text(json.dumps(report, indent=1, default=str))
short = rct.brief(report, guide=False)
kept = run / "kept_moments.json"                      # the build this round started from, second by second (direct_build writes it)
if kept.is_file():
    then = dict(map(tuple, json.loads(kept.read_text())))
    now = {row["t"]: row.get("fidelity_metric") for row in report.get("samples") or []}
    short["moved"] = {word: [[t, then[t], now[t]] for t in sorted(then) if isinstance(now.get(t), (int, float)) and sign * (now[t] - then[t]) >= 0.02]
                      for word, sign in (("fell", -1), ("rose", 1))}
short["took_seconds"] = round(time.time() - started)
print(json.dumps(short, indent=1, default=str)[:6000])
