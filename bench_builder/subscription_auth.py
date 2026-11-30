"""Validate the local subscription route before launching an opt-in build or reviewer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

from gamedev_bench_harness import HarnessPluginError
from bench_builder.util.process import run_isolated


BUNDLED_CLI_PATHS = (
    Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'),
    Path('/Applications/Codex.app/Contents/Resources/codex'),
)


def subscription_cli() -> str | None:
    """Prefer the installed desktop runtime over an adapter's private CLI dependency."""
    for path in BUNDLED_CLI_PATHS:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return shutil.which('codex')


def subscription_environment(cwd: Path) -> dict[str, str]:
    """Pin the validated runtime only in the child; reject caller routing overrides first."""
    require_chatgpt_subscription(cwd)
    executable = subscription_cli()
    if not executable:
        raise HarnessPluginError('Subscription runtime disappeared after validation')
    return {**os.environ, 'CODEX_PATH': executable}


def require_chatgpt_subscription(cwd: Path) -> None:
    # The ACP adapter accepts independent provider and authentication overrides.
    # A CLI reporting a ChatGPT login does not rule them out.
    overrides = {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE",
                 "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "CODEX_CONFIG", "DEFAULT_AUTH_REQUEST",
                 "MODEL_PROVIDER", "CHATGPT_BASE_URL"}
    active = sorted(k for k, v in os.environ.items() if v and (k in overrides or k.startswith("ACPX_AUTH_")))
    if os.environ.get('CODEX_PATH') and os.environ['CODEX_PATH'] != subscription_cli():
        active.append('CODEX_PATH')
    if active:
        raise HarnessPluginError("Subscription-only session has authentication or provider overrides: "
                                 + ", ".join(active))

    cwd = Path(cwd).resolve()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    configs = {home / "config.toml", Path("/etc/codex/config.toml"),
               *(p / ".codex/config.toml" for p in (cwd, *cwd.parents))}
    try:
        for path in configs:
            if not path.is_file():
                continue
            with path.open("rb") as stream:
                config = tomllib.load(stream)
            profile = (config.get("profiles") or {}).get(config.get("profile"), {})
            for layer in (config, profile):
                if (layer.get("model_provider", "openai") != "openai" or layer.get("openai_base_url")
                        or layer.get("chatgpt_base_url") or layer.get("forced_login_method", "chatgpt") != "chatgpt"
                        or "openai" in (layer.get("model_providers") or {})):
                    raise HarnessPluginError("Subscription-only session requires the built-in ChatGPT provider")
        for path in (Path.home() / ".acpx/config.json", cwd / ".acpxrc.json"):
            if path.is_file():
                config = json.loads(path.read_text(encoding="utf-8"))
                if config.get("auth") or "codex" in (config.get("agents") or {}):
                    raise HarnessPluginError("Subscription-only session cannot use acpx auth or adapter overrides")
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise HarnessPluginError("Could not verify the subscription provider configuration") from exc

    executable = subscription_cli()
    if not executable:
        raise HarnessPluginError("Subscription-only session requires the signed-in Codex CLI")
    try:
        result = run_isolated((executable, "login", "status"), 15, cwd=cwd, check=False)
    except (OSError, subprocess.SubprocessError):
        raise HarnessPluginError("Could not verify the local ChatGPT login") from None
    status = (result.stdout + "\n" + result.stderr).strip()
    if result.returncode or status != "Logged in using ChatGPT":
        raise HarnessPluginError("Subscription-only session requires a ChatGPT login; run `codex login`")
