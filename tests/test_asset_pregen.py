import io
import json
from pathlib import Path
import shutil

from PIL import Image
import pytest

from bench_builder import asset_pregen as pregen
from bench_builder import glb_normalize
from bench_builder import tripo_tools as tripo
from glb_samples import CHARACTER, CRATE, PISTOL, TRIPO_SCALE, glb, preview_png

COSTS = {"/generation/text-to-model": 20.0, "/generation/image-to-model": 30.0, "/generation/text-to-image": 5.0,
         "/generation/image-to-image": 5.0, "/animations/rig-check": 0.0, "/animations/rig": 25.0,
         "/animations/retarget": 10.0}
MODELS = {"crate": glb(CRATE), "pistol": glb(PISTOL), "guard": glb(CHARACTER, matrix=TRIPO_SCALE)}
PREVIEWS = {"crate": preview_png(CRATE, "+X"), "pistol": preview_png(PISTOL, "+X"),
            "guard": preview_png(CHARACTER, "+X")}
RIG = glb(CHARACTER, skinned=True)


class FakeTripo:
    """Tripo API stand-in: tasks finish after ``finish_after`` polls; outputs depend on the endpoint."""

    def __init__(self, finish_after=0, fail=(), riggable=True):
        self.finish_after, self.fail, self.riggable = finish_after, set(fail), riggable
        self.created: list[tuple[str, dict]] = []
        self.endpoints: dict[str, str] = {}
        self.polls: dict[str, int] = {}
        self.events: list[tuple] = []
        self.uploads: list[Path] = []

    def create(self, endpoint, body):
        task_id = f"task-{len(self.created) + 1}"
        self.created.append((endpoint, body))
        self.endpoints[task_id] = endpoint
        self.events.append(("create", task_id))
        return task_id

    def upload_image(self, path):
        self.uploads.append(Path(path))
        return "file_token_1"

    def tasks(self, task_ids):
        self.events.append(("poll", tuple(task_ids)))
        found = {}
        for task_id in task_ids:
            endpoint = self.endpoints[task_id]
            self.polls[task_id] = self.polls.get(task_id, 0) + 1
            if self.polls[task_id] <= self.finish_after:
                found[task_id] = {"task_id": task_id, "status": "running", "progress": 50}
                continue
            if endpoint in self.fail:
                found[task_id] = {"task_id": task_id, "status": "failed", "error_message": "prompt rejected"}
                continue
            base = f"https://cdn.test/{task_id}"
            output = {
                "/generation/text-to-model": {"model_url": f"{base}/m.glb", "rendered_image_url": f"{base}/p.png"},
                "/generation/image-to-model": {"model_url": f"{base}/m.glb", "rendered_image_url": f"{base}/p.png"},
                "/generation/text-to-image": {"generated_image_url": f"{base}/c.png"},
                "/generation/image-to-image": {"generated_image_url": f"{base}/c.png"},
                "/animations/rig-check": {"riggable": self.riggable, "rig_type": "biped"},
                "/animations/rig": {"model_url": f"{base}/r.glb", "rendered_image_url": f"{base}/p.png"},
                "/animations/retarget": {"model_url": f"{base}/a.glb"},
            }[endpoint]
            found[task_id] = {"task_id": task_id, "status": "success", "progress": 100,
                              "credits_consumed": COSTS[endpoint], "output": output}
        return found

    def download(self, url, destination):
        name, file = destination.parent.name, destination.name
        if file.endswith(".glb"):
            data = RIG if file == "rig.glb" else MODELS[name] if file == "model.glb" else glb(CRATE)
        elif "rendered-image" in file:
            data = PREVIEWS[name]
        else:
            stream = io.BytesIO()
            Image.new("RGB", (8, 8), (200, 50, 50)).save(stream, "PNG")
            data = stream.getvalue()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        return len(data)

    def balance(self):
        return {"balance": 1000.0, "frozen": 0.0}


def _manifest():
    reference = {"instance_id": "i.guard.1", "video_id": "video-0001", "timestamp_seconds": 1.5,
                 "frame_path": "samples/video-0001/request-0001/frame-0000.png", "bbox_xyxy": [40, 20, 90, 150]}
    common = {"type_ids": ["x"], "references": [reference], "instancing": {"strategy": "single"}}
    return [
        {**common, "id": "crate", "kind": "prop", "priority": "supporting", "generation": "text_to_model",
         "prompt": "a battered wooden shipping crate, isolated, flat bottom", "forward": "none", "pivot": "base",
         "expected_size_m": {"height": 1.0}, "instancing": {"strategy": "instanced", "observed_instances": 5}},
        {**common, "id": "pistol", "kind": "viewmodel", "priority": "important", "generation": "text_to_model",
         "prompt": "compact matte black semi-automatic pistol, isolated, no hands", "forward": "muzzle",
         "pivot": "grip", "expected_size_m": {"depth": .2}},
        {**common, "id": "guard", "kind": "character", "priority": "critical", "generation": "concept_image_to_model",
         "prompt": "tall guard in a dark padded jacket, grey trousers and black boots", "forward": "depicted_front",
         "pivot": "base", "expected_size_m": {"height": 1.8}, "rig": {"animations": ["walk", "idle"]}},
    ]


def _run_dir(tmp_path, name="run", manifest=None):
    run = tmp_path / name
    package = run / "public-inputs/video_agent"
    frame = package / "samples/video-0001/request-0001/frame-0000.png"
    frame.parent.mkdir(parents=True)
    Image.new("RGB", (160, 160), (30, 30, 40)).save(frame)  # Dark footage gets its levels stretched.
    (package / "analysis").mkdir()
    design = {"game_identity": {"title": "Neon Rescue 2091"},
              "asset_manifest": _manifest() if manifest is None else manifest}
    (package / "analysis/game_design.json").write_text(json.dumps(design))
    (run / "candidate").mkdir()
    return run


class _Optimizer:
    def __init__(self):
        self.calls: list[tuple[str, int]] = []

    def __call__(self, path, size):
        self.calls.append((path.name, size))
        shutil.copy2(path, path.with_name(path.stem + ".web.glb"))


def _pregenerate(tmp_path, run, client, *, budget=3000, cap=1000, optimizer=None, **options):
    service = tripo.TripoService(run, run / "candidate", client=client, budget_credits=budget)
    summary = pregen.pregenerate_assets(run_dir=run, candidate=run / "candidate", library_root=tmp_path / "library",
                                        service=service, credit_cap=cap, optimizer=optimizer or _Optimizer(),
                                        poll_seconds=5, **options)
    index = json.loads((run / "candidate/assets/tripo/assets.json").read_text())
    return summary, {row["id"]: row for row in index["assets"]}, index


def test_manifest_is_generated_concurrently_normalized_and_indexed(tmp_path):
    run, client, optimizer = _run_dir(tmp_path), FakeTripo(), _Optimizer()
    summary, assets, index = _pregenerate(tmp_path, run, client, optimizer=optimizer)
    assert summary["summary"]["ready"] == 3 and index["summary"]["library_hits"] == 0
    # Every first stage was submitted before the first poll: the assets generate side by side.
    first_poll = next(ids for kind, *ids in client.events if kind == "poll")[0]
    assert len(first_poll) == 3
    guard = assets["guard"]
    assert [step for step in guard["tripo_tasks"]] == ["concept", "model", "rig_check", "rig", "anim:idle", "anim:walk"]
    concept_endpoint, concept = client.created[int(guard["tripo_tasks"]["concept"].split("-")[1]) - 1]
    assert concept_endpoint == "/generation/image-to-image" and concept["template"] == "t_pose"
    assert concept["prompt"].startswith("full-body character, T-pose") and client.uploads[0].name == "reference-crop.png"
    assert guard["files"]["reference_crop"] == "assets/tripo/guard/reference-crop.png"
    assert guard["files"]["model"] == "assets/tripo/guard/rig.normalized.web.glb"
    assert guard["files"]["animations"] == {"idle": "assets/tripo/guard/anim-idle.glb",
                                            "walk": "assets/tripo/guard/anim-walk.glb"}
    assert guard["size_m"]["height"] == pytest.approx(1.8) and guard["normalization"]["forward_native"] == "+X"
    assert index["budget"]["spent_credits"] == 20 + 20 + (5 + 30 + 25 + 2 * 10)
    assert ("model.normalized.glb", 2048) in optimizer.calls  # The first-person weapon keeps sharper textures.
    pistol = glb_normalize.measure(run / "candidate" / assets["pistol"]["files"]["model"])
    assert pistol["min"][2] < -.15 and pistol["max"][2] < .05  # Muzzle down -Z, grip at the origin.
    crate = assets["crate"]
    assert crate["normalization"]["forward_native"] is None and crate["instancing"]["strategy"] == "instanced"
    assert crate["references"][0]["timestamp_seconds"] == 1.5
    assert all((run / "candidate" / path).is_file() for row in assets.values()
               for path in row["files"].values() if isinstance(path, str))
    text = (run / "candidate/assets/tripo/assets.json").read_text()
    assert str(tmp_path) not in text and "tsk_" not in text
    ledger = json.loads((run / "tripo/ledger.json").read_text())
    assert len(ledger["tasks"]) == len(client.created) == 1 + 1 + 6


def test_original_characters_are_designed_from_text_and_never_reuse_crop_based_ones(tmp_path):
    # A crop-based guard is in the library first; the original-character run must not reuse it.
    _pregenerate(tmp_path, _run_dir(tmp_path, "crop"), FakeTripo())
    run, client = _run_dir(tmp_path, "original"), FakeTripo()
    summary, assets, index = _pregenerate(tmp_path, run, client, original_characters=True)
    guard = assets["guard"]
    assert guard["source"] == "tripo" and "reference_crop" not in guard["files"]
    concept_endpoint, concept = client.created[int(guard["tripo_tasks"]["concept"].split("-")[1]) - 1]
    assert concept_endpoint == "/generation/text-to-image" and client.uploads == []
    assert "not a likeness" in concept["prompt"] and concept["template"] == "t_pose"
    assert not (run / "candidate/assets/tripo/guard/reference-crop.png").exists()
    # Props and weapons are unaffected and still come from the library.
    assert assets["crate"]["source"] == "library" and assets["pistol"]["source"] == "library"


def test_pregeneration_cap_and_run_budget_skip_by_priority(tmp_path):
    run, client = _run_dir(tmp_path), FakeTripo()
    _, assets, index = _pregenerate(tmp_path, run, client, cap=100)
    # Critical guard (80) first, then the important pistol (30) does not fit, the supporting crate (20) does.
    assert {k: v["status"] for k, v in assets.items()} == {"crate": "ready", "pistol": "skipped_budget",
                                                           "guard": "ready"}
    assert "needs about 30 credits" in assets["pistol"]["error"]
    assert not any(body.get("prompt", "").startswith("compact") for _, body in client.created)
    assert index["budget"]["planned_credits"] == 100

    tight = _run_dir(tmp_path, "tight")  # A fresh library: no free hits from the run above.
    _, assets, _ = _pregenerate(tmp_path / "fresh", tight, FakeTripo(), budget=90, cap=1000)
    assert {k: v["status"] for k, v in assets.items()} == {"crate": "skipped_budget", "pistol": "skipped_budget",
                                                           "guard": "ready"}


def test_rigging_beyond_the_run_budget_still_delivers_the_static_model(tmp_path, monkeypatch):
    run, client = _run_dir(tmp_path, manifest=[_manifest()[2]]), FakeTripo()
    monkeypatch.setattr(pregen, "estimate_credits", lambda request: 35)  # The plan underestimates the chain.
    _, assets, _ = _pregenerate(tmp_path, run, client, budget=50)
    guard = assets["guard"]
    assert guard["status"] == "ready" and "rig" not in guard["tripo_tasks"]
    assert any("Run budget exceeded" in note for note in guard["notes"])
    assert guard["files"]["model"] == "assets/tripo/guard/model.normalized.web.glb"
    # Stored as the static request, so a later run with budget for the rig does not reuse it.
    stored = json.loads(next((tmp_path / "library/neon-rescue-2091").glob("*/entry.json")).read_text())
    assert "rig" not in stored["request"]

    unriggable = _run_dir(tmp_path, "unriggable", manifest=[_manifest()[2]])
    _, assets, _ = _pregenerate(tmp_path / "other-library", unriggable, FakeTripo(riggable=False))
    assert assets["guard"]["status"] == "ready" and "not riggable" in " ".join(assets["guard"]["notes"])


def test_library_reuses_assets_across_runs_and_renormalizes_for_free(tmp_path):
    first = _run_dir(tmp_path, "first")
    _pregenerate(tmp_path, first, FakeTripo())

    second, client, optimizer = _run_dir(tmp_path, "second"), FakeTripo(), _Optimizer()
    _, assets, index = _pregenerate(tmp_path, second, client, optimizer=optimizer)
    assert client.created == [] and optimizer.calls == []
    assert index["summary"]["library_hits"] == 3 and index["budget"]["spent_credits"] == 0
    assert {row["source"] for row in assets.values()} == {"library"}
    assert assets["guard"]["files"]["animations"]["walk"] == "assets/tripo/guard/anim-walk.glb"
    assert (second / "candidate/assets/tripo/guard/anim-walk.glb").is_file()
    assert assets["guard"]["tripo_tasks"]["rig"]  # The original rig task can still take new clips.

    resized = _manifest()
    resized[0]["expected_size_m"] = {"height": 2.0}
    third, client, optimizer = _run_dir(tmp_path, "third", manifest=resized), FakeTripo(), _Optimizer()
    _, assets, _ = _pregenerate(tmp_path, third, client, optimizer=optimizer)
    assert client.created == [] and optimizer.calls == [("model.normalized.glb", 1024)]
    assert assets["crate"]["size_m"]["height"] == pytest.approx(2.0)

    reworded = _manifest()
    reworded[0]["prompt"] = "a battered pine shipping crate, isolated, flat bottom"
    fourth, client = _run_dir(tmp_path, "fourth", manifest=reworded), FakeTripo()
    _, assets, _ = _pregenerate(tmp_path, fourth, client)
    assert [body.get("prompt") for _, body in client.created] == [reworded[0]["prompt"]]
    assert assets["crate"]["source"] == "tripo"


def test_upgrade_on_continue_reprices_and_does_not_reuse_lower_tier_files(tmp_path):
    item = {**_manifest()[0], "quality": {"texture_quality": "standard", "face_limit": 7000}}
    run, client = _run_dir(tmp_path, manifest=[item]), FakeTripo()
    _, assets, _ = _pregenerate(tmp_path, run, client)
    assert assets["crate"]["status"] == "ready"
    folder = run / "candidate/assets/tripo/crate"
    (folder / "old-optimized.glb").write_bytes(b"old standard geometry")

    # Existing generation used 20 of the cap. Changing quality must not reset it.
    _, assets, index = _pregenerate(tmp_path, run, client, cap=59, quality_profile="extreme")
    assert index["budget"]["spent_credits"] == 20
    assert assets["crate"]["status"] == "skipped_budget" and not assets["crate"]["files"]
    assert len(client.created) == 1

    optimizer = _Optimizer()
    _, assets, index = _pregenerate(tmp_path, run, client, cap=60, quality_profile="extreme", optimizer=optimizer)
    assert index["budget"]["spent_credits"] == 40  # The fixture provider actually billed 20 per task.
    row = assets["crate"]
    assert row["status"] == "ready" and row["source"] == "tripo"
    assert row["requested_quality"] == {"texture_quality": "extreme", "model": "v3.1-20260211",
                                        "face_limit": 7000, "web_texture_size": 4096}
    assert client.created[-1][1]["texture_quality"] == "extreme" and row["estimated_credits"] == 40
    assert optimizer.calls == [("model.normalized.glb", 4096)]
    _pregenerate(tmp_path, run, client, cap=60, quality_profile="extreme")
    assert len(client.created) == 2

    second = _run_dir(tmp_path, "second", manifest=[item])
    _, assets, _ = _pregenerate(tmp_path, second, client, cap=0, quality_profile="extreme")
    assert assets["crate"]["source"] == "library" and len(client.created) == 2
    assert not (second / "candidate/assets/tripo/crate/old-optimized.glb").exists()


def test_continue_resumes_running_tasks_without_resubmitting(tmp_path):
    run, client = _run_dir(tmp_path), FakeTripo(finish_after=10)
    _, assets, _ = _pregenerate(tmp_path, run, client, timeout_seconds=0)
    assert {row["status"] for row in assets.values()} == {"pending_tripo"}
    assert assets["crate"]["next"].startswith("Still running on Tripo")
    first_stage = len(client.created)
    assert first_stage == 3

    client.finish_after = 0
    _, assets, _ = _pregenerate(tmp_path, run, client)
    assert {row["status"] for row in assets.values()} == {"ready"}
    assert len(client.created) == first_stage + 1 + 1 + 1 + 2  # Only the guard's later steps are new.
    again = len(client.created)
    _pregenerate(tmp_path, run, client)
    assert len(client.created) == again  # A finished run is idempotent.


def test_failures_and_invalid_entries_are_reported_not_fatal(tmp_path):
    manifest = _manifest()
    manifest.append({"id": "Bad ID", "kind": "prop", "prompt": "anything at all here"})
    manifest.append({"id": "ghost", "kind": "prop", "prompt": ""})
    run, client = _run_dir(tmp_path, manifest=manifest), FakeTripo(fail={"/generation/text-to-model"})
    _, assets, _ = _pregenerate(tmp_path, run, client)
    assert assets["crate"]["status"] == assets["pistol"]["status"] == "failed"
    assert "prompt rejected" in assets["crate"]["error"]
    assert assets["guard"]["status"] == "ready"
    assert assets["Bad ID"]["status"] == "invalid" and assets["ghost"]["error"] == "no usable prompt"
    assert any("prompt" in issue for issue in assets["ghost"]["manifest_issues"])


def test_running_out_of_credits_stops_pregeneration_at_once(tmp_path):
    class OutOfCredits(FakeTripo):
        def create(self, endpoint, body):
            self.created.append((endpoint, body))
            raise tripo.TripoCreditsExhausted("Tripo error 2010 You don't have enough credit to create this task")

    run, client = _run_dir(tmp_path), OutOfCredits()
    service = tripo.TripoService(run, run / "candidate", client=client, budget_credits=3000)
    with pytest.raises(tripo.TripoCreditsExhausted):
        pregen.pregenerate_assets(run_dir=run, candidate=run / "candidate", library_root=tmp_path / "library",
                                  service=service, credit_cap=1000, optimizer=_Optimizer(), poll_seconds=5)
    # No later asset is tried, and the record ends the round before its first turn.
    assert len(client.created) == 1
    assert tripo.credits_exhausted(run).startswith("Tripo error 2010")


def test_prepare_is_gated_and_the_host_step_never_raises(tmp_path, monkeypatch):
    run = _run_dir(tmp_path)
    arguments = dict(run_dir=run, candidate=run / "candidate", runs_root=tmp_path / "runs")
    assert pregen.prepare_asset_pregeneration("P", plugin_id="own-agent", **arguments) == ("P", None)
    monkeypatch.setattr(pregen, "tripo_configured", lambda: True)
    assert pregen.prepare_asset_pregeneration("P", plugin_id="dsh", **arguments) == ("P", None)
    monkeypatch.setenv("GBB_TRIPO_PREGEN", "0")
    assert pregen.prepare_asset_pregeneration("P", plugin_id="own-agent", **arguments) == ("P", None)
    monkeypatch.delenv("GBB_TRIPO_PREGEN")
    prompt, step = pregen.prepare_asset_pregeneration("P", plugin_id="own-agent", **arguments)
    assert "assets/tripo/assets.json" in prompt and callable(step)

    empty = _run_dir(tmp_path, "empty", manifest=[])
    assert pregen.prepare_asset_pregeneration("P", plugin_id="own-agent", run_dir=empty, candidate=empty / "candidate",
                                              runs_root=tmp_path / "runs") == ("P", None)

    (run / pregen.CONTRACT_PATH).write_text("{not json")
    result = step()
    assert result["status"] == "failed" and "JSONDecodeError" in result["error"]
    index = json.loads((run / "candidate/assets/tripo/assets.json").read_text())
    assert index["assets"] == [] and index["error"].startswith("pre-generation failed")
    assert pregen.library_root(tmp_path / "runs") == tmp_path / "runs/asset-library"


def test_lite_build_writes_the_asset_index_before_the_first_turn(tmp_path, monkeypatch):
    from contextlib import nullcontext

    from bench_builder import program_bench
    from bench_builder.harness_plugins import HarnessRunResult, get_harness_plugin

    package = tmp_path / "package"
    for name in ("task", "task_gt", "evaluator"):
        (package / name).mkdir(parents=True)
    (package / "task/task_config.json").write_text(json.dumps({
        "name": "Asset fixture", "engine_type": "webgame", "instruction": "Build a garage.",
        "metadata": {"github_repo": "https://example.test/garage.git"},
    }), encoding="utf-8")
    for name in ("task", "task_gt"):
        (package / name / "LICENSE").write_text("MIT", encoding="utf-8")
    task = program_bench.bootstrap_package(package)
    plugin = get_harness_plugin("acpx")
    spec = plugin.profile(runtime_engine="webgame", model="fixture", options={})
    profile = program_bench.AgentProfile(
        profile_id=spec.profile_id, display_name=spec.display_name, image=spec.image,
        argv=spec.argv, enabled=True, runtime_engines=spec.runtime_engines,
    )
    monkeypatch.setattr(program_bench, "_bound_screenshot_broker", lambda *args: nullcontext())
    monkeypatch.setattr(program_bench, "_prepare_shell_workspace", lambda _task, *, candidate, **kw:
                        program_bench.ShellWorkspace(
                            candidate=candidate, public=candidate, toolchain_sha256="a" * 64,
                            tools_sha256="b" * 64, node_version="24.1.0", chromium_revision="1234",
                            dependencies={}))
    original_inputs = program_bench._prepare_public_inputs

    def public_inputs(task, target):
        original_inputs(task, target)
        contract = target / "video_agent/analysis/game_design.json"
        contract.parent.mkdir(parents=True)
        contract.write_text(json.dumps({"game_identity": {"title": "Neon Rescue 2091"}, "asset_manifest": _manifest()}))

    monkeypatch.setattr(program_bench, "_prepare_public_inputs", public_inputs)
    monkeypatch.setattr(tripo, "tripo_configured", lambda: True)
    monkeypatch.setattr(pregen, "tripo_configured", lambda: True)
    monkeypatch.delenv("GBB_ASSET_LIBRARY", raising=False)
    calls, turns = [], []

    def pregenerate(**kwargs):
        calls.append(kwargs)
        index = kwargs["candidate"] / pregen.INDEX_PATH
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text('{"assets": []}')
        return {"status": "complete"}

    def run(_plugin, request):
        turns.append(((request.candidate / pregen.INDEX_PATH).is_file(), request.prompt_path.read_text()))
        (request.candidate / "index.html").write_text("<main>Game</main>", encoding="utf-8")
        return HarnessRunResult(command=("fixture",), returncode=0, stdout="built", stderr="", duration_seconds=.01,
                                timed_out=False, evidence={"status": "verified"},
                                events_name=plugin.descriptor.events_name, status="complete", artifacts={})

    monkeypatch.setattr(pregen, "pregenerate_assets", pregenerate)
    monkeypatch.setattr(type(plugin), "run", run)
    build = program_bench.run_agent_build(task, profile=profile, mode="lite", root=tmp_path / "runs",
                                          harness_plugin_id="own-agent", harness_options={"tripo_assets": "on", "tripo_quality_profile": "extreme"})
    assert build.status == "agent_complete", build.result.get("diagnostics")
    assert turns[0][0] and "## Pre-generated 3D assets" in turns[0][1]
    assert calls[0]["quality_profile"] == "extreme" and "requires extreme Tripo textures" in turns[0][1]
    assert calls[0]["library_root"] == tmp_path / "runs/asset-library"
    assert calls[0]["fallback_game"] == task.task_id and calls[0]["run_dir"] == build.run_dir

    # Without the tripo_assets workflow feature the build neither pre-generates nor mentions Tripo.
    calls.clear(); turns.clear()
    plain = program_bench.run_agent_build(task, profile=profile, mode="lite", root=tmp_path / "runs",
                                          harness_plugin_id="own-agent")
    assert plain.status == "agent_complete", plain.result.get("diagnostics")
    assert calls == [] and "Tripo" not in turns[0][1] and "Pre-generated 3D assets" not in turns[0][1]

    from bench_builder.subscription_auth import HarnessPluginError

    def unavailable(_):
        raise HarnessPluginError("no ChatGPT login")
    monkeypatch.setattr("bench_builder.subscription_auth.require_chatgpt_subscription", unavailable)
    calls.clear(); turns.clear()
    with pytest.raises(program_bench.ProgramBenchError, match="no ChatGPT login"):
        program_bench.run_agent_build(task, profile=profile, mode="lite", root=tmp_path / "runs",
                                      harness_plugin_id="own-agent", harness_options={"agent": "codex", "tripo_assets": "on",
                                                                               "subscription_only": "on"})
    assert not calls and not turns
