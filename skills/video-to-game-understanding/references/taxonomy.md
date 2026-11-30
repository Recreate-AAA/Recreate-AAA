# Classifying existing requirements

Read the exact version, definitions, leaf IDs and levels in
[taxonomy.json](taxonomy.json). The agent and validator share this controlled
draft vocabulary. Labels organize requirements; they do not prove correctness,
coverage, difficulty or player experience.

## Current benchmark scope

The active v2 vocabulary covers turning single-player, short-session gameplay video into games playable on the web:
controls, space, rules, resources, agents, flow, world, interface and visuals.
It has 27 leaves and three levels: structure, transition and sequence.
Multiplayer interaction, narrative systems, audio, subjective player experience
and cross-session save/load are outside this release. Do not generate additional
requirements for them or reclassify them as UI, visuals or general rules to fit.
An ordinary visible text label can still be an interface assertion; its story
meaning or branching logic is outside scope. In-session progression and restart
remain covered. A missing audio/input/state capture is an evidence limitation,
not a reason to infer success or failure from images.

Do not delete or change explicit source requirements merely to fit this scope.
If a requested obligation is outside the active scope, flag it in EVIDENCE.md and
resolve the task scope before handoff; never disguise it with a supported label.

## When to annotate

For a new package, the tool-owned input manifest pins `taxonomy_version`.
Preserve that version in `game_design.json` and annotate every requirement before
handoff. Partial files may contain unannotated requirements while working;
`get_inventory_status` lists them as pending. Removing the version does not opt
a new package out.

A reopened legacy package without a pinned version is not an automatic migration
request. Preserve its existing contract and IDs. If it already declares a taxonomy
version, follow that version; do not relabel a frozen contract under a newer
vocabulary. For `gamedev-requirements-v1-draft`, use the exact archived
[v1 vocabulary](taxonomy-versions/gamedev-requirements-v1-draft.json).
Unannotated legacy contracts remain readable. The archive supports old packages
and result interpretation; it is not a menu of categories for new packages.

## Classify after extracting evidence-grounded requirements

First write the acceptance condition and evidence, then add:

- `primary_domain`: exactly one full leaf ID, such as `resources.collection`.
  Its prefix supplies the top-level domain; no redundant parent field is needed.
- `level`: `structure` for content/configuration presence, `transition` for an
  action/event outcome, `sequence` for behavior over time, repeated actions or
  interacting systems. Choose what the assertion requires, not how many frames
  you sampled. The former `experience` level is historical only; player studies
  and predicted "fun" are outside the current benchmark scope.
- `requirement_group_id`: a nonempty task-local identifier for a functional
  obligation, such as `coin_collection`. Reuse it for related requirements across
  domains and keep it stable across inspection batches. It is not a dependency,
  priority or score weight.
- `secondary_domains`: other relevant controlled leaf IDs, or `[]`. Do not
  repeat the primary leaf or duplicate entries.

Classify the assertion, not the actor, source file or old category. A wall's
placement is `world.layout`; blocking motion is `space.collision`; material
and color are `visuals.assets`. NPC action selection is `agents.decisions`;
hit eligibility is `rules.damage`; resource quantities are
`resources.inventory`; displayed quantities matching state are `interface.hud`.
Failure conditions are `rules.outcomes`; behavior after failure is `flow.restart`.

Specific domains take precedence over general rules: resource accounting,
physical constraints and in-session transitions have their own domains.
Testing one transition with several frames does not by itself make it a sequence.
A restart assertion checking restored controls and state across attempts does
need a sequence.

Preserve the requirement ID, `category`, `evaluation_unit`, acceptance,
priority, targets, dependencies, evidence references, evidence status and
confidence when adding labels. Instance/event expansion is independent of
behavioral level. If a compound requirement needs decomposition, handle it in the
normal authoring workflow with explicit references; do not silently split, merge
or renumber requirements just to assign labels.

Do not manufacture requirements to fill domains or levels, or infer hidden
mechanics from the vocabulary. Inferred/unshown behavior retains its evidence
status. Labels are separate from evaluation methods and capture/artifact types.

## Example

This excerpt shows fields on an existing requirement, not a replacement contract.
Its ID, old category and event scope stay unchanged:

```json
{
  "taxonomy_version": "gamedev-requirements-v2-draft",
  "observable_requirements": [
    {
      "id": "coin.single_award",
      "category": "gameplay",
      "evaluation_unit": "event",
      "taxonomy": {
        "primary_domain": "resources.collection",
        "level": "sequence",
        "requirement_group_id": "coin_collection",
        "secondary_domains": []
      }
    }
  ]
}
```

"A coin awards exactly one unit across first and repeated contact" needs a
sequence despite its event evaluation unit. A separate HUD assertion can use
`interface.hud` and the same group. Neither labels nor extra assertions invent
source evidence.
