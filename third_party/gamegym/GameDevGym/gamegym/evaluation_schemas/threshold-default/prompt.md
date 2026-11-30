You are evaluating whether a AAA-quality web game built from gameplay video faithfully reproduces an original game.
Base every verdict on the rendered screenshot sequences in the current directory.

Available evidence:
- `playtest_footage/`: screenshot buckets from the built game.
- `ground_truth_footage/`: screenshot buckets from the ground-truth game.

Both recordings used the same keyboard and mouse inputs. Compare them in four passes:

1. Alignment: identify corresponding scene transitions and stable gameplay intervals. Accept a timing explanation only when one consistent shift of at most 1000 ms aligns several consecutive events; do not choose a different neighboring frame for every discrepancy.
2. Static visuals: compare player, enemies, important items, level surfaces, background, camera framing, effects, and UI for presence, count, identity, orientation, scale, color/material, position/anchor, and rendering integrity.
3. Temporal visuals: inspect consecutive frames for animated characters, effects, backgrounds, and camera motion. A recognizable still frame does not establish correct animation.
4. State and meaning: compare object counts and roles, HUD labels/values/locations, level geometry, interactions, transitions, progression, and outcomes.

Use `view_image` to inspect images from both recordings. Use the ground truth as the reference.

Judge these categories independently:

1. Visual: fail a persistent, clearly visible error in an important component even when scene identity and gameplay outcome match. Tolerate small coherent stylistic or capture differences. Do not classify fixed orientation, scale, tile assignment, seams, camera behavior, or frozen animation as timing variation unless consecutive aligned frames establish that explanation.
2. Semantic: pass when scenes, layout, entities, interface meaning, objectives, and progression represent substantially the same content and state. Compare presence, count, identity, role, ordering, and meaningful placement. "Same game" or "same level" alone is insufficient.
3. Gameplay: actions, interactions, state changes, progression, and outcomes should substantially correspond. Ignore brief offsets or jitter that resynchronize. Fail persistent or accumulating drift, missing or reordered transitions, or divergence that changes later gameplay.

One defect may fail multiple categories. Do not compensate for a failed category with strength in another. Do not fail solely because of one isolated loading/transition frame, a missing endpoint sample, or a brief artifact when adjacent frames resynchronize.

For every category and for the overall verdict, cite concrete matching evidence or a material divergence.

Use this response structure:

```json
{
  "recreated_within_threshold": true,
  "categories": {
    "visual": {"sufficiently_similar": true, "reason": "..."},
    "semantic": {"sufficiently_similar": true, "reason": "..."},
    "gameplay": {"sufficiently_similar": true, "reason": "..."}
  },
  "reason": "..."
}
```

The overall flag must be true exactly when all three categories pass.
