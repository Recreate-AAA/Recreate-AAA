# RecreateAAA

Rebuild a playable browser game from a gameplay recording, with your own coding agent.

Give the agent a recording (the video, and if you have it, the keyboard, mouse or gamepad input trace). The place
is reconstructed from the footage as Gaussian splats, the camera and controls are measured from the inputs, and the
agent builds the game on top, keeping a change only when a replay of the recording's inputs looks more like the
recording. Tripo 3D models, Wiki research and a physically based render kit are optional.

Only use footage you own or are licensed to copy: the reconstruction is made of the recording's own pixels.

## Set up

Python 3.11+, [uv](https://docs.astral.sh/uv/), ffmpeg on `PATH`, and a graphics card for reconstruction.

```sh
./setup.sh            # macOS / Linux; add --cv for the CV runtime (cameras, depth, poses, detection)
```

```powershell
.\setup.ps1           # Windows; add -Cv for the CV runtime
```

Setup installs the Python environment and the replay browser, lays out three.js where the scripts look for it,
and copies the skills into `.claude/skills/` and `.agents/skills/` for Claude Code and Codex. Training the splats
wants a graphics card, here or on another machine: `skills/recording-to-game/setup.md`.

## Use

Open this folder with your coding agent and ask it to rebuild a recording as a game. The skills tell it how:

| Skill | What it covers |
|---|---|
| `recording-to-game` | From a recording to a game: the reconstruction, the builder rounds, reading logs, figures |
| `video-to-game-understanding` | Studying the footage and writing down what the game is (its rules, objects, places) |
| `tripo3d` | Generating characters, weapons and props as 3D models with Tripo (needs a Tripo key) |

## Status

Version 0.1, first import. Checked on Windows on 2026-11-30: the tests pass (310, one failure that upstream has
too), the judge's replay of a reconstructed place scores as it does upstream, and the footage analysis tools answer
over MCP. Not yet checked here: a reconstruction from scratch, and a builder round.

The skills are still upstream's text: `recording-to-game` describes a pipeline (Video Agent, Agent Build, a web
server, `scripts/video2game.py`) that is not part of this repository. Its "directly" and "by hand" paths are the
ones that work here.

## Where the code comes from

The workflow is developed in gamedev-bench-builder, the benchmark's repository. `tools/sync_from_bench.py` takes
the part a coding agent needs from a commit there: it follows every import from the entry points, stops at the
benchmark's engine (the build pipeline, the web interface, evaluation), and writes the few engine functions the
kept code calls into slim modules of the same name. `upstream.json` records the commit and every file. Change those
files upstream and sync again; README, setup, `tools/`, `vendor/`, `tests/conftest.py` and, after the first import,
`skills/` belong to this repository.

```sh
uv run python tools/sync_from_bench.py ../gamedev-bench-builder --ref main --check
```

`third_party/gamegym` is the replay and recording backend; `vendor/three` is three.js 0.185.1 (MIT).
