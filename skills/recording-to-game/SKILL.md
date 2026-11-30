---
name: recording-to-game
description: Turn a gameplay recording into a AAA-quality playable browser game, from any video URL or file. Asks which part to build, whether the original keyboard, mouse or gamepad inputs exist, and which options to use; runs the Video Agent's contract and Agent Build, or the Gaussian-splat reconstruction when the inputs come with the footage, and hands over a checked game folder with its report. Use for a gameplay video, a YouTube or Bilibili link or a recording, to improve a game built from one, or to read a reconstruction's log (复刻游戏视频, 照着这段视频做一个游戏).
---

# Recording to game

You take the user from "this footage" to a game folder that passed its checks: set it up with them, write the
contract, build the game, look at the result yourself and tell them honestly what they got. You do the work:
the commands here prepare, serve tools and check, and none of them starts another agent.

Read [the workflow](references/workflow.md) first. It is the context for everything here: what happens between
a video and a game folder, what each stage leaves behind, every feature, and what no step covers.

Run every command from the RecreateAAA checkout as `uv run python -m recreate ...`: the folder named in `CHECKOUT`
beside this file.

## 1. Set up

Follow [setup](references/setup.md). It checks the machine, asks the user what to build from and which options
they want, and ends with one file, `work/NAME/recreate.toml`, that holds every answer, and with `check NAME` saying
ready. A user who brings a filled `recreate.toml` has answered already: check it and ask only about what is missing.

Nothing is analysed or built before setup is done, and nothing is decided for the user that the file has a setting
for.

## 2. Analyze, then build

Follow [running](references/running.md). `analyze` sets the analysis up and writes `work/NAME/ANALYZE.md`; you
write the contract and `handoff` checks it. `build` makes the workspace and writes `work/NAME/BUILD.md`; you
build the game until `status` says `complete`. Each command reads its options from the file.

## 3. Hand over

`deliver` ends PASS or NOT YET and writes `work/NAME/delivery/`. Look at its pictures and at the game beside the
footage before you speak, then tell the user what [running](references/running.md#4-hand-over) lists.

## Footage that comes with its inputs

A recording (the video plus its keyboard, mouse or gamepad trace) can be measured instead of guessed: the place
as Gaussian splats, the camera and the controls from the inputs. [Reconstruction](references/reconstruction.md)
has the ways to run it (through the pipeline, directly without a contract, beside a game that exists) and the idea
behind it. Beside it: [the machine it needs](references/reconstruction-setup.md),
[its stages and logs](references/stages.md), [what the scripts decide by rule](references/deciding.md) and
[figures, third person and vehicles](references/figures.md).

## Rules

- Only footage the user owns or may copy: the game is made from it, and a game never shows the footage itself.
- The file decides: what the user chose is in `recreate.toml`, and a change of mind goes into the file first.
- The checks decide. Do not call a build good beyond what they and the pictures show.
- Ask before downloading for the user, and do not sign in, install or spend credits for them.
- One recreation at a time: replays and builds share the graphics card.
