# GameDevBench product interface

## Product polish / September 2026

The workbench serves turning any gameplay video into a AAA-quality game that is
playable on the web: choose a source, build, then play and compare retained
versions. Keep every governed authoring and legacy operation.
The distinctive element is the playable stage, framed like a quiet game console.

- Midnight `#17243B`: navigation and the game surround.
- Cloud `#F3F5F9`: workspace background.
- Porcelain `#FFFFFF`: editing surface.
- Cobalt `#4263D0`: selected controls and the next action.
- Jade `#28765C`: verified evidence and available builds.
- Amber `#AD681A`: running work and recovery states.

Instrument Sans remains locally bundled: 13–14 px controls, 16 px body, 24–32 px
headings. No remote font or decorative image requests. Left-aligned content,
comfortable line height, tabular metrics; identifiers wrap independently of titles.

```text
navigation | searchable projects | title / context
           |                     | compact, keyboard-operable stage track
           |                     | game stage or current action
           |                     | expandable evidence / advanced tools
```

Review of the first plan: another permanent summary column would repeat the
existing cramped dashboard. Evidence therefore becomes a disclosure below the
work, and filters are exposed on demand. A focused preview expands without
changing or reloading the embedded game. Loading, errors, keyboard focus and
reduced motion are part of the shared components. Workspace code loads on demand.
Retained candidate URLs, sandbox permissions, recording and build APIs stay intact.

## Product brief

GameDevBench is a local operations console for benchmark curators and game-AI
researchers. Its primary job is to carry one source game through an eight-stage,
evidence-governed build without losing the operator's place or exposing hidden
evaluation material.

## Design tokens

### Color

- **Instrument** `#182126` — navigation, media surrounds, and persistent chrome.
- **Workbench** `#E8ECEB` — the editing surface; neutral without reading as paper.
- **Panel** `#F7F8F6` — raised working regions and forms.
- **Action** `#2F6680` — available actions and active navigation only.
- **Running** `#D89537` — live jobs, elapsed time, and operator attention.
- **Verified** `#3F7355` — passed evidence only; never decorative.
- **Fault** `#B84D45` — failed validation and destructive actions.

Text uses `#172126` on light surfaces and `#E7ECEB` on Instrument. Dividers use
`#C5CECC`; they communicate grouping rather than decorating every container.

### Type

Instrument Sans Variable is the only UI family. Its open counters remain legible
in dense controls and its tabular numbers carry run metrics without introducing a
generic monospace-label motif. The scale is 12 / 14 / 16 / 22 / 34 px with a
compact 1.35 body leading and a maximum reading measure of 76 characters.

### Layout

Left-align operational content. The desktop frame keeps navigation, task context,
and stage work visible at once:

```text
┌──────────────┬───────────────────────────────────────────────────────┐
│ product rail │ task context + global command                        │
│              ├───────────────────────────────────────────────────────┤
│ workspaces   │ evidence track (real eight-stage sequence)           │
│              ├───────────────────────────────┬───────────────────────┤
│ environment  │ current stage workspace       │ evidence / run dock   │
│ + health     │ forms, preview, activity      │ facts and history     │
└──────────────┴───────────────────────────────┴───────────────────────┘
```

At tablet width the evidence dock moves below the workspace. On mobile the rail
becomes a top drawer and the evidence track becomes a horizontally scrollable,
keyboard-operable sequence.

## Interaction principles

1. **One next action.** The current governed stage owns the primary button;
   advanced or destructive actions stay subordinate.
2. **Evidence is the navigation.** Stage markers exist because this workflow is
   truly sequential. Their labels, status, and artifacts are useful information.
3. **Motion confirms causality.** A stage panel changes after selection, buttons
   show pending state immediately, and only live jobs pulse. Reduced-motion users
   get the same state changes without movement.
4. **Dense, not cramped.** Commands gather in one toolbar while explanatory copy
   stays beside the control it clarifies. Repeated rounded cards are avoided.
5. **Safe by projection.** Browser models contain summaries and bounded artifact
   identifiers, never private evaluator payloads, secrets, or host paths.

## Self-critique revision

The initial direction used a uniformly dark, bright-accent developer dashboard.
That could describe almost any observability product. The revised dual-material
layout comes from this product's actual work: games and recordings need a dark
viewing surround, while authoring evidence benefits from a quiet, high-legibility
bench. The single memorable device is the evidence track; decorative gradients,
card grids, all-caps eyebrow labels, and automatic section entrances are removed.
