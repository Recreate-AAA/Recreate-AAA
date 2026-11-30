from __future__ import annotations

import subprocess


def run_and_stream(cmd: list[str], cwd: str | None = None) -> tuple[list[str], int]:
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        cwd=cwd,
    )
    assert process.stdout is not None
    logs: list[str] = []
    for line in process.stdout:
        logs.append(line)
        print(line, end="", flush=True)
    return logs, process.wait()
