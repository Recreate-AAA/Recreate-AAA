"""One recreation's settings in one file, ``work/NAME/recreate.toml``: the footage and every choice about the build.

    python -m recreate init NAME        write the file with every setting at its default
    python -m recreate check NAME       what the file still lacks, and what this machine lacks for it

The skill's setup fills the file in with the user; a file the user brings instead answers the same questions.
``prepare``, ``analyze``, ``build`` and ``continue`` read it when it is there: its settings become the command's
options, and an option typed on the command line wins. The file says what to build, never which agent builds it.
"""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path
from typing import Any

from recreate.project import emit, folder, load, save

FILE = "recreate.toml"
RECORDED = "recorded"       # the task's recordings/ folder the footage's original inputs are copied to
VIDEO = (".mp4", ".webm", ".mkv", ".mov")

TEMPLATE = '''# What to build and how: every setting of one recreation. Edit it, then `python -m recreate check {name}`.
# Left as it is, a setting keeps the default shown here.

[footage]
source = ""          # a YouTube / Bilibili / direct video link, or a video file. Only footage you own or may use
start = 0            # where the part starts, in seconds
end = 0              # where it ends, in seconds; 0 = the end of the video. 20 s to 3 min of continuous play builds best
inputs = ""          # the footage's original inputs: a recording folder (recording.mp4, input.jsonl,
                     # session_metadata.json). "" = there are none, and they are read from the footage
brief = ""           # one sentence on what you want from it: "the boss fight", "the chase as a playable level"

[options]
wiki = false         # Wiki research: the game's documented rules, numbers and maps go into the contract
game_name = ""       # the game's name, for Wiki research
tripo = false        # Tripo models for characters, weapons, vehicles and props (Tripo credits; needs a Tripo key)
reconstruct = ""     # "first" or "third": the place as Gaussian splats, seen in first or third person (needs inputs)
review = false       # strict completion: fresh reviewers judge each requirement (their tokens, every round)
audit = false        # contract audit: reviewers mark what the footage cannot show, before the build (their tokens)
render_kit = true    # physically based rendering, the material library and look fitting
target = 100         # percent of the requirements that must pass for the build to count as complete
'''

DEFAULTS: dict[str, dict[str, Any]] = {
    "footage": {"source": "", "start": 0, "end": 0, "inputs": "", "brief": ""},
    "options": {"wiki": False, "game_name": "", "tripo": False, "reconstruct": "", "review": False, "audit": False,
                "render_kit": True, "target": 100},
}
# What an option needs of the machine, by the name `recreate.doctor` checks it under.
OPTION_NEEDS = {"tripo": ("Tripo key",), "reconstruct": ("CV runtime", "splat trainer", "graphics card for replays")}
STAGES = ("prepare", "analyze", "build")       # doctor's routes every recreation goes through, by how they start


def path(name: str) -> Path:
    return folder(name) / FILE


def read(name: str) -> dict[str, dict[str, Any]]:
    """The file's settings over the defaults. Raises SystemExit for a file that is missing, not TOML, or that holds
    a setting this module does not know (a typo would otherwise silently keep the default)."""
    file = path(name)
    if not file.is_file():
        raise SystemExit(f"{file} is missing: run `python -m recreate init {name}`")
    try:
        given = tomllib.loads(file.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"{file} is not valid TOML: {exc}") from exc
    settings = {section: dict(values) for section, values in DEFAULTS.items()}
    for section, values in given.items():
        if section not in DEFAULTS or not isinstance(values, dict):
            raise SystemExit(f"{file}: [{section}] is not a section of this file ({', '.join(DEFAULTS)})")
        for key, value in values.items():
            if key not in DEFAULTS[section]:
                raise SystemExit(f"{file}: [{section}] has no setting `{key}` ({', '.join(DEFAULTS[section])})")
            default = DEFAULTS[section][key]
            number = isinstance(default, int) and not isinstance(default, bool)
            right = (isinstance(value, (int, float)) and not isinstance(value, bool)) if number else type(value) is type(default)
            if not right:
                raise SystemExit(f"{file}: [{section}] {key} = {value!r} should be "
                                 f"{'a number' if number else 'true or false' if isinstance(default, bool) else 'text in quotes'}")
            settings[section][key] = value
    return settings


def _is_link(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def _session_video(session: Path) -> Path | None:
    return next((p for p in sorted(session.glob("recording.*")) if p.suffix.lower() in VIDEO), None)


def source(settings: dict[str, dict[str, Any]]) -> str:
    """The video ``prepare`` takes: the given source, else the video of the recording folder."""
    footage = settings["footage"]
    if footage["source"] or not footage["inputs"]:
        return footage["source"]
    video = _session_video(Path(footage["inputs"]))
    return str(video) if video else ""


def problems(settings: dict[str, dict[str, Any]]) -> list[str]:
    """What the settings still lack or contradict, one line each; ``[]`` when a recreation can start from them."""
    footage, options = settings["footage"], settings["options"]
    found: list[str] = []
    if footage["inputs"]:
        session = Path(footage["inputs"])
        if not session.is_dir():
            found.append(f"footage.inputs: {session} is not a folder")
        else:
            trace = session / "input.jsonl"
            if not trace.is_file() or not trace.stat().st_size:
                found.append(f"footage.inputs: {session} has no input.jsonl with inputs in it")
            if not (session / "session_metadata.json").is_file():
                found.append(f"footage.inputs: {session} has no session_metadata.json")
            if not footage["source"] and _session_video(session) is None:
                found.append(f"footage.inputs: {session} has no recording.mp4, so footage.source must name the video")
    given = source(settings)
    if not given and not footage["inputs"]:
        found.append("footage.source: a link or a video file is needed")
    elif given and not _is_link(given) and not Path(given).is_file():
        found.append(f"footage.source: {given} is neither a link nor a video file")
    if footage["start"] < 0 or footage["end"] < 0 or (footage["end"] and footage["end"] <= footage["start"]):
        found.append("footage.start / footage.end: seconds, with end after start (end = 0 means the end of the video)")
    if not footage["brief"].strip():
        found.append("footage.brief: one sentence on what the user wants from this footage")
    if options["reconstruct"] not in ("", "first", "third"):
        found.append('options.reconstruct: "", "first" or "third"')
    elif options["reconstruct"] and not footage["inputs"]:
        found.append("options.reconstruct needs footage.inputs: the place is reconstructed from a recording with its inputs")
    if not 1 <= options["target"] <= 100:
        found.append("options.target: a percentage from 1 to 100")
    return found


def machine(settings: dict[str, dict[str, Any]], doctor: dict[str, Any]) -> list[str]:
    """What this machine lacks for these settings, from ``recreate.doctor.check``'s result: the stages every
    recreation goes through, and what the chosen options add."""
    checks, routes = doctor["checks"], doctor["routes"]
    optional = {name for names in OPTION_NEEDS.values() for name in names}
    missing = []
    for stage in STAGES:
        route = next((name for name in routes if name.startswith(stage)), None)
        if route and not routes[route]:
            why = "; ".join(f"{name}: {check['why']}" for name, check in checks.items()
                            if name not in optional and not check.get("ok") and check.get("why"))
            missing.append(f"{route}: {why or 'not ready'}")
    for option, names in OPTION_NEEDS.items():
        if settings["options"][option]:
            missing += [f"{name} (for options.{option}): {(checks.get(name) or {}).get('why') or 'not ready'}"
                        for name in names if not (checks.get(name) or {}).get("ok")]
    return missing


# What each command takes from the file -----------------------------------------------------------

def _flags(command: str, name: str, settings: dict[str, dict[str, Any]]) -> list[str]:
    footage, options = settings["footage"], settings["options"]
    switch = lambda flag, on: [flag] if on else []
    value = lambda flag, given: [flag, str(given)] if given not in ("", 0) else []
    if command == "prepare":
        return [source(settings), "--name", name, *value("--start", footage["start"]), *value("--end", footage["end"]),
                *value("--brief", footage["brief"].strip())]
    if command == "analyze":
        return [*switch("--wiki", options["wiki"]), *(value("--game-name", options["game_name"]) if options["wiki"] else []),
                *switch("--tripo", options["tripo"]), *switch("--audit", options["audit"])]
    if command == "build":
        return [*switch("--tripo", options["tripo"]), *value("--reconstruct", options["reconstruct"]),
                *switch("--review", options["review"]), *switch("--no-render-kit", not options["render_kit"]),
                "--target", str(options["target"])]
    return ["--target", str(options["target"])]                                                       # continue


def expand(command: str, argv: list[str]) -> list[str]:
    """``argv`` with the file's settings in front of what was typed, when NAME has a file; else ``argv`` as it is."""
    if not argv or argv[0].startswith("-"):
        return argv
    if command == "prepare":
        if "--name" in argv:                                   # prepare SOURCE --name NAME: everything is typed
            return argv
        name, typed = argv[0], argv[1:]
        settings = read(name)
        lacking = [p for p in problems(settings) if p.startswith("footage.")]
        if lacking:
            raise SystemExit(f"{path(name)} is not ready:\n  " + "\n  ".join(lacking))
        return [*_flags("prepare", name, settings), *typed]
    name = argv[0]
    try:
        file = path(name)
    except SystemExit:
        return argv
    return [name, *_flags(command, name, read(name)), *argv[1:]] if file.is_file() else argv


def attach_inputs(name: str) -> Path | None:
    """Copy the footage's original inputs into the task (``recordings/recorded``), where a build finds a recorded
    session. Returns the folder, or None when the file names no inputs."""
    if not path(name).is_file():
        return None
    session = read(name)["footage"]["inputs"]
    if not session:
        return None
    from recreate.pipeline import _task_root

    data = load(name)
    target = _task_root() / data["task_id"] / "recordings" / RECORDED
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(session, target)
    data.setdefault("source", {})["inputs"] = str(Path(session).resolve())
    save(name, data)
    return target


# Commands ------------------------------------------------------------------------------------------

def init(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        raise SystemExit("python -m recreate init NAME")
    file = path(argv[0])
    if file.is_file():
        raise SystemExit(f"{file} exists already")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(TEMPLATE.format(name=argv[0]), encoding="utf-8")
    emit({"settings": str(file), "next": f"fill it in, then python -m recreate check {argv[0]}"})
    return 0


def check(argv: list[str]) -> int:
    """``check NAME [--no-machine]``: the settings' problems and what the machine lacks for them. 0 when ready."""
    names = [a for a in argv if not a.startswith("-")]
    if len(names) != 1:
        raise SystemExit("python -m recreate check NAME [--no-machine]")
    settings = read(names[0])
    lacking = problems(settings)
    missing: list[str] = []
    if "--no-machine" not in argv:
        from recreate import doctor

        missing = machine(settings, doctor.check())
    ready = not lacking and not missing
    emit({"settings": str(path(names[0])), "problems": lacking, "machine": missing, "ready": ready,
          **({} if ready else {"next": "fix what is listed, then check again"})})
    return 0 if ready else 1


def prepare(argv: list[str]) -> int:
    from recreate import pipeline

    by_file = bool(argv) and not argv[0].startswith("-") and "--name" not in argv
    code = pipeline.prepare(expand("prepare", argv))
    if code == 0 and by_file and attach_inputs(argv[0]):
        print(f"the footage's original inputs are in the task as recordings/{RECORDED}", flush=True)
    return code


def analyze(argv: list[str]) -> int:
    from recreate import pipeline

    return pipeline.analyze(expand("analyze", argv))


def build(argv: list[str]) -> int:
    from recreate import pipeline

    return pipeline.build(expand("build", argv))


def continue_build(argv: list[str]) -> int:
    from recreate import pipeline

    return pipeline.continue_build(expand("continue", argv))
