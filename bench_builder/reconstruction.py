"""Reconstruction as a feature of the build: the place the recording shows, measured, instead of one modelled by eye.

The build step calls :func:`prepare_reconstruction` when the `reconstruction` feature is on
(bench_builder.workflow_features). It runs ``scripts.splat_build`` on the run's recording (the place as Gaussian
splats, the controller measured from the footage, the figures with their motion, what is drawn on the screen, what
happens) and gives the result to the build in one of two ways:

- a new build starts from it: the place is laid over the starter page, and the builder adds the game to it;
- a build that already is a game (Continue Build on one made before, with or without this feature) gets it beside
  the game, in ``place/``: none of the game's files is touched, and the builder is told to compare the two and take
  over what the place does better (the scenery, the camera's numbers, what moves, what is drawn on the screen).

Every round the builder is told what the place holds and which tools go with it (the briefs scripts.direct_build
gives its builders).

Everything else about the build is as it was. The Video Agent contract and the Wiki research say what the game is,
the builder has its tools (Tripo, replays, progress), the critic and the review judge it by the contract: nothing
here writes into the run's public inputs, so a build with the feature is judged by the same rule as one without.
The review fails a build that holds a video file, so the recording stays out of the candidate: the tools that read
footage are pointed at the reconstruction's own folder.

Whether to reconstruct is read from the contract, case by case: ``player_camera.mode`` first_person or third_person
is a camera a reconstruction can follow (third person: the camera on an arm round the player's figure); a side or
top-down 2D view, a fixed camera, a menu, a vehicle or a cinematic source is not, and neither is a recording without
inputs (a trailer): such a build goes on as it always did. Where the contract does not say (contracts written before
`player_camera` existed), nothing is guessed: the build option ``reconstruction_view`` (first or third) says it, and
overrules the contract where it is given. Where
the reconstruction fails or does not end in time the build also goes on as it always did, the prompt says why, and
it is not tried again for that recording (remove ``<run>/reconstruction.failed`` to have it tried).

``GBB_SPLAT_ENV`` names a shell file to source first (where the graphics card is: GBB_SPLAT_REMOTE and the rest,
see scripts/splat/remote.sh); without it the place is trained on this machine. A place takes about half an hour to
make (cameras five minutes, two trainings twenty, the page's timing five), so a later build of the same task with the
same recording uses the one an earlier build made; it is given up after ``GBB_SPLAT_MINUTES`` (120).
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLLOWED = {"first_person": "first", "third_person": "third"}       # contract camera modes a reconstruction can follow
BESIDE = "place"                                                    # where the place lies in a build that already is a game
# What of the place is not the game's: the work folder, the footage (the review fails a build holding a video file).
KEPT_OUT = shutil.ignore_patterns(".splat", ".key", "mirror", "recording.mp4", "frame_timestamps.jsonl", "gamepad.jsonl")
FITS = """The contract says what the game is: its rules, objectives, what things do, what the player is told. The place below
is what the recording shows, measured: where the two differ about a size, a speed or the camera, the measured one
stands, and what the contract has that the place lacks (rules, states, menus, things that happen) is yours to build
on top of it. `index.html` already draws the place and moves the camera; keep both working as you add the game. The
place's colours are the recording's own: draw it as `index.html` does, with no tone mapping, exposure or
post-processing over it (a render kit, where you have one, is for what you add), and keep any such change only
when `scripts.mirror` says the picture is more like the recording with it.

"""
ADOPT = """Your build already is a game, and none of its files was touched. Beside it, in `{beside}/`, is the place as the
recording shows it, measured from the footage: `{beside}/index.html` is that place alone (it draws it and moves the
camera by the recording's inputs). Everything named in the notes below is in `{beside}/`.

See where you stand first: run `scripts.mirror` (below) on your build and on `{build}/{beside}`. The sheets put each
beside the recording: what your scenery and your camera get wrong, and what the place gets right. Then take over
what is better, case by case, and keep what is yours (the rules, the states, the interface, everything the contract
asks for):

- the scenery: draw the place instead of scenery modelled by eye (`import {{ loadSplats }} from './{beside}/splats.js'`,
  `scene.add(await loadSplats(THREE, './{beside}/'))`), and keep of your own only what the place lacks or what the
  game needs as a thing of its own (what is picked up, a door that opens). Draw it with no tone mapping, exposure or
  post-processing over it: its colours are the recording's own.
- the camera: `{beside}/controller.json` holds the lens, the heights and the speeds measured from the footage. Move
  the camera with `{beside}/controller.js` (`loadController('./{beside}/')`), or set your own controller to those
  numbers. The place is in metres, in that controller's coordinates (the recording's first frame stands at x 0,
  z 0): bring your game's things into its coordinates (`scripts.probe` turns a pixel of the recording into a
  position there), not the place into yours.
- what moves, the figures, what is drawn on the screen, what happens (`moving.js`, `actors.js`, `overlays.js`,
  `events.json`): where your own are missing or worse.

The modules take your page's `THREE` and the folder as arguments. `actors.js` loads `GLTFLoader` from
`{beside}/lib`, which imports `three` through the page's import map; they are written against the three.js in
`{beside}/lib`, so use that one if yours is much older. Change one thing at a time and run `scripts.mirror` after
each: a change stays when the picture is more like the recording and the game still does what the contract asks.

"""
NOT_MADE = "\n\n## Reconstruction\n\n{why} Build the place from the footage as you otherwise would.\n"


def prepare_reconstruction(prompt: str, *, run_dir: Path, candidate: Path, public: Path, fresh: bool, figures: bool = False, view: str = "") -> str:
    """Give the build the reconstructed place (over a new build's starter, beside a game that exists), and tell the
    builder, every round, what it holds."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts import direct_build

    inside = next((folder for folder in (candidate, candidate / BESIDE) if (folder / "splats.bin").is_file()), None)
    if inside is None:
        from bench_builder import story_beats

        contract = story_beats.load_contract(run_dir) or {}; camera = contract.get("player_camera") if isinstance(contract.get("player_camera"), dict) else {}
        mode = str(camera.get("mode") or "")
        session = next((p for p in sorted((public / "recordings").glob("*")) if (p / "recording.mp4").is_file() and (p / "input.jsonl").is_file()), None)
        # (a recording without inputs, a trailer: the file is there and empty. Its cameras would have to come from the
        # pictures alone, which is not offered here: it is built as without the feature)
        if session is None or not (session / "input.jsonl").read_text(encoding="utf-8").strip():
            return prompt + NOT_MADE.format(why="No reconstruction was made for this build: the run has no recording with an input trace.")
        # How the camera sees the world is the contract's to say, and the build's own option says it where the contract
        # does not or is wrong (`reconstruction_view`). It is not guessed: half an hour on a wrong guess helps nobody.
        if not view and not mode:
            return prompt + NOT_MADE.format(why="No reconstruction was made for this build: the contract does not say how the camera sees the world "
                                                "(`player_camera.mode`). Whoever runs the build can say it with the build option `reconstruction_view` (`first` or `third`).")
        if not view and mode not in FOLLOWED:
            return prompt + NOT_MADE.format(why=f"No reconstruction was made for this build: the contract's camera is `{mode}`, which a reconstruction cannot follow.")
        asked = ["--view", view or FOLLOWED[mode], "--eye-height", str(float(camera.get("eye_height_m") or 1.6)), *(["--characters"] if figures else [])]
        key = _key(session, asked)
        failed = next((note for note in sorted(run_dir.parent.glob("*/reconstruction.failed")) if note.read_text().strip() == key), None)
        if failed is not None:
            return prompt + NOT_MADE.format(why=f"A reconstruction of the place from this recording was tried by an earlier build and did not come through (`{failed.with_suffix('.log')}`).")
        # The same recording asked for the same way was reconstructed by an earlier build of this task: that place again (half
        # an hour not spent twice). To have it made anew, remove that run's `reconstruction` folder.
        place = next((made.parent for made in sorted(run_dir.parent.glob("*/reconstruction/.key"), reverse=True)
                      if made.read_text().strip() == key and (made.parent / "index.html").is_file()), None)
        if place is not None:
            (run_dir / "reconstruction.log").write_text(f"the place an earlier build made of this recording is used again: {place}\n", encoding="utf-8")
        else:
            place = run_dir / "reconstruction"
            said = _make(["uv", "run", "python", "-m", "scripts.splat_build", str(session), "--out", str(place), *asked], run_dir / "reconstruction.log")
            if said or not (place / "index.html").is_file():
                (run_dir / "reconstruction.failed").write_text(key + "\n", encoding="utf-8")
                return prompt + NOT_MADE.format(why=f"A reconstruction of the place from the recording was tried and did not come through ({said or 'it left no page'}; the whole log is `{run_dir / 'reconstruction.log'}`).")
            (place / ".key").write_text(key + "\n", encoding="utf-8")
        if not (place / "sounds.json").is_file():        # the recording's own sounds, cut out and sorted (scripts.sounds): a place has none of its own
            with (run_dir / "reconstruction.log").open("a", encoding="utf-8") as log:
                try:
                    subprocess.run(["uv", "run", "python", "-m", "scripts.sounds", str(place)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, timeout=900, check=False)
                except subprocess.TimeoutExpired:                # (sound matters least: the build goes on without)
                    pass
        if fresh:
            inside = candidate
            shutil.copytree(place, inside, ignore=KEPT_OUT, dirs_exist_ok=True)      # over the starter page; what the build put there besides stays
        else:
            inside = candidate / BESIDE
            shutil.copytree(place, inside, ignore=KEPT_OUT)                           # beside the game that is there: none of its files is touched
            shutil.copy2(place / ".run", candidate / ".run")                         # (which recording `scripts.mirror` judges the game against)
    build = candidate.relative_to(ROOT) if candidate.is_relative_to(ROOT) else candidate
    decided = inside.relative_to(ROOT) if inside.is_relative_to(ROOT) else inside
    # (the place's own folder, where the recording is: a continued build's candidate still says where, in `.data`)
    place = Path((inside / ".data").read_text().strip()).parents[1] if (inside / ".data").is_file() else inside
    measured = direct_build.TUNED.format(**{"lead_frames": 0, **json.loads((inside / "controller.json").read_text())}) if (inside / "controller.json").is_file() else ""
    return (prompt + "\n\n## The reconstructed place\n\n" + (FITS if inside == candidate else ADOPT.format(beside=BESIDE, build=build)) + direct_build.briefs(inside) + "\n\n"
            + direct_build.TOOLS.format(root=ROOT, build=build, decided=decided, footage=place.relative_to(ROOT) if place.is_relative_to(ROOT) else place,
                                        measured=measured, colour=direct_build.TAKEN)
            + "\n\nThe recording itself is not in your build and must not be (a build holding a video file fails the review): "
              "`scripts.probe` is given the reconstruction's own folder, as written above, and what you make goes into your build.\n")


def _make(command: list[str], log: Path) -> str:
    """Run the reconstruction with its output in ``log``; returns what went wrong ("" when nothing did)."""
    minutes = float(os.environ.get("GBB_SPLAT_MINUTES") or 120)
    shell = (f"source {shlex.quote(os.environ['GBB_SPLAT_ENV'])} && " if os.environ.get("GBB_SPLAT_ENV") else "") + "exec " + " ".join(shlex.quote(part) for part in command)
    with log.open("w", encoding="utf-8") as out:               # (written as it goes: half an hour is long to wait blind)
        running = subprocess.Popen(["bash", "-c", shell], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = running.wait(timeout=minutes * 60)
        except subprocess.TimeoutExpired:                      # a connection that hangs, a queue that never starts the job: the build goes on without
            os.killpg(running.pid, signal.SIGTERM); running.wait()
            return f"it had not ended after {minutes:.0f} minutes"
    if code == 0:
        return ""
    last = next((line.strip() for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()) if line.strip()), "")
    return f"its last line: `{last[-200:]}`" if last else f"it ended with status {code}"


def _key(session: Path, asked: list[str]) -> str:
    """What a place was made of: the recording, its input trace, and how it was asked for."""
    told = hashlib.sha256(" ".join(asked).encode())
    for name in ("recording.mp4", "input.jsonl"):
        with (session / name).open("rb") as file:
            for block in iter(lambda: file.read(1 << 20), b""):
                told.update(block)
    return told.hexdigest()
