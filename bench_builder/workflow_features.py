"""Optional video-to-game workflow features and the presets that select them.

With no feature selected, Video Agent and Agent Build behave as they did before these
features existed. Video Agent jobs store their selection; builds carry theirs as acpx
harness options, so Continue Build overrides and the recorded run configuration show it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# name -> stages that read it. Tripo spans both: Video Agent writes the asset manifest and
# the build pre-generates it and binds the Tripo tools.
FEATURES: dict[str, tuple[str, ...]] = {
    "contract_audit": ("video_agent",),
    "tripo_assets": ("video_agent", "builder"),
    "replay_tools": ("builder",),
    "strict_completion": ("builder",),
    "align_videos": ("builder",),
    "no_network": ("builder",),
    "render_kit": ("builder",),
    "search_gpu": ("builder",),
    "reconstruction": ("builder",),
}
# Builder features as acpx options. Strict completion is the independent completion review
# (with dependency-aware, weighted scoring). Align videos changes how the build's replays
# (replay_compare and the strict-completion review) run: the same aligned replay as evaluations.
# No network keeps the agent off the network (bench_builder.harness_plugins.acpx; Codex only).
# Search GPU draws each round's replays on the graphics card the host really has (gl_backend.searched_gpu).
_BUILDER_OPTION = {"tripo_assets": "tripo_assets", "replay_tools": "replay_tools",
                   "strict_completion": "independent_review", "align_videos": "align_videos",
                   "no_network": "no_network", "render_kit": "render_kit", "search_gpu": "search_gpu",
                   "reconstruction": "reconstruction"}
# Appended to the build prompt of a build without network access.
NO_NETWORK_PROMPT = (
    "\n\n## No network access\n\n"
    "This build has no network access. Work only from the supplied inputs and the tools provided in "
    "this session. Do not search the web, download anything, install packages from a registry, use a "
    "git remote, or contact any host other than this machine; localhost is allowed. Commands run in a "
    "sandbox without network access. A request to run a command outside the sandbox is refused and "
    "ends the current turn, so do not make one.\n"
)
# Features that limit the agent instead of adding to the workflow: the Full workflow preset leaves them
# off (frontend WorkflowFeatures.tsx `restriction`). No network access also needs the Codex agent.
RESTRICTIONS = frozenset({"no_network"})
# Reconstruction starts a build from the place as the recording shows it (bench_builder.reconstruction: cameras solved,
# Gaussian splats, the measured controller, the figures, what is drawn on the screen) where the contract's camera is one
# a reconstruction can follow; a recording it cannot follow is built as without the feature. A build that already is a
# game gets the place beside it instead of over it. The option `reconstruction_view` (first, third) says the camera where
# the contract does not. It takes a graphics card
# and half an hour before the first turn (once per recording: a later build uses the place again), and builds with it have not yet been compared with builds without on
# the same task: the Full workflow preset leaves it off until they have (frontend WorkflowFeatures.tsx `optIn`).
OPT_IN = frozenset({"reconstruction"})


def full_workflow(stage: str) -> tuple[str, ...]:
    """What the Full workflow preset selects for ``stage``: every feature of it but the restrictions and what is opt-in."""
    return tuple(name for name, stages in FEATURES.items() if stage in stages and name not in RESTRICTIONS | OPT_IN)


def normalize_features(value: Any, *, stage: str) -> tuple[str, ...]:
    """Selected features in canonical order; names another stage reads are rejected."""
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise ValueError("workflow features must be a list of feature names")
    names = set()
    for item in value:
        if not isinstance(item, str) or item not in FEATURES:
            raise ValueError(f"Unknown workflow feature: {item}")
        if stage not in FEATURES[item]:
            raise ValueError(f"Workflow feature {item} does not apply to the {stage.replace('_', ' ')}")
        names.add(item)
    return tuple(name for name in FEATURES if name in names)


def builder_options(options: Mapping[str, str], features: Iterable[str]) -> dict[str, str]:
    """``options`` with the builder features set as selected and every unselected one removed."""
    selected = set(normalize_features(features, stage="builder"))
    result = {key: value for key, value in options.items() if key not in _BUILDER_OPTION.values()}
    if "tripo_assets" not in selected:
        result.pop("tripo_quality_profile", None)
    for feature, key in _BUILDER_OPTION.items():
        if feature in selected:
            result[key] = "on"
    return result


def option_on(options: Mapping[str, Any] | None, key: str) -> bool:
    return str((options or {}).get(key, "")).strip().casefold() == "on"


def replay_tools_enabled(options: Mapping[str, Any] | None) -> bool:
    # Strict completion judges replay-fidelity windows on replay_compare evidence, so it needs the tools.
    return option_on(options, "replay_tools") or option_on(options, "independent_review")

