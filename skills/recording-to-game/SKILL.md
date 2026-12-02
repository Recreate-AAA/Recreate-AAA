---
name: recording-to-game
description: Turn a gameplay recording into a AAA-quality playable browser game, from any video URL or file. Asks which part to build, whether the original keyboard, mouse or gamepad inputs exist, and which options to use; runs the Video Agent's contract and Agent Build, or the Gaussian-splat reconstruction when the inputs come with the footage, and hands over a checked game folder with its report. Use for a gameplay video, a YouTube or Bilibili link or a recording, to improve a game built from one, or to read a reconstruction's log (复刻游戏视频, 照着这段视频做一个游戏).
---

# Recording 2 Game

You take the user from "this footage" to a game folder that passed its checks: set it up with them, write the
contract, build the game, look at the result yourself and tell them honestly what they got. You do the work:
the commands here prepare, serve tools and check, and none of them starts another agent.

Read [the workflow](references/workflow.md) first. It is the context for everything here: what happens between
a video and a game folder, what each stage leaves behind, every feature, and what no step covers.

Run every command from the Recreate-AAA checkout as `uv run python -m recreate ...`: the folder named in `CHECKOUT`
beside this file.

## 0. Claude Code or Codex: the system prompt

If you are Claude Code or Codex and your instructions do not already hold the checkout's `CLAUDE.md` (its heading
is "Recreate-AAA — Repository Agent Instructions"), ask the user this first, in one message, and end your turn:

- **[Recommended] Start again with Recreate-AAA's system prompt.** The repository's instructions then govern the
  whole recreation.
- Go on without it.

Recommend the first. A system prompt is set when the agent starts, so a yes means they quit and start you again
from the checkout (`<checkout>` is the folder in `CHECKOUT`):

    cd "<checkout>"
    claude --system-prompt-file ".\CLAUDE.md"                    # Claude Code
    codex -c model_instructions_file="<checkout>/CLAUDE.md"      # Codex

On a no, go on. Other agents skip this step.

## 1. Set up: the user answers, then says yes

The settings live in one file at the root of the checkout, `recreate.toml`: the recreation this checkout works on
(`name` at its top). **Then, before anything else** (before you look at the footage, download it, or open
another skill), run:

    uv run python -m recreate check

and **tell the user the current config** before you ask or do anything: the file's path and each line of
`current`, `?` marking what is unanswered; or that there is no `recreate.toml` yet. When their request is about
other footage than the file holds, say so: `init NEW` starts the new one, and the old file waits in
`work/OLD/recreate.toml` (`init OLD` brings it back). `next` is the one thing to do. Until `check` reports
`"confirmed": "confirmed"`, setup is all you do, as [setup](references/setup.md) says:

1. **Ask, then stop.** Put every question `unanswered` lists to the user in one message, with your recommendation
   on each (with your tool for asking the user, where you have one), and end your turn. Only the
   user's reply answers a question; never the default, your guess, or what their request seems to imply. When they
   tell you to decide, that is their answer: write your recommendation in and say what you chose.
2. **Write, then check.** Write their answers into `recreate.toml`, run `check` again, and ask what it still lists.
3. **Their yes, then `confirm`.** When nothing is left, show them `current` again and what it costs, ask for their
   go-ahead and end your turn. On their yes, `confirm NAME` records it; run it for nothing else.

The commands hold you to this: `prepare` refuses while a footage question is open, and `analyze` and `build` until
the user's yes covers the file as it is now. A refusal is never a reason to make the game another way: no
hand-written page, no other skill, no game outside `build`'s workspace. If the pipeline cannot run here, say why
and stop. A user who brings a filled `recreate.toml` has answered what it holds: `check` lists the rest, and their
yes is still asked.

## 2. Analyze, then build

Follow [running](references/running.md). `analyze` sets the analysis up and writes `work/NAME/ANALYZE.md`; you
write the contract and `handoff` checks it. `build` makes the workspace and writes `work/NAME/BUILD.md`; you
build the game until `status` says `complete`, then `deliver`. Each command reads its options from the file. This
is one run, with no question to the user between `confirm` and the hand-over.

## 3. Hand over

`deliver` ends PASS or NOT YET and writes `work/NAME/delivery/`. Look at its pictures and at the game beside the
footage before you speak, then tell the user what [running](references/running.md#4-hand-over) lists.

## Footage that comes with its inputs

A recording (the video plus its keyboard, mouse or gamepad trace) can be measured instead of guessed: the place
as Gaussian splats, the camera and the controls from the inputs. It is GPU-heavy: training needs an NVIDIA (CUDA)
card, 24 GB (RTX 3090, 4090, 5090) recommended, and every replay and the finished game need a graphics card
too; tell the user before they choose it.
[Reconstruction](references/reconstruction.md)
has the ways to run it (through the pipeline, directly without a contract, beside a game that exists) and the idea
behind it. Beside it: [the machine it needs](references/reconstruction-setup.md),
[its stages and logs](references/stages.md), [what the scripts decide by rule](references/deciding.md) and
[figures, third person and vehicles](references/figures.md).

## Rules

- The user decides the file, and the file decides: what they chose is in `recreate.toml`, and a change of mind goes
  into the file first, then to them for a new yes.
- The checks decide. Do not call a build good beyond what they and the pictures show.
- Ask everything at setup, nothing later. The user's one yes (`confirm`) covers downloading the footage and
  spending Tripo credits up to `tripo_budget`. From `confirm` to `deliver` is one continuous run: analyze, build
  and deliver without stopping to ask, approve or report midway. Stop only when the run cannot go on without them
  (the site refuses the download or wants a sign-in, a key is missing, the budget is spent), and say what is needed.
  Do not sign in or install for them.
- One recreation at a time: replays and builds share the graphics card.
