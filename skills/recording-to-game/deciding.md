Reference for the recording-to-game skill: what the scripts read off a recording by rule, how to check each reading, and how to decide otherwise.

## Deciding case by case

The scripts measure, and where something has to be judged they make a first reading by rule and print what they
went by. The rules are defaults, not the workflow: recordings differ too much for one line to be right, and
whoever runs this (you) can look at the footage. Look, decide, and overrule; do not build on a reading you have not
checked, and do not add a rule to a script for a case that is one decision.

| What was read by rule | How to check it | How to decide otherwise |
|---|---|---|
| The view: first person unless told | a frame: is the player's own figure in the picture, is it a vehicle, is the camera fixed or cutting | `--view third`; a recording this cannot reconstruct (2D, fixed camera, cuts): `--from-nothing` |
| Which things that move were followed | `moving/` (each thing's pictures); a frame where something is missing | `--opponent T,X,Y` points at a thing nothing followed (needs the build made again) |
| Which things are figures (the line is 0.4) | the `thing K: ... a body seen at X` lines; the thing's pictures | `decisions.json`: `"figures": {"K": true or false}` |
| Which figure is the player's | the `the player is thing K` line | `"player": K` or `null` |
| Who the player is up against | the `an opponent \| a bystander (...)` lines with their evidence; the footage | `"roles": {"K": "opponent" or "other"}` |
| Which figures get a body, and how many (6) | cost against what the game needs; a crowd of extras does not need bodies | `"bodies": [K, ...]`, or `--characters N` |
| What is drawn on the screen | `overlays/` (each element's picture); a frame with a prompt or bar that is not among them | `"screen": {"add": [{"box", "at"}], "drop": [box]}` (`at`: one moment it is there; when it came and went is read from its pixels)` |
| What happens (events) | `events.json` against the footage | follows from the above |

After writing `decisions.json` into the build: `uv run python -m scripts.decide BUILD` does again everything that
follows from it (figures, their motion and roles, models, overlays, events) in a minute or two, without making the
place again. A builder in a later round has the same file and the same command, and is told to use them first.
What cannot be decided this way, because nothing was measured for it: a thing that was never followed, a camera
the solver got wrong (read the camera lines of the log first; nothing later can make up for them).

What is decided and what is not. A judgement (is this a figure, who is the opponent, is this drawn on the screen) is
yours case by case. A measurement is read from the pixels, also after you decide: point at a screen element with a
box and one moment, and when it came and went is read from its own pixels (typed by eye for a one-second prompt,
the times were 0.4 s off at both ends; read, they are to the frame). What a build is judged by is not a builder's to
change: the list of events the judge holds is written when the place is made and put back before every scoring;
`scripts.decide` in a builder's hands changes what its build does (`events.json`), not that list. If the list itself
is wrong (a false element became an event), that is for whoever runs the pipeline: make the place first
(`scripts.splat_build`), decide on it, run `scripts.decide PLACE --judge`, and start the builders from it
(`scripts.direct_build ... --place PLACE`, which also saves making it again). A builder may correct a measured number (`controller.json`,
the splats) when the footage shows it wrong; the round's log says `changed what was measured: ...`, and the replay,
the view from off the path and the delayed inputs judge the change like any other.
