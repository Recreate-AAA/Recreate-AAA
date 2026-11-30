"""Cheap per-turn snapshots of a candidate's source in a sidecar git repository.

At every goal-turn boundary the build commits the candidate's source tree to
``agent/snapshots/repo.git`` (a bare repository; the candidate itself is never touched),
so a regression that appears between two turns can be diffed afterwards::

    python -m bench_builder.candidate_snapshots list runs/<task>/<run>
    python -m bench_builder.candidate_snapshots diff runs/<task>/<run> 2 3 [--stat] [-- src/]

Dependencies, generated evidence and the task's own input files (``node_modules``,
``.runtime``, ``verification``, ``candidate_screenshots``, ``reference_screenshots``) are
left out. Large binary assets are not stored: their size and
SHA-256 go to ``.gbb-snapshot/large-files.json`` in the snapshot, so a swapped model or
texture still shows up in the diff.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

SCHEMA = "gamedevbench.candidate-snapshot.v1"
DIRECTORY = "snapshots"
# Excluded wherever they appear.
EXCLUDED_ANYWHERE = frozenset({"node_modules", ".git"})
# Harness-owned directories at the candidate root.
EXCLUDED_TOP_LEVEL = frozenset({".runtime", "verification", "candidate_screenshots", "reference_screenshots"})
LARGE_BINARY_BYTES = 256 * 1024
MAX_STORED_BYTES = 8 * 1024 * 1024
MANIFEST_PATH = ".gbb-snapshot/large-files.json"
BRANCH = "refs/heads/turns"
INDEX_NAME = "snapshots.jsonl"
GIT_TIMEOUT_SECONDS = 120
_BINARY_SUFFIXES = frozenset({
    ".glb", ".bin", ".fbx", ".blend", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".ktx2",
    ".basis", ".dds", ".hdr", ".exr", ".tga", ".psd", ".mp3", ".ogg", ".wav", ".m4a", ".flac",
    ".mp4", ".webm", ".mov", ".mkv", ".woff", ".woff2", ".ttf", ".otf", ".zip", ".gz", ".7z",
    ".wasm", ".pck", ".so", ".dylib", ".dll", ".exe",
})
_IDENTITY = {"GIT_AUTHOR_NAME": "GameDevBench snapshots", "GIT_AUTHOR_EMAIL": "snapshots@gamedevbench.invalid",
             "GIT_COMMITTER_NAME": "GameDevBench snapshots", "GIT_COMMITTER_EMAIL": "snapshots@gamedevbench.invalid"}


class SnapshotError(RuntimeError):
    pass


def snapshot_dir(path: Path) -> Path:
    """Accept a run directory, its agent/ directory or the snapshot directory itself."""
    for candidate in (path / "agent" / DIRECTORY, path / DIRECTORY, path):
        if (candidate / INDEX_NAME).is_file() or (candidate / "repo.git").is_dir():
            return candidate
    raise SnapshotError(f"no candidate snapshots under {path}")


def _git(repo: Path, *args: str, input: bytes | None = None, env: Mapping[str, str] | None = None,
         work_tree: Path | None = None) -> bytes:
    if shutil.which("git") is None:
        raise SnapshotError("git is not installed; candidate snapshots are disabled")
    command = ["git", f"--git-dir={repo}", *((f"--work-tree={work_tree}",) if work_tree else ()), *args]
    environment = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                   "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", **_IDENTITY, **(env or {})}
    try:
        completed = subprocess.run(command, input=input, capture_output=True, env=environment,
                                   timeout=GIT_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise SnapshotError(f"git {args[0]} did not finish within {GIT_TIMEOUT_SECONDS} s") from None
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()[-300:]
        raise SnapshotError(f"git {args[0]} failed: {detail}")
    return completed.stdout


def _is_binary(path: Path, size: int) -> bool:
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return True
    with path.open("rb") as stream:
        return b"\0" in stream.read(min(size, 8192))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect(candidate: Path, previous: Mapping[str, Mapping[str, Any]] | None = None
            ) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """Paths to store, large files to record by hash, and paths that could not be read.

    ``previous`` maps a large file's path to its last record; an unchanged size and mtime
    reuse that hash instead of reading the asset again.
    """
    stored: list[str] = []
    large: list[dict[str, Any]] = []
    unreadable: list[str] = []
    previous = previous or {}
    for folder, directories, filenames in os.walk(candidate, followlinks=False):
        relative_folder = Path(folder).relative_to(candidate)
        top = relative_folder == Path(".")
        kept = []
        for name in sorted(directories):
            if name.casefold() in EXCLUDED_ANYWHERE or (top and name in EXCLUDED_TOP_LEVEL):
                continue
            if (Path(folder) / name).is_symlink():
                filenames.append(name)  # stored as a link, never followed
                continue
            kept.append(name)
        directories[:] = kept
        for name in sorted(filenames):
            path = Path(folder) / name
            relative = (relative_folder / name).as_posix()
            try:
                metadata = path.lstat()
                if path.is_symlink():
                    stored.append(relative)
                    continue
                if not path.is_file() or not os.access(path, os.R_OK):
                    unreadable.append(relative)
                    continue
                size = metadata.st_size
                if size > MAX_STORED_BYTES or (size > LARGE_BINARY_BYTES and _is_binary(path, size)):
                    known = previous.get(relative) or {}
                    unchanged = known.get("size") == size and known.get("mtime_ns") == metadata.st_mtime_ns
                    large.append({"path": relative, "size": size, "mtime_ns": metadata.st_mtime_ns,
                                  "sha256": known["sha256"] if unchanged and known.get("sha256") else _sha256(path)})
                else:
                    stored.append(relative)
            except OSError:
                unreadable.append(relative)
    return stored, large, unreadable


def _entries(directory: Path) -> list[dict[str, Any]]:
    path = directory / INDEX_NAME
    if not path.is_file():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # a torn final line from an interrupted write
        if isinstance(entry, dict) and entry.get("commit"):
            entries.append(entry)
    return entries


def take_snapshot(candidate: Path, directory: Path, *, goal_turn: int, label: str,
                  invocation: int | None = None) -> dict[str, Any]:
    """Commit the candidate's current source tree; returns the index entry."""
    started = time.monotonic()
    candidate = candidate.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    repo = directory / "repo.git"
    if not (repo / "HEAD").is_file():
        _git(repo, "init", "--quiet", "--bare")
    entries = _entries(directory)
    if invocation is None:
        invocation = max((int(entry.get("invocation") or 1) for entry in entries), default=1)
    last_manifest = {}
    if entries:
        try:
            raw = _git(repo, "show", f"{entries[-1]['commit']}:{MANIFEST_PATH}")
            last_manifest = {item["path"]: item for item in json.loads(raw)["large_files"]}
        except (SnapshotError, ValueError, KeyError, TypeError):
            last_manifest = {}
    stored, large, unreadable = collect(candidate, last_manifest)
    index_file = directory / "index.tmp"
    index_file.unlink(missing_ok=True)
    environment = {"GIT_INDEX_FILE": str(index_file)}
    try:
        _git(repo, "update-index", "--add", "--remove", "-z", "--stdin", work_tree=candidate, env=environment,
             input=b"".join(os.fsencode(path) + b"\0" for path in stored))
        manifest = json.dumps({"schema": SCHEMA, "large_files": large, "unreadable": unreadable,
                               "excluded": sorted(EXCLUDED_ANYWHERE | EXCLUDED_TOP_LEVEL)},
                              indent=1, ensure_ascii=False).encode("utf-8") + b"\n"
        blob = _git(repo, "hash-object", "-w", "--stdin", input=manifest).decode().strip()
        _git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{MANIFEST_PATH}", env=environment)
        tree = _git(repo, "write-tree", env=environment).decode().strip()
    finally:
        index_file.unlink(missing_ok=True)
    parent = entries[-1]["commit"] if entries else ""
    message = f"{label} (goal turn {goal_turn}, invocation {invocation})\n"
    commit = _git(repo, "commit-tree", "--no-gpg-sign", tree, *(("-p", parent) if parent else ()),
                  input=message.encode("utf-8")).decode().strip()
    _git(repo, "update-ref", BRANCH, commit)
    _git(repo, "update-ref", f"refs/tags/{label}", commit)
    entry = {
        "schema": SCHEMA, "seq": len(entries) + 1, "label": label, "goal_turn": goal_turn,
        "invocation": invocation, "commit": commit, "tree": tree, "files": len(stored),
        "large_files": len(large), "unreadable": len(unreadable),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(time.monotonic() - started, 2),
    }
    with (directory / INDEX_NAME).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry) + "\n")
    return entry


def next_invocation(directory: Path) -> int:
    """Turn numbers restart when an interrupted build is resumed; count those runs apart."""
    return max((int(entry.get("invocation") or 1) for entry in _entries(directory)), default=0) + 1


def resolve(directory: Path, reference: str) -> str:
    """A goal turn number (``0`` = before the first turn), ``latest``, a label, or a commit."""
    entries = _entries(directory)
    if reference == "latest" and entries:
        return entries[-1]["commit"]
    if reference.isdigit():
        for entry in reversed(entries):
            if int(entry.get("goal_turn", -1)) == int(reference):
                return entry["commit"]
        raise SnapshotError(f"no snapshot for goal turn {reference}; run `list` to see the snapshots")
    for entry in reversed(entries):
        if entry.get("label") == reference or str(entry["commit"]).startswith(reference):
            return entry["commit"]
    raise SnapshotError(f"unknown snapshot {reference!r}; use a goal turn number, a label or a commit")


def export(directory: Path, reference: str, target: Path, candidate: Path | None = None) -> list[str]:
    """Write snapshot ``reference``'s tree to ``target``; returns the large files it could not restore.

    Large binaries are stored by hash only, so they are copied from ``candidate`` (the live
    project) when its file still has the recorded hash.
    """
    import io
    import tarfile

    commit = resolve(directory, reference)
    repo = directory / "repo.git"
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(_git(repo, "archive", "--format=tar", commit))) as archive:
        members = [m for m in archive.getmembers() if not m.name.startswith(MANIFEST_PATH.split("/")[0])]
        archive.extractall(target, members=members, filter="data")
    missing = []
    for item in json.loads(_git(repo, "show", f"{commit}:{MANIFEST_PATH}"))["large_files"]:
        source = (candidate / item["path"]) if candidate else None
        if source is not None and source.is_file() and source.stat().st_size == item["size"] and _sha256(source) == item["sha256"]:
            (target / item["path"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / item["path"])
        else:
            missing.append(item["path"])
    return missing


def diff(directory: Path, first: str, second: str, options: Sequence[str] = (), paths: Sequence[str] = ()
         ) -> str:
    repo = directory / "repo.git"
    return _git(repo, "diff", "--no-color", *options, resolve(directory, first), resolve(directory, second),
                "--", *paths).decode("utf-8", "replace")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect per-turn candidate snapshots of a build.")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="List the snapshots of a run")
    listing.add_argument("run", type=Path, help="run directory, its agent/ directory or agent/snapshots")
    compare = commands.add_parser("diff", help="Diff two snapshots (what changed from FIRST to SECOND)")
    compare.add_argument("run", type=Path)
    compare.add_argument("first", help="goal turn number (0 = before turn 1), label, 'latest' or commit")
    compare.add_argument("second")
    compare.add_argument("--stat", action="store_true", help="only summarize changed files")
    compare.add_argument("--name-status", action="store_true", help="only list changed paths")
    compare.add_argument("paths", nargs="*", help="limit the diff to these candidate paths")
    exporting = commands.add_parser("export", help="Write one snapshot's project to a directory")
    exporting.add_argument("run", type=Path)
    exporting.add_argument("reference", help="goal turn number, label, 'latest' or commit")
    exporting.add_argument("target", type=Path)
    args = parser.parse_args(argv)
    try:
        directory = snapshot_dir(args.run)
        if args.command == "list":
            for entry in _entries(directory):
                print(f"{entry['label']:<10} turn {entry['goal_turn']:>3}  run {entry.get('invocation', 1)}  "
                      f"{entry['commit'][:12]}  {entry['files']} files, {entry['large_files']} large  "
                      f"{entry['created_at']}")
            return 0
        if args.command == "export":
            run = args.run.resolve()
            live = run / "candidate" if (run / "candidate").is_dir() else None
            missing = export(directory, args.reference, args.target, live)
            for path in missing:
                print(f"not restored (large file changed since the snapshot): {path}", file=sys.stderr)
            return 0
        options = [*(["--stat"] if args.stat else []), *(["--name-status"] if args.name_status else [])]
        sys.stdout.write(diff(directory, args.first, args.second, options, args.paths))
        return 0
    except SnapshotError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
