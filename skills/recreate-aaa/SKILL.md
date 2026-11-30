---
name: recreate-aaa
description: Recreate a gameplay video as a playable browser game, start to finish. Ask the user which video and which part, let them choose the optional features, run the build pipeline (the Video Agent's analysis, then Agent Build), follow it, and hand over a checked game folder with its report. Use when someone wants to recreate, remake, rebuild or clone a game from a gameplay video, a YouTube or Bilibili link or a video file (复刻游戏视频, 照着这段视频做一个游戏).
---

# Recreate a gameplay video

You lead the user from "this video" to a game folder that passed its checks. The work is done by the build
pipeline in this repository, the same code the benchmark runs: a **Video Agent** studies the footage and writes the
contract (what the game is: rules, objects, places, measurements), then **Agent Build** builds the game from it
in goal mode until the builder's checked requirements reach the target. Both are separate agent sessions started
by the commands below; you do not build or write the contract yourself. Your part is to talk with the user,
choose with them, start and follow the pipeline, check the result and tell them honestly what they got.

Run every command from the repository root as `uv run python -m recreate ...`. More on the features, timing and
failures: [details](references/details.md).

## 0. Check the machine

`uv run python -m recreate doctor` says what is ready. Tell the user in a sentence or two what that means. If
`analyze` or `build` is false, stop and say what to fix; sign-ins and installs are the user's. The pipeline's
agents use their own Codex home (`runs/codex-home`, a copy of the local sign-in and nothing else), so no other
skill or setting of the user's reaches them.

## 1. Ask what to recreate

One message (use your question tool where you have one):

- **The footage**: a link (YouTube, Bilibili, a direct video URL) or a video file. Only footage they own or may
  use: the game is built from it.
- **Which part**: start and end in seconds. 20 seconds to 3 minutes of continuous play builds best.
- **A short name** (letters, digits, dashes), and in a sentence what they want from it ("the chase as a playable
  level", "the boss fight"): that sentence goes to the Video Agent as the gameplay brief.

Then `uv run python -m recreate prepare SOURCE --name NAME --start S --end E --brief "..."`. It downloads the
clip, makes the reference frames and the Video Agent's package, and says the title it found.

## 2. Choose the features

You may glance at the footage first (`uv run python -m recreate look NAME sample_frames '{"video": "video-0001",
"start_seconds": 0, "end_seconds": END, "count": 6, "height": 360}'`, then open the images) to know the game's
name and its camera. Then ask, with your recommendation:

**Always on** (they cost nothing extra; say so, do not ask): the Video Agent's contract, Agent Build in goal mode
to a 100% target, and, wherever there is a recording to replay against (a trailer gets an empty-input one), replays
of the build against the footage, aligned the way evaluation aligns them, drawn on the graphics card.

| Option | What it adds | What it costs |
|---|---|---|
| Wiki research (`analyze --wiki --game-name "..."`) | the game's documented rules, numbers and maps in the contract | network access; longer analysis |
| Tripo models (`analyze --tripo` and `build --tripo`) | characters, weapons, vehicles and props as textured 3D models, pre-generated from the contract's asset list, and Tripo tools for the builder | Tripo credits (tens per model); needs a Tripo key |
| Render kit (`build --render-kit`) | a physically based renderer, material library and look fitting for the builder | longer instructions for the builder |
| Gaussian-splat reconstruction (`build --reconstruct first` or `third`) | the place reconstructed from the footage as splats, under the game | a recording with its input trace, the CV runtime, a splat trainer and a graphics card; half an hour before the first turn. Not for a video from the web |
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

    uv run python -m recreate build NAME [--tripo] [--render-kit] [...]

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

## Rules

- You run and follow the pipeline; you do not edit the game or the contract yourself.
- The checks decide. Do not call a build good beyond what they and the pictures show.
- Ask before downloading for the user, and do not sign in, install or spend credits for them.
- One recreation at a time: replays and builds share the graphics card.
