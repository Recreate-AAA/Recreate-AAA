"""Reusable offline Node toolchain vended into a sandboxed agent workspace.

The exact-root Codex sandbox denies every host path outside the candidate
directory and disables the network, so an agent that is expected to build a web
game needs its whole toolchain inside the workspace.  This module builds that
toolchain once per specification on the curator side (where the network is
allowed), binds it to a content digest, and copies it into a candidate on
demand.

Only digests, versions, and booleans are meant to leave this module; host paths
stay internal so they never reach an attestation.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from bench_builder.util.digest import json_digest, named_bytes_digest


TOOLCHAIN_SCHEMA = "program-bench.agent-toolchain.v1"
TOOLCHAIN_LOCK_NAME = "toolchain.lock.json"
TOOLCHAIN_DIR_NAME = "agent-toolchain"
#: Exact npm pins.  ``playwright-core`` must stay compatible with the Chromium
#: headless shell revision already present in the host Playwright cache.
TOOLCHAIN_DEPENDENCIES: Mapping[str, str] = {
    "playwright-core": "1.62.0",
    "pngjs": "7.0.0",
    "three": "0.185.1",
    "vite": "8.2.1",
}
_NODE_VERSION_RE = re.compile(r"v(\d+\.\d+\.\d+)")
_REVISION_RE = re.compile(r"[0-9]{3,6}\Z")
_WINDOWS_NODE_DIST_FILES = ("node.exe", "npm", "npm.cmd", "npx", "npx.cmd")
_POSIX_NODE_DIST_FILES = ("node", "npm", "npx")
_NPM_INSTALL_TIMEOUT = 900
_Runner = Callable[..., subprocess.CompletedProcess[str]]


class AgentToolchainError(RuntimeError):
    """Raised when the offline agent toolchain cannot be built or verified."""


@dataclass(frozen=True)
class AgentToolchain:
    """A verified, content-bound toolchain template ready to be copied."""

    root: Path
    node_version: str
    chromium_revision: str
    godot_version: str | None
    dependencies: Mapping[str, str]
    spec_sha256: str
    toolchain_sha256: str
    lock: Mapping[str, Any]

    @property
    def node_dir(self) -> Path:
        return self.root / "node"

    @property
    def node_executable(self) -> Path:
        return self.node_dir / ("node.exe" if os.name == "nt" else "node")

    @property
    def node_modules(self) -> Path:
        return self.root / "node_modules"

    @property
    def browsers_root(self) -> Path:
        return self.root / "browsers"

    @property
    def chromium_executable(self) -> Path:
        return chromium_executable(self.root, self.chromium_revision)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": TOOLCHAIN_SCHEMA,
            "node_version": self.node_version,
            "chromium_revision": self.chromium_revision,
            "godot_version": self.godot_version,
            "dependencies": dict(self.dependencies),
            "spec_sha256": self.spec_sha256,
            "toolchain_sha256": self.toolchain_sha256,
        }


def chromium_executable(toolchain_root: Path, revision: str) -> Path:
    """Return the headless-shell path inside a template or materialized copy."""

    browser_root = (
        Path(toolchain_root)
        / "browsers"
        / f"chromium_headless_shell-{revision}"
    )
    candidates = (
        browser_root / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
        browser_root / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell",
        browser_root / "chrome-headless-shell-mac-x64" / "chrome-headless-shell",
        browser_root / "chrome-headless-shell-linux64" / "chrome-headless-shell",
    )
    return next((path for path in candidates if path.is_file()), candidates[0])


def _io_path(path: Path) -> Path:
    """Use Win32 extended-length syntax so deep node_modules stay traversable."""

    if sys.platform != "win32":
        return path
    value = str(path if path.is_absolute() else path.absolute())
    if value.startswith("\\\\?\\"):
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def _is_link_or_reparse(path: Path) -> bool:
    try:
        metadata = _io_path(path).lstat()
    except OSError as exc:
        raise AgentToolchainError(f"cannot inspect toolchain entry: {exc}") from exc
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    attributes = getattr(metadata, "st_file_attributes", 0)
    return stat.S_ISLNK(metadata.st_mode) or bool(attributes & reparse_flag)


def _reject_links(root: Path, *, label: str) -> None:
    if _is_link_or_reparse(root):
        raise AgentToolchainError(f"{label} must not be a link or reparse point")
    if not _io_path(root).is_dir():
        return
    items = list(_io_path(root).rglob("*"))
    if os.name == "nt":
        with ThreadPoolExecutor(max_workers=min(16, max(1, len(items)))) as pool:
            inspected = pool.map(_is_link_or_reparse, items)
            checks = zip(items, inspected)
            for item, is_link in checks:
                if is_link:
                    raise AgentToolchainError(
                        f"{label} contains an escaping link or reparse point"
                    )
        return
    for item in items:
        if _is_link_or_reparse(item):
            if os.name == "nt" or not item.resolve().is_relative_to(root.resolve()):
                raise AgentToolchainError(
                    f"{label} contains an escaping link or reparse point"
                )


def _copytree_isolated(source: Path, destination: Path, *, symlinks: bool) -> Path:
    """Copy a verified tree without sharing writable file identity.

    Windows serializes ``shutil.copytree`` across thousands of Node and
    Chromium files. Parallel independent copies avoid that startup bottleneck
    while retaining the per-run isolation that hard links would violate.
    """

    if os.name != "nt":
        return shutil.copytree(source, destination, symlinks=symlinks)
    source_root = _io_path(source)
    target_root = _io_path(destination)
    entries = list(source_root.rglob("*"))
    directories = [entry for entry in entries if entry.is_dir()]
    files = [entry for entry in entries if entry.is_file()]
    target_root.mkdir(parents=True, exist_ok=False)
    for directory in directories:
        (target_root / directory.relative_to(source_root)).mkdir(
            parents=True, exist_ok=True
        )

    def copy_file(source_file: Path) -> None:
        shutil.copy2(
            source_file,
            target_root / source_file.relative_to(source_root),
        )

    def copy_directory_metadata(source_directory: Path) -> None:
        shutil.copystat(
            source_directory,
            target_root / source_directory.relative_to(source_root),
            follow_symlinks=False,
        )

    with ThreadPoolExecutor(max_workers=min(16, max(1, len(files)))) as pool:
        for _ in pool.map(copy_file, files):
            pass
        for _ in pool.map(
            copy_directory_metadata,
            [*reversed(directories), source_root],
        ):
            pass
    return destination


def _tree_files(root: Path, *, exclude: Sequence[str] = ()) -> list[Path]:
    io_root = _io_path(root)
    excluded = {name.casefold() for name in exclude}
    files = [
        item
        for item in io_root.rglob("*")
        if item.is_file()
        and not (
            excluded
            and excluded.intersection(
                part.casefold() for part in item.relative_to(io_root).parts
            )
        )
    ]
    return sorted(files, key=lambda item: item.relative_to(io_root).as_posix())


def tree_sha256(
    root: Path,
    *,
    exclude: Sequence[str] = (),
    prefetch: bool = False,
) -> str:
    """Digest a tree with the governed ``<relative path>\\0<bytes>\\0`` layout."""

    io_root = _io_path(Path(root))
    files = _tree_files(Path(root), exclude=exclude)
    if prefetch and os.name == "nt" and files:

        def prefetch_file(path: Path) -> None:
            with path.open("rb") as source:
                for _chunk in iter(lambda: source.read(4 * 1024 * 1024), b""):
                    pass

        with ThreadPoolExecutor(max_workers=min(16, len(files))) as pool:
            for _ in pool.map(prefetch_file, files):
                pass
    return named_bytes_digest(
        (path.relative_to(io_root).as_posix(), path) for path in files
    )


def toolchain_spec(*, include_godot: bool = False) -> dict[str, Any]:
    """Return the version-free part of the specification this host must satisfy."""

    return {
        "schema": TOOLCHAIN_SCHEMA,
        "dependencies": dict(TOOLCHAIN_DEPENDENCIES),
        "layout": [
            "node",
            "node_modules",
            "browsers",
            *(("godot",) if include_godot else ()),
        ],
        "browser": "chromium_headless_shell",
        "platform": f"{sys.platform}-{platform.machine().casefold()}",
    }


def _spec_sha256(*, node_version: str, godot_version: str | None = None) -> str:
    return json_digest(
        {
            **toolchain_spec(include_godot=godot_version is not None),
            "node_version": node_version,
            "godot_version": godot_version,
        }
    )


def _host_godot() -> tuple[Path, str, Path]:
    executable = shutil.which("godot") or shutil.which("godot-mono")
    if executable is None:
        raise AgentToolchainError("Godot 4.7.1 is required for a Godot agent toolchain")
    binary = Path(executable).resolve()
    completed = subprocess.run(
        (str(binary), "--version"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        shell=False,
    )
    version = (completed.stdout or completed.stderr).strip()
    if completed.returncode or not version.startswith("4.7.1.stable"):
        raise AgentToolchainError(
            f"Godot 4.7.1.stable is required; found {version or 'unknown'}"
        )
    if sys.platform == "darwin":
        templates_root = (
            Path.home()
            / "Library"
            / "Application Support"
            / "Godot"
            / "export_templates"
            / "4.7.1.stable"
        )
    elif os.name == "nt":
        appdata = os.environ.get("APPDATA")
        templates_root = (
            Path(appdata) / "Godot" / "export_templates" / "4.7.1.stable"
            if appdata
            else Path()
        )
    else:
        templates_root = (
            Path.home()
            / ".local"
            / "share"
            / "godot"
            / "export_templates"
            / "4.7.1.stable"
        )
    if not (templates_root / "web_nothreads_release.zip").is_file():
        raise AgentToolchainError("matching Godot 4.7.1 Web export templates are missing")
    return binary, version, templates_root


def _copy_godot(staging: Path, binary: Path, templates: Path) -> None:
    root = staging / "godot"
    root.mkdir()
    name = "godot.exe" if os.name == "nt" else "godot"
    shutil.copy2(binary, root / name)
    destination = root / "data" / "export_templates" / "4.7.1.stable"
    destination.parent.mkdir(parents=True)
    _copytree_isolated(templates, destination, symlinks=False)


def _host_node_distribution(project_root: Path) -> Path:
    candidates: list[Path] = []
    vendored = project_root / ".node" / "node.exe"
    if vendored.is_file():
        candidates.append(vendored)
    vendored_posix = project_root / ".node" / "bin" / "node"
    if vendored_posix.is_file():
        candidates.append(vendored_posix)
    discovered = shutil.which("node")
    if discovered:
        candidates.append(Path(discovered))
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file() and not _is_link_or_reparse(resolved.parent):
            return resolved.parent
    raise AgentToolchainError("a host Node.js distribution is required")


def _host_node_version(node_executable: Path, *, runner: _Runner) -> str:
    completed = runner(
        [str(node_executable), "--version"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        shell=False,
    )
    match = _NODE_VERSION_RE.search(f"{completed.stdout}\n{completed.stderr}")
    if completed.returncode != 0 or match is None:
        raise AgentToolchainError("host Node.js version could not be resolved")
    return match.group(1)


def _npm_environment(cache_root: Path) -> dict[str, str]:
    home = cache_root / "home"
    cache = cache_root / "npm-cache"
    home.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    environment: dict[str, str] = {}
    for name in ("COMSPEC", "PATH", "PATHEXT", "SYSTEMROOT", "TEMP", "TMP", "WINDIR"):
        value = os.environ.get(name)
        if value:
            environment[name] = value
    environment.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "NPM_CONFIG_AUDIT": "false",
            "NPM_CONFIG_CACHE": str(cache),
            "NPM_CONFIG_FUND": "false",
            "NPM_CONFIG_UPDATE_NOTIFIER": "false",
            "NPM_CONFIG_USERCONFIG": os.devnull,
        }
    )
    return environment


def _copy_node_distribution(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    names = _WINDOWS_NODE_DIST_FILES if os.name == "nt" else _POSIX_NODE_DIST_FILES
    for name in names:
        candidate = source / name
        if not candidate.is_file():
            if name in {"node.exe", "node"}:
                raise AgentToolchainError("host Node.js executable is unavailable")
            continue
        shutil.copy2(candidate.resolve(), destination / name)
    npm_candidates = (
        source / "node_modules" / "npm",
        source.parent / "lib" / "node_modules" / "npm",
    )
    npm_package = next((path for path in npm_candidates if path.is_dir()), npm_candidates[0])
    if npm_package.is_dir():
        _reject_links(npm_package, label="host npm package")
        _copytree_isolated(
            _io_path(npm_package),
            _io_path(destination / "node_modules" / "npm"),
            symlinks=False,
        )


def _install_dependencies(
    staging: Path,
    *,
    node_executable: Path,
    cache_root: Path,
    runner: _Runner,
) -> None:
    manifest = {
        "name": "gbb-agent-toolchain",
        "version": "0.0.0",
        "private": True,
        "dependencies": dict(TOOLCHAIN_DEPENDENCIES),
    }
    (staging / "package.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    npm_cli = node_executable.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    if not npm_cli.is_file():
        raise AgentToolchainError("vendored npm CLI is unavailable")
    completed = runner(
        [
            str(node_executable),
            str(npm_cli),
            "install",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--loglevel=error",
        ],
        cwd=str(staging),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_NPM_INSTALL_TIMEOUT,
        check=False,
        shell=False,
        env=_npm_environment(cache_root),
    )
    if completed.returncode != 0:
        raise AgentToolchainError(
            "agent toolchain dependency installation failed: "
            + (completed.stderr or completed.stdout or "").strip()[-500:]
        )
    if not (staging / "package-lock.json").is_file():
        raise AgentToolchainError("agent toolchain dependency lock was not produced")
    for name in TOOLCHAIN_DEPENDENCIES:
        if not (staging / "node_modules" / name).is_dir():
            raise AgentToolchainError(f"agent toolchain dependency is missing: {name}")


def _installed_versions(staging: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in sorted(TOOLCHAIN_DEPENDENCIES):
        manifest = staging / "node_modules" / name / "package.json"
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AgentToolchainError(
                f"agent toolchain dependency manifest is unreadable: {name}"
            ) from exc
        version = str(payload.get("version") or "")
        if version != TOOLCHAIN_DEPENDENCIES[name]:
            raise AgentToolchainError(
                f"agent toolchain dependency version drifted: {name}"
            )
        versions[name] = version
    return versions


def _chromium_revision(staging: Path) -> str:
    browsers = staging / "node_modules" / "playwright-core" / "browsers.json"
    try:
        payload = json.loads(browsers.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentToolchainError("Playwright browser registry is unreadable") from exc
    entries = payload.get("browsers") if isinstance(payload, Mapping) else None
    if not isinstance(entries, list):
        raise AgentToolchainError("Playwright browser registry is invalid")
    for entry in entries:
        if isinstance(entry, Mapping) and entry.get("name") == "chromium-headless-shell":
            revision = str(entry.get("revision") or "")
            if not _REVISION_RE.fullmatch(revision):
                raise AgentToolchainError("Chromium headless shell revision is invalid")
            return revision
    raise AgentToolchainError("Playwright browser registry has no headless shell")


def _host_browser_root(revision: str) -> Path:
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    roots: list[Path] = []
    if configured:
        roots.append(Path(configured))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "ms-playwright")
    if sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    elif os.name != "nt":
        roots.append(Path.home() / ".cache" / "ms-playwright")
    for root in roots:
        candidate = root / f"chromium_headless_shell-{revision}"
        if (candidate / "INSTALLATION_COMPLETE").is_file():
            return candidate
    raise AgentToolchainError(
        "host Playwright Chromium headless shell "
        f"revision {revision} is not installed"
    )


def _copy_browser(staging: Path, revision: str) -> None:
    source = _host_browser_root(revision)
    _reject_links(source, label="host Chromium headless shell")
    destination = staging / "browsers" / f"chromium_headless_shell-{revision}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    _copytree_isolated(_io_path(source), _io_path(destination), symlinks=False)
    if not chromium_executable(staging, revision).is_file():
        raise AgentToolchainError("copied Chromium headless shell is incomplete")


def _write_lock(staging: Path, payload: Mapping[str, Any]) -> None:
    (staging / TOOLCHAIN_LOCK_NAME).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _load_lock(root: Path) -> dict[str, Any] | None:
    lock = root / TOOLCHAIN_LOCK_NAME
    if not lock.is_file() or _is_link_or_reparse(lock):
        return None
    try:
        payload = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _toolchain_from_lock(root: Path, payload: Mapping[str, Any]) -> AgentToolchain | None:
    dependencies = payload.get("dependencies")
    if (
        payload.get("schema") != TOOLCHAIN_SCHEMA
        or not isinstance(dependencies, Mapping)
        or dict(dependencies) != dict(TOOLCHAIN_DEPENDENCIES)
        or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("toolchain_sha256") or ""))
    ):
        return None
    node_version = str(payload.get("node_version") or "")
    revision = str(payload.get("chromium_revision") or "")
    godot_version = str(payload.get("godot_version") or "") or None
    if not _NODE_VERSION_RE.fullmatch(f"v{node_version}") or not _REVISION_RE.fullmatch(revision):
        return None
    if payload.get("spec_sha256") != _spec_sha256(
        node_version=node_version, godot_version=godot_version
    ):
        return None
    toolchain = AgentToolchain(
        root=root,
        node_version=node_version,
        chromium_revision=revision,
        godot_version=godot_version,
        dependencies=dict(dependencies),
        spec_sha256=str(payload["spec_sha256"]),
        toolchain_sha256=str(payload["toolchain_sha256"]),
        lock=dict(payload),
    )
    if not toolchain.node_executable.is_file() or not toolchain.chromium_executable.is_file():
        return None
    if godot_version is not None and not (
        root / "godot" / ("godot.exe" if os.name == "nt" else "godot")
    ).is_file():
        return None
    if (
        tree_sha256(
            root,
            exclude=(TOOLCHAIN_LOCK_NAME,),
            prefetch=os.name == "nt",
        )
        != toolchain.toolchain_sha256
    ):
        return None
    return toolchain


def ensure_agent_toolchain(
    *,
    root: Path | str,
    project_root: Path | str,
    runner: _Runner = subprocess.run,
    rebuild: bool = False,
    include_godot: bool = False,
) -> AgentToolchain:
    """Return a verified toolchain template, building it once when required.

    ``root`` is the mutable output directory that owns the template cache and the
    npm cache; ``project_root`` is only used to prefer a repository-vendored Node
    distribution over the one on ``PATH``.
    """

    cache_root = Path(root).resolve()
    node_distribution = _host_node_distribution(Path(project_root).resolve())
    node_name = "node.exe" if os.name == "nt" else "node"
    node_version = _host_node_version(node_distribution / node_name, runner=runner)
    godot: tuple[Path, str, Path] | None = _host_godot() if include_godot else None
    godot_version = godot[1] if godot else None
    spec_sha256 = _spec_sha256(
        node_version=node_version, godot_version=godot_version
    )
    template_root = cache_root / TOOLCHAIN_DIR_NAME / spec_sha256
    if template_root.is_dir() and not rebuild:
        payload = _load_lock(template_root)
        if payload is not None:
            existing = _toolchain_from_lock(template_root, payload)
            if existing is not None:
                return existing
    template_root.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=f".{spec_sha256[:12]}-", dir=template_root.parent)
    )
    retired = template_root.parent / f".retired-{uuid.uuid4().hex[:12]}"
    try:
        _copy_node_distribution(node_distribution, staging / "node")
        node_executable = staging / "node" / node_name
        _install_dependencies(
            staging,
            node_executable=node_executable,
            cache_root=cache_root / "lite-runtime",
            runner=runner,
        )
        versions = _installed_versions(staging)
        revision = _chromium_revision(staging)
        _copy_browser(staging, revision)
        if godot is not None:
            _copy_godot(staging, godot[0], godot[2])
        _reject_links(staging, label="agent toolchain template")
        digest = tree_sha256(
            staging,
            exclude=(TOOLCHAIN_LOCK_NAME,),
            prefetch=os.name == "nt",
        )
        payload = {
            "schema": TOOLCHAIN_SCHEMA,
            "platform": toolchain_spec()["platform"],
            "node_version": node_version,
            "chromium_revision": revision,
            "godot_version": godot_version,
            "dependencies": versions,
            "spec_sha256": spec_sha256,
            "toolchain_sha256": digest,
        }
        _write_lock(staging, payload)
        if template_root.exists():
            template_root.replace(retired)
        staging.replace(template_root)
        toolchain = _toolchain_from_lock(template_root, payload)
        if toolchain is None:
            raise AgentToolchainError("agent toolchain template failed verification")
        return toolchain
    finally:
        shutil.rmtree(_io_path(staging), ignore_errors=True)
        shutil.rmtree(_io_path(retired), ignore_errors=True)


def materialize_agent_toolchain(
    toolchain: AgentToolchain,
    destination: Path | str,
) -> str:
    """Copy a verified template into a candidate workspace and rebind its digest."""

    target = Path(destination)
    if target.exists():
        raise AgentToolchainError("agent toolchain destination already exists")
    target_browser = chromium_executable(target, toolchain.chromium_revision)
    if sys.platform == "win32" and len(str(target_browser.absolute())) >= 260:
        raise AgentToolchainError(
            "agent browser launch path exceeds the Windows limit; use a shorter run root"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    _copytree_isolated(
        _io_path(toolchain.root),
        _io_path(target),
        symlinks=os.name != "nt",
    )
    _reject_links(target, label="materialized agent toolchain")
    digest = tree_sha256(
        target,
        exclude=(TOOLCHAIN_LOCK_NAME,),
        prefetch=os.name == "nt",
    )
    if digest != toolchain.toolchain_sha256:
        raise AgentToolchainError("materialized agent toolchain does not match its template")
    # A normal ``Path.is_file`` silently returns False once the browser path
    # crosses legacy MAX_PATH.  Candidate run directories are much deeper than
    # the shared template, so the exact same verified browser passed readiness
    # and then appeared absent only after materialization.  Use the extended
    # Win32 form consistently with copy and digest traversal.
    if not _io_path(chromium_executable(target, toolchain.chromium_revision)).is_file():
        raise AgentToolchainError("materialized agent toolchain has no browser")
    return digest


def materialize_project_dependencies(
    toolchain: AgentToolchain,
    destination: Path | str,
) -> str:
    """Prepare the project's offline ``node_modules`` before the Agent starts."""

    target = Path(destination)
    if target.exists():
        raise AgentToolchainError("project dependencies destination already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    _copytree_isolated(
        _io_path(toolchain.node_modules),
        _io_path(target),
        symlinks=os.name != "nt",
    )
    _reject_links(target, label="materialized project dependencies")
    source_digest = tree_sha256(toolchain.node_modules)
    digest = tree_sha256(target, prefetch=os.name == "nt")
    if digest != source_digest:
        raise AgentToolchainError("materialized project dependencies do not match the toolchain")
    return digest


HARNESS_SCRIPTS_ROOT = Path(__file__).resolve().parent / "harness_scripts"
HARNESS_SCRIPT_FILES = (
    "workspace_probe.mjs",
    "chromium_client.py",
)


def harness_scripts_sha256() -> str:
    """Digest host-owned probes and the bounded workspace broker client."""

    return named_bytes_digest(
        (name, HARNESS_SCRIPTS_ROOT / name) for name in HARNESS_SCRIPT_FILES
    )


__all__ = [
    "HARNESS_SCRIPT_FILES",
    "HARNESS_SCRIPTS_ROOT",
    "TOOLCHAIN_DEPENDENCIES",
    "TOOLCHAIN_LOCK_NAME",
    "TOOLCHAIN_SCHEMA",
    "AgentToolchain",
    "AgentToolchainError",
    "harness_scripts_sha256",
    "chromium_executable",
    "ensure_agent_toolchain",
    "materialize_project_dependencies",
    "materialize_agent_toolchain",
    "toolchain_spec",
    "tree_sha256",
]
