"""Named harness configurations and workflow defaults for new sessions."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
import tempfile
import threading
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from bench_builder.harness_plugins import get_harness_plugin
from bench_builder.harness_plugins.models import is_harness_model_id


HARNESS_SETTINGS_PATH = Path(__file__).resolve().parents[1] / ".gamedevbench" / "harness_settings.json"
_LOCK = threading.RLock()


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HarnessConfiguration(SettingsModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
    name: str = Field(min_length=1, max_length=120)
    plugin_id: str = Field(default="acpx", pattern=r"^[a-z][a-z0-9_]{0,63}$")
    model: str | None = None
    options: dict[str, str] = Field(default_factory=dict)
    goal_mode: bool = True
    timeout_seconds: int = Field(default=1800, ge=1, le=86400)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        if not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError("Configuration name must not be blank or contain control characters")
        return value.strip()

    @field_validator("model")
    @classmethod
    def safe_model(cls, value: str | None) -> str | None:
        if value is not None and not is_harness_model_id(value):
            raise ValueError("Invalid model ID")
        return value


class HarnessDefaults(SettingsModel):
    builder: str | None = "default-builder"
    video_agent: str | None = "default-video"
    batch: list[str] = Field(default_factory=list, max_length=20)


def _initial_configurations() -> list[HarnessConfiguration]:
    from bench_builder.workflow_features import builder_options, full_workflow

    # A new installation's builder starts with the Full workflow preset ticked (the Build page reads a
    # configuration's features from its options); a saved configuration keeps its own.
    options = builder_options({"agent": "codex"}, full_workflow("builder"))
    return [
        HarnessConfiguration(id="default-builder", name="Default builder", options=options, timeout_seconds=1800),
        HarnessConfiguration(id="default-video", name="Video understanding", plugin_id="codex_goals", timeout_seconds=3600),
    ]


class HarnessSettings(SettingsModel):
    version: Literal[2] = 2
    configurations: list[HarnessConfiguration] = Field(default_factory=_initial_configurations, max_length=100)
    defaults: HarnessDefaults = Field(default_factory=HarnessDefaults)

    @model_validator(mode="after")
    def check_references(self) -> "HarnessSettings":
        ids = [configuration.id for configuration in self.configurations]
        names = [configuration.name.casefold() for configuration in self.configurations]
        if len(set(ids)) != len(ids) or len(set(names)) != len(names):
            raise ValueError("Configuration IDs and names must be unique")
        for reference in [self.defaults.builder, self.defaults.video_agent, *self.defaults.batch]:
            if reference is not None and reference not in ids:
                raise ValueError(f"Default references missing configuration: {reference}")
        if len(set(self.defaults.batch)) != len(self.defaults.batch):
            raise ValueError("Batch defaults must not contain duplicate configurations")
        return self

    def configuration(self, configuration_id: str | None, *, use: str) -> HarnessConfiguration:
        selected = configuration_id or getattr(self.defaults, use, None)
        configuration = next((item for item in self.configurations if item.id == selected), None)
        if configuration is None:
            raise ValueError(f"Choose a saved harness configuration for {use.replace('_', ' ')}")
        usage = configuration_usage(configuration)
        if not usage.get(use):
            reason = usage["videoAgentReason" if use == "video_agent" else "builderReason"]
            raise ValueError(str(reason))
        return configuration.model_copy(deep=True)


def configuration_usage(configuration: HarnessConfiguration) -> dict[str, Any]:
    native_video = configuration.plugin_id == "codex_goals"
    try:
        plugin = None if native_video else get_harness_plugin(configuration.plugin_id)
    except RuntimeError:
        return {"builder": False, "video_agent": False, "batch": False,
                "builderReason": "Harness plugin is not installed.", "videoAgentReason": "Harness plugin is not installed."}
    video = native_video or configuration.plugin_id == "acpx"
    return {
        "builder": not native_video,
        "batch": bool(plugin and plugin.descriptor.supports_sessions),
        "video_agent": video,
        "builderReason": "Codex Goals is the dedicated video analysis runner; use an ACP configuration for builds." if native_video else "",
        "videoAgentReason": "" if video else (
            "This harness cannot yet receive Video Agent's local video tools; use Codex Goals or acpx."
        ),
    }


def load_harness_settings() -> HarnessSettings:
    with _LOCK:
        if HARNESS_SETTINGS_PATH.is_symlink():
            raise ValueError("Harness settings must be a regular file")
        if not HARNESS_SETTINGS_PATH.exists():
            return HarnessSettings()
        return HarnessSettings.model_validate_json(HARNESS_SETTINGS_PATH.read_text(encoding="utf-8"))


def save_harness_settings(settings: HarnessSettings) -> HarnessSettings:
    # Validation only: saving must never start an agent or probe a paid session.
    for choice in settings.configurations:
        if choice.plugin_id == "codex_goals":
            if choice.options or not choice.goal_mode:
                raise ValueError("Codex Goals accepts no advanced harness options and requires Goal mode")
            continue
        plugin = get_harness_plugin(choice.plugin_id)
        # Normalize a copy in consumers; saving retains explicit configured values.
        plugin.validate_options(choice.options)
        if choice.goal_mode and not plugin.descriptor.supports_goal_mode:
            raise ValueError(f"{choice.plugin_id} does not support Goal mode")
    for use in ("builder", "video_agent"):
        if getattr(settings.defaults, use) is not None:
            settings.configuration(None, use=use)
    for configuration_id in settings.defaults.batch:
        settings.configuration(configuration_id, use="batch")
    with _LOCK:
        path = HARNESS_SETTINGS_PATH
        attributes = getattr(path.parent.lstat(), "st_file_attributes", 0) if path.parent.exists() else 0
        if path.is_symlink() or path.parent.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Harness settings directory must not be a link")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
                temporary = output.name
                json.dump(settings.model_dump(), output, indent=2, ensure_ascii=False)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)
    return settings
