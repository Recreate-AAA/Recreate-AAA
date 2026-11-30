# The workflow, and every feature in it

Context for everything else in this skill: what runs between a video and a game folder, what each stage leaves
behind, and which features exist. Read it once before setting anything up.

## One page

```
footage ──► the contract ──► contract audit ──► the build ──────────────► deliver
            what the game   can it be met?     build, replay, compare    checks, then
            is (+ Wiki)     (strict)           with the footage, fix     the game folder
                                                    ▲             │
                                                    └── what does not match yet
```

The work has two parts:

- The **Video Agent's part** is understanding: study the footage and write the **contract**, what the game is, as
  requirements that can be checked against the footage, with its rules, objects, places and measurements. Its
  instructions are the `video-to-game-understanding` skill.
- **Agent Build** is building: a three.js browser game from the contract, turn after turn, until the share of
  requirements that pass reaches the target.

**You do both parts.** The benchmark starts an agent of its own for each; here the agent that runs the skill is
the Video Agent and then the builder, and no other agent is started. The contract's format, the instructions,
the tools and the checks are the benchmark pipeline's own, so a build made here is comparable with one the
benchmark makes. [Running](running.md) has the steps.

## Stages

| Stage | Command | What happens | What it leaves |
|---|---|---|---|
| Prepare | `prepare` | fetches the footage, cuts the part, samples reference frames (every 0.5 s), packages them for the Video Agent, copies the original inputs into the task when there are any | `dataset/task/video-NAME/`, `work/NAME/project.json` |
| Analyze | `analyze`, `handoff` | `analyze` sets the analysis up and writes `ANALYZE.md`. You sample frames, measure the camera and the space, inventory what is on screen, read the Wiki when asked, and write the contract. `handoff` is the completion check | `video_agent/analysis/`: `GAMEPLAY.md`, `MECHANICS.md`, `ENTITIES.md`, `WORLD.md`, `PRESENTATION.md`, `EVIDENCE.md`, `game_design.json`, and the measured tracks |
| Build | `build` | `build` makes the workspace (Tripo models and the reconstruction first, when chosen) and writes `BUILD.md`. You build the game there with the tools below, recording which requirements you have checked | `runs/video-NAME/<run>/candidate/` (the game), `prompt.md`, `agent/` (logs, progress, reviews) |
| Deliver | `deliver` | checks the build's files and the pipeline's verdict, copies the game without footage or tooling, writes the report | `work/NAME/delivery/`: `game/`, `REPORT.md`, `pictures/`, play scripts |

Every stage takes its options from `work/NAME/recreate.toml` ([setup](setup.md)).

## Where the inputs come from

Replaying a build with the footage's inputs and setting it beside the footage is how most checks work. Which
inputs there are decides how much of the workflow acts:

| Footage | Inputs replayed | What follows |
|---|---|---|
| Gameplay with its original inputs (`footage.inputs`) | the recorded keys, mouse or gamepad | every check below; the reconstruction is possible |
| Cinematic (a trailer, a cutscene, edited footage; the Video Agent marks it `source_mode: cinematic`) | none: an empty-input recording | the game replays the footage's shots on its own (trailer mode: cut times, framing, camera moves) and hands over to the player at the first key; replays and reviews compare shot by shot |
| Gameplay without inputs | the inputs read from the footage during the analysis | until that is in the pipeline: no replay, so no replay tools, no look fitting and no strict completion; the builder checks itself by sampling the footage and its own screenshots |

A game may never show the footage itself: no `<video>`, no footage frames as textures.

## What the contract holds

- **Requirements** (`observable_requirements`): each one a thing to see or do, with when and where the footage
  shows it. They are what the target percentage counts.
- **Space in numbers**: `player_camera` (mode, field of view, eye height, speeds) for gameplay; a camera rig per
  shot for cinematic footage; `places` in metres (rooms with their openings, roads, landmarks). Measured from the
  frames (`measure_view`, `measure_room`, `scan_walkthrough` with the CV runtime).
- **Tracks** measured over the whole footage: `space_track.json` (room size second by second),
  `motion_track.json` (pans, pushes, cuts), `audio_track.json` (loudness, bands, onsets).
- **Cinematic footage**: a shot list, one requirement and one checkpoint per shot.
- **With Wiki research**: a table of the game's systems with what the Wiki says of each, requirements that cite
  it, and `rule_probes`: scripted tests of documented rules the footage never shows.
- **With Tripo models**: an asset manifest of the characters, weapons, vehicles and props worth a 3D model.

## What happens in a build

1. **Models first.** With Tripo on, the manifest's models are generated before the first turn (one to three
   minutes each), turned and sized alike, and kept in a library per game for the next build.
2. **The place first**, with the reconstruction on: Gaussian splats from the recording, with its measured
   controller ([reconstruction](reconstruction.md)).
3. **The builder's turns.** It has the footage's frames and the contract, and these tools:
   - `sample_frames`, `get_video_metadata`: look at the footage.
   - `update_progress`, `get_progress`: record which requirements it has checked, with evidence.
   - With a recording to replay: `replay_compare` and `replay_result` (the build replayed as the judge replays
     it, beside the footage, with a scorecard of `scene`, `control` and `audio`), `beat_timeline` (did prompts,
     subtitles and events come on time), `grade_match` and `look_fit` (fit exposure, grade, light and surfaces to
     the footage), `rule_probes` (run the Wiki's documented rules), `controls_check` (does it answer mouse, keys
     and gamepad the way a player expects).
   - With Tripo on: tools to generate further models.
4. **Replays run on a fixed-step clock** (30 steps a second), so the same inputs give the same game whatever the
   machine is doing, and a replay can be compared frame for frame.
5. **The end of a build.** Without strict completion the build is complete when its own record of checked
   requirements reaches the target and its runtime checks pass (`status`). With it, `review` replays the build and
   fresh reviewers judge it, your subagents who never saw your notes: a scene critic reads every comparison sheet,
   the others grade every requirement on frame pairs. Their findings come back
   (`candidate/verification/latest-review.md`) for another round; only their confirmation of the build as it
   stands completes it.

## Features

On without asking:

| Feature | Stage | What it does |
|---|---|---|
| Video Agent | analyze | writes the contract from the footage |
| Agent Build in goal mode | build | builds until the requirements that pass reach the target (100%) |
| Replays against the footage (`replay_tools`) | build | the replay tools of step 3, where there is a recording to replay |
| Aligned replays (`align_videos`) | build | those replays start and run as evaluation's do |
| The graphics card (`search_gpu`) | build | replays are drawn on the graphics card when there is one |
| Render kit (`render_kit`) | build | physically based rendering, a PBR material library and `look.json`, the one object that decides how a frame looks; `look_fit` fits it to the footage |

Chosen in setup ([setup](setup.md#4-the-options) has what each costs):

| Feature | Stage | What it does |
|---|---|---|
| Wiki research | analyze | the game's documented rules, numbers and maps go into the contract, with rule probes |
| Tripo models | analyze, build | textured, rigged 3D models with preset animations for what the contract lists |
| Gaussian splat reconstruction | build | the place itself as Gaussian splats, with a controller measured from the inputs |
| Strict completion | analyze, build | at the handoff your subagents mark the requirements the footage cannot show and the camera the recorded inputs can reach is measured (the contract audit); in the build fresh reviewers, your subagents, decide completion on replays instead of the builder's own record (step 5) |
| Target | build | how complete is complete: the share of requirements that must pass |

## What no step covers

Say these to the user rather than let a number speak for them:

- **`deliver` checks that the game runs, not that it is good.** The page loads, holds no footage, runs offline,
  answers keys and mouse, and replays like the footage where there is a recording. Looks and motion are judged
  by replays and reviewers, which need a recording.
- **Without strict completion the target is your own word.** A build can record every requirement as passed and
  still differ plainly from the footage. Strict completion (`review`) puts fresh reviewers in that place. Without
  it, before you call a build done, give a subagent of your own that has not seen your notes the contract's
  requirements and your replay sheets or screenshots beside the footage, and take what it does not confirm as not
  passed.
- **Motion is as good as its source.** Tripo's animations are a fixed set of presets (idle, walk, run, a slash,
  hurt, fall, jump); a move the footage shows and no preset has must be animated by the builder.
- **The contract decides what is built.** What the Video Agent did not write down, a boss's move list say, is
  not asked of the builder, whatever the Wiki pages hold.
