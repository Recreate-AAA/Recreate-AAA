"""One recreation's settings in one file, ``recreate.toml`` at the repository root: the footage and every choice
about the build, where the user sees it first. It holds the recreation this checkout works on (``name`` at its
top); another one's file waits in ``work/NAME/recreate.toml`` until ``init NAME`` brings it back.

    python -m recreate init NAME        start NAME: the root file with every question unanswered ("?"), the
                                        recreation it held put away in work/
    python -m recreate check [NAME]     the current settings, what is unanswered, what this machine lacks, what next
    python -m recreate confirm NAME     the user's go-ahead for the file as it stands

The user answers the questions; the agent asks them and writes the answers in. Setup is a gate, not advice:
``prepare`` refuses while a footage question is unanswered, and ``analyze`` and ``build`` refuse until every
question is answered and ``confirm`` recorded the user's yes to the file as it is now (a change afterwards needs a
new yes). A request sent from the page is the user's own choice and passes the gate. The settings become the
command's options, and an option typed on the command line wins. The file says what to build, never which agent
builds it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from recreate.project import ROOT, emit, folder, load, save

FILE = "recreate.toml"
ACTIVE = ROOT / FILE           # the recreation this checkout works on, where the user sees it first
CONFIRMED = "confirmed.json"   # in work/NAME/: the fingerprint of the settings the user said yes to
UNANSWERED = "?"               # a question's value until the user has answered it
RECORDED = "recorded"       # the task's recordings/ folder the footage's original inputs are copied to
VIDEO = (".mp4", ".webm", ".mkv", ".mov")

TEMPLATE = '''# What to build and how: every setting of the recreation this checkout works on. Its work goes to work/{name}/.
# "?" is a question the user has not answered yet. Only the user answers it: ask, then write the answer in.
# `python -m recreate check` shows this file and what is left. `analyze` and `build` start only when nothing is
# left and the user said yes to the whole file (`python -m recreate confirm {name}`).
# `python -m recreate init OTHER` starts another recreation: this file then waits in work/{name}/recreate.toml.

name = "{name}"

[footage]
source = "?"         # a YouTube / Bilibili / direct video link, or a video file.
start = "?"          # where the part starts, in seconds
end = "?"            # where it ends, in seconds; 0 = the end of the video. 20 s to 3 min of continuous play builds best
inputs = "?"         # the footage's original inputs: a recording folder (recording.mp4, input.jsonl,
                     # session_metadata.json). "" = there are none, and they are read from the footage
brief = ""           # not asked: the goal is the pipeline's own, the part recreated as the original game. Text here
                     # goes to the analysis as the editable gameplay brief, for a note the footage does not show

[options]
wiki = "?"           # true / false. Wiki research: the game's documented rules, numbers and maps go into the contract
game_name = ""       # the game's name, for Wiki research
tripo = "?"          # true / false. Tripo models for characters, weapons, vehicles and props (Tripo credits; a key)
tripo_budget = 1000  # the most Tripo credits this recreation may spend; the user's yes covers spending up to it,
                     # so the build never stops to ask, and the Tripo tools refuse past it
gaussian_splat_reconstruct = "?"  # "first", "third" or "" (none): the place as Gaussian splats, seen in first
                                  # or third person (needs inputs)
review = "?"         # true / false. Strict completion: your subagents mark what the footage cannot show before the
                     # build, then fresh ones decide completion on replays, not your own record (your tokens, each round)
render_kit = true    # physically based rendering, the material library and look fitting (on unless the user says no)
target = "?"         # percent of the requirements that must pass for the build to count as complete (usually 100)
'''

# Every question setup asks, by setting. A setting not here (game_name, render_kit) has a default that is not a
# question. A question is answered when the file holds it with a value other than "?": a file the user brings
# answers the questions it names, and the rest are asked.
QUESTIONS: dict[str, str] = {
    "footage.source": "Which footage: a YouTube, Bilibili or direct video link, or a video file?",
    "footage.start": "Which part: where does it start, in seconds?",
    "footage.end": "Which part: where does it end, in seconds (0 = the end of the video)?",
    "footage.inputs": "Are the original keyboard, mouse or gamepad inputs recorded with this footage? "
                      "Their recording folder, or none",
    "options.wiki": "Wiki research: the game's documented rules, numbers and maps in the contract?",
    "options.tripo": "Tripo models for characters, weapons, vehicles and props (Tripo credits)?",
    "options.gaussian_splat_reconstruct": "Gaussian splat reconstruction of the place: first person, third "
                                          "person, or none (needs the original inputs)?",
    "options.review": "Strict completion: fresh reviewers decide when the build is complete (more tokens)?",
    "options.target": "How complete: what percent of the requirements must pass (usually 100)?",
}

DEFAULTS: dict[str, dict[str, Any]] = {
    "footage": {"source": "", "start": 0, "end": 0, "inputs": "", "brief": ""},
    "options": {"wiki": False, "game_name": "", "tripo": False, "tripo_budget": 1000, "gaussian_splat_reconstruct": "", "review": False,
                "render_kit": True, "target": 100},
}
# What an option needs of the machine, by the name `recreate.doctor` checks it under.
OPTION_NEEDS = {"tripo": ("Tripo key",), "gaussian_splat_reconstruct": ("CV runtime", "splat trainer", "graphics card for replays")}
STAGES = ("prepare", "analyze", "build")       # doctor's routes every recreation goes through, by how they start


def active() -> str | None:
    """The recreation the root's ``recreate.toml`` holds, or None when there is no such file."""
    if not ACTIVE.is_file():
        return None
    try:
        name = tomllib.loads(ACTIVE.read_text(encoding="utf-8")).get("name")
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"{ACTIVE} is not valid TOML: {exc}") from exc
    if not isinstance(name, str) or not name:
        raise SystemExit(f'{ACTIVE}: `name = "..."` at its top names the recreation it holds')
    folder(name)                                                  # a name the work folder can take
    return name


def path(name: str) -> Path:
    """NAME's settings: the root file while it holds NAME, else the one waiting in ``work/NAME/``."""
    return ACTIVE if active() == folder(name).name else folder(name) / FILE


def _given(name: str) -> dict[str, Any]:
    file = path(name)
    if not file.is_file():
        raise SystemExit(f"{file} is missing: run `python -m recreate init {name}`, then ask the user its questions")
    try:
        return tomllib.loads(file.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"{file} is not valid TOML: {exc}") from exc


def read(name: str) -> dict[str, dict[str, Any]]:
    """The file's settings over the defaults; an unanswered question ("?") keeps its default here, and
    ``unanswered`` names it. Raises SystemExit for a file that is missing, not TOML, or that holds a setting this
    module does not know (a typo would otherwise silently keep the default)."""
    file = path(name)
    given = _given(name)
    settings = {section: dict(values) for section, values in DEFAULTS.items()}
    for section, values in given.items():
        if section == "name" and isinstance(values, str):          # which recreation the file holds
            continue
        if section not in DEFAULTS or not isinstance(values, dict):
            raise SystemExit(f"{file}: [{section}] is not a section of this file ({', '.join(DEFAULTS)})")
        for key, value in values.items():
            if key not in DEFAULTS[section]:
                raise SystemExit(f"{file}: [{section}] has no setting `{key}` ({', '.join(DEFAULTS[section])})")
            if value == UNANSWERED and f"{section}.{key}" in QUESTIONS:
                continue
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
    if options["gaussian_splat_reconstruct"] not in ("", "first", "third"):
        found.append('options.gaussian_splat_reconstruct: "", "first" or "third"')
    elif options["gaussian_splat_reconstruct"] and not footage["inputs"]:
        found.append("options.gaussian_splat_reconstruct needs footage.inputs: the place is reconstructed from a recording with its inputs")
    if options["tripo"] and not options["tripo_budget"] > 0:
        found.append("options.tripo_budget: the Tripo credits this recreation may spend, more than 0")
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


# The gate: the user's answers, and their yes ------------------------------------------------------

def unanswered(name: str) -> list[str]:
    """The questions the file does not answer yet ("?" or left out), in the order setup asks them. The
    reconstruction is not a question when the user said there are no original inputs: it needs them."""
    given = _given(name)
    left = []
    for question in QUESTIONS:
        section, key = question.split(".")
        value = (given.get(section) or {}).get(key, UNANSWERED)
        if value == UNANSWERED:
            left.append(question)
    if "footage.inputs" not in left and (given.get("footage") or {}).get("inputs") == "":
        left = [q for q in left if q != "options.gaussian_splat_reconstruct"]
    return left


def _open(name: str, settings: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
    """The unanswered questions, and the settings' problems except those of a question still unanswered."""
    left = unanswered(name)
    return left, [p for p in problems(settings) if p.split(":")[0].split(" ")[0] not in left]


def _fingerprint(settings: dict[str, dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()


def confirmation(name: str, settings: dict[str, dict[str, Any]]) -> str:
    """``confirmed`` when the user said yes to these very settings, ``changed`` when they said yes to others,
    else ``no``."""
    file = folder(name) / CONFIRMED
    if not file.is_file():
        return "no"
    try:
        said = json.loads(file.read_text(encoding="utf-8")).get("fingerprint")
    except (OSError, ValueError):
        return "no"
    return "confirmed" if said == _fingerprint(settings) else "changed"


def _asked_on_page(command: str, name: str) -> bool:
    """Whether the page sent this step for this recreation and it is not finished: the user chose it there."""
    from recreate import inbox

    return any(r["kind"] == command and r.get("name") == name and r["status"] in ("queued", "taken")
               for r in inbox.requests())


def _not_done(name: str, lines: list[str], what: str) -> SystemExit:
    return SystemExit(
        f"Setup of {name} is not done, so nothing is {what}.\n  " + "\n  ".join(lines) + "\n"
        f"Ask the user (the recording-to-game skill's references/setup.md), write each answer into {path(name)}, "
        f"then `python -m recreate check {name}`. Never answer a question for them, and do not make the game any "
        "other way meanwhile.")


def gate(command: str, name: str) -> None:
    """Raises SystemExit unless the user has set ``command`` up: ``prepare`` needs every footage question answered;
    ``analyze`` and ``build`` need every question answered and the user's yes to the file as it is now, or a
    request for them from the page."""
    if command in ("analyze", "build") and _asked_on_page(command, name):
        return
    if not path(name).is_file():
        raise _not_done(name, [f"{path(name)} does not exist: `python -m recreate init {name}` writes it with "
                               "every question unanswered"], "prepared, analysed or built")
    settings = read(name)
    left, lacking = _open(name, settings)
    if command == "prepare":
        left = [q for q in left if q.startswith("footage.")]
        lacking = [p for p in lacking if p.startswith("footage.")]
    if left or lacking:
        raise _not_done(name, [f"{q}: not answered. {QUESTIONS[q]}" for q in left] + lacking,
                        "fetched" if command == "prepare" else "analysed or built")
    if command == "prepare":
        return
    state = confirmation(name, settings)
    if state != "confirmed":
        raise _not_done(name, ["the file changed after the user said yes to it: show them what changed"
                               if state == "changed" else "the user has not said yes to these settings",
                               f"after their yes in the conversation: `python -m recreate confirm {name}`"],
                        "analysed or built")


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
                *switch("--tripo", options["tripo"]), *switch("--review", options["review"])]
    if command == "build":
        return [*switch("--tripo", options["tripo"]), *(value("--tripo-budget", options["tripo_budget"]) if options["tripo"] else []),
                *value("--gaussian-splat-reconstruct", options["gaussian_splat_reconstruct"]),
                *switch("--review", options["review"]), *switch("--no-render-kit", not options["render_kit"]),
                "--target", str(options["target"])]
    raise ValueError(command)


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
    from recreate.footage import task_root

    data = load(name)
    target = task_root() / data["task_id"] / "recordings" / RECORDED
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(session, target)
    data.setdefault("source", {})["inputs"] = str(Path(session).resolve())
    save(name, data)
    return target


# Commands ------------------------------------------------------------------------------------------

def init(argv: list[str]) -> int:
    """``init NAME``: make NAME the recreation of the root's ``recreate.toml``. The one it held waits in
    ``work/ITS_NAME/recreate.toml``; NAME's own file comes back from ``work/NAME/`` when it has one, else the file
    starts with every question unanswered. Nothing is deleted."""
    if len(argv) != 1 or argv[0].startswith("-"):
        raise SystemExit("python -m recreate init NAME")
    name = folder(argv[0]).name
    held = active()
    if held == name:
        raise SystemExit(f"{ACTIVE} holds {name} already: python -m recreate check")
    waiting = folder(name) / FILE
    if waiting.is_file():
        given = tomllib.loads(waiting.read_text(encoding="utf-8"))
        if given.get("name", name) != name:
            raise SystemExit(f"{waiting} says name = {given['name']!r}: it should be {name!r}")
    put_away = None
    if held:
        put_away = folder(held) / FILE
        put_away.parent.mkdir(parents=True, exist_ok=True)
        os.replace(ACTIVE, put_away)
    brought_back = waiting.is_file()
    if brought_back:
        text = waiting.read_text(encoding="utf-8")
        ACTIVE.write_text(text if "name" in tomllib.loads(text) else f'name = "{name}"\n\n{text}', encoding="utf-8")
        waiting.unlink()
    else:
        ACTIVE.write_text(TEMPLATE.format(name=name), encoding="utf-8")
    emit({"settings": str(ACTIVE), "name": name,
          **({"put_away": f"{held}'s settings wait in {put_away}"} if held else {}),
          **({"brought_back": f"{name}'s settings from {waiting}, as they were"} if brought_back else {}),
          "next": "python -m recreate check: show the user the current settings, then ask what it lists"})
    return 0


def current(name: str) -> dict[str, Any]:
    """The settings as the file states them, one line each, for the user to see: ``"?"`` where a question is
    unanswered, the default where the file leaves a setting that is no question out."""
    given, left = _given(name), set(unanswered(name))
    shown: dict[str, Any] = {"name": name}
    for section, values in DEFAULTS.items():
        for key, default in values.items():
            value = (given.get(section) or {}).get(key, UNANSWERED)
            shown[f"{section}.{key}"] = (UNANSWERED if f"{section}.{key}" in left else
                                         default if value == UNANSWERED else value)
    return shown


def check(argv: list[str]) -> int:
    """``check [NAME] [--no-machine]``: the current settings, the questions still open, the settings' problems, what
    the machine lacks for them, whether the user said yes to the file, and the one thing to do next. NAME defaults to
    the recreation the root file holds. 0 when setup is done."""
    names = [a for a in argv if not a.startswith("-")]
    if len(names) > 1:
        raise SystemExit("python -m recreate check [NAME] [--no-machine]")
    name = names[0] if names else active()
    if name is None:
        emit({"settings": str(ACTIVE), "current": None,
              "next": f"there is no {FILE} at the repository root yet: tell the user so, pick a short name from the "
                      "footage, then python -m recreate init NAME"})
        return 1
    settings = read(name)
    questions, lacking = _open(name, settings)
    left = {q: QUESTIONS[q] for q in questions}
    missing: list[str] = []
    if "--no-machine" not in argv:
        from recreate import doctor

        missing = machine(settings, doctor.check())
    ready = not left and not lacking and not missing
    state = confirmation(name, settings)
    if left:
        step = ("ask the user what `unanswered` lists, in one message with your recommendation for each, and wait "
                "for their reply; write their answers into the file, then check again. Never answer one for them")
    elif lacking:
        step = "fix the settings `problems` lists (ask the user where it is their choice), then check again"
    elif missing:
        step = "`machine` is the user's to install: name the step and wait, then check again"
    elif state != "confirmed":
        step = (f"show the user `current`{' and what changed since their yes' if state == 'changed' else ''}, say "
                f"what it costs, and ask for their go-ahead; only after their yes, python -m recreate confirm {name}")
    else:
        prepared = (folder(name) / "project.json").is_file()
        step = f"python -m recreate {'analyze' if prepared else 'prepare'} {name}"
    emit({"settings": str(path(name)), "current": current(name), "unanswered": left, "problems": lacking,
          "machine": missing, "ready": ready, "confirmed": state, "next": step})
    return 0 if ready and state == "confirmed" else 1


def confirm(argv: list[str]) -> int:
    """``confirm NAME``: record the user's yes to the file as it is now. Run it only after the user said yes, in the
    conversation, to the settings ``check`` showed. ``analyze`` and ``build`` start only from a confirmed file."""
    if len(argv) != 1 or argv[0].startswith("-"):
        raise SystemExit("python -m recreate confirm NAME")
    name = argv[0]
    settings = read(name)
    left, lacking = _open(name, settings)
    if left or lacking:
        raise _not_done(name, [f"{q}: not answered. {QUESTIONS[q]}" for q in left] + lacking, "confirmed")
    record = {"fingerprint": _fingerprint(settings), "settings": settings,
              "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}
    (folder(name) / CONFIRMED).write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    prepared = (folder(name) / "project.json").is_file()
    emit({"confirmed": True, "settings": settings,
          "next": f"python -m recreate {'analyze' if prepared else 'prepare'} {name}"})
    return 0


def prepare(argv: list[str]) -> int:
    from recreate import footage

    if not argv or argv[0].startswith("-") or "--name" in argv:
        raise SystemExit(f"python -m recreate prepare NAME: the footage comes from {FILE} at the repository root, "
                         "which the user fills in with you (`init NAME`, then setup)")
    gate("prepare", argv[0])
    code = footage.prepare(expand("prepare", argv))
    if code == 0 and attach_inputs(argv[0]):
        print(f"the footage's original inputs are in the task as recordings/{RECORDED}", flush=True)
    return code


def analyze(argv: list[str]) -> int:
    from recreate import analysis

    if argv and not argv[0].startswith("-"):
        gate("analyze", argv[0])
    return analysis.analyze(expand("analyze", argv))


def build(argv: list[str]) -> int:
    from recreate import building

    if argv and not argv[0].startswith("-"):
        gate("build", argv[0])
    return building.build(expand("build", argv))
