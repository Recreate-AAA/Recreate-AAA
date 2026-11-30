Reference for the recording-to-game skill: people and other figures in the recording, a camera that follows one (third person), vehicles and cuts.

## Figures, and a camera that follows one

Two options of `scripts.splat_build` (and `scripts.direct_build`), both off unless asked for; without them a build
is what it was.

- `--view third`: the camera follows the player's figure. The inputs then move the figure, and the camera sits on
  an arm round it (`orbit_m` behind a pivot `pivot_m` over its feet, `shoulder_m` to the right), measured with the
  rest of the controller. `--eye-height` is then the camera's height over the ground when it looks level. Where
  the look inputs do not explain the turning (a view locked onto an enemy, or turned by a mouse), the heading is
  taken from the pictures and kept in `heading.json`, and the page's camera faces as it says.
- `--opponent T,X,Y` (as often as needed): points at what the player is up against, for what neither a detector
  nor geometry finds (a beast, a machine): the thing at X, Y of the picture (0 to 1, from the top left) at T
  seconds is followed from that point, kept, and taken for an opponent.
- `--characters [N]`: the people among what moves get bodies, N of them at most (6 unless said). `people.py` finds people in the frames (a detector) and
  the things that move are followed from their bodies first; with `--view third` the person who is there most of
  the time at one place on the screen is the player's figure. `actors.py` runs a pose model on every picture of
  each thing: a thing is a figure if a body is seen in most of them (a knight 0.59, lanterns and a gate 0.07 to
  0.25; the line is 0.4), anything else stays a flat picture. A figure's motion is kept as directions, where each
  limb points frame by frame, and `scripts.model` has Tripo make a rigged model from its best picture (redrawn in
  a T-pose first, still holding what it holds; two minutes and about 60 credits, 90 for the player, who also gets
  clips to stand, walk and run). `actors.js` turns the model's own bones to those directions: a figure that is not the player does what it
  did, when it did it. The player's figure stands where the controller has the player and is moved by its own
  recorded motion, with nothing bound to a key as a fixed move: beside every frame is kept the situation the keys
  were in (how long ago each key the controller has no use for went down, whether it is held, how the figure was
  going), and the page goes on from the frame whose situation is most like the present one. The recording's keys
  give the recording's motion, however long a move was, carried as far as the recording's camera was carried; the
  model's clips stand in only for going about in a way the recording never went. Where the view stayed turned toward one figure, the camera is kept on that
  figure as it stands now (`lock` in `actors.json`). A place can be full of figures: all the people found are
  followed (up to 24, beside the 12 other things), and who the player is up against is read from what each did,
  not assumed: how much of the time it faced the player, how near it came, how much the view was on it, how much
  of its time it spent in moves (`evidence` and `role` in `actors.json`). Bodies go to the player's figure, then
  the opponents, then whoever had most to do with the player; the rest stay flat pictures. An opponent need not be
  a figure: a thing that stayed flat pictures is one where the view is locked onto it, where it was pointed at, or
  where it is there half the time, near, and a quarter of the picture tall. And an opponent is not a replay: while
  the player is about where the recording had them it does what it did when it did it; once the player is
  elsewhere, or the recording has run out, it goes on from the recorded moment at which the player was as far
  from it as now, comes at the player or backs off as fast as it did then, toward wherever the player now is. A
  figure in the air is lifted off the floor (`lift`), and `gbb-hit` on the window says when a hand, or what it
  holds, reaches the other's body at the speed of a blow (`actors.blow`, 6 m/s): damage and health are a builder's
  to make of it.

| Line | Healthy | When it is not |
|---|---|---|
| `third person: the look inputs leave N% of the turning the pictures show unexplained` | appears only for a locked view | on a free camera: the look keys or stick are not the ones the controller thinks |
| `N sightings of people on M frames looked at` | about one a frame per person | 0 with people in view: they are small (under 8% of the height), or not human in shape |
| `thing K: ... -> the player, left out of the second training` | once, with `--view third` | never: the figure was not found as a person, or left the middle of the screen; no player's figure, the camera still works |
| `thing K: on N pictures, a body seen at X -> a figure H m tall (depth unit U)` | X over 0.5, H a body's height | X near 0.4: small or half hidden, the motion will be rough; H far off: the thing's depth is wrong |
| `the player is thing K; its motion is kept with the keys' situation frame by frame (N keys beside the controller's: ...)` | the keys that attack, roll, jump | a key missing: it is in the controller's own list (a move on the sprint or jump key) |
| `thing K: an opponent \| a bystander (a figure \| not a figure; faces the player X% of the time, its limbs busy Z%, comes within N m, the view is on it Y%, ...)` | an opponent faces the player and is looked at most of the time | a bystander that is plainly the enemy: it fought from far off, or it is not a figure and small in the picture: point at it with `--opponent` |
| `thing K: a body for it (..., S MB, clips ...)` | S under 2 | `no body made`: Tripo refused or the model could not be rigged; the flat pictures stay |

Needs: `rtmlib` and `onnxruntime` in the CV runtime on this machine (`uv pip install --python runs/cv-runtime/bin/python
rtmlib onnxruntime`; the two models download on first use) and a Tripo key for the bodies. Without the first no
person is looked for and no figure is read; without the second the figures have motion and no body. Either way
the build goes on with flat pictures.

What it is and is not: the motion is the recording's (a pose model's reading of it, rough where a limb is small or
hidden, and it reads people only), the body is a guess from one picture, right from where it was filmed. A figure
that is not the player replays; it is not yet an opponent: its `moves` (the stretches where its body changes
fast, with how far the player stood) are what a builder makes one from. `scripts.model` is also a builder's tool
for anything else that has to be a body (a weapon, a prop, a vehicle). Written 2026-11-15. One third-person
recording with known answers (`runs/ab/knight-duel`, 13 seconds: a knight the keys move, a larger one that comes at
it) builds end to end: lens, speeds and the camera's arm within 2% of the truth, both figures found and given
bodies, the larger read as the opponent, the player's figure in step with its recorded motion to the frame when
the recording's keys are replayed, scene 0.87. Checked in the page only, on that build with its data changed by
hand (`runs/keep-1115/crowdlock.py`): with a lock set, the view stays on the line to the locked opponent while the
player strafes and walks (0.0 degrees off); a second opponent acts on its own, and two on their own keep a body's
width apart. Not checked on footage: finding a lock in a recording, a mouse, a move that carries the player,
telling several opponents apart in a crowd, an opponent that is not a figure.

## Written, and not yet through a build

- A vehicle (`--view vehicle`): the camera step measures pedals, wheel, the camera's arm and how it follows from the
  adjusted cameras, and `probe` and `controller.js` drive by the same model. Measured once, on a 19.5 s driving
  recording made for it (numbers within 0.01% to 6.4% of the truth, braking the worst); that recording was lost in a
  restart. The vehicle's body is not made: it keeps its place on the screen and is left out like a HUD, so it is the
  builder's to model (`scripts.model`). The earlier pipeline's `reconstruction` feature does not use it yet.
- A recording that cuts (`--cuts`): hard cuts are found (to the frame on a recording spliced from two; none on
  seven without), every take goes through the camera step by itself and is a scene of its own, set apart along +x;
  the page and the probe jump at the cuts. What is put together from the takes has not been compared with a truth,
  and laying takes of the same place together does not work yet.
