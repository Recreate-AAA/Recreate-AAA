"""Offline contract tests for the vendored shell-agent toolchain.

Building the real template needs Windows, a host Node distribution and a warm
npm cache, so that path is covered by the gated live spike.  What is checked
here is everything the backend binds against: digest stability, the harness
scripts kept outside the Agent workspace, and the offline environment handed
to the agent's shell.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from bench_builder import agent_toolchain


def test_toolchain_spec_is_stable_and_version_free() -> None:
    spec = agent_toolchain.toolchain_spec()

    assert spec == agent_toolchain.toolchain_spec()
    assert "node_version" not in spec
    assert set(spec["dependencies"]) == set(agent_toolchain.TOOLCHAIN_DEPENDENCIES)
    assert spec["browser"] == "chromium_headless_shell"


def test_tree_digest_is_ordered_and_supports_exclusions(tmp_path: Path) -> None:
    root = tmp_path / "template"
    (root / "node").mkdir(parents=True)
    (root / "node" / "node.exe").write_bytes(b"binary")
    (root / agent_toolchain.TOOLCHAIN_LOCK_NAME).write_text("{}", encoding="utf-8")

    without_lock = agent_toolchain.tree_sha256(
        root, exclude=(agent_toolchain.TOOLCHAIN_LOCK_NAME,)
    )

    assert without_lock == agent_toolchain.tree_sha256(
        root, exclude=(agent_toolchain.TOOLCHAIN_LOCK_NAME,)
    )
    assert without_lock == agent_toolchain.tree_sha256(
        root,
        exclude=(agent_toolchain.TOOLCHAIN_LOCK_NAME,),
        prefetch=True,
    )
    assert without_lock != agent_toolchain.tree_sha256(root)

    (root / agent_toolchain.TOOLCHAIN_LOCK_NAME).write_text(
        '{"rewritten": true}', encoding="utf-8"
    )
    assert (
        agent_toolchain.tree_sha256(
            root, exclude=(agent_toolchain.TOOLCHAIN_LOCK_NAME,)
        )
        == without_lock
    )


def test_harness_scripts_are_bound() -> None:
    digest = agent_toolchain.harness_scripts_sha256()

    assert len(digest) == 64
    assert agent_toolchain.HARNESS_SCRIPT_FILES == (
        "workspace_probe.mjs",
        "chromium_client.py",
    )


def test_materialized_toolchain_rejects_a_template_that_does_not_match(
    tmp_path: Path,
) -> None:
    template = tmp_path / "template"
    (template / "node").mkdir(parents=True)
    (template / "node" / "node.exe").write_bytes(b"binary")
    toolchain = agent_toolchain.AgentToolchain(
        root=template,
        node_version="24.18.0",
        chromium_revision="1234",
        godot_version=None,
        dependencies={},
        spec_sha256="a" * 64,
        toolchain_sha256="b" * 64,
        lock={},
    )

    with pytest.raises(agent_toolchain.AgentToolchainError, match="does not match"):
        agent_toolchain.materialize_agent_toolchain(toolchain, tmp_path / "copy")


def test_materialized_toolchain_is_an_independent_verified_copy(
    tmp_path: Path,
) -> None:
    template = tmp_path / "template"
    browser = agent_toolchain.chromium_executable(template, "1234")
    browser.parent.mkdir(parents=True)
    browser.write_bytes(b"browser")
    (template / "node").mkdir()
    source_node = template / "node" / "node.exe"
    source_node.write_bytes(b"node")
    digest = agent_toolchain.tree_sha256(
        template, exclude=(agent_toolchain.TOOLCHAIN_LOCK_NAME,)
    )
    toolchain = agent_toolchain.AgentToolchain(
        root=template,
        node_version="24.18.0",
        chromium_revision="1234",
        godot_version=None,
        dependencies={},
        spec_sha256="a" * 64,
        toolchain_sha256=digest,
        lock={},
    )
    destination = tmp_path / "copy"

    assert (
        agent_toolchain.materialize_agent_toolchain(toolchain, destination) == digest
    )
    (destination / "node" / "node.exe").write_bytes(b"changed")

    assert source_node.read_bytes() == b"node"


@pytest.mark.skipif(os.name != "nt", reason="browser launch limit is Windows-specific")
def test_materialized_toolchain_rejects_browser_beyond_launch_path_limit(
    tmp_path: Path,
) -> None:
    template = tmp_path / "template"
    browser = agent_toolchain.chromium_executable(template, "1234")
    browser.parent.mkdir(parents=True)
    browser.write_bytes(b"browser")
    (template / "node").mkdir()
    (template / "node" / "node.exe").write_bytes(b"node")
    digest = agent_toolchain.tree_sha256(
        template, exclude=(agent_toolchain.TOOLCHAIN_LOCK_NAME,)
    )
    toolchain = agent_toolchain.AgentToolchain(
        root=template,
        node_version="24.18.0",
        chromium_revision="1234",
        godot_version=None,
        dependencies={},
        spec_sha256="a" * 64,
        toolchain_sha256=digest,
        lock={},
    )
    # Keep the destination itself below 260 characters while pushing the nested
    # Chromium executable beyond it, matching a real ProgramBench run layout.
    destination = (
        tmp_path
        / ("candidate-" + "a" * 55)
        / ("workspace-" + "b" * 55)
        / ".runtime"
        / "toolchain"
    )

    with pytest.raises(
        agent_toolchain.AgentToolchainError,
        match="browser launch path exceeds",
    ):
        agent_toolchain.materialize_agent_toolchain(toolchain, destination)
