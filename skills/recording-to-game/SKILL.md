---
name: recording-to-game
description: Recreate gameplay footage as a playable browser game, start to finish, from a YouTube or Bilibili link, a video file, or a recording with its keyboard, mouse or gamepad input trace. Ask the user which footage and which part, whether they have its original inputs, and which optional features they want; run and follow the build pipeline (the Video Agent's contract, then Agent Build), or for a recording with inputs the Gaussian-splat reconstruction; hand over a checked game folder with its report. Also improves a game already built from a recording with the reconstruction, reads a reconstruction's log, and decides what to do when a stage goes wrong. Use when someone wants to recreate, remake, rebuild or clone a game from gameplay footage (复刻游戏视频, 照着这段视频做一个游戏).
---

# Recording to game

You lead the user from "this footage" to a game folder that passed its checks. The work is done by the build
pipeline in this repository, the same code the benchmark runs: a **Video Agent** studies the footage and writes the
contract (what the game is: rules, objects, places, measurements), then **Agent Build** builds the game from it
in goal mode until the builder's checked requirements reach the target. Both are separate agent sessions started
by the commands below; you do not build or write the contract yourself. Your part is to talk with the user,
choose with them, start and follow the pipeline, check the result and tell them honestly what they got.

With the footage's original inputs (a recording: the video plus its keyboard, mouse or gamepad trace) more can be
measured than guessed. Scripts measure the place (Gaussian splats), the camera and controls, what moves and what
is drawn on the screen; a builder adds what has to be understood: the rules, the objectives, the interface's
meaning, collisions the picture does not show. That half is in [With the original inputs](#with-the-original-inputs).

Run every command from the repository root as `uv run python -m recreate ...`. More on the features, timing and
failures: [details](details.md). Only build from footage the user owns or may copy: the game is made from it.

## 0. Check the machine

`uv run python -m recreate doctor` says what is ready. Tell the user in a sentence or two what that means. If
`analyze` or `build` is false, stop and say what to fix; sign-ins and installs are the user's. The pipeline's
agents use their own Codex home (`runs/codex-home`, a copy of the local sign-in and nothing else), so no other
skill or setting of the user's reaches them.

## 1. Ask what to recreate

One message (use your question tool where you have one):

- **The footage**: a link (YouTube, Bilibili, a direct video URL), a video file, or a recording folder. Only
  footage they own or may use.
- **Which part**: start and end in seconds. 20 seconds to 3 minutes of continuous play builds best.
- **The original inputs**: do they have the keys, mouse or gamepad recorded with this footage (a recording folder
  with `recording.mp4`, `input.jsonl` and `session_metadata.json`, as GameGym records it)? Two answers:
  - **Yes, here they are**: they are used as they are. The camera, the controls and their timing are measured
    from them instead of read off the pictures, builds are replayed with the same inputs against the footage, and
    the reconstruction becomes possible. Go on in [With the original inputs](#with-the-original-inputs).
  - **No**: the Video Agent infers the inputs from the footage. Until that inference is in the pipeline, a build
    without inputs gets no input trace: it is not replayed against the footage (except a cinematic source, which
    gets an empty-input recording), and the reconstruction is not available.
- **A short name** (letters, digits, dashes), and in a sentence what they want from it ("the chase as a playable
  level", "the boss fight"): that sentence goes to the Video Agent as the gameplay brief.

Then `uv run python -m recreate prepare SOURCE --name NAME --start S --end E --brief "..."`. It downloads the
clip, makes the reference frames and the Video Agent's package, and says the title it found. `prepare` takes a
video: a link or a file (a recording's `recording.mp4` too, without its inputs).

## 2. Choose the features

You may glance at the footage first (`uv run python -m recreate look NAME sample_frames '{"video": "video-0001",
"start_seconds": 0, "end_seconds": END, "count": 6, "height": 360}'`, then open the images) to know the game's
name and its camera. Then ask, with your recommendation:

**Always on** (they cost nothing extra; say so, do not ask): the Video Agent's contract, Agent Build in goal mode
to a 100% target, and, wherever there is a recording to replay against (a trailer gets an empty-input one), replays
of the build against the footage, aligned the way evaluation aligns them, drawn on the graphics card.

**On unless they say otherwise**: the render kit, a physically based renderer, material library and look fitting
for the builder (its look fitting needs a recording to replay against). It costs only longer instructions;
`build --no-render-kit` leaves it out.

| Option | What it adds | What it costs |
|---|---|---|
| Wiki research (`analyze --wiki --game-name "..."`) | the game's documented rules, numbers and maps in the contract | network access; longer analysis |
| Tripo models (`analyze --tripo` and `build --tripo`) | characters, weapons, vehicles and props as textured 3D models, pre-generated from the contract's asset list, and Tripo tools for the builder | Tripo credits (tens per model); needs a Tripo key |
| Gaussian-splat reconstruction (`build --reconstruct first` or `third`) | the place reconstructed from the footage as splats, under the game | the original inputs, the CV runtime, a splat trainer and a graphics card; half an hour before the first turn |
| Strict completion (`build --review`) | fresh reviewers judge the requirements against replays instead of the builder's own checks | the reviewers' tokens, each review round |
| Contract audit (`analyze --audit`) | reviewers mark what the footage cannot show before the build | the reviewers' tokens |
| No network (`build --no-network`) | builders work offline | Codex only; builders cannot look anything up |
| Builder (`--agent codex` or `claude`, `--model`), target (`--target`) | who builds, and how complete is complete | defaults: Codex, its default model, 100% |

## 3. Analyze

    uv run python -m recreate analyze NAME [--wiki --game-name "..."] [--tripo]

Run it in the background; it follows the Video Agent until it hands off (up to an hour) and keeps its worker alive.
Check `uv run python -m recreate status NAME` every 10 to 15 minutes, not more often, and tell the user what moved.
If it ends without a handoff, say why (the message) and ask whether to start it again.

## 4. Build

    uv run python -m recreate build NAME [--tripo] [--review] [...]

Also in the background, also followed: it can take hours. Each status line has the builder's turn, its own
checked requirements and the target. Tell the user at milestones (first turn done, half the requirements, a review).
A build that stops below its target can go on: `uv run python -m recreate continue NAME`.

## 5. Deliver

`uv run python -m recreate deliver NAME` checks the build's files (the page loads without errors, holds no
footage, runs offline, answers keys and mouse for a first- or third-person camera, and replays like the footage
where there is a recording) and reads the pipeline's verdict, then writes `work/NAME/delivery/`: `game/`,
`REPORT.md`, `pictures/` (footage frames, the game's own screenshots, side-by-side sheets) and play scripts.
Look at the pictures yourself before you speak. On NOT YET, say which check failed and what it means for a
player, and offer `continue`.

## 6. Hand over

Tell the user, briefly: where the game is, how to play it (`play.ps1` or `play.sh`, http://localhost:8830, a
browser that uses the graphics card, click in first), the verdict with its main numbers, the two or three biggest
differences from the footage you saw, and what no check covers.

## With the original inputs

A recording is rebuilt in two halves. What can be measured is measured from the footage by scripts: the place
(Gaussian splats), the camera and controls, what moves, what is drawn on the screen, what happens. What has to be
understood is a builder agent's part: the rules, the objectives, the interface's meaning, collisions the picture
does not show. The measured half is the same whichever way you run it; the cases below differ in where the other
half comes from.

| What the user has | What to run | Section |
|---|---|---|
| A recording, and the game has rules worth a contract (objectives, states, texts) | the pipeline with `build --reconstruct` | Through the pipeline |
| A recording, and what is wanted is the place and its controls, or a comparison | `scripts.direct_build` | Directly |
| A game built earlier from this recording, before the reconstruction existed or without it | the place beside it, by hand | A game that exists |
| A side-on or top-down 2D game, a fixed camera, a menu, a trailer without inputs, a vehicle | the pipeline as in steps 1 to 6: with `--reconstruct` on it notices and builds the old way | (nothing to do) |

A recording folder (`SESSION`) holds `recording.mp4`, `input.jsonl` (key events with `code` and `time_ns`),
`session_metadata.json`, for a gamepad `nitrogen/gamepad.jsonl` and, when a replay harness filmed it,
`frame_timestamps.jsonl`. In the pipeline it is the task's recording under `public-inputs/recordings/`.

### The graphics card

Everything after the cameras wants a graphics card (training, following what moves), and a reconstructed page
cannot be replayed by the software renderer (a few frames a minute), so the judge needs one too.

- The card for training: `source runs/gpu.env` for the scripts (your own file, made from
  `scripts/splat/gpu.env.example`; it sets `GBB_SPLAT_REMOTE` and the rest: one job on the other machine over one
  connection), or `GBB_SPLAT_ENV=runs/gpu.env` in the environment of `recreate build`, which sources it for each
  reconstruction. On a machine that has never run this, go through `setup.md` first.
- The card for replays: `GBB_GL_BACKEND=auto` (the scripts set it themselves, and `recreate build` searches for
  the card each round with `search_gpu`).

A place takes about half an hour for 39 s of footage (cameras 5 min, upload and depths 2, first training and what
moves 14, second training 6, the page's timing 5). It is made once per recording: the pipeline uses an earlier
build's place again, and `scripts.direct_build --place PLACE` starts from one already made.

### Through the pipeline

    GBB_SPLAT_ENV=runs/gpu.env uv run python -m recreate build NAME --reconstruct first|third [other options]

This needs the recording in the task's `recordings/` and selected in its development draft, so that every build
freezes it into its public inputs. `recreate prepare` makes a task from a video only and does not attach a
recording yet; until it does, a recording goes the direct way. With the recording in the task:

1. Before the builder's first turn the place is made from the task's recording (`<run>/reconstruction.log`, read
   it as `stages.md` says) and laid over the starter page: the candidate starts as the place with its measured
   controller, what moves, the figures, the screen elements, the recording's sounds cut out.
2. Every round's prompt carries what the place holds and its tools (`scripts.mirror`, `scripts.probe`,
   `scripts.model`, `scripts.decide`) between the pipeline's own sections. The contract says what the game is; where
   contract and place differ about a size, a speed or the camera, the measured one stands.
3. The rest is the pipeline as ever: the Tripo tools, the critic, the review by the contract. Nothing is written
   into the run's public inputs, so builds with and without the feature are judged by the same rule.

`--reconstruct first` or `third` is the view to reconstruct with; it also overrules a contract whose
`player_camera.mode` is wrong. A reconstruction that fails or has not ended after two hours (`GBB_SPLAT_MINUTES`)
lets the build go on the old way; the prompt and `<run>/reconstruction.log` say why, and it is not tried again for
that recording until `<run>/reconstruction.failed` is removed.

### Directly

```bash
uv run python -m scripts.direct_build SESSION --out OUT --about "one sentence on what the recording shows and whose it is"
```

No contract, no review: the place is made, then builder rounds add what the picture does not hold, each kept only
if the deterministic judge says the build is more like the recording (the three checks under The idea). The kept
game ends up in `OUT/build`, every candidate's scores in `OUT/REPORT.md`; hand over those two, served like a
delivery (`python -m http.server 8830 --directory OUT/build`). `--view third` when the player's own figure is in
the picture, `--characters` to give figures bodies (Tripo), `--rounds 0` for the place alone.

To look and decide before any builder starts (a figure the rules misread, a false screen element): make the place
first, decide, then start from it.

```bash
uv run python -m scripts.splat_build SESSION --out PLACE --eye-height 1.7
uv run python -m scripts.decide PLACE --judge          # after writing PLACE/decisions.json (deciding.md)
uv run python -m scripts.direct_build SESSION --out OUT --about "..." --place PLACE
```

`uv run python -m scripts.to_run OUT TASK` lays a finished direct build out as a run of that task.

### A game that exists

For a build made before from this recording (a candidate with its own scenery, rules and interface). The game is
kept; the place comes in beside it and takes over what it does better. `recreate continue` does not add the
reconstruction to a build, so this is done by hand:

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

### Keep in mind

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

### The idea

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

### Reading logs, deciding, figures

- `setup.md`: what a machine needs before the first run (runtimes, the graphics card's settings, a first run that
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

### Not covered

Recordings without an input trace; a gamepad's buttons other than through the keys they are bound to, a dead zone or curve that differs between
sticks or axes, a radial dead zone (one dead zone and one curve for both sticks is measured); a camera on a spring
behind the figure; figures that are not human in shape (they stay flat pictures: the pose model reads
people) and what a figure holds as a thing of its own; lighting that changes over time; walls the game
has but does not draw, what opens a door, steps and slopes (`walls.json` has only what the splats show at body height, on a flat floor). The splats are trained over black and are partly
see-through, so geometry placed right behind a surface shows through it: keep backing geometry for the holes.

## Rules

- You run and follow the pipeline; you do not edit the game or the contract yourself.
- The checks decide. Do not call a build good beyond what they and the pictures show.
- Ask before downloading for the user, and do not sign in, install or spend credits for them.
- One recreation at a time: replays and builds share the graphics card.
