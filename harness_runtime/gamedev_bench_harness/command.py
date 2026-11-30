"""Shell-free command resolution shared by local harness plugins."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
import re
import shutil


PROMPT_TRANSPORTS = {"stdin", "argv_append", "argv_after_flag"}
CWD_BINDINGS = {"workspace", "argument"}


@dataclass(frozen=True, slots=True)
class ResolvedCommand:
    binary: str
    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str]
    stdin_payload: bytes | None


def bind_native_session(
    argv: tuple[str, ...] | list[str], session_id_flag: str, session_id: str
) -> tuple[str, ...]:
    """Bind one CLI turn to the Harness-owned native session identifier."""

    if not session_id_flag or not session_id:
        raise ValueError("native session id binding is incomplete")
    return (*argv, session_id_flag, session_id)


def resolve_command(
    *,
    binary: str,
    argv: tuple[str, ...] | list[str],
    prompt_transport: str,
    prompt_flag: str | None,
    cwd_binding: str,
    cwd_flag: str | None,
    workspace: Path,
    prompt: str,
    env: dict[str, str],
) -> ResolvedCommand:
    """Resolve structured Harness metadata without evaluating a shell command."""

    if not binary or prompt_transport not in PROMPT_TRANSPORTS or cwd_binding not in CWD_BINDINGS:
        raise ValueError("invalid harness command profile")
    resolved_workspace = workspace.resolve()
    args = list(argv)
    if not all(isinstance(value, str) for value in args):
        raise ValueError("harness argv must contain strings")

    if cwd_binding == "argument":
        if not cwd_flag:
            raise ValueError("argument cwd binding requires cwd_flag")
        args = [cwd_flag, str(resolved_workspace), *args]
    elif cwd_flag is not None:
        raise ValueError("workspace cwd binding cannot declare cwd_flag")

    stdin_payload = None
    if prompt_transport == "stdin":
        if prompt_flag is not None:
            raise ValueError("stdin prompt transport cannot declare prompt_flag")
        stdin_payload = prompt.encode("utf-8")
    elif prompt_transport == "argv_append":
        if prompt_flag is not None:
            raise ValueError("argv_append cannot declare prompt_flag")
        args.append(prompt)
    else:
        if not prompt_flag or prompt_flag not in args:
            raise ValueError("argv_after_flag requires a present prompt_flag")
        args.insert(args.index(prompt_flag) + 1, prompt)

    return ResolvedCommand(
        binary=binary,
        argv=tuple(args),
        cwd=resolved_workspace,
        env=dict(env),
        stdin_payload=stdin_payload,
    )


def resolve_harness_command(
    binary: str,
    argv: tuple[str, ...],
    env: dict[str, str],
) -> tuple[str, tuple[str, ...]]:
    """Resolve Windows script shims to their owned Node entry points."""

    if os.name != "nt":
        resolved = shutil.which(binary, path=env.get("PATH"))
        return (resolved or binary), argv
    if binary == "npx":
        shim = shutil.which("npx.cmd", path=env.get("PATH"))
        if shim is None:
            return binary, argv
        root = Path(shim).resolve().parent
        node = (root / "node.exe").resolve()
        entry = (root / "node_modules" / "npm" / "bin" / "npx-cli.js").resolve()
        if node.is_file() and entry.is_file():
            return str(node), (str(entry), *argv)
        return binary, argv
    if binary == "dsh":
        shim = shutil.which("dsh.cmd", path=env.get("PATH"))
        node = shutil.which("node.exe", path=env.get("PATH"))
        if shim is None or node is None:
            return binary, argv
        root = Path(shim).resolve().parent
        entry = (
            root / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
        ).resolve()
        if Path(node).is_file() and entry.is_file():
            return str(Path(node).resolve()), (str(entry), *argv)
        return binary, argv
    if binary not in {"cursor-agent", "agent"}:
        resolved = shutil.which(binary, path=env.get("PATH"))
        return (resolved or binary), argv
    local_app_data = env.get("LOCALAPPDATA")
    if not local_app_data:
        return binary, argv
    root = (Path(local_app_data) / "cursor-agent").resolve()
    versions = root / "versions"
    if not versions.is_dir():
        return binary, argv
    candidates = sorted(
        (
            path
            for path in versions.iterdir()
            if path.is_dir()
            and re.fullmatch(
                r"\d{4}\.\d{1,2}\.\d{1,2}(?:-\d{2}-\d{2}-\d{2})?-[a-f0-9]+",
                path.name,
            )
        ),
        key=lambda path: path.name,
        reverse=True,
    )
    for version in candidates:
        node = version / "node.exe"
        entry = version / "index.js"
        if node.is_file() and entry.is_file():
            return str(node.resolve()), (str(entry.resolve()), *argv)
    return binary, argv


__all__ = [
    "CWD_BINDINGS",
    "PROMPT_TRANSPORTS",
    "ResolvedCommand",
    "bind_native_session",
    "resolve_command",
    "resolve_harness_command",
]
