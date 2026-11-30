<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/logo-dark.svg">
    <img src="docs/media/logo.svg" alt="RecreateAAA" width="132">
  </picture>
</p>

<h1 align="center">RecreateAAA</h1>

<p align="center">
  <b>Turn a gameplay video into a playable browser game, with your coding agent.</b>
</p>

<p align="center">
  <b>English</b> · <a href="README_zh.md">中文</a>
</p>

<p align="center">
  <a href="https://recreate-aaa.github.io/">Website</a> ·
  <a href="docs/media/recreateaaa-promo.mp4">Promo film</a> ·
  <a href="https://recreate-aaa.github.io/games/elden/">Play the Elden Ring recreation</a>
</p>

<p align="center">
  <a href="docs/media/recreateaaa-promo.mp4"><img src="docs/media/promo-poster.jpg" alt="The promo film: the original Elden Ring beside its recreation, replayed with the same controller input" width="820"></a>
  <br>
  <sub>The promo film (41 s, with sound). Click to play.</sub>
</p>

Give your agent a link or a video file and say which part. It first does the Video Agent's part: studies the
footage and writes down what the game is, its rules, objects, places and measurements. Then it does Agent Build:
builds the game from that, turn after
turn, until the builder's checked requirements reach the target, replaying its game against the footage as it
goes. A physically based render kit is on by default; Wiki research, Tripo 3D models and Gaussian-splat
reconstruction of the place are options.

Only use footage you own or are licensed to copy: the game is built from it.

## Features

- **Video in, game out.** A link or a file, and the part you want. What comes back is a three.js browser game you
  can play, with a report of its checks and pictures of the game beside the footage.
- **A written contract before any code.** The Video Agent samples the frames (and, as an option, searches the
  game's wiki) and writes down the rules, objects, places and measurements the build must meet.
- **Built in rounds until it passes.** Agent Build edits the game turn after turn, replaying it against the
  footage as it goes; what does not match yet goes into the next round, until the checked requirements reach the
  target.
- **Replayed with the same input.** When the footage comes with its recorded controller input, the recreation is
  driven by that same input and set beside the original moment by moment, aligned the way evaluation aligns them.
- **AAA-looking scenes.** A physically based render kit with colour grading by default; as options, Tripo 3D models and a
  Gaussian-splat reconstruction of the place from the footage itself.
- **Your own coding agent does it.** Open the folder with the agent you use and ask. The analysis and the build
  are done by that agent, with the pipeline's instructions and tools; nothing starts another agent, and no
  particular agent or sign-in is needed.
- **Every command is yours too.** The skill runs the same commands you can run yourself: init, check, prepare,
  analyze, tool, handoff, build, status, deliver.

## How it works

<p align="center">
  <img src="docs/media/workflow.gif" alt="The workflow: the original game's video and inputs go to the Video Agent and the controller; Agent Build edits the game; Replay runs it with the same inputs; Compare sets it against the original and sends a fix list back, until it passes and the game artifact comes out" width="820">
</p>

1. **Original game.** The footage, and its recorded inputs when it has them.
2. **Video Agent.** Writes the contract: frame sampling, wiki search.
3. **Agent Build.** Edits the game: rule probes, Tripo assets, scene rebuild, colour grading.
4. **Replay.** Runs the game with the same inputs as the footage.
5. **Compare.** Sets it against the original; what does not match goes back to Agent Build as a fix list.
6. **Game artifact.** When it passes: a playable web game.

## What it has made

The website shows each recreation beside its original: Elden Ring (Promised Consort Radahn), GTA VI,
NieR:Automata, Assassin's Creed Odyssey, Black Myth: Wukong, Sekiro, Street Fighter 6, Celeste and Plants vs.
Zombies. Elden Ring, NieR:Automata and Black Myth: Wukong can be played in the browser:
[recreate-aaa.github.io](https://recreate-aaa.github.io/).

## Set up

Python 3.11+, [uv](https://docs.astral.sh/uv/), Node.js (with `npm`), ffmpeg on `PATH`, a graphics card for
replays, and the coding agent you already use.

```sh
./setup.sh            # macOS / Linux; add --cv for the CV runtime (detection, depth, reconstruction)
```

```powershell
.\setup.ps1           # Windows; add -Cv for the CV runtime
```

Setup installs the Python environment and the replay browser, lays out three.js where the scripts look for it,
and installs the `recording-to-game` skill into `.claude/skills/` and `.agents/skills/`, where the agents that read
those folders find it; another agent reads `skills/recording-to-game/SKILL.md` directly.

## Use

Open this folder with your coding agent and say what you want, for example "recreate this gameplay video as a
game: <link>". The `recording-to-game` skill takes it from there. Its setup asks which part, whether you have the
original inputs, what you want from it and which options, and writes every answer into one file,
`work/NAME/recreate.toml`. Then your agent writes the contract, builds the game and hands over
`work/NAME/delivery/` with the game, a report of its checks and pictures of the game beside the footage.

The file is yours too: fill it in yourself and the questions are answered, and the same file sets the same
recreation up again. The commands prepare, serve the pipeline's tools and check; none of them starts an agent:

```sh
uv run python -m recreate doctor            # what this machine can do
uv run python -m recreate init demo         # work/demo/recreate.toml: the footage and every option, with defaults
uv run python -m recreate check demo        # what the file and this machine still lack
uv run python -m recreate prepare demo      # fetch the part, sample the reference frames
uv run python -m recreate analyze demo      # set the analysis up: work/demo/ANALYZE.md says how to write the contract
uv run python -m recreate tool demo         # the pipeline's tools as commands: footage, progress, replays, Tripo
uv run python -m recreate handoff demo      # the contract's completion check
uv run python -m recreate build demo        # set the build up: work/demo/BUILD.md says how to build the game
uv run python -m recreate status demo       # what the contract still owes, or how far the build has come
uv run python -m recreate deliver demo      # checks, then work/demo/delivery/
```

```toml
[footage]
source = "https://www.youtube.com/watch?v=..."
start = 10
end = 70
inputs = ""            # a recording folder with the original inputs, when you have them
brief = "the chase as a playable level"

[options]
wiki = true            # the game's documented rules, numbers and maps in the contract
game_name = "..."
tripo = true           # 3D models for characters, weapons, vehicles and props
```

With no options this is the benchmark pipeline's default: its contract, its build instructions, its tools and
its checks, with your agent where the benchmark starts one of its own, plus what costs nothing and only helps.
All of this is on without asking:

| Feature | What it does |
|---|---|
| The Video Agent's part | your agent studies the footage with the pipeline's footage tools and writes the contract: GAMEPLAY.md and the other notes, and game_design.json; the pipeline's own check says when it is complete |
| Agent Build | your agent builds in the workspace the pipeline prepares, with its build instructions and tools, until the requirements it has checked reach the target, 100% (`target` in the file) |
| Replays against the footage (`replay_tools`) | the builder replays its game with the footage's inputs and sets it beside the footage, where there is a recording to replay; a cinematic source (a trailer, edited footage) gets an empty-input recording so it is replayed too |
| Aligned replays (`align_videos`) | those replays start and run as evaluation's do |
| The graphics card (`search_gpu`) | replays are drawn on the graphics card when there is one |
| Render kit (`render_kit`) | physically based rendering, a PBR material library and look fitting for the builder (`build --no-render-kit` leaves it out) |

| Skill | What it covers |
|---|---|
| `recording-to-game` | The one entry, and the only skill setup installs: setup with the user into `recreate.toml`, the stages from a video or a recording to a checked game, the workflow and its features as context, and the Gaussian-splat reconstruction in depth |
| `video-to-game-understanding` | How to write the contract: `recreate analyze` hands it to your agent in `ANALYZE.md` |
| `builder-progress`, `tripo3d` | The build's progress tool, and Tripo models when that option is on: `recreate build` puts them in the build's workspace |

## Where the code comes from

The pipeline is developed in gamedev-bench-builder, the benchmark's repository. `tools/sync_from_bench.py` takes
its build pipeline from a commit there (video projects, the Video Agent's package, tools and contract, Agent
Build's workspace, instructions and tools, the reconstruction, every workflow feature) and leaves out the rest of
the benchmark: the web interface, evaluation, experiment management, and the harness that starts the benchmark's
agents (acpx and the other harness plugins, the Video Agent's runners, the build jobs). Where the pipeline names
something of evaluation or of the harness, a stand-in of the same name is written that refuses to run. `upstream.json` records the commit and every file. Change those files upstream and sync again;
README, setup, `tools/`, `vendor/`, `recreate/` and the `recording-to-game` skill belong to this repository.

```sh
uv run python tools/sync_from_bench.py ../gamedev-bench-builder --ref main --check
```

`third_party/gamegym` is the replay backend; `vendor/three` is three.js
0.185.1 (MIT). `docs/media/` holds the logo, the promo film and the workflow figure shown above.
