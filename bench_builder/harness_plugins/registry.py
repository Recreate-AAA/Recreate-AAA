"""Harness plugin registry with built-ins and Python entry-point discovery."""

from __future__ import annotations

from functools import lru_cache
import importlib.metadata
import re
from typing import Any

from bench_builder.harness_plugins.base import (
    HarnessPlugin,
    HarnessPluginDescriptor,
    HarnessPluginError,
)
from bench_builder.harness_plugins.acpx import PLUGIN as ACPX_PLUGIN
from bench_builder.harness_plugins.dsh import PLUGIN as DSH_PLUGIN


ENTRY_POINT_GROUP = "gamedev_bench.harness_plugins"
_PLUGIN_ID = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_BUILTINS: tuple[HarnessPlugin, ...] = (ACPX_PLUGIN, DSH_PLUGIN)
_REGISTERED: dict[str, HarnessPlugin] = {}


def _checked(plugin: Any) -> HarnessPlugin:
    candidate = plugin() if isinstance(plugin, type) else plugin
    descriptor = getattr(candidate, "descriptor", None)
    plugin_id = str(getattr(descriptor, "plugin_id", "") or "")
    if not _PLUGIN_ID.fullmatch(plugin_id):
        raise HarnessPluginError("harness plugin id is invalid")
    for method in ("validate_options", "probe", "profile", "run"):
        if not callable(getattr(candidate, method, None)):
            raise HarnessPluginError(f"harness plugin {plugin_id} is missing {method}()")
    return candidate


@lru_cache(maxsize=1)
def _entry_point_plugins() -> tuple[HarnessPlugin, ...]:
    discovered: list[HarnessPlugin] = []
    for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        try:
            discovered.append(_checked(entry_point.load()))
        except (HarnessPluginError, ImportError, AttributeError, TypeError) as exc:
            raise HarnessPluginError(
                f"could not load harness plugin entry point {entry_point.name}: {exc}"
            ) from exc
    return tuple(discovered)


def register_harness_plugin(plugin: HarnessPlugin, *, replace: bool = False) -> None:
    """Register one process-wide plugin, primarily for local extensions and tests."""

    candidate = _checked(plugin)
    plugin_id = candidate.descriptor.plugin_id
    existing = {
        item.descriptor.plugin_id for item in (*_BUILTINS, *_entry_point_plugins())
    }
    if (plugin_id in existing or plugin_id in _REGISTERED) and not replace:
        raise HarnessPluginError(f"harness plugin is already registered: {plugin_id}")
    if candidate.descriptor.formal and all(
        candidate is not item for item in _BUILTINS
    ):
        raise HarnessPluginError(
            "external harness plugins cannot self-assert formal isolation assurance"
        )
    _REGISTERED[plugin_id] = candidate


def unregister_harness_plugin(plugin_id: str) -> None:
    _REGISTERED.pop(str(plugin_id), None)


def harness_plugins() -> tuple[HarnessPlugin, ...]:
    ordered: dict[str, HarnessPlugin] = {}
    for plugin in (*_BUILTINS, *_entry_point_plugins()):
        candidate = _checked(plugin)
        plugin_id = candidate.descriptor.plugin_id
        if plugin_id in ordered and ordered[plugin_id] is not candidate:
            raise HarnessPluginError(f"duplicate harness plugin id: {plugin_id}")
        if candidate.descriptor.formal and all(
            candidate is not item for item in _BUILTINS
        ):
            raise HarnessPluginError(
                "external harness plugins cannot self-assert formal isolation assurance"
            )
        ordered[plugin_id] = candidate
    for plugin in _REGISTERED.values():
        candidate = _checked(plugin)
        ordered[candidate.descriptor.plugin_id] = candidate
    return tuple(ordered.values())


def harness_plugin_ids() -> tuple[str, ...]:
    return tuple(plugin.descriptor.plugin_id for plugin in harness_plugins())


def get_harness_plugin(plugin_id: str) -> HarnessPlugin:
    identifier = str(plugin_id).strip().casefold()
    for plugin in harness_plugins():
        if plugin.descriptor.plugin_id == identifier:
            return plugin
    raise HarnessPluginError(f"unknown harness plugin: {identifier or '<empty>'}")


def plugin_descriptors() -> tuple[HarnessPluginDescriptor, ...]:
    return tuple(plugin.descriptor for plugin in harness_plugins())


__all__ = [
    "ENTRY_POINT_GROUP",
    "get_harness_plugin",
    "harness_plugin_ids",
    "harness_plugins",
    "plugin_descriptors",
    "register_harness_plugin",
    "unregister_harness_plugin",
]
