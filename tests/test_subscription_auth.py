import json
from pathlib import Path
import subprocess

import pytest

from bench_builder import subscription_auth as auth
from bench_builder.harness_plugins.acpx import AcpxHarnessPlugin
from bench_builder.independent_review import IndependentReviewError, ReviewerCommand


def test_subscription_only_checks_local_login_and_refuses_rerouting(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, 'BUNDLED_CLI_PATHS', ())
    monkeypatch.setattr(auth.os, "environ", {})
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(auth.shutil, "which", lambda _: "/test/bin/codex")
    state = {"status": "Logged in using ChatGPT"}
    def command(argv, *_args, **kwargs):
        assert tuple(argv[1:]) == ("login", "status")
        return subprocess.CompletedProcess(argv, 0, "", state["status"])
    monkeypatch.setattr(auth, "run_isolated", command)

    auth.require_chatgpt_subscription(tmp_path)
    child = auth.subscription_environment(tmp_path)
    assert child['CODEX_PATH'] == '/test/bin/codex'
    assert 'CODEX_PATH' not in auth.os.environ
    state["status"] = "Logged in using an API key"
    with pytest.raises(auth.HarnessPluginError, match="requires a ChatGPT login"):
        auth.require_chatgpt_subscription(tmp_path)
    state["status"] = "Logged in using ChatGPT"
    monkeypatch.setenv("ACPX_AUTH_API_KEY", "test-secret")
    with pytest.raises(auth.HarnessPluginError, match="ACPX_AUTH_API_KEY") as blocked:
        auth.require_chatgpt_subscription(tmp_path)
    assert "test-secret" not in str(blocked.value)
    monkeypatch.delenv("ACPX_AUTH_API_KEY")
    monkeypatch.setenv('CODEX_PATH', '/unverified/runtime')
    with pytest.raises(auth.HarnessPluginError, match='CODEX_PATH'):
        auth.subscription_environment(tmp_path)
    monkeypatch.delenv('CODEX_PATH')
    (tmp_path / ".acpxrc.json").write_text(json.dumps({"agents": {"codex": {"command": "different-agent"}}}))
    with pytest.raises(auth.HarnessPluginError, match="adapter overrides"):
        auth.require_chatgpt_subscription(tmp_path)
    (tmp_path / ".acpxrc.json").unlink()
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('model_provider = "other"')
    with pytest.raises(auth.HarnessPluginError, match="built-in ChatGPT provider"):
        auth.require_chatgpt_subscription(tmp_path)


def test_subscription_prefers_installed_runtime_and_falls_back(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    runtime.write_text('#!/bin/sh\n')
    runtime.chmod(0o755)
    monkeypatch.setattr(auth, 'BUNDLED_CLI_PATHS', (runtime,))
    monkeypatch.setattr(auth.shutil, 'which', lambda _: '/old/runtime')
    assert auth.subscription_cli() == str(runtime)
    runtime.unlink()
    assert auth.subscription_cli() == '/old/runtime'


def test_builder_and_reviewer_reject_other_agents_under_subscription_policy(tmp_path, monkeypatch):
    plugin = AcpxHarnessPlugin()
    with pytest.raises(auth.HarnessPluginError, match="requires agent=codex"):
        plugin.validate_options({"agent": "claude", "subscription_only": "on"})
    with pytest.raises(IndependentReviewError, match="require the Codex agent"):
        ReviewerCommand(("acpx",), "claude", subscription_only=True).prepare(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    capability = plugin.probe(tmp_path, {"agent": "codex", "subscription_only": "on"})
    assert not capability.ready and "OPENAI_API_KEY" in capability.reason and "test-key" not in capability.reason
    with pytest.raises(IndependentReviewError, match="OPENAI_API_KEY"):
        ReviewerCommand(("acpx",), "codex", subscription_only=True).prepare(tmp_path)
