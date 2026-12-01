# The reconstruction: footage that comes with its inputs

A recording is rebuilt in two halves. What can be measured is measured from the footage by scripts: the place
(Gaussian splats), the camera and controls, what moves, what is drawn on the screen, what happens. What has to be
understood is a builder agent's part: the rules, the objectives, the interface's meaning, collisions the picture
does not show. The measured half is the same whichever way you run it; the cases below differ in where the other
half comes from.

| What the user has | What to run | Section |
|---|---|---|
| A recording, and the game has rules worth a contract (objectives, states, texts) | the pipeline with `options.gaussian_splat_reconstruct` in `recreate.toml` | Through the pipeline |
| A recording, and what is wanted is the place and its controls, or a comparison | `scripts.direct_build` | Directly |
| A game built earlier from this recording, before the reconstruction existed or without it | the place beside it, by hand | A game that exists |
| A side-on or top-down 2D game, a fixed camera, a menu, a trailer without inputs, a vehicle | the pipeline as it is: with `options.gaussian_splat_reconstruct` set it notices and builds the old way | (nothing to do) |

A recording folder (`SESSION`) holds `recording.mp4`, `input.jsonl` (key events with `code` and `time_ns`),
`session_metadata.json`, for a gamepad `nitrogen/gamepad.jsonl` and, when a replay harness filmed it,
`frame_timestamps.jsonl`. In the pipeline it is the task's recording under `public-inputs/recordings/`.

## The graphics card

Everything after the cameras wants a graphics card (training, following what moves), and a reconstructed page
cannot be replayed by the software renderer (a few frames a minute), so the judge needs one too.

- The card for training: `source runs/gpu.env` for the scripts (your own file, made from
  `scripts/splat/gpu.env.example`; it sets `GBB_SPLAT_REMOTE` and the rest: one job on the other machine over one
  connection), or `GBB_SPLAT_ENV=runs/gpu.env` in the environment of `recreate build`, which sources it for each
  reconstruction. On a machine that has never run this, go through `reconstruction-setup.md` first.
- The card for replays: the scripts set `GBB_GL_BACKEND=auto` themselves.

A place takes about half an hour for 39 s of footage (cameras 5 min, upload and depths 2, first training and what
moves 14, second training 6, the page's timing 5). It is made once per recording: the pipeline uses an earlier
build's place again, and `scripts.direct_build --place PLACE` starts from one already made.

## Through the pipeline

In `recreate.toml` at the repository root, set `footage.inputs` to the recording folder and `options.gaussian_splat_reconstruct`
to `"first"` or `"third"` (the view to reconstruct with), then run with the graphics card's settings in the
environment:

    GBB_SPLAT_ENV=runs/gpu.env uv run python -m recreate build NAME

`prepare` copies the recording into the task (`recordings/recorded`). The build has to select it as the recording
it replays and freeze it into its public inputs; a build that does not (see `<run>/public-inputs/recordings/`)
gets no reconstruction, and the recording goes the direct way below. With the recording in the run:

1. Before the builder's first turn the place is made from the task's recording (`<run>/reconstruction.log`, read
   it as `stages.md` says) and laid over the starter page: the candidate starts as the place with its measured
   controller, what moves, the figures, the screen elements, the recording's sounds cut out.
2. Every round's prompt carries what the place holds and its tools (`scripts.mirror`, `scripts.probe`,
   `scripts.model`, `scripts.decide`) between the pipeline's own sections. The contract says what the game is; where
   contract and place differ about a size, a speed or the camera, the measured one stands.
3. The rest is the pipeline as ever: the Tripo tools, the critic, the review by the contract. Nothing is written
   into the run's public inputs, so builds with and without the feature are judged by the same rule.

`options.gaussian_splat_reconstruct` also overrules a contract whose `player_camera.mode` is wrong. A reconstruction that fails or has not ended after two hours (`GBB_SPLAT_MINUTES`)
lets the build go on the old way; the prompt and `<run>/reconstruction.log` say why, and it is not tried again for
that recording until `<run>/reconstruction.failed` is removed.

## Directly

```bash
uv run python -m scripts.direct_build SESSION --out OUT --about "one sentence on what the recording shows and whose it is"
```

No contract, no review: the place is made, then builder rounds add what the picture does not hold, each kept only
if the deterministic judge says the build is more like the recording (the three checks under The idea). The kept
game ends up in `OUT/build`, every candidate's scores in `OUT/REPORT.md`; hand over those two, served like a
delivery (`python -m http.server 8830 --directory OUT/build`).

You are the builder of every round; the script starts no agent. Run it in the background. When a round is due it
prints a line starting with `YOUR TURN`, naming a task file under `OUT/.engine/prompts/` and the build folder to work
in, and waits. Do what the task file says (yourself, or with a subagent of your own that starts from that file
alone and has not seen your earlier rounds), write your final reply to the `.notes.md` file it names, then create
the `.done` file. The script judges the round, keeps it or not, and hands over the next one. `--view third` when the player's own figure is in
the picture, `--characters` to give figures bodies (Tripo), `--rounds 0` for the place alone.

To look and decide before any builder starts (a figure the rules misread, a false screen element): make the place
first, decide, then start from it.

```bash
uv run python -m scripts.splat_build SESSION --out PLACE --eye-height 1.7
uv run python -m scripts.decide PLACE --judge          # after writing PLACE/decisions.json (deciding.md)
uv run python -m scripts.direct_build SESSION --out OUT --about "..." --place PLACE
```

`uv run python -m scripts.to_run OUT TASK` lays a finished direct build out as a run of that task.

## A game that exists

For a build made before from this recording (a candidate with its own scenery, rules and interface). The game is
kept; the place comes in beside it and takes over what it does better. `recreate build` starts a build from the
starter page, so for a game that exists this is done by hand:

1. Make the place (`scripts.splat_build SESSION --out PLACE`) and copy it into the game as `place/`, without
   `PLACE/.splat` and without `recording.mp4`. None of the game's files is touched; `place/index.html` is the place
   alone. Write the path of `PLACE/.splat/seen` into `GAME/.run` so that `scripts.mirror GAME` judges the game
   against the recording.
2. Measure first: `scripts.mirror` on the game and on `GAME/place`, the same judge on both. On the Lantern Quay
   (2026-11-15) the game the pipeline had built scored scene 0.800, control 0.625; the place beside it scene 0.849,
   control 0.947. So the gain there was mostly the camera and controls, then the scenery; the game kept what the
   place lacks (its sound scored 0.864, the place has none, and the rules).
3. Take over case by case: the splats instead of scenery modelled by eye, the measured controller (or its
   numbers), what moves, the figures, the screen elements, each only where the game's own is missing or worse,
   one change at a time with `scripts.mirror` after each. The game's things are brought into the place's
   coordinates (metres, the recording's first frame at x 0, z 0), not the other way round.

Check afterwards: `GAME/place/splats.bin` exists and the game's own files are still there; `scripts.mirror` on the
game has moved toward the place's numbers.

## Keep in mind

- **A place still takes about half an hour for every new recording.** That step has not been made faster; only
  doing it twice is avoided. The first build from a recording waits (39 s of footage: two trainings about 20 min,
  the cameras 5, the page's timing 5), and a later build of the same recording with the same view and eye height
  takes the place already made. Plan for the wait and tell the user before starting; it does not count against a
  builder's time limit. Making the step itself faster (fewer training steps, a shorter replay for the page's
  timing) needs a comparison that shows the picture does not get worse, and that comparison has not been run.
- **`scripts.direct_build` cannot start from a game that exists.** It always starts from the place; improving a
  game that was already built is done by hand (A game that exists). The reason it is not in `direct_build`: one of
  its checks (`elsewhere`, the view from off the recorded path compared with the reconstruction) takes for granted
  that the build stands on the reconstruction, and a game modelled by someone else does not answer it.

## The idea

Measure what can be measured, model only the rest, and never believe a score taken where the builder looked.

1. **The inputs already say where the camera was.** A controller (lens, turn and pitch rates, speeds, how far
   the picture runs ahead of the keys) turns the input trace into a camera path. It is tuned until the cameras
   it implies agree with points matched between frames, then bundle adjustment settles the rest. The camera is
   never searched for from pictures alone: that fails on turns on the spot and on repeating structure.
2. **The place is in the pixels.** With the cameras known, Gaussian splats are optimised against the frames.
   Near the filmed path the result is photographic (35 dB on frames left out of training).
3. **What cannot be measured is a builder's part**: collisions, things that move, HUD, sound, and something
   solid behind the splats where they have holes. A builder gets the reconstructed scene, the footage, a
   mirror (the judge's replay on demand) and a probe, and adds to the same three.js scene. The target is what
   the recording contains: nobody is asked to film more, and where the camera never looked needs to be
   plausible, not faithful.
4. **Three checks decide what is kept, and no footage is hidden.** The reconstruction uses the whole recording:
   what was filmed is the target. A builder's round is kept only if (a) the scene score rises and control
   does not fall, a second recording of the same place deciding when there is one; (b) `delayed` is at least
   0.7: the same inputs sent a second late give the same pictures a second late, which a build that plays
   pictures by the clock fails (0.32 against 0.94); (c) `elsewhere` is at least 0.9: from places off the
   filmed path the build still looks like the script-made reconstruction, which a build that is only right
   where it was filmed, or that damaged the reconstruction, fails. A round that falls is told why, and the
   next builder gets that.

## Reading logs, deciding, figures

- `reconstruction-setup.md`: what a machine needs before the first run (runtimes, the graphics card's settings, a first run that
  proves the setup).
- `stages.md`: every stage's healthy log lines and what each failure looked like and what fixed it; running the
  steps on a graphics card elsewhere; validating a change (the stress test); what to expect on three recordings
  with known answers. Read it before judging a `reconstruction.log` or a `direct_build` log.
- `deciding.md`: what the scripts read by rule (which things are figures, who the player and the opponents are,
  which get bodies, what is drawn on the screen), how to check each and how to decide otherwise
  (`decisions.json`, `scripts.decide`). Judgement is yours case by case; measurements are read from the pixels;
  what a build is judged by is not a builder's to change.
- `figures.md`: people and other figures, a camera that follows one (third person), a locked view, opponents that
  go on their own, vehicles and recordings that cut, and what of all that has been through a build.

## Not covered

Recordings without an input trace; a gamepad's buttons other than through the keys they are bound to, a dead zone or curve that differs between
sticks or axes, a radial dead zone (one dead zone and one curve for both sticks is measured); a camera on a spring
behind the figure; figures that are not human in shape (they stay flat pictures: the pose model reads
people) and what a figure holds as a thing of its own; lighting that changes over time; walls the game
has but does not draw, what opens a door, steps and slopes (`walls.json` has only what the splats show at body height, on a flat floor). The splats are trained over black and are partly
see-through, so geometry placed right behind a surface shows through it: keep backing geometry for the holes.
