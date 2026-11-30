Reference for the recording-to-game skill: what each stage of the reconstruction prints when it is healthy, what went wrong before and what fixed it, and how to run and validate it.

## Stages and what a healthy log looks like

`scripts.splat_build SESSION --out BUILD` is round 0 on its own (no agent: the cameras take minutes to half an
hour of processors here, everything after them about 25 minutes with a graphics card, replays included). Its lines:

| line | healthy | when it is not |
|---|---|---|
| `fixed on the screen ...: N% of the picture` | a few percent for a HUD | 0% with a visible HUD: the camera hardly moved; over 60% is refused |
| `controller tuned to the matched points: they miss by A -> B px` | B of a few pixels | B above 10: the trace and the video are not in step; look for `frame_timestamps.jsonl` or an offset between them |
| `N cameras (K left out), ... reprojection error E px; adjustment moved the cameras ... (median D)` | E under 1, D under 0.05 m, K = 0 | large D: the controller lacks something (see `camera_residuals.json`); many left out: too little texture |
| `controller from the adjusted cameras: ... walk A -> B m/s (floor found at ...)` | repeats until B settles | `floor found` with under 2% of the points: no floor in view, the speed keeps its first estimate |
| `N of M images got a depth ...; S show sky` | misfit of a few percent | |
| `exposure is steady (frames within N% ...)` | under 15% | `exposure changes over the recording`: the frames were divided by each one's measured gain before training and `exposure.json` has the gains for the game to put back |
| `thing K: on N frames ..., seen through by other moments: X -> left out of the second training` | a walker 0.7, a still post near 0 | every thing `left in the place` and a figure smeared: its piece was not among the twelve largest that were followed |
| `thing K: the place without it lacks X of it -> moves` | 0.3 to 0.9 for what moves | `part of the place` (under 0.2): the scene shows it anyway and its picture is dropped |
| `... splats kept | reconstruction to game: ... cameras off the controller's path by mean D m` | D of centimetres | a scale far from 1 or D of decimetres: the controller's speed is wrong (check against a recording with known answers) |
| `N solid cells of 0.1 m around the path (K more where the camera itself went)` | walls, posts, furniture; K a few dozen (doors, things picked up, stray splats) | thousands of K: the cameras are not where the player was |
| `N things drawn on the screen: A there throughout, B part of the time` | a HUD's pieces, a counter, a banner | 0 with a HUD in the footage: the camera never turned while it was up (cameras.py finds the screen by what stays put when the camera turns); a prompt up for a moment is missed for the same reason |
| `N things happen in the recording that the page is held to: overlay-2, thing-1-gone, ...` | what comes up on the screen after the start, what is gone while still in view | none with such things in the footage: see the line about what is drawn on the screen |
| `the page is shown N frame(s) ahead to meet the judge's clock (scene by lag: ...)` | one lag clearly best | flat across lags: the recording hardly moves, the lag does not matter |

Files in a build: `index.html` (the scene), `splats.js` (the place as one three.js object), `controller.js`
(the measured controller, identical to `scripts/probe.py`), `controller.json`, `splats.bin`, `sky.jpg` (the sky
as a panorama, where the frames show one), `hud.png` (what stayed fixed on the screen), and
`camera_residuals.json` (where the footage's camera departs from the controller: jumps, head bob, walls),
`events.json` (what happens in the recording that a game has to make happen: the page reports each through
`window.__gameBeats`, and the judge's replay grades them on time, early, late or missing inside `control`),
`overlays.json` with `overlays/` and `overlays.js` (everything the recording drew on the screen, the HUD included, as
pictures cut to their own pixels, each with where it was and from when to when; drawn in the canvas by the clock),
`moving.json` with `moving/` and `moving.js` (what moved, cut out of every frame and stood back up where it was, played
by the game's clock), `walls.json` (a floor plan of what stands in a walker's way, from the splats; `controller.js`
keeps the player out of it), `exposure.json` (each frame's gain, where the exposure changed), `actors.json` with
`actors.js` and `assets/tripo/figure-K/` (the figures with bodies: their motion and their models), `heading.json`
(a camera's heading that the inputs do not explain),
and, in the engine, `sounds/` with `sounds.json`: the recording's own sounds cut out and sorted, each with when it
was heard, where the camera stood and the key it follows or repeats under (`uv run python -m scripts.sounds BUILD`).

Check a build against any recording of the same game, on footage it was not made from:

```bash
uv run python -m scripts.mirror BUILD            # the judge's replay: scene, control, audio, side-by-side sheets
uv run python scripts/splat/psnr.py RECORDING REPLAY.webm START END      # PSNR and SSIM at 640x360
```

Look at the sheets before the numbers, and at a screenshot before the sheets where the picture is dark: the
replay is a compressed video. Twice it was the replay that was wrong and not the build: at 1 Mbit/s dark parts
turned to grey blocks, and until 2026-11-15 the video was 9% darker than the page with its shadows crushed (full-range
screenshots encoded without converting the range; scene scores from before that day are not comparable with later
ones: the same build went from 0.815 to 0.931). When one part of the score (structure, edges, colour) is low over a
whole recording and the others are near 1, compare the brightness of the recording, a page screenshot and the replay
at the same moments before touching the build. PSNR punishes a one-pixel shift of fine stripes as hard as a missing
wall; the scene score works on thumbnails and cannot tell a photographic rebuild from a rough one; and PSNR
taken from a replay video stops near 27 dB however good the build is, because the replay is a compressed
video (the same build, screenshot against frame, measured 34.5 dB). Use replay numbers to rank builds, a
screenshot to say how close one is; and a screenshot is itself a pixel or so off the frame (the controller's
camera against the real one), which costs 5 dB that no eye sees: move it onto the frame before comparing sharpness.

## What goes wrong, and what fixed it

- **Blurry everywhere, cameras "adjusted" by exactly 0.000 m.** Bundle adjustment took no step: a few points
  triangulated near infinity owned the cost. Points are filtered first and the loss is robust.
- **Sharp on straights, smeared in turns.** The picture runs ahead of or behind the keys by a frame (2.7
  degrees at 80 degrees per second). The lead is fitted, never assumed, and adjustment does not recover from
  a wrong one.
- **Everything the wrong size, floor not at y = 0.** Walking speed cannot be seen in two frames. It comes from
  where the floor turns up under the adjusted cameras, given the eye height (`--eye-height`): the lowest
  height where points under the path gather. Only the first pass may rescale by much; a later pass that
  wants to has taken a table for the floor.
- **Right on a still frame, a frame late in every turn when replayed.** A page replayed by the judge runs a
  whole number of frames behind the recording (how the replay clock meets the page's loop). The build finds
  that number by replaying itself, as it does the colours.
- **Hazy picture edges after training on this machine.** Brush given frames with transparency loses
  sharpness, so it gets them only when the recording really has sky (a fifth of the frames or more).
- **Haze everywhere, and the game's brightness never matches for long.** The recording adapts its exposure; splats are
  one fixed scene and average it (6.7 dB lost at a third of a stop either way). Each frame's gain is measured from
  the triangulated points and divided out before training, which gets most of it back; the game puts it back from
  what is on screen.
- **Dark smoke where the sky should be.** A sky has nothing to match. A depth model marks it, the splats are
  trained to be empty there, and the sky is a panorama behind the scene.
- **HUD text floating in the world.** Screen-fixed pixels are masked out of matching and training; the HUD
  is rebuilt as HTML from `hud.png`.
- **Video and inputs out of step by more than a few frames** (a capture started late). The offset is searched
  over two seconds either way before anything else; the log line says how many frames the picture leads.
- **Cameras walk the wrong way, or drift sideways late in the recording.** A key the first measurement could
  not tell was assumed to follow W, A, S, D, or one key ended up with two parts (S as both back and right put
  the camera 0.78 m off after 36 s and cost 6 dB). Every key held for half a second is tried in every part
  against the matched points until nothing changes, and a key has one part. Read the `keys by the matched
  points` line: each key once.
- **The judged score rose and the picture got worse.** A colour fit on top of a reconstruction learns the
  colour shift of the judge's compressed video (27.1 to 26.6 dB against the real frames). It is off when a
  reconstruction is the base.
- **A round fixed one thing and broke another.** It falls as a whole; the reason goes to the next builder
  (`REPORT.md` has it), who can redo the good half.
- **A frame rate that is not the game's, without a table of frame times.** Each frame's own moment is fitted
  to its matched points. This passed on one recording at 24 frames a second and failed on another: when the
  log warns that matched points still miss by more than 8 px, do not trust the result.
- **Rates off by a constant factor (0.83).** The video's frames are not evenly spaced in game time (a harness
  filming 30 steps a second at 25 frames). `frame_timestamps.jsonl` gives each frame's step.
- **Soft where the camera came close to a wall.** Too few splats for the detail: the default is 1.5 million and
  30000 steps (2.4 to 2.8 dB over 700 thousand and 12000 on two scenes, same frame rate on the page).
- **Ghosts where something moved.** One still scene cannot hold it. Where the frame differs from the splats' own
  render and other moments look through that place, a piece of something that moves has been found; SAM 2.1 follows
  the whole thing through every frame, a second training leaves it out, and its pictures are stood back up where it
  was (`moving.json`; a walking figure: outline against truth 0.85, its region 22 to 30 dB). They are flat pictures
  on the game's clock: right from the recording's path only. A thing the second scene shows anyway is dropped.
- **A door shut for most of the recording shows open; a patrolling figure is missing.** Not solved: their pieces
  were smaller than the twelve that were followed (a change of light makes large ones). The score dips where the
  camera stands at the door.
- **The player ran into something and everything after is in the wrong place.** The controller walks through walls.
  Three things went wrong at once on a recording made for this: the walking speed came out 30% low (time held
  against a wall counted as walking), the reconstruction was laid over the controller's wrong path (7.5% too
  large, two metres off), and frames with too few points kept the path given. The speed now comes from the
  stretches walked freely, the reconstruction is placed by headings, step lengths and the first second when that fits
  a quarter of the cameras better than the whole path does (the log line says `by the start`), and
  `walls.json` stops the replayed player where the splats have a wall (round a fountain and along a wall: 0.4 to
  0.6 m from the true path against 0.7 to 1.3). Walls that are not drawn are not in it.
- **Two builds of one recording differ by 0.01.** The camera stage does not give the same answer twice. Compare
  two ways of doing a later step on one set of cameras (`--retrain`); training alone repeats to about 0.003.
- **Streaks when looking from where the recording never stood.** A splat is only known from the side it was
  filmed from. More training, depth supervision, fewer splats or penalties on needle shapes did not change
  this (all within 0.3 dB on a second walk). What helps is something solid behind: builders model those
  parts, and `uTrust = 1` lets a splat fade when viewed from outside the cone it was filmed in.

## Running it well

- The builder of each turn is you: `scripts.direct_build` starts no agent, it hands each turn over (a `YOUR TURN`
  line and a task file) and waits. One builder and one or two rounds is the default that paid for itself; more
  attempts bought nothing against run-to-run noise of 0.03.
- The steps after the cameras want a graphics card (training, and SAM 2.1 for what moves). With one elsewhere, set
  `GBB_SPLAT_REMOTE="scripts/splat/remote.sh"` with `GBB_GPU_SSH`, `GBB_GPU_DIR`, `GBB_GPU_PYTHON`, optionally
  `GBB_GPU_SBATCH` and `GBB_GPU_SETUP`, and `GBB_SPLAT_TRAINER` / `GBB_SPLAT_SEGMENT` as commands for that machine
  (see the script): the frames and their cameras go up over one connection, the same `scripts.splat_build` carries on
  there as one job on the machine's own disk, and the build comes back. The cameras stay here: they use two or
  three processors whatever the machine has, and a cluster's are slower. With a card on this machine set only
  `GBB_SPLAT_TRAINER` and `GBB_SPLAT_SEGMENT`. Without either Brush trains here and nothing that moves is found.
- `--from-nothing` skips the reconstruction and has builders model the place by hand: use it for the
  comparison, or when a recording's camera cannot be measured (no inputs, cutscenes, a camera that never
  translates).
- Validate changes to any stage on every recording whose true answers are known (`--only "as is"` of the stress
  test on each takes minutes), and on a path the build was not made from. A stage that looked right on one
  scene was wrong on the next more than once: a camera-stage change checked on three recordings broke the
  fourth, the only one with keys held just once.
- Before calling the camera stage sound on a new kind of recording, run the stress test: it alters a
  recording in ways whose answers are known (smaller, another shape and lens, 24 frames a second, mirrored so
  the keys swap, started late so video and inputs are out of step, heavily compressed, a HUD drawn on, drifting
  exposure, motion blur, grain, a dark capture at a low bit rate, a gamepad at full stick) and
  prints what the stage makes of each. It found eight assumptions that three recordings had hidden.

  ```bash
  uv run python -m scripts.splat.stress SESSION OUT --eye-height H
  ```

## What to expect (three recordings with known answers, 2026-11-14)

- Controller, fully automatic: turn and pitch rates within 0.3%, walking speed within 0.6%, lens within 0.2%.
- A gamepad recording of a fourth place with a controller unlike the others (dead zone 0.12, curve exponent 1.6,
  smoothed look, speed that turns with the camera): every number within 1% of the truth except the dead zone (0.111)
  and exponent (1.635); on a second walk that took no part, the camera the controller gives is a median 1.3 cm
  from the true one. The page, screenshot against frame, is 31 to 38 dB there.
- Reconstruction alone, about 20 minutes and no agent: a room walk scores scene 0.94 on the footage it was
  made from, 0.91 on the withheld stretch and 0.83 on a second walk through the room, level with the best
  hand-built version after an hour of a builder and two rounds (0.83) and well above it on the filmed path.
- With one builder round on a small game (HUD, pickups, a gate, jumping, sound): scene 0.92, control 0.94 on
  the footage, against 0.84 and 0.95 for a hand-built version; on a second recording it was still behind
  (0.68 against 0.72). What was not filmed is where the remaining difference is.
