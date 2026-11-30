"""Per-turn candidate snapshots in a sidecar git repository."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from bench_builder import candidate_snapshots as snapshots


def _git(directory: Path, *args: str) -> str:
    return subprocess.run(["git", f"--git-dir={directory / 'repo.git'}", *args], capture_output=True, text=True,
                          check=True).stdout


@pytest.fixture
def run(tmp_path):
    candidate = tmp_path / "run" / "candidate"
    for relative, content in {
        "index.html": b"<script src='src/main.js'></script>",
        "src/main.js": b"export const speed = 1;\n",
        "assets/icon.png": b"\x89PNG\r\n\x1a\n" + b"\0" * 2048,
        "assets/model.glb": b"glTF" + os.urandom(300 * 1024),
        "lib/three.module.js": b"// vendored\n" * 100_000,
        "lib/huge.json": b"[" + b"0," * (5 * 1024 * 1024) + b"0]",
        "node_modules/three/index.js": b"module.exports = {}",
        "src/node_modules/local/index.js": b"nested dependency",
        ".runtime/toolchain/node": b"binary",
        "verification/replay-compare/report.json": b"{}",
        "candidate_screenshots/start.png": b"png",
        "vendor/.git/config": b"[core]",
    }.items():
        path = candidate / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (candidate / "src/latest.js").symlink_to("main.js")
    return tmp_path / "run"


def test_snapshot_keeps_source_and_records_large_assets_by_hash(run):
    directory = run / "agent" / "snapshots"
    entry = snapshots.take_snapshot(run / "candidate", directory, goal_turn=0, label="start", invocation=1)

    stored = sorted(_git(directory, "ls-tree", "-r", "--name-only", entry["commit"]).splitlines())
    assert stored == [".gbb-snapshot/large-files.json", "assets/icon.png", "index.html", "lib/three.module.js",
                      "src/latest.js", "src/main.js"]
    manifest = json.loads(_git(directory, "show", f"{entry['commit']}:{snapshots.MANIFEST_PATH}"))
    large = {item["path"]: item for item in manifest["large_files"]}
    assert sorted(large) == ["assets/model.glb", "lib/huge.json"]
    assert large["assets/model.glb"]["sha256"] == snapshots._sha256(run / "candidate/assets/model.glb")
    assert "120000" in _git(directory, "ls-tree", entry["commit"], "src/latest.js")  # a link, not followed
    assert (entry["label"], entry["goal_turn"], entry["files"], entry["large_files"]) == ("start", 0, 5, 2)
    assert _git(directory, "rev-parse", "refs/tags/start").strip() == entry["commit"]


def test_snapshot_leaves_out_the_tasks_input_files(run):
    candidate, directory = run / "candidate", run / "agent" / "snapshots"
    for relative, content in {
        "reference_screenshots/instruction.md": b"# Gameplay\n",
        "reference_screenshots/frame_0000_t000000ms.png": b"\x89PNG\r\n\x1a\n" + b"\0" * 2048,
        "reference_screenshots/source_clip.mp4": os.urandom(300 * 1024),
        "src/reference_screenshots/notes.md": b"the game's own folder of that name\n",
    }.items():
        path = candidate / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    entry = snapshots.take_snapshot(candidate, directory, goal_turn=0, label="start", invocation=1)

    stored = _git(directory, "ls-tree", "-r", "--name-only", entry["commit"]).splitlines()
    manifest = json.loads(_git(directory, "show", f"{entry['commit']}:{snapshots.MANIFEST_PATH}"))
    recorded = stored + [item["path"] for item in manifest["large_files"]]
    assert not [path for path in recorded if path.startswith("reference_screenshots/")]
    assert "src/reference_screenshots/notes.md" in stored
    assert "reference_screenshots" in manifest["excluded"]


def test_cli_diffs_two_turns_including_swapped_assets(run, capsys):
    candidate, directory = run / "candidate", run / "agent" / "snapshots"
    snapshots.take_snapshot(candidate, directory, goal_turn=0, label="start", invocation=1)
    (candidate / "src/main.js").write_text("export const speed = 2;\n")
    (candidate / "assets/model.glb").write_bytes(b"glTF" + os.urandom(300 * 1024))
    snapshots.take_snapshot(candidate, directory, goal_turn=1, label="turn-001", invocation=1)

    assert snapshots.main(["diff", str(run), "0", "1"]) == 0
    patch = capsys.readouterr().out
    assert "-export const speed = 1;" in patch and "+export const speed = 2;" in patch
    assert "large-files.json" in patch and "index.html" not in patch
    assert snapshots.main(["diff", str(run / "agent"), "start", "latest", "--name-status"]) == 0
    assert capsys.readouterr().out.split() == ["M", ".gbb-snapshot/large-files.json", "M", "src/main.js"]
    assert snapshots.main(["diff", str(run), "1", "0", "--", "assets"]) == 0
    assert capsys.readouterr().out == ""
    assert snapshots.main(["list", str(directory)]) == 0
    listing = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in listing] == ["start", "turn-001"]
    assert snapshots.main(["diff", str(run), "0", "7"]) == 1
    assert "no snapshot for goal turn 7" in capsys.readouterr().err


def test_unchanged_large_assets_are_not_hashed_again(run, monkeypatch):
    candidate, directory = run / "candidate", run / "agent" / "snapshots"
    snapshots.take_snapshot(candidate, directory, goal_turn=0, label="start", invocation=1)
    hashed: list[str] = []
    real = snapshots._sha256
    monkeypatch.setattr(snapshots, "_sha256", lambda path: hashed.append(path.name) or real(path))
    snapshots.take_snapshot(candidate, directory, goal_turn=1, label="turn-001", invocation=1)
    assert hashed == []
    (candidate / "lib/huge.json").write_bytes(b"[1]" * (3 * 1024 * 1024))
    snapshots.take_snapshot(candidate, directory, goal_turn=2, label="turn-002", invocation=1)
    assert hashed == ["huge.json"]


def test_a_resumed_build_numbers_its_turns_apart(run):
    candidate, directory = run / "candidate", run / "agent" / "snapshots"
    assert snapshots.next_invocation(directory) == 1
    first = [snapshots.take_snapshot(candidate, directory, goal_turn=turn, label=f"turn-{turn:03d}", invocation=1)
             for turn in (0, 1, 2)]
    assert snapshots.next_invocation(directory) == 2
    (candidate / "src/main.js").write_text("resumed\n")
    resumed = snapshots.take_snapshot(candidate, directory, goal_turn=1, label="turn-001", invocation=2)
    assert snapshots.resolve(directory, "2") == first[2]["commit"]
    assert snapshots.resolve(directory, "1") == resumed["commit"]
    assert _git(directory, "rev-parse", f"{resumed['commit']}^").strip() == first[2]["commit"]


def test_snapshots_need_git_and_say_so(run, monkeypatch):
    monkeypatch.setattr(snapshots.shutil, "which", lambda _name: None)
    with pytest.raises(snapshots.SnapshotError, match="git is not installed"):
        snapshots.take_snapshot(run / "candidate", run / "agent/snapshots", goal_turn=0, label="start")
