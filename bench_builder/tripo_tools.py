"""Run-bound Tripo3D (API v3) asset-generation tools for Builder agents.

The server runs on the host, outside the agent: the API key is read here from
``TRIPO_API_KEY`` or a private env file (``GBB_TRIPO_ENV``, default
``~/.config/gamedevbench/tripo.env``) and never enters the prompt, the run
directory or the MCP configuration. Every created task is recorded in
``<run>/tripo/ledger.json``; downloaded files land in
``<candidate>/assets/tripo/<name>/`` so the game can load them directly.
"""

from __future__ import annotations

import argparse
from functools import wraps
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import uuid

# Harnesses launch this absolute file from the candidate, outside the repository.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bench_builder.util.file_lock import exclusive_file_lock

BASE_URL = os.environ.get("GBB_TRIPO_BASE_URL", "https://openapi.tripo3d.ai/v3").rstrip("/")
KEY_FILE = Path(os.environ.get("GBB_TRIPO_ENV", "~/.config/gamedevbench/tripo.env")).expanduser()
DEFAULT_BUDGET_CREDITS = 3000
SKILL_SOURCE = Path(__file__).resolve().parents[1] / "skills/tripo3d/SKILL.md"
# Harnesses that run MCP servers next to the live local candidate.
# Recreate-AAA: the builds `recreate build` prepares, whose tools run as local servers (`recreate tool`).
TRIPO_HARNESSES = frozenset({"own-agent"})

SERIES = {"h3.1": "v3.1-20260211", "h3.0": "v3.0-20250812", "p1": "P1-20260311", "p2": "P2-20260801"}
RIG_MODEL = "v3.0-20260909"
IMAGE_MODEL = "seedream_v4"
RIG_PRESETS = ("idle", "walk", "run", "dive", "climb", "jump", "slash", "shoot", "hurt", "fall", "turn")
QUALITY_PROFILES = ("manifest", "extreme")
EXTREME_TEXTURE_SIZE = 4096
TEXTURE_TIERS = ("none", "standard", "detailed", "extreme")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_TERMINAL_OK = "success"
_PENDING = {"queued", "running"}
# Tripo refuses a task the account cannot pay for with this code. Every request is made up to
# CREDIT_ATTEMPTS times while that is the answer: credits frozen for in-flight tasks come back
# when those fail, and a refused request created nothing, so asking again cannot double-bill.
OUT_OF_CREDITS = 2010
CREDIT_ATTEMPTS = 3
CREDIT_RETRY_SECONDS = 10
# Written into the run when a task was refused on every attempt; the Harness ends the build round
# on it (harness_plugins.acpx) and prepare_tripo_skill clears it for the next round.
CREDITS_EXHAUSTED = Path("tripo/credits-exhausted.json")


class TripoError(ValueError):
    """An expected failure whose message is safe to show the agent."""


class TripoCreditsExhausted(TripoError):
    """Tripo refused a request because the account is out of credits."""


# ---------------------------------------------------------------- credentials

def load_api_key() -> str:
    key = os.environ.get("TRIPO_API_KEY", "").strip()
    if not key and KEY_FILE.is_file():
        for line in KEY_FILE.read_text(encoding="utf-8").splitlines():
            name, _, value = line.strip().partition("=")
            if name.strip() == "TRIPO_API_KEY":
                key = value.strip().strip("'\"")
    return key


def tripo_configured() -> bool:
    return load_api_key().startswith("tsk_")


# ---------------------------------------------------------------- cost model

def check_quality_profile(value: str) -> str:
    if value not in QUALITY_PROFILES:
        raise TripoError("tripo_quality_profile must be one of: " + ", ".join(QUALITY_PROFILES))
    return value


def generation_cost(series: str, mode: str, texture: str, *, geometry_detailed: bool = False,
                    smart_low_poly: bool = False) -> int:
    """Credits for one 3D generation (Tripo pricing page, 2026-10)."""
    tier = TEXTURE_TIERS.index(texture)
    if series.startswith("h"):
        base = (10, 20, 30, 40)[tier] + (10 if mode != "text" else 0)
    elif series == "p1":
        base = (30, 40, 50, 60)[tier] + (10 if mode != "text" else 0)
    else:  # p2
        base = (100, 110, 120, 130)[tier]
    return base + (20 if geometry_detailed else 0) + (10 if smart_low_poly else 0)


# ---------------------------------------------------------------- HTTP client

class TripoClient:
    def __init__(self, api_key: str, base_url: str = BASE_URL, *, opener: Callable = urlopen):
        if not api_key.startswith("tsk_"):
            raise TripoError("Tripo is not configured on this host")
        self._key = api_key
        self.base_url = base_url
        self._open = opener

    def _request(self, method: str, path: str, **options: Any) -> dict:
        """One API call, asked again while Tripo answers that the account is out of credits.

        Returns the first success; after CREDIT_ATTEMPTS refusals the last one is raised.
        """
        for _attempt in range(CREDIT_ATTEMPTS - 1):
            try:
                return self._send(method, path, **options)
            except TripoCreditsExhausted:
                time.sleep(CREDIT_RETRY_SECONDS)
        return self._send(method, path, **options)

    def _send(self, method: str, path: str, *, body: dict | None = None,
              multipart: tuple[str, bytes, str] | None = None, retry_limits: bool = False) -> dict:
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        data = None
        if multipart is not None:
            filename, payload, content_type = multipart
            boundary = uuid.uuid4().hex
            data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
                    f"Content-Type: {content_type}\r\n\r\n").encode() + payload + f"\r\n--{boundary}--\r\n".encode()
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        for attempt in range(6):
            try:
                with self._open(Request(self.base_url + path, data=data, method=method, headers=headers),
                                timeout=60) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except HTTPError as exc:
                text = exc.read().decode("utf-8", "replace")
                try:
                    payload = json.loads(text)
                except ValueError:
                    payload = {"message": text[:300]}
                code = payload.get("code") if isinstance(payload, dict) else None
                # Rate/concurrency limits reject the request before a task exists, so a
                # retry cannot double-bill; other failures are surfaced unchanged.
                if exc.code == 429 and (retry_limits or code in {1007, 2000}) and attempt < 5:
                    delay = float(exc.headers.get("Retry-After") or 2 ** attempt)
                    time.sleep(min(delay, 32))
                    continue
                if exc.code >= 500 and method == "GET" and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise _refusal(exc.code, payload) from None
            except URLError as exc:
                if method == "GET" and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise TripoError(f"Tripo request failed: {exc.reason}") from None
        if not isinstance(payload, dict) or payload.get("code") not in (0, None):
            raise _refusal(200, payload)
        return payload.get("data") if isinstance(payload.get("data"), dict) else payload

    def balance(self) -> dict:
        return self._request("GET", "/account/balance")

    def upload_image(self, path: Path) -> str:
        content_type = mimetypes.guess_type(path.name)[0] or "image/png"
        data = self._request("POST", "/files", multipart=(path.name, path.read_bytes(), content_type))
        token = data.get("file_token")
        if not isinstance(token, str):
            raise TripoError("Tripo upload returned no file token")
        return token

    def create(self, endpoint: str, body: dict) -> str:
        data = self._request("POST", endpoint, body=body)
        task_id = data.get("task_id")
        if not isinstance(task_id, str):
            raise TripoError("Tripo returned no task id")
        return task_id

    def tasks(self, task_ids: list[str]) -> dict[str, dict]:
        data = self._request("POST", "/tasks/list", body={"task_ids": task_ids}, retry_limits=True)
        tasks = data.get("tasks") or {}
        if isinstance(tasks, list):
            tasks = {item.get("task_id"): item for item in tasks if isinstance(item, dict)}
        return {key: value for key, value in tasks.items() if isinstance(value, dict)}

    def download(self, url: str, destination: Path) -> int:
        # Signed CDN URLs need no credentials; never forward the API key to them.
        with self._open(Request(url, headers={"User-Agent": "gamedevbench-tripo/1"}), timeout=180) as response:
            destination.parent.mkdir(parents=True, exist_ok=True)
            tmp = destination.with_suffix(destination.suffix + ".part")
            with tmp.open("wb") as output:
                shutil.copyfileobj(response, output)
        tmp.replace(destination)
        return destination.stat().st_size


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise TripoError("name must be 1-64 chars of a-z, 0-9, '_' or '-' (it becomes the asset folder)")


def _error_text(status: int, payload: Any) -> str:
    if not isinstance(payload, dict):
        return f"Tripo HTTP {status}"
    parts = [f"Tripo error {payload.get('code', status)}", str(payload.get("message") or "").strip()]
    if payload.get("suggestion"):
        parts.append(f"({payload['suggestion']})")
    return " ".join(part for part in parts if part)


def _refusal(status: int, payload: Any) -> TripoError:
    out_of_credits = isinstance(payload, dict) and payload.get("code") == OUT_OF_CREDITS
    return (TripoCreditsExhausted if out_of_credits else TripoError)(_error_text(status, payload))


def _output_urls(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    """Collect every http(s) URL in a task output with the key that names it."""
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            found += _output_urls(item, key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += _output_urls(item, f"{prefix}_{index}")
    elif isinstance(value, str) and value.startswith(("https://", "http://")):
        found.append((prefix or "file", value))
    return found


def optimize_glb(source: Path, texture_size: int = 1024) -> dict:
    """Local glTF-Transform pass -> ``<stem>.web.glb`` beside ``source`` (quantized, WebP)."""
    if texture_size not in {512, 1024, 2048, EXTREME_TEXTURE_SIZE}:
        raise TripoError("texture_size must be 512, 1024, 2048 or 4096")
    target = source.with_name(source.stem + ".web.glb")
    skinned = b'"skins"' in source.read_bytes()[:4 * 1024 * 1024]
    # On Windows npx is npx.cmd, which subprocess only finds by its full path.
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if npx is None:
        raise TripoError("glTF optimize needs Node.js: npx is not on PATH")
    command = [npx, "-y", "@gltf-transform/cli@4.5.1", "optimize", str(source), str(target),
               "--compress", "quantize", "--texture-compress", "webp", "--texture-size", str(texture_size)]
    if skinned:
        command += ["--simplify", "false", "--flatten", "false", "--join", "false",
                    "--instance", "false", "--palette", "false"]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
    if completed.returncode != 0 or not target.is_file():
        raise TripoError("glTF optimize failed: " + (completed.stderr or completed.stdout)[-600:])
    return {"output": target, "input_bytes": source.stat().st_size, "output_bytes": target.stat().st_size,
            "skinned": skinned}


# ---------------------------------------------------------------- run-bound service

class TripoService:
    """Create Tripo tasks for one build run, enforce its credit budget, store results."""

    def __init__(self, run_dir: Path, candidate: Path, client: TripoClient | None = None,
                 budget_credits: int | None = None):
        self.run_dir = run_dir.resolve()
        self.candidate = candidate.resolve()
        self.assets = self.candidate / "assets" / "tripo"
        self.ledger_path = self.run_dir / "tripo" / "ledger.json"
        self.budget = int(budget_credits if budget_credits is not None else
                          os.environ.get("GBB_TRIPO_BUDGET_CREDITS", DEFAULT_BUDGET_CREDITS))
        self._client = client
        self._ledger_lock = self.ledger_path.with_suffix(".lock")

    @property
    def client(self) -> TripoClient:
        if self._client is None:
            self._client = TripoClient(load_api_key())
        return self._client

    @property
    def quality_profile(self) -> str:
        # Read the host's current build policy on each request. A resumed MCP session
        # keeps its original binding even when the next round upgrades texture quality.
        try:
            result = json.loads((self.run_dir / "result.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return "manifest"
        options = (result.get("build") or {}).get("harness_options") or {}
        return check_quality_profile(options.get("tripo_quality_profile", "manifest"))

    # -- ledger
    def _ledger(self) -> dict:
        if self.ledger_path.is_file():
            return json.loads(self.ledger_path.read_text(encoding="utf-8"))
        return {"budget_credits": self.budget, "tasks": {}}

    def _save(self, ledger: dict) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.ledger_path)

    @staticmethod
    def _task_cost(task: dict) -> float:
        if task["status"] == _TERMINAL_OK:
            actual = task.get("credits_consumed")
            return float(task["estimate"] if actual is None else actual)
        return task["estimate"] if task["status"] in _PENDING else 0

    def _committed(self, ledger: dict) -> float:
        return sum(self._task_cost(task) for task in ledger["tasks"].values())

    def task_commitments(self, *, include_pending: bool = True) -> dict[str, float]:
        with exclusive_file_lock(self._ledger_lock):
            return {key: self._task_cost(task) for key, task in self._ledger()["tasks"].items()
                    if include_pending or task["status"] == _TERMINAL_OK}

    def committed_credits(self) -> float:
        """Credits spent or reserved by this run's tasks so far."""
        with exclusive_file_lock(self._ledger_lock):
            return self._committed(self._ledger())

    def _create(self, endpoint: str, body: dict) -> str:
        """Create a task; when Tripo refused it for credits on every attempt, record that in the run.

        Only creating a task spends credits. A builder without the assets it asked for would go on
        with stand-ins, so the Harness ends the build round on the record (see credits_exhausted).
        """
        try:
            return self.client.create(endpoint, body)
        except TripoCreditsExhausted as exc:
            record = self.run_dir / CREDITS_EXHAUSTED
            record.parent.mkdir(parents=True, exist_ok=True)
            tmp = record.with_suffix(".tmp")
            tmp.write_text(json.dumps({"message": str(exc), "attempts": CREDIT_ATTEMPTS, "at": time.time()}) + "\n",
                           encoding="utf-8")
            tmp.replace(record)
            raise

    def _start(self, *, name: str, kind: str, endpoint: str, body: dict, estimate: int,
               label: str = "", reuse_key: str = "") -> dict:
        _check_name(name)
        with exclusive_file_lock(self._ledger_lock):
            ledger = self._ledger()
            if reuse_key:
                for task_id, task in ledger["tasks"].items():
                    if task.get("reuse_key") == reuse_key and task["status"] in _PENDING | {_TERMINAL_OK}:
                        return {"task_id": task_id, "name": name, "kind": kind, "reused": True, "estimated_credits": 0,
                                "next": "Call tripo_wait with this task_id."}
            committed = self._committed(ledger)
            if committed + estimate > self.budget:
                raise TripoError(
                    f"Run budget exceeded: {committed:.0f} of {self.budget} credits committed, "
                    f"this {kind} costs about {estimate}. Reuse existing assets instead.")
            task_id = self._create(endpoint, body)
            ledger["tasks"][task_id] = {
                "name": name, "kind": kind, "label": label, "endpoint": endpoint, "request": body,
                "estimate": estimate, "status": "queued", "files": [], "created_at": time.time(),
                **({"reuse_key": reuse_key} if reuse_key else {}),
            }
            self._save(ledger)
        return {"task_id": task_id, "name": name, "kind": kind, "estimated_credits": estimate,
                "next": "Call tripo_wait with this task_id (it downloads the result when ready)."}

    def _image_file(self, image_path: str) -> Path:
        path = Path(image_path)
        path = (self.candidate / path) if not path.is_absolute() else path
        path = path.resolve()
        if not path.is_relative_to(self.candidate):
            raise TripoError("image_path must be a file inside the project directory")
        if path.suffix.casefold() not in _IMAGE_SUFFIXES or not path.is_file():
            raise TripoError("image_path must be an existing PNG, JPEG or WebP file")
        if path.stat().st_size > 20 * 1024 * 1024:
            raise TripoError("image_path must be at most 20 MB")
        return path

    def _image_token(self, image_path: str) -> str:
        return self.client.upload_image(self._image_file(image_path))

    # -- tools
    def balance(self) -> dict:
        with exclusive_file_lock(self._ledger_lock):
            ledger = self._ledger()
        account = self.client.balance()
        return {"account_balance": account.get("balance"), "account_frozen": account.get("frozen"),
                "run_budget_credits": self.budget, "run_committed_credits": round(self._committed(ledger), 2),
                "run_tasks": len(ledger["tasks"])}

    def concept_image(self, name: str, prompt: str, reference_image_path: str = "",
                      template: str = "t_pose") -> dict:
        _check_name(name)
        if template not in {"", "t_pose", "character_completion", "3d_enhance", "variants", "figure"}:
            raise TripoError("template must be t_pose, character_completion, 3d_enhance, variants, figure or empty")
        body: dict[str, Any] = {"prompt": prompt.strip()}
        if template:
            body["template"] = template
        if reference_image_path:
            body |= {"input": self._image_token(reference_image_path), "model": "seedream_v5"}
            endpoint = "/generation/image-to-image"
        else:
            body["model"] = IMAGE_MODEL
            endpoint = "/generation/text-to-image"
        return self._start(name=name, kind="concept_image", endpoint=endpoint, body=body, estimate=5)

    def generate_model(self, name: str, prompt: str = "", image_path: str = "", image_task_id: str = "",
                       series: str = "h3.1", face_limit: int = 20000, texture_quality: str = "standard",
                       smart_low_poly: bool = False, negative_prompt: str = "",
                       model_seed: int | None = None, texture_seed: int | None = None) -> dict:
        if series not in SERIES:
            raise TripoError("series must be one of: " + ", ".join(SERIES))
        if texture_quality not in TEXTURE_TIERS:
            raise TripoError("texture_quality must be one of: " + ", ".join(TEXTURE_TIERS))
        if self.quality_profile == "extreme":
            texture_quality = "extreme"
        _check_name(name)
        sources = [bool(prompt.strip()), bool(image_path), bool(image_task_id)]
        if sum(sources) != 1:
            raise TripoError("give exactly one of prompt (text-to-model), image_path or image_task_id")
        if not 500 <= int(face_limit) <= 200000:
            raise TripoError("face_limit must be between 500 and 200000 for web assets")
        textured = texture_quality != "none"
        body: dict[str, Any] = {"model": SERIES[series], "face_limit": int(face_limit), "texture": textured,
                                "pbr": textured, "auto_size": True}
        if textured:
            body["texture_quality"] = texture_quality
        if smart_low_poly:
            if not series.startswith("h"):
                raise TripoError("smart_low_poly is only available on h3.1/h3.0")
            if int(face_limit) > 20000:
                raise TripoError("smart_low_poly needs face_limit <= 20000")
            body["smart_low_poly"] = True
        if model_seed is not None:
            body["model_seed"] = int(model_seed)
        if texture_seed is not None:
            body["texture_seed"] = int(texture_seed)
        if image_path or image_task_id:
            mode = "image"
            body["input"] = image_task_id.strip() or self._image_token(image_path)
            endpoint = "/generation/image-to-model"
        else:
            mode = "text"
            body["prompt"] = prompt.strip()[:1024]
            if negative_prompt.strip():
                body["negative_prompt"] = negative_prompt.strip()[:255]
            endpoint = "/generation/text-to-model"
        estimate = generation_cost(series, mode, texture_quality, smart_low_poly=smart_low_poly)
        return self._start(name=name, kind="model", endpoint=endpoint, body=body, estimate=estimate)

    def retexture_model(self, name: str, model_task_id: str, texture_quality: str = "standard",
                        reference_image_path: str = "") -> dict:
        """Generate replacement PBR maps for an existing model, keeping the original model and rig files."""
        _check_name(name)
        if not model_task_id.strip() or texture_quality not in ("standard", "detailed", "extreme"):
            raise TripoError("Provide a model task id and a standard, detailed or extreme texture tier")
        tier = "extreme" if self.quality_profile == "extreme" else texture_quality
        body = {"input": model_task_id.strip(), "model": SERIES["h3.0"], "texture_quality": tier, "pbr": True}
        identity = {**body, "name": name}
        if reference_image_path:
            guide = self._image_file(reference_image_path)
            identity["guide_sha256"] = hashlib.sha256(guide.read_bytes()).hexdigest()
            body["texture_prompt"] = {"image": self.client.upload_image(guide)}
        reuse_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return self._start(name=name, kind="retexture", endpoint="/models/texture", body=body,
                           estimate={"standard": 10, "detailed": 20, "extreme": 30}[tier], reuse_key=reuse_key)

    def rig_check(self, model_task_id: str) -> dict:
        task_id = self._create("/animations/rig-check", {"input": model_task_id})
        with exclusive_file_lock(self._ledger_lock):
            ledger = self._ledger()
            source = ledger["tasks"].get(model_task_id, {})
            ledger["tasks"][task_id] = {"name": source.get("name", "rig-check"), "kind": "rig_check",
                                        "label": "", "endpoint": "/animations/rig-check",
                                        "request": {"input": model_task_id}, "estimate": 0,
                                        "status": "queued", "files": [], "created_at": time.time()}
            self._save(ledger)
        return {"task_id": task_id, "estimated_credits": 0,
                "next": "Call tripo_wait; output.riggable and output.rig_type tell whether to rig."}

    def rig(self, name: str, model_task_id: str, rig_type: str = "biped") -> dict:
        body = {"input": model_task_id, "model": RIG_MODEL, "rig_type": rig_type, "spec": "mixamo",
                "out_format": "glb"}
        return self._start(name=name, kind="rig", endpoint="/animations/rig", body=body, estimate=25)

    def animate(self, name: str, rig_task_id: str, animation: str, in_place: bool = False) -> dict:
        preset = animation.removeprefix("preset:")
        if preset not in RIG_PRESETS:
            raise TripoError("animation must be one of: " + ", ".join(RIG_PRESETS))
        body = {"input": rig_task_id, "animation": f"preset:{preset}", "out_format": "glb",
                "export_with_geometry": False, "animate_in_place": bool(in_place)}
        return self._start(name=name, kind="animation", endpoint="/animations/retarget", body=body,
                           estimate=10, label=preset)

    def wait(self, task_ids: list[str], timeout_seconds: int = 90) -> dict:
        ids = list(dict.fromkeys(str(item) for item in task_ids))
        if not ids or len(ids) > 50:
            raise TripoError("give 1-50 task ids")
        deadline = time.monotonic() + max(5, min(int(timeout_seconds), 240))
        results: dict[str, dict] = {}
        while True:
            remote = self.client.tasks(ids)
            with exclusive_file_lock(self._ledger_lock):
                ledger = self._ledger()
                for task_id in ids:
                    info = remote.get(task_id)
                    entry = ledger["tasks"].get(task_id)
                    if info is None:
                        results[task_id] = {"status": "not_found"}
                        continue
                    status = str(info.get("status") or "unknown")
                    result = {"status": status, "progress": info.get("progress")}
                    if entry is not None:
                        entry["status"] = status if status in _PENDING | {_TERMINAL_OK} else "failed"
                        if status == _TERMINAL_OK and not entry["files"]:
                            entry["credits_consumed"] = info.get("credits_consumed")
                            entry["output"] = {k: v for k, v in (info.get("output") or {}).items()
                                               if not isinstance(v, str) or not v.startswith("http")}
                            entry["files"] = self._download(task_id, entry, info.get("output") or {})
                        result |= {"name": entry["name"], "kind": entry["kind"], "files": entry["files"],
                                   "credits_consumed": entry.get("credits_consumed")}
                    if status == _TERMINAL_OK:
                        output = info.get("output") or {}
                        result["output"] = {k: v for k, v in output.items()
                                            if not isinstance(v, str) or not v.startswith("http")}
                    elif status not in _PENDING:
                        result["error"] = " ".join(str(info.get(key) or "") for key in ("error_code", "error_message")).strip()
                    results[task_id] = result
                self._save(ledger)
            if all(item["status"] not in _PENDING for item in results.values()) or time.monotonic() >= deadline:
                break
            time.sleep(3)
        pending = [task_id for task_id, item in results.items() if item["status"] in _PENDING]
        return {"tasks": results, "pending": pending,
                "next": "Call tripo_wait again for the pending ids." if pending else "All tasks finished."}

    def _download(self, task_id: str, entry: dict, output: dict) -> list[str]:
        folder = self.assets / entry["name"]
        if entry["kind"] == "retexture":
            if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
                raise TripoError("Invalid task id for the texture output")
            folder = folder / "textures" / task_id
        files = []
        urls = _output_urls(output)
        model_count = sum(key.startswith("model") for key, _url in urls)
        for key, url in urls:
            suffix = Path(urlsplit(url).path).suffix.casefold() or ".bin"
            if key.startswith("model"):
                stem = entry["kind"] if entry["kind"] != "animation" else f"anim-{entry['label']}"
                if model_count > 1:
                    stem += "-" + key.replace("model_urls_", "").replace("model_url", "0")
            else:
                stem = f"{entry['kind']}-{key.replace('_url', '').replace('_', '-')}"
                if entry["kind"] == "animation":
                    stem += f"-{entry['label']}"
            destination = folder / f"{stem}{suffix}"
            self.client.download(url, destination)
            files.append(destination.relative_to(self.candidate).as_posix())
        (folder / f"{entry['kind']}{'-' + entry['label'] if entry['label'] else ''}.task.json").write_text(
            json.dumps({"task_id": task_id, "request": entry["request"], "files": files}, indent=2) + "\n",
            encoding="utf-8")
        return files

    def optimize(self, path: str, texture_size: int = 1024) -> dict:
        source = (self.candidate / path).resolve()
        if not source.is_relative_to(self.candidate) or source.suffix.casefold() != ".glb" or not source.is_file():
            raise TripoError("path must be a .glb file inside the project directory")
        if self.quality_profile == "extreme":
            texture_size = EXTREME_TEXTURE_SIZE
        result = optimize_glb(source, texture_size)
        return {"input": path, "output": result["output"].relative_to(self.candidate).as_posix(),
                "input_bytes": result["input_bytes"], "output_bytes": result["output_bytes"],
                "skinned": result["skinned"], "three_js": "GLTFLoader loads it directly (KHR_mesh_quantization, WebP)."}

    def assets_list(self) -> dict:
        with exclusive_file_lock(self._ledger_lock):
            ledger = self._ledger()
        rows = [{"task_id": task_id, "name": task["name"], "kind": task["kind"], "label": task["label"],
                 "status": task["status"], "files": task["files"],
                 **({"texture_quality": task["request"].get("texture_quality", "none")}
                    if task["kind"] == "model" else {})}
                for task_id, task in ledger["tasks"].items()]
        return {"tasks": rows, "run_committed_credits": round(self._committed(ledger), 2),
                "run_budget_credits": self.budget}


# ---------------------------------------------------------------- MCP wiring

def create_tripo_mcp_server(service: TripoService) -> Any:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    def expose(method):
        @wraps(method)
        def call(**kwargs):
            try:
                return method(**kwargs)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise ToolError(str(exc)) from exc
        return call

    server = MCPServer("tripo3d")
    for tool_name, method in (
        ("tripo_balance", service.balance),
        ("tripo_concept_image", service.concept_image),
        ("tripo_generate_model", service.generate_model),
        ("tripo_retexture_model", service.retexture_model),
        ("tripo_rig_check", service.rig_check),
        ("tripo_rig", service.rig),
        ("tripo_animate", service.animate),
        ("tripo_wait", service.wait),
        ("tripo_optimize", service.optimize),
        ("tripo_assets", service.assets_list),
    ):
        server.tool(name=tool_name)(expose(method))
    return server


def tripo_mcp_servers(run_dir: Path, candidate: Path) -> tuple[dict[str, Any], ...]:
    """Bind run and project paths only; credentials stay on the host."""
    return ({
        "name": "tripo3d",
        "command": sys.executable,
        "args": [str(Path(__file__).resolve()), "--run-dir", str(run_dir.resolve()),
                 "--candidate", str(candidate.resolve()), "--stdio"],
        "env": [],
    },)


def credits_exhausted(run_dir: Path) -> str:
    """Tripo's last refusal once this run's account ran out of credits in the round, or ""."""
    record = run_dir / CREDITS_EXHAUSTED
    if not record.is_file():
        return ""
    try:
        message = json.loads(record.read_text(encoding="utf-8")).get("message")
    except (OSError, ValueError, AttributeError):
        message = None
    return str(message or "Tripo is out of credits")


def prepare_tripo_skill(prompt: str, *, run_dir: Path, candidate: Path, plugin_id: str,
                        quality_profile: str = "manifest") -> tuple[str, tuple[dict[str, Any], ...]]:
    """Install the tripo3d skill into the candidate and describe the bound tools.

    Returns the prompt unchanged and no servers when Tripo is not configured on
    this host or the harness cannot run MCP servers beside the candidate.
    """
    # Every round asks Tripo afresh: the account may have been topped up since one ran out.
    (run_dir / CREDITS_EXHAUSTED).unlink(missing_ok=True)
    if plugin_id not in TRIPO_HARNESSES or not tripo_configured() or not SKILL_SOURCE.is_file():
        return prompt, ()
    skill = SKILL_SOURCE.read_text(encoding="utf-8")
    for root in (".claude/skills", ".agents/skills"):
        destination = candidate / root / "tripo3d" / "SKILL.md"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(skill, encoding="utf-8")
    budget = int(os.environ.get("GBB_TRIPO_BUDGET_CREDITS", DEFAULT_BUDGET_CREDITS))
    prompt += (
        "\n\n## 3D assets: Tripo3D skill\n\n"
        "A host-side `tripo3d` MCP server generates textured, rigged and animated 3D models for this "
        "project (tools `mcp__tripo3d__tripo_*`; if your client hides MCP tools until loaded, search for "
        "them by that name). Read the `tripo3d` skill first: `.claude/skills/tripo3d/SKILL.md`. Use it "
        "for characters, weapons, vehicles and hero props that primitives cannot match; keep simple "
        f"architecture procedural. This run may spend at most {budget} Tripo credits; the tools enforce "
        "it. Downloaded files appear under `assets/tripo/<name>/` in this project.\n"
    )
    if check_quality_profile(quality_profile) == "extreme":
        prompt += (
            "This build requires extreme Tripo textures. All new models use texture_quality=extreme "
            "and PBR. Use tripo_assets to check older models' texture tiers; verify the model loaded in "
            "the game, its materials and its appearance against reference frames. tripo_optimize allows "
            "textures up to 4096 px in this build.\n"
        )
    return prompt, tripo_mcp_servers(run_dir, candidate)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--stdio", action="store_true", help="Serve MCP over stdio")
    parser.add_argument("--balance", action="store_true", help="Print the account balance and exit")
    args = parser.parse_args(argv)
    service = TripoService(args.run_dir, args.candidate)
    if args.balance:
        print(json.dumps(service.balance(), indent=2))
        return 0
    if not args.stdio:
        parser.error("choose --stdio or --balance")
    create_tripo_mcp_server(service).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
