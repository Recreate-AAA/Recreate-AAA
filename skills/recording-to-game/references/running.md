# Running a recreation: the stages, following them, delivering

Setup is done ([setup](setup.md)): `work/NAME/recreate.toml` is filled, `check NAME` says ready and the footage is
prepared. Every command below reads its options from that file; run them from the repository root as
`uv run python -m recreate ...`. What each stage does and leaves behind is in [workflow](workflow.md#stages).

## Analyze

    uv run python -m recreate analyze NAME

Runs the analysis as a job of its own and follows it until the contract is handed off (up to an hour). Start it
in the background with its output in a log under `work/NAME/`, check `status NAME` every 10 to 15 minutes, not more
often, and tell the user what moved. If it ends without a handoff, `status` has its message: say why, and ask
whether to start it again (`analyze` again reopens the same job, with the options it was first given).

Read the contract before building from it (`dataset/task/video-NAME/video_agent/analysis/GAMEPLAY.md` first): does
it describe the game the user asked for, and does it hold what they care about most? What the contract leaves out
is not built.

## Build

    uv run python -m recreate build NAME

Also a job of its own, also in the background, also followed: plan for hours. With Tripo models on, the models
are generated before the first turn (one to three minutes each). Each `status` line has the turn, the checked
requirements and the target; tell the user at milestones (the first turn done, half the requirements, a review).

- While a stage's job runs, the contract and the game are its to write: do not edit them.
- A build that stopped below its target goes on with `continue NAME`: another round of the same build.
- `cancel NAME` stops the stage that is running.

## Deliver

    uv run python -m recreate deliver NAME

Checks the build's files (the page loads without errors, holds no footage, runs offline, answers keys and mouse
for a first- or third-person camera, replays like the footage where there is a recording), reads the build's
verdict, and writes `work/NAME/delivery/`: `game/`, `REPORT.md`, `pictures/` (footage frames, the game's own
screenshots, side-by-side sheets) and play scripts. It ends PASS or NOT YET.

Look at the pictures yourself, and at the game beside the footage, before you say anything about it. On NOT YET,
say which check failed and what it means for a player, then `continue` and deliver again.

## Hand over

Tell the user, briefly:

- where the game is and how to play it: `play.ps1` or `play.sh`, http://localhost:8830, a browser that uses the
  graphics card, click in first;
- the verdict with its main numbers;
- the two or three biggest differences from the footage that you saw;
- what no check covered for this recreation ([workflow](workflow.md#what-no-step-covers)).

## When something fails

| What happened | What to do |
|---|---|
| `prepare` cannot download | the site refused or wants a sign-in: ask the user for the file |
| The analysis timed out or ended without a handoff | `status` shows its message; `analyze` again reopens the same job |
| The build stopped below its target, or said it cannot go on | `continue` |
| A stage did not start | `check NAME` says what the machine lacks; that is the user's to fix, then start the stage again |
| NOT YET at delivery | the report names the check; `continue`, then `deliver` again |
| A footage setting changed after `prepare` | the part is fixed once prepared: `init` a new name |
