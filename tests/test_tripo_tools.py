import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from bench_builder import tripo_tools as tripo


class FakeClient:
    def __init__(self):
        self.created: list[tuple[str, dict]] = []
        self.remote: dict[str, dict] = {}
        self.downloads: list[str] = []

    def create(self, endpoint, body):
        task_id = f"task-{len(self.created) + 1}"
        self.created.append((endpoint, body))
        self.remote[task_id] = {"task_id": task_id, "status": "running", "progress": 10}
        return task_id

    def upload_image(self, path):
        return "file_token_1"

    def tasks(self, task_ids):
        return {task_id: self.remote[task_id] for task_id in task_ids if task_id in self.remote}

    def download(self, url, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"glTF" + url.encode())
        self.downloads.append(url)
        return destination.stat().st_size

    def balance(self):
        return {"balance": 1000.0, "frozen": 0.0}


def _service(tmp_path, budget=100):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    client = FakeClient()
    return tripo.TripoService(tmp_path / "run", candidate, client=client, budget_credits=budget), client


def test_generation_cost_matches_the_published_price_table():
    assert tripo.generation_cost("h3.1", "text", "standard") == 20
    assert tripo.generation_cost("h3.1", "image", "standard") == 30
    assert tripo.generation_cost("h3.1", "text", "none") == 10
    assert tripo.generation_cost("h3.1", "text", "detailed", smart_low_poly=True) == 40
    assert tripo.generation_cost("p1", "text", "standard") == 40
    assert tripo.generation_cost("p2", "image", "standard") == 110


@pytest.mark.parametrize("template", ["", "t_pose", "character_completion", "3d_enhance", "variants", "figure"])
def test_reference_concept_uses_supported_template_without_changing_endpoint(tmp_path, template):
    service, client = _service(tmp_path)
    (service.candidate / "reference.png").write_bytes(b"image fixture")
    result = service.concept_image("prop", "Extract the foreground prop", "reference.png", template)
    endpoint, body = client.created[0]
    assert endpoint == "/generation/image-to-image"
    assert body["input"] == "file_token_1"
    assert body["model"] == "seedream_v5"
    assert body.get("template", "") == template
    assert ("template" in body) == bool(template)
    assert result["estimated_credits"] == 5


def test_obsolete_concept_template_rejected_before_upload_or_paid_submission(tmp_path):
    service, client = _service(tmp_path)
    with pytest.raises(tripo.TripoError, match="template must"):
        service.concept_image("prop", "Extract the prop", "missing-reference.png", "asset_extraction")
    assert client.created == []
    assert service.committed_credits() == 0


def test_generate_model_sends_explicit_versions_and_enforces_the_run_budget(tmp_path):
    service, client = _service(tmp_path, budget=45)
    first = service.generate_model(name="crate", prompt="a wooden crate", face_limit=4000)
    endpoint, body = client.created[0]
    assert endpoint == "/generation/text-to-model"
    assert body["model"] == "v3.1-20260211" and body["face_limit"] == 4000 and body["auto_size"] is True
    assert "export_orientation" not in body and "quad" not in body
    assert first["estimated_credits"] == 20
    service.generate_model(name="barrel", prompt="a metal barrel")  # 40 committed (both pending)
    with pytest.raises(tripo.TripoError, match="Run budget exceeded"):
        service.generate_model(name="car", prompt="a car")
    assert len(client.created) == 2


def test_resumed_on_demand_tools_charge_and_optimize_at_the_new_tier(tmp_path, monkeypatch):
    service, client = _service(tmp_path, budget=70)
    service.generate_model(name="old", prompt="an old crate")
    (service.run_dir / "result.json").write_text(json.dumps({
        "build": {"harness_options": {"tripo_assets": "on", "tripo_quality_profile": "extreme"}}
    }))
    created = service.generate_model(name="new", image_task_id="concept-id", texture_quality="standard")
    assert created["estimated_credits"] == 50
    assert client.created[-1][1]["texture_quality"] == "extreme" and client.created[-1][1]["pbr"]
    with pytest.raises(tripo.TripoError, match="budget"):
        service.generate_model(name="extra", prompt="a metal toolbox")
    assert [row["texture_quality"] for row in service.assets_list()["tasks"]] == ["standard", "extreme"]

    sizes = []
    def optimize(path, size):
        sizes.append(size)
        return {"input_bytes": 4, "output_bytes": 4, "skinned": False, "output": path}
    monkeypatch.setattr(tripo, "optimize_glb", optimize)
    (service.candidate / "asset.glb").write_bytes(b"glTF")
    service.optimize("asset.glb", texture_size=512)
    assert sizes == [4096]


def test_inputs_are_validated_before_any_paid_call(tmp_path):
    service, client = _service(tmp_path)
    with pytest.raises(tripo.TripoError, match="name"):
        service.generate_model(name="../escape", prompt="x")
    with pytest.raises(tripo.TripoError, match="exactly one"):
        service.generate_model(name="a", prompt="x", image_task_id="t")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    with pytest.raises(tripo.TripoError, match="inside the project"):
        service.generate_model(name="a", image_path=str(outside))
    with pytest.raises(tripo.TripoError, match="animation must be one of"):
        service.animate(name="a", rig_task_id="t", animation="moonwalk")
    assert client.created == []


def test_wait_downloads_outputs_into_the_project_and_records_credits(tmp_path):
    service, client = _service(tmp_path)
    task = service.generate_model(name="npc", prompt="a man in a tracksuit, T-pose")
    pending = service.wait([task["task_id"]], timeout_seconds=5)
    assert pending["pending"] == [task["task_id"]]
    client.remote[task["task_id"]] = {
        "task_id": task["task_id"], "status": "success", "progress": 100, "credits_consumed": 20.0,
        "output": {"model_url": "https://cdn.example/model.glb",
                   "rendered_image_url": "https://cdn.example/preview.webp"},
    }
    done = service.wait([task["task_id"]], timeout_seconds=5)
    files = done["tasks"][task["task_id"]]["files"]
    assert files == ["assets/tripo/npc/model.glb", "assets/tripo/npc/model-rendered-image.webp"]
    assert (service.candidate / files[0]).read_bytes().startswith(b"glTF")
    ledger = json.loads(service.ledger_path.read_text())
    assert ledger["tasks"][task["task_id"]]["credits_consumed"] == 20.0
    assert "https://" not in json.dumps(done["tasks"][task["task_id"]]["output"])
    # A second wait does not download again.
    service.wait([task["task_id"]], timeout_seconds=5)
    assert len(client.downloads) == 2


def test_animation_files_are_named_after_their_preset(tmp_path):
    service, client = _service(tmp_path)
    task = service.animate(name="npc", rig_task_id="rig-1", animation="preset:walk", in_place=True)
    _, body = client.created[0]
    assert body == {"input": "rig-1", "animation": "preset:walk", "out_format": "glb",
                    "export_with_geometry": False, "animate_in_place": True}
    client.remote[task["task_id"]] = {"status": "success", "credits_consumed": 10.0,
                                      "output": {"model_url": "https://cdn.example/a.glb"}}
    done = service.wait([task["task_id"]], timeout_seconds=5)
    assert done["tasks"][task["task_id"]]["files"] == ["assets/tripo/npc/anim-walk.glb"]


def test_optimize_runs_npx_by_its_resolved_path(tmp_path, monkeypatch):
    source = tmp_path / "rig.glb"
    source.write_bytes(b'glTF {"skins": []}')
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        Path(command[5]).write_bytes(b"glTF")
        return tripo.subprocess.CompletedProcess(command, 0, "", "")

    # Windows only has npx.cmd, which subprocess cannot find by its bare name.
    monkeypatch.setattr(tripo.shutil, "which", lambda name: r"C:\node\npx.cmd" if name == "npx.cmd" else None)
    monkeypatch.setattr(tripo.subprocess, "run", run)
    result = tripo.optimize_glb(source)
    assert commands[0][0] == r"C:\node\npx.cmd" and result["output"] == tmp_path / "rig.web.glb"
    assert result["skinned"] and "--simplify" in commands[0]
    monkeypatch.setattr(tripo.shutil, "which", lambda name: None)
    with pytest.raises(tripo.TripoError, match="npx is not on PATH"):
        tripo.optimize_glb(source)


def test_skill_is_installed_and_bound_without_credentials(tmp_path, monkeypatch):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    monkeypatch.setattr(tripo, "tripo_configured", lambda: False)
    prompt, servers = tripo.prepare_tripo_skill("P", run_dir=tmp_path, candidate=candidate, plugin_id="own-agent")
    assert (prompt, servers) == ("P", ())

    monkeypatch.setattr(tripo, "tripo_configured", lambda: True)
    monkeypatch.setenv("TRIPO_API_KEY", "tsk_secret_value")
    prompt, servers = tripo.prepare_tripo_skill("P", run_dir=tmp_path, candidate=candidate, plugin_id="own-agent")
    assert "mcp__tripo3d__tripo_" in prompt and ".claude/skills/tripo3d/SKILL.md" in prompt
    assert (candidate / ".claude/skills/tripo3d/SKILL.md").is_file()
    assert (candidate / ".agents/skills/tripo3d/SKILL.md").is_file()
    assert [server["name"] for server in servers] == ["tripo3d"]
    assert "tsk_secret_value" not in json.dumps(servers) + prompt
    assert servers == tripo.tripo_mcp_servers(tmp_path, candidate)  # deterministic for Continue

    assert tripo.prepare_tripo_skill("P", run_dir=tmp_path, candidate=candidate, plugin_id="dsh") == ("P", ())


def test_api_key_comes_from_the_private_env_file(tmp_path, monkeypatch):
    key_file = tmp_path / "tripo.env"
    key_file.write_text("# comment\nTRIPO_API_KEY='tsk_from_file'\n")
    monkeypatch.delenv("TRIPO_API_KEY", raising=False)
    monkeypatch.setattr(tripo, "KEY_FILE", key_file)
    assert tripo.load_api_key() == "tsk_from_file"
    with pytest.raises(tripo.TripoError):
        tripo.TripoClient("not-a-key")


def test_extreme_retexture_reuses_a_model_without_spending_twice(tmp_path):
    service, client = _service(tmp_path, budget=30)
    service.run_dir.mkdir(parents=True)
    (service.run_dir / "result.json").write_text(json.dumps({
        "build": {"harness_options": {"tripo_quality_profile": "extreme"}}}))
    target = service.candidate / "assets/tripo/driver/model.glb"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"original rig")
    guide = service.candidate / "guide.png"
    guide.write_bytes(b"guide")
    first = service.retexture_model("driver", "original", reference_image_path="guide.png")
    second = service.retexture_model("driver", "original", reference_image_path="guide.png")
    assert second["reused"] and second["task_id"] == first["task_id"]
    assert client.created == [("/models/texture", {"input": "original", "model": "v3.0-20250812",
        "pbr": True, "texture_quality": "extreme", "texture_prompt": {"image": "file_token_1"}})]
    with pytest.raises(tripo.TripoError, match="budget"):
        service.retexture_model("driver", "another-model")
    client.remote[first["task_id"]] = {"status": "success", "credits_consumed": 30,
                                       "output": {"model_url": "https://cdn.example/texture.glb"}}
    files = service.wait([first["task_id"]])["tasks"][first["task_id"]]["files"]
    assert files == [f"assets/tripo/driver/textures/{first['task_id']}/retexture.glb"]
    assert target.read_bytes() == b"original rig"


def test_concurrent_retexture_services_share_one_paid_submission(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import time

    class SlowClient(FakeClient):
        def create(self, endpoint, body):
            time.sleep(0.08)
            return super().create(endpoint, body)

    client = SlowClient()
    gate = Barrier(2)
    def submit():
        service = tripo.TripoService(tmp_path / "run", tmp_path / "candidate", client=client, budget_credits=30)
        gate.wait(timeout=5)
        return service.retexture_model("driver", "previous-model", "extreme")["task_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(submit) for _ in range(2)]
        assert [call.result() for call in calls] == ["task-1", "task-1"]
    assert len(client.created) == 1


def _refused(number):
    """Tripo's out-of-credits answer, numbered so a test can tell which attempt was reported."""
    return {"code": 2010, "message": f"You don't have enough credit to create this task ({number})",
            "suggestion": "Please purchase more credit"}


def _api(monkeypatch, *answers):
    """A real TripoClient whose requests get ``answers`` in turn, each an HTTP status and JSON body."""
    calls, waits = [], []

    def opener(request, timeout):
        calls.append((request.get_method(), request.full_url))
        status, payload = answers[len(calls) - 1]
        body = io.BytesIO(json.dumps(payload).encode())
        if status != 200:
            raise HTTPError(request.full_url, status, "refused", {}, body)
        return body

    monkeypatch.setattr(tripo.time, "sleep", waits.append)
    return tripo.TripoClient("tsk_test", opener=opener), calls, waits


def test_out_of_credits_is_asked_three_times_and_the_last_refusal_is_raised(monkeypatch):
    # Tripo documents 403; a 200 that carries the code is the same refusal.
    client, calls, waits = _api(monkeypatch, (403, _refused(1)), (200, _refused(2)), (403, _refused(3)))
    with pytest.raises(tripo.TripoCreditsExhausted,
                       match=r"^Tripo error 2010 .* this task \(3\) \(Please purchase more credit\)$"):
        client.create("/generation/text-to-model", {"prompt": "a crate"})
    assert len(calls) == tripo.CREDIT_ATTEMPTS == 3
    assert waits == [tripo.CREDIT_RETRY_SECONDS] * 2


def test_a_later_attempt_returns_once_credits_are_back_and_other_refusals_are_not_repeated(monkeypatch):
    client, calls, waits = _api(monkeypatch, (403, _refused(1)), (200, {"code": 0, "data": {"task_id": "t-1"}}))
    assert client.create("/generation/text-to-model", {"prompt": "a crate"}) == "t-1"
    assert len(calls) == 2 and waits == [tripo.CREDIT_RETRY_SECONDS]

    client, calls, waits = _api(monkeypatch, (400, {"code": 1004, "message": "face_limit is invalid"}))
    with pytest.raises(tripo.TripoError, match="1004") as refused:
        client.create("/generation/text-to-model", {"prompt": "a crate"})
    assert not isinstance(refused.value, tripo.TripoCreditsExhausted)
    assert len(calls) == 1 and waits == []


@pytest.mark.parametrize("submit", [lambda service: service.generate_model(name="crate", prompt="a wooden crate"),
                                    lambda service: service.rig_check("model-task")],
                         ids=["paid task", "free rig check"])
def test_a_task_refused_for_credits_on_every_attempt_is_recorded_for_the_harness(tmp_path, monkeypatch, submit):
    client, calls, _waits = _api(monkeypatch, *((403, _refused(n)) for n in (1, 2, 3)))
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    service = tripo.TripoService(tmp_path / "run", candidate, client=client, budget_credits=100)
    assert tripo.credits_exhausted(service.run_dir) == ""
    with pytest.raises(tripo.TripoCreditsExhausted):
        submit(service)
    assert len(calls) == 3 and service.committed_credits() == 0
    assert tripo.credits_exhausted(service.run_dir) == (
        "Tripo error 2010 You don't have enough credit to create this task (3) (Please purchase more credit)")
    # The next round asks Tripo afresh, whether or not its tools are bound.
    tripo.prepare_tripo_skill("P", run_dir=service.run_dir, candidate=candidate, plugin_id="codex_goals")
    assert tripo.credits_exhausted(service.run_dir) == ""
