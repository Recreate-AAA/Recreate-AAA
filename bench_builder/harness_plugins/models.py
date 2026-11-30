"""Optional dynamic model catalog shared by the UI and batch CLI."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

from bench_builder.harness_plugins.base import HarnessModelChoice, HarnessPluginError
from bench_builder.harness_plugins.registry import get_harness_plugin


_MODEL_ID = re.compile(
    r"[^\W_][\w .:/+@()-]*(?:\[[\w-]+\])?\Z"
)


def is_harness_model_id(value: str) -> bool:
    """Validate model IDs and CLI aliases without enumerating catalog entries."""
    return (
        len(value) <= 200
        and value == value.strip()
        and _MODEL_ID.fullmatch(value) is not None
    )


def harness_default_model(descriptor: Any, options: Mapping[str, Any]) -> str | None:
    """Leave model selection to the harness unless it declares a default."""
    return descriptor.default_model


def harness_model_choices(
    plugin_id: str,
    *,
    project_root: Path,
    options: Mapping[str, Any] | None = None,
) -> tuple[HarnessModelChoice, ...]:
    """Return a validated live model catalog when the plugin exposes one."""

    plugin = get_harness_plugin(plugin_id)
    normalized = plugin.validate_options(options)
    provider = getattr(plugin, "models", None)
    if not callable(provider):
        default = harness_default_model(plugin.descriptor, normalized)
        return (HarnessModelChoice(default, default),) if default else ()
    try:
        raw = provider(project_root.resolve(), normalized)
    except HarnessPluginError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise HarnessPluginError(
            f"{plugin.descriptor.display_name} model discovery failed: {exc}"
        ) from exc
    choices: list[HarnessModelChoice] = []
    seen: set[tuple[str, tuple[tuple[str, str], ...]]] = set()
    for item in raw:
        model_id = str(item.model_id).strip()
        display_name = str(item.display_name).strip()
        model_options = plugin.validate_options({**normalized, **dict(item.options)})
        identity = (model_id, tuple(sorted(model_options.items())))
        if (
            not is_harness_model_id(model_id)
            or not display_name
            or len(display_name) > 200
            or identity in seen
        ):
            continue
        seen.add(identity)
        choices.append(HarnessModelChoice(model_id, display_name, model_options))
    return tuple(choices)


__all__ = ["harness_model_choices", "is_harness_model_id"]
