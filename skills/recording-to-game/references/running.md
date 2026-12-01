# Running a recreation: the contract, the build, the delivery

Setup is done ([setup](setup.md)): the user answered every question in `recreate.toml` at the repository root and
said yes to it (`check` reports `"confirmed": "confirmed"`), and the footage is prepared. You do the two parts of the work yourself, each from a file its command writes. The commands read their
options from `recreate.toml`; run them from the repository root as `uv run python -m recreate ...`. What each
stage is for and what it leaves behind is in [workflow](workflow.md#stages).

## 1. Write the contract

    uv run python -m recreate analyze NAME

It sets the analysis up (the Wiki research and the asset list when chosen, the skill as this recreation gets it)
and writes `work/NAME/ANALYZE.md`. Read that file and do what it says: it points to the Video Agent's skill, and
its tools are commands.

    uv run python -m recreate tool NAME                          # every tool, with its arguments
    uv run python -m recreate tool NAME sample_frames '{...}'    # one call; images come back as paths to open
    uv run python -m recreate status NAME                        # what the contract still owes

When nothing is pending:

    uv run python -m recreate handoff NAME

It runs the pipeline's completion check and marks the contract ready. With strict completion (`review` in the
file) it audits the contract first: run it in the background and answer its `REVIEWER` lines as you answer a
review's (step 2); the requirements your subagents find the footage cannot show are left out of what the build's
reviewers must confirm. Before going on, read your contract as the
user would: does `GAMEPLAY.md` describe the game they asked for, and does it hold what they care about most? What
the contract leaves out is not built, so a boss's moves, a rule, a place that matters to them must be in it.

## 2. Build the game

    uv run python -m recreate build NAME

It makes the run exactly as the pipeline makes it for a builder of its own: the workspace with the contract, the
footage's frames and the toolchain, the Tripo models (one to three minutes each) and the reconstruction when
chosen, the render kit, the tool servers. Then it writes `work/NAME/BUILD.md`: where the workspace is, and the
pipeline's build instructions with how to read them here. Read it and build.

    uv run python -m recreate tool NAME                          # the build's tools now: progress, footage, replays, Tripo
    uv run python -m recreate tool NAME update_progress '{...}'  # record what you checked; the only writer of the record
    uv run python -m recreate status NAME                        # passed / total, the target, the runtime checks

With strict completion (`review` in the file) your record does not decide when the build is complete:

    uv run python -m recreate review NAME                        # in the background, once your record reaches the target

It replays the build beside the footage and prints a `REVIEWER` line for each reviewer's brief (a scene critic and
three graders). Give each brief file to a fresh subagent of yours, the file alone, save its whole reply where the
line says, then create the `.done` file. The findings land in the workspace's `verification/latest-review.md`: fix
them and review again. `status` says `complete` only when the newest review confirmed the build as it stands.
`review NAME --scene-only` asks the scene critic alone, whenever you want its report.

- This is hours of work. Tell the user at milestones: the game first runs, half the requirements, the target.
- Look at your game beside the footage often: the footage's frames are in the workspace, and with a recording to
  replay, `replay_compare` sets the two side by side and scores them.
- If your session ends before the build does, the workspace and the record stay. A later session reads `BUILD.md`
  and `get_progress` and goes on.
- `build` again starts a new workspace from the starter page; it does not continue the one you have.

## 3. Deliver

    uv run python -m recreate deliver NAME

Checks the build's files (the page loads without errors, holds no footage, runs offline, answers keys and mouse
for a first- or third-person camera, replays like the footage), reads the build's
record against its target, and writes `work/NAME/delivery/`: `game/`, `REPORT.md`, `pictures/` (footage frames,
the game's own screenshots, side-by-side sheets) and play scripts. It ends PASS or NOT YET.

Look at the pictures yourself, and at the game beside the footage, before you say anything about it. On NOT YET,
say which check failed and what it means for a player, fix it in the workspace, and deliver again.

## 4. Hand over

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
| `handoff` lists pending items | each line says what the contract still owes: write it, then hand off again |
| A command says setup is not done | back to [setup](setup.md): ask the user what it lists, or get their yes to the changed file; never fill it in for them |
| `build` says the contract is not handed off | `handoff NAME` first |
| A command cannot start | `check NAME` says what the machine lacks; that is the user's to install |
| A tool is not in the list | it is not part of this build: replays, probes and look fitting need `replay_tools` (on by default); Tripo's tools need that option |
| NOT YET at delivery | the report names the check: fix it in the workspace, then `deliver` again |
| A footage setting changed after `prepare` | the part is fixed once prepared: `init` a new name |
