Reference for the recording-to-game skill: what each option changes, timing, and what to do when a step fails.

## Options

| Option | Flags | Notes |
|---|---|---|
| Wiki research | `analyze --wiki [--game-name]` | the Video Agent reads the game's wiki and adopts documented rules into the contract (with rule probes) |
| Tripo models | `analyze --tripo`, `build --tripo` | the Video Agent writes the asset list; the build pre-generates the models before its first turn and gives the builder Tripo tools. Budget: `GBB_TRIPO_BUDGET_CREDITS` |
| Reconstruction | `build --reconstruct first|third` | Gaussian splats of the place from a recording with inputs; [With the original inputs](SKILL.md#with-the-original-inputs) and `stages.md` have the stages |
| Strict completion | `build --review` | reviewers replay the build and judge each requirement; their verdict replaces the builder's |
| Contract audit | `analyze --audit` | camera reachability and reviewers before the handoff |
| No network | `build --no-network` | Codex sandbox without network |

## Timing

Analysis: up to the hour it is given. Build: a turn of the builder is minutes to an hour, and goal mode goes on
turn after turn until the target; plan for hours. With Tripo, models take one to three minutes each before the
first turn.

## When something fails

- `prepare` cannot download: the site refused or wants a sign-in. Ask for the file.
- The Video Agent timed out or ended without a handoff: `status` shows its message. `analyze` again reopens the
  same job (its options stay as first chosen).
- The build stopped below its target (`failed`, `needs_review`, or the builder said it cannot go on): `continue`.
- The agent did not start: it is not signed in (`codex login` / `claude auth login`, by the user), then `continue`.
- NOT YET at delivery: the report names the check; `continue`, then deliver again.

## Going deeper

- `skills/video-to-game-understanding`: what the Video Agent follows.
- `skills/tripo3d`, `skills/builder-progress`: what the builder is given with those features.
- `setup.md`, `stages.md`, `deciding.md`, `figures.md` (beside this file): the reconstruction, its stages and logs.
