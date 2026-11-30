Reference for the recording-to-game skill: what the pipeline does with no options, what each option changes, timing,
and what to do when a step fails.

## The pipeline with no options

`recreate` calls the same functions the benchmark's web interface calls, so a build started here is one the
benchmark would make:

| Step | What runs | Default |
|---|---|---|
| prepare | `create_video_project`, `materialize_video_clip`, `prepare_video_project` (frames every 0.5 s at 640x360) | the clip you chose |
| analyze | the Video Agent: Codex with its goals feature, the `video-to-game-understanding` skill and the footage tools; writes GAMEPLAY.md, MECHANICS.md, ENTITIES.md, WORLD.md, PRESENTATION.md, EVIDENCE.md and game_design.json | one hour; no Wiki, no audit, no asset list |
| build | Agent Build through acpx: the builder gets the clip, the frames and the contract, works in goal mode, reports its checked requirements with the builder-progress tool, and the build ends when they reach the target | Codex; target 100%; a turn ends after 30 minutes without activity |
| deliver | RecreateAAA's own checks of the result | |

Three workflow features are always on because they cost nothing extra and only help: `replay_tools` (the builder
can replay its game against the footage), `align_videos` (those replays start as evaluation's do) and
`search_gpu` (replays are drawn on the graphics card when there is one). They act only where the task has a
recording to replay. A video from the web has no input trace; when the Video Agent marks it cinematic (a trailer,
edited footage), `build` first gives it an empty-input recording and trailer-mode instructions, as the
benchmark's recipe runner does, so the builder's replays compare with the footage.

## Options

| Option | Flags | Notes |
|---|---|---|
| Wiki research | `analyze --wiki [--game-name]` | the Video Agent reads the game's wiki and adopts documented rules into the contract (with rule probes) |
| Tripo models | `analyze --tripo`, `build --tripo` | the Video Agent writes the asset list; the build pre-generates the models before its first turn and gives the builder Tripo tools. Budget: `GBB_TRIPO_BUDGET_CREDITS` |
| Render kit | on; `build --no-render-kit` leaves it out | PBR library, post-processing, `look.json` and look fitting in `lib/render-kit/`; the fitting replays against a recording, so it needs one. The benchmark's default leaves the kit off |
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
