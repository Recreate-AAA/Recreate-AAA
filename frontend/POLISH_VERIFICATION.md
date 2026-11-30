# Frontend polish verification — 2026-09-04

## Preserved workflows

All five workspaces and their existing backend operations remain reachable.
The original 79 directly called API operation names remain present after the
module extraction. No saved game candidate or reference package was edited by
the interface work.

The application shell is now about 220 lines rather than 1,783. Tasks, video,
experiments, batch operations and legacy tools load on demand. Shared components
provide the agent build console, repository picker, tab navigation, feedback,
dialog focus management and game frame. The production entry bundle is about
252 KB / 78 KB gzip, versus 397 KB / 112 KB gzip before this change. These are
entry-bundle sizes, not the total bytes of every workspace loaded together.

## Real retained build previews

Each of these existing runs was selected, launched through the normal UI,
observed rendering its own game in the iframe, and stopped after inspection:

| Task | Run | Observed result |
| --- | --- | --- |
| Video 3WhItByKVFo Full Pipeline | `20260904T162223Z-acpx-codex` | Backyard Defense, six-lane pool game |
| PvZ Pool 3-7 Full Pipeline 09-04 | `20260904T152205Z-acpx-codex` | Pool Level 3-7, plant grid and character |
| PvZ Level 1-1 Acceptance 09-06 Final | `20260904T092248Z-acpx-codex` | Level 1-1 game and title sequence |
| PvZ Level 1-1 Acceptance 09-06 Final | `20260904T090444Z-acpx-codex` | Independent retained Level 1-1 version |
| PvZ Level 1-1 Acceptance 09-05 Gold | `20260904T082308Z-acpx-codex` | Tutorial lawn and planting controls |

Focus mode was visually checked on the pool game. A component regression test
also asserts that entering and leaving focus mode retains the identical iframe
node, URL and sandbox permissions. Existing stop/retry preview behavior remains.
This verifies preview preservation, not a new visual-fidelity score against the
source videos. Four existing history entries already lack playable files; their
recovery guidance remains available and they are not presented as playable.

## Checks

- Production TypeScript/Vite build.
- Original nine frontend regression tests plus new tests for stage-key navigation,
  iframe preservation, project selection, empty experiment searches, repository
  errors and workspace-load recovery.
- `tests/test_web_api.py`: 20 passed during frontend regression verification.
- Browser visual checks at the default 1280 × 720 viewport and 390 × 844 mobile
  viewport: task workbench, experiments, reference preview, video workbench,
  video intake, navigation drawer and repository dialog.
- Keyboard Escape closes dialogs; repository search receives initial focus.
- Reduced-motion CSS covers the new feedback and disclosure surfaces.
- `git diff --check`.

## Fixes discovered while reviewing

- Newly selected Build Project no longer jumps back to an existing build.
- Empty experiment searches show a recovery action instead of an endless loader.
- Reference-build controls no longer inherit the video toolbar's flex layout.
- Usable repositories sort ahead of unsupported sources; blocked-source reasons
  wrap below the title on narrow screens.
- Game controls stay above the preview and remain legible against the dark stage.
- A failed lazy module renders a reload action instead of a blank application.
