"""python -m recreate COMMAND ...: see recreate/__init__.py and skills/recording-to-game/SKILL.md."""

from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "doctor": ("recreate.doctor", "main"),
    "init": ("recreate.config", "init"),
    "check": ("recreate.config", "check"),
    "prepare": ("recreate.config", "prepare"),          # these four take their options from work/NAME/recreate.toml
    "look": ("recreate.look", "main"),
    "analyze": ("recreate.config", "analyze"),
    "build": ("recreate.config", "build"),
    "continue": ("recreate.config", "continue_build"),
    "cancel": ("recreate.pipeline", "cancel"),
    "status": ("recreate.pipeline", "status"),
    "deliver": ("recreate.deliver", "main"),
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        import recreate

        print(recreate.__doc__)
        return 2
    module, function = COMMANDS[sys.argv[1]]
    return getattr(importlib.import_module(module), function)(sys.argv[2:])


if __name__ == "__main__":
    raise SystemExit(main())
