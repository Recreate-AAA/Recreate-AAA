"""work/NAME/recreate.toml: the file is read strictly and becomes each command's options."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from recreate import config, project

SESSION = Path(__file__).parent / "fixtures" / "beat_game" / "session"       # input.jsonl and metadata, no video

FULL = '''
[footage]
source = "https://example.com/watch?v=1"
start = 70
end = 183.5
brief = "the boss fight"

[options]
wiki = true
game_name = "Some Game"
tripo = true
review = true
render_kit = false
target = 90
'''


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(project, "WORK", tmp_path / "work")
    return tmp_path / "work"


def write(name: str, text: str) -> None:
    file = config.path(name)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def test_the_template_holds_every_setting_at_its_default():
    assert config.init(["demo"]) == 0
    assert config.read("demo") == config.DEFAULTS
    assert tomllib.loads(config.path("demo").read_text(encoding="utf-8")) == config.DEFAULTS
    with pytest.raises(SystemExit, match="exists already"):
        config.init(["demo"])


def test_the_file_never_names_who_builds():
    settings = {key for section in config.DEFAULTS.values() for key in section}
    assert not settings & {"agent", "model", "harness", "minutes", "idle_minutes", "network"}
    for command in ("analyze", "build"):
        assert not {"--agent", "--model"} & set(config._flags(command, "demo", config.DEFAULTS))


def test_an_empty_file_says_what_is_needed():
    config.init(["demo"])
    assert config.problems(config.read("demo")) == [
        "footage.source: a link or a video file is needed",
        "footage.brief: one sentence on what the user wants from this footage"]


@pytest.mark.parametrize("text, message", [
    ("[footage]\nsorce = 'x'\n", "has no setting `sorce`"),
    ("[extras]\na = 1\n", r"\[extras\] is not a section"),
    ("[options]\ntripo = 'yes'\n", "should be true or false"),
    ("[options]\naudit = true\n", "has no setting `audit`"),          # it is part of `review`
    ("[options]\ntarget = '90'\n", "should be a number"),
    ("[footage]\nsource = 3\n", "should be text in quotes"),
    ("[footage\n", "not valid TOML"),
])
def test_a_setting_the_file_gets_wrong_is_named(text, message):
    write("demo", text)
    with pytest.raises(SystemExit, match=message):
        config.read("demo")


def test_settings_become_each_commands_options():
    write("demo", FULL)
    assert config.problems(config.read("demo")) == []
    assert config.expand("prepare", ["demo"]) == [
        "https://example.com/watch?v=1", "--name", "demo", "--start", "70", "--end", "183.5", "--brief", "the boss fight"]
    assert config.expand("analyze", ["demo"]) == ["demo", "--wiki", "--game-name", "Some Game", "--tripo", "--review"]
    assert config.expand("build", ["demo", "--target", "80"]) == [
        "demo", "--tripo", "--review", "--no-render-kit", "--target", "90", "--target", "80"]              # typed last, so it wins


def test_without_a_file_a_command_is_left_as_typed():
    assert config.expand("build", ["other", "--tripo"]) == ["other", "--tripo"]
    assert config.expand("prepare", ["clip.mp4", "--name", "other"]) == ["clip.mp4", "--name", "other"]
    assert config.expand("analyze", ["--help"]) == ["--help"]


def test_prepare_refuses_a_file_without_its_footage():
    config.init(["demo"])
    with pytest.raises(SystemExit, match="footage.source"):
        config.expand("prepare", ["demo"])


def test_original_inputs_are_checked_and_needed_for_the_reconstruction(tmp_path):
    write("demo", f'[footage]\ninputs = {json.dumps(str(SESSION))}\nbrief = "x"\n')
    assert config.problems(config.read("demo")) == [
        f"footage.inputs: {SESSION} has no recording.mp4, so footage.source must name the video"]
    (tmp_path / "recording").mkdir()
    for file in SESSION.iterdir():
        (tmp_path / "recording" / file.name).write_bytes(file.read_bytes())
    (tmp_path / "recording" / "recording.mp4").write_bytes(b"video")
    write("demo", f'[footage]\ninputs = {json.dumps(str(tmp_path / "recording"))}\nbrief = "x"\n[options]\ngaussian_splat_reconstruct = "third"\n')
    settings = config.read("demo")
    assert config.problems(settings) == []
    assert config.source(settings) == str(tmp_path / "recording" / "recording.mp4")
    write("demo", '[footage]\nsource = "https://example.com/v"\nbrief = "x"\n[options]\ngaussian_splat_reconstruct = "first"\n')
    assert config.problems(config.read("demo")) == [
        "options.gaussian_splat_reconstruct needs footage.inputs: the place is reconstructed from a recording with its inputs"]


def test_the_inputs_are_copied_into_the_task(tmp_path, monkeypatch):
    from recreate import footage

    monkeypatch.setattr(footage, "task_root", lambda: tmp_path / "tasks")
    write("demo", f'[footage]\nsource = "https://example.com/v"\ninputs = {json.dumps(str(SESSION))}\nbrief = "x"\n')
    project.save("demo", {"name": "demo", "task_id": "video-demo", "source": {"value": "https://example.com/v"}})
    target = config.attach_inputs("demo")
    assert target == tmp_path / "tasks" / "video-demo" / "recordings" / "recorded"
    assert (target / "input.jsonl").read_bytes() == (SESSION / "input.jsonl").read_bytes()
    assert project.load("demo")["source"]["inputs"] == str(SESSION.resolve())
    write("demo", '[footage]\nsource = "https://example.com/v"\nbrief = "x"\n')
    assert config.attach_inputs("demo") is None


def test_the_machine_check_names_only_what_these_settings_need():
    ok = {"ok": True, "why": ""}
    checks = {name: ok for name in ("ffmpeg", "browser", "graphics card for replays")}
    checks |= {"Tripo key": {"ok": False, "why": "no Tripo key"}, "CV runtime": {"ok": False, "why": "run setup with --cv"},
               "splat trainer": {"ok": False, "why": "no trainer"}}
    routes = {"prepare and look at a video": True, "analyze (as this machine has it)": True, "build": True}
    settings = {section: dict(values) for section, values in config.DEFAULTS.items()}
    assert config.machine(settings, {"checks": checks, "routes": routes}) == []
    settings["options"].update(tripo=True, gaussian_splat_reconstruct="first")
    assert config.machine(settings, {"checks": checks, "routes": routes}) == [
        "Tripo key (for options.tripo): no Tripo key", "CV runtime (for options.gaussian_splat_reconstruct): run setup with --cv",
        "splat trainer (for options.gaussian_splat_reconstruct): no trainer"]
    checks["ffmpeg"] = {"ok": False, "why": "ffmpeg is not on PATH"}
    routes["prepare and look at a video"] = routes["build"] = False
    settings = {section: dict(values) for section, values in config.DEFAULTS.items()}
    assert config.machine(settings, {"checks": checks, "routes": routes}) == [
        "prepare and look at a video: ffmpeg: ffmpeg is not on PATH", "build: ffmpeg: ffmpeg is not on PATH"]
