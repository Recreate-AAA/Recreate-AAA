# RecreateAAA

Turn a gameplay video into a playable browser game, with your coding agent.

Give the agent a link or a video file and say which part. A Video Agent studies the footage and writes down what
the game is: its rules, objects, places and measurements. Agent Build then builds the game from that, turn after
turn, until the builder's checked requirements reach the target, replaying its game against the footage as it
goes. Wiki research, Tripo 3D models, a physically based render kit and Gaussian-splat reconstruction of the place
are options.

Only use footage you own or are licensed to copy: the game is built from it.

## Set up

Python 3.11+, [uv](https://docs.astral.sh/uv/), Node.js (with `npx`), ffmpeg on `PATH`, a signed-in Codex CLI
(`codex login`; it runs the Video Agent and, by default, the builder) and a graphics card for replays.

```sh
./setup.sh            # macOS / Linux; add --cv for the CV runtime (detection, depth, reconstruction)
```

```powershell
.\setup.ps1           # Windows; add -Cv for the CV runtime
```

Setup installs the Python environment and the replay browser, lays out three.js where the scripts look for it,
and copies the skills into `.claude/skills/` and `.agents/skills/`. The pipeline's agents run with their own Codex
home (`runs/codex-home`, a copy of your sign-in and nothing else), so your other skills and settings do not reach
them.

## Use

Open this folder with your coding agent and say what you want, for example "recreate this gameplay video as a
game: <link>". The `recreate-aaa` skill takes it from there: it asks which part and what you want from it, lets
you choose the options, runs and follows the pipeline, and hands over `work/NAME/delivery/` with the game, a
report of its checks and pictures of the game beside the footage.

The commands it runs are yours too:

```sh
uv run python -m recreate doctor                                   # what this machine can do
uv run python -m recreate prepare LINK_OR_FILE --name demo --start 10 --end 70 --brief "the chase as a level"
uv run python -m recreate analyze demo --wiki --game-name "..."    # the Video Agent's contract
uv run python -m recreate build demo --tripo                       # Agent Build
uv run python -m recreate status demo                              # where it is
uv run python -m recreate continue demo                            # another round, when it stopped short
uv run python -m recreate deliver demo                             # checks, then work/demo/delivery/
```

With no options this is the benchmark pipeline's default run, plus three things that cost nothing and only help
(replays against the footage, aligned as evaluation aligns them, on the graphics card).

| Skill | What it covers |
|---|---|
| `recreate-aaa` | The whole way from a video to a checked game, with the user |
| `video-to-game-understanding` | What the Video Agent follows to write the contract |
| `builder-progress`, `tripo3d` | What the builder is given: its progress tool, and Tripo models when that option is on |
| `recording-to-game` | Gaussian-splat reconstruction in depth: its stages and logs, figures, third person |

## Where the code comes from

The pipeline is developed in gamedev-bench-builder, the benchmark's repository. `tools/sync_from_bench.py` takes
its build pipeline from a commit there (video projects, the Video Agent, Agent Build, the harness, the
reconstruction, every workflow feature) and leaves out the rest of the benchmark: the web interface, evaluation
and experiment management. Where the pipeline names something of evaluation, a stand-in of the same name is written
that refuses to run. `upstream.json` records the commit and every file. Change those files upstream and sync again;
README, setup, `tools/`, `vendor/`, `recreate/` and the `recreate-aaa` skill belong to this repository.

```sh
uv run python tools/sync_from_bench.py ../gamedev-bench-builder --ref main --check
```

`third_party/gamegym` is the replay backend; `harness_runtime/` the agent harness; `vendor/three` is three.js
0.185.1 (MIT).
