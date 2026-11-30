"""Generate the Video Agent's asset manifest with Tripo before the Builder's first turn.

Runs on the host beside the run-bound TripoService, so tasks share its ledger and
credit budget and the API key never reaches the agent. Each entry is generated
once per game and request: results are cached in a per-game library outside run
directories (``<runs>/asset-library/<game>/<request hash>/``), normalized to
three.js conventions (bench_builder.glb_normalize), web-optimized, copied to
``<candidate>/assets/tripo/<id>/`` and indexed in ``assets/tripo/assets.json``,
which the Builder prompt points to.
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable, Mapping
import uuid

from bench_builder import glb_normalize
from bench_builder.asset_manifest import (
    ASSET_ID, ASSET_KINDS, FORWARD_CONVENTIONS, GENERATION_ROUTES, KIND_DEFAULTS, KIND_QUALITY, PIVOTS,
    PRIORITIES, game_key, validate_asset_manifest,
)
from bench_builder.tripo_tools import (
    EXTREME_TEXTURE_SIZE, RIG_PRESETS, SERIES, TEXTURE_TIERS, TRIPO_HARNESSES, TripoCreditsExhausted, TripoError,
    TripoService, check_quality_profile, generation_cost, optimize_glb, tripo_configured,
)

PREGEN_VERSION = 1
CONTRACT_PATH = Path("public-inputs/video_agent/analysis/game_design.json")
INDEX_PATH = Path("assets/tripo/assets.json")
LIBRARY_DIRNAME = "asset-library"
DEFAULT_CAP_SHARE = .5  # of the run budget, leaving the rest for on-demand generation
DEFAULT_TIMEOUT_SECONDS = 20 * 60
DEFAULT_CONCURRENCY = 6
_T_POSE = "full-body character, T-pose, arms straight out, neutral studio lighting, plain background. "
# Prefix for characters designed from text alone (tripo_original_characters=on): the source game's
# people are not copied, so no frame crop is sent and the design is explicitly new.
_ORIGINAL = ("An original character design with an invented face, not a likeness of any real person or of any "
             "existing game or film character. ")
_IN_PLACE = {"walk", "run"}
_PENDING = {"queued", "running"}
CONVENTIONS = {
    "units": "metres", "up": "+Y", "forward": "-Z",
    "forward_meaning": {
        "depicted_front": "the side shown facing the viewer: a character's face, a vehicle's nose, a door's outer face",
        "muzzle": "the working end of a held weapon or tool",
        "none": "no meaningful front; left unrotated",
    },
    "pivot": {
        "base": "bottom centre, resting on y = 0", "grip": "where the hand holds a first-person weapon",
        "center": "bounding-box centre", "back": "centre of the +Z face that touches a wall",
    },
    "three_js": ("GLTFLoader().loadAsync(files.model): gltf.scene is already oriented, scaled and pivoted; only set "
                 "position and rotation.y to place it. Heading toward a direction (dx, dz): rotation.y = "
                 "Math.atan2(-dx, -dz); Object3D.lookAt aims +Z, so rotateY(Math.PI) after it. Instanced entries "
                 "share one geometry (InstancedMesh or clone()); animated characters use SkeletonUtils.clone."),
    "animations": ("files.animations clips bind by bone name to the same entry's files.model; the normalization sits "
                   "in the model's root node, so the clips play unchanged."),
}
PROMPT_SECTION = (
    "\n\n## Pre-generated 3D assets\n\n"
    "Before this session the host generated the Video Agent's asset manifest with Tripo3D. Read "
    "`assets/tripo/assets.json` first. Each ready entry gives `files.model` (a web-optimized GLB), the reference "
    "times and frame crops it was made from, its measured `size_m` and instancing hints. Ready models already use "
    "three.js conventions (metres, +Y up, front or muzzle facing -Z, pivot at the base, grip or back face as "
    "listed), so place `gltf.scene` directly instead of re-orienting or re-scaling it. Entries listed under "
    "`uncertain` were oriented or scaled from weak cues: check them in a screenshot before relying on them. Use "
    "the tripo3d tools only for missing, failed or skipped entries; the pre-generation spent part of this run's "
    "Tripo budget.\n"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read(path: Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _digest(value: Any, length: int) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:length]


def _env_number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def pregeneration_enabled() -> bool:
    return os.environ.get("GBB_TRIPO_PREGEN", "1").strip().casefold() not in {"0", "false", "no", "off"}


def library_root(runs_root: Path) -> Path:
    return Path(os.environ.get("GBB_ASSET_LIBRARY") or Path(runs_root) / LIBRARY_DIRNAME)


# ---------------------------------------------------------------- requests and library

def _effective(entry: Mapping[str, Any]) -> dict[str, Any]:
    defaults = KIND_DEFAULTS.get(entry.get("kind"), KIND_DEFAULTS["prop"])
    return {**entry,
            "generation": entry.get("generation") if entry.get("generation") in GENERATION_ROUTES else defaults["generation"],
            "forward": entry.get("forward") if entry.get("forward") in FORWARD_CONVENTIONS else defaults["forward"],
            "pivot": entry.get("pivot") if entry.get("pivot") in PIVOTS else defaults["pivot"],
            "priority": entry.get("priority") if entry.get("priority") in PRIORITIES else "important",
            "expected_size_m": entry.get("expected_size_m") if isinstance(entry.get("expected_size_m"), Mapping) else {}}


def generation_request(entry: Mapping[str, Any], *, quality_profile: str = "manifest",
                       original_characters: bool = False) -> dict[str, Any]:
    """Everything that changes what Tripo returns; its hash is the library key.

    The reference crop is deliberately excluded: another clip of the same game
    reuses a character generated from the same prompt. ``original_characters``
    is included (as ``concept.reference = "none"``), so a text-only character never
    reuses one that was generated from a crop of the source footage.
    """
    kind = entry["kind"]
    quality = dict(KIND_QUALITY[kind])
    overrides = entry.get("quality") if isinstance(entry.get("quality"), Mapping) else {}
    if isinstance(overrides.get("face_limit"), int) and 500 <= overrides["face_limit"] <= 200000:
        quality["face_limit"] = overrides["face_limit"]
    if overrides.get("texture_quality") in TEXTURE_TIERS:
        quality["texture_quality"] = overrides["texture_quality"]
    if check_quality_profile(quality_profile) == "extreme":
        quality["texture_quality"] = "extreme"
    smart = overrides.get("smart_low_poly") is True and quality["face_limit"] <= 20000
    prompt = " ".join(str(entry["prompt"]).split())
    request: dict[str, Any] = {
        "version": PREGEN_VERSION, "route": entry["generation"], "prompt": prompt,
        "negative_prompt": " ".join(str(entry.get("negative_prompt") or "").split())[:255],
        "series": "h3.1", "face_limit": quality["face_limit"], "texture_quality": quality["texture_quality"],
        "smart_low_poly": smart,
    }
    if entry["generation"] == "concept_image_to_model":
        character = kind == "character"
        original = character and original_characters
        request["concept"] = {"template": "t_pose" if character else "",
                              "prompt": (_T_POSE if character else "") + (_ORIGINAL if original else "") + prompt}
        if original:
            request["concept"]["reference"] = "none"
        rig = entry.get("rig")
        if character and isinstance(rig, Mapping):
            animations = rig.get("animations") if isinstance(rig.get("animations"), list) else []
            request["rig"] = {"animations": sorted({str(a) for a in animations if a in RIG_PRESETS})}
    return request


def estimate_credits(request: Mapping[str, Any]) -> int:
    image = request["route"] == "concept_image_to_model"
    cost = generation_cost(request["series"], "image" if image else "text", request["texture_quality"],
                           smart_low_poly=request["smart_low_poly"]) + (5 if image else 0)
    if "rig" in request:
        cost += 25 + 10 * len(request["rig"]["animations"])
    return cost


class AssetLibrary:
    """Per-game cache of generated and normalized assets, keyed by request hash."""

    def __init__(self, root: Path, game: str):
        self.root = Path(root) / game

    def lookup(self, key: str) -> dict | None:
        meta = _read(self.root / key / "entry.json")
        names = meta.get("names")
        if not isinstance(names, list) or not names or not all((self.root / key / "raw" / n).is_file() for n in names):
            return None
        return meta

    def _commit(self, staging: Path, target: Path) -> None:
        try:
            os.rename(staging, target)
        except OSError:  # Another build stored the same key first; keep that copy.
            shutil.rmtree(staging, ignore_errors=True)

    def store(self, key: str, meta: Mapping[str, Any], folder: Path, names: list[str]) -> None:
        if self.lookup(key) is not None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self.root / key, ignore_errors=True)  # An incomplete earlier copy.
        staging = self.root / f".staging-{uuid.uuid4().hex}"
        (staging / "raw").mkdir(parents=True)
        for name in names:
            shutil.copy2(folder / name, staging / "raw" / name)
        _write(staging / "entry.json", {**meta, "names": names, "stored_at": _now()})
        self._commit(staging, self.root / key)

    def materialize(self, key: str, folder: Path) -> list[str]:
        meta = self.lookup(key) or {}
        folder.mkdir(parents=True, exist_ok=True)
        for name in meta.get("names", []):
            shutil.copy2(self.root / key / "raw" / name, folder / name)
        return list(meta.get("names", []))

    def variant(self, key: str, variant: str) -> Path | None:
        path = self.root / key / "normalized" / variant
        return path if (path / "normalization.json").is_file() else None

    def store_variant(self, key: str, variant: str, folder: Path, names: list[str], normalization: Mapping) -> None:
        parent = self.root / key / "normalized"
        if not (self.root / key).is_dir() or self.variant(key, variant) is not None:
            return
        parent.mkdir(parents=True, exist_ok=True)
        staging = parent / f".staging-{uuid.uuid4().hex}"
        staging.mkdir()
        for name in names:
            shutil.copy2(folder / name, staging / name)
        _write(staging / "normalization.json", normalization)
        self._commit(staging, parent / variant)


# ---------------------------------------------------------------- jobs

@dataclass
class _Job:
    entry: dict
    order: int
    request: dict = field(default_factory=dict)
    key: str = ""
    estimate: int = 0
    status: str = "planned"
    source: str = "tripo"
    tasks: dict[str, str] = field(default_factory=dict)
    done: set[str] = field(default_factory=set)
    files: dict[str, Any] = field(default_factory=dict)
    credits: float = 0.0
    riggable: bool | None = None
    rig_type: str = "biped"
    waiting: set[str] = field(default_factory=set)
    normalization: dict | None = None
    notes: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    error: str = ""
    static_reason: str = ""
    store_key: str = ""

    @property
    def id(self) -> str:
        return str(self.entry.get("id"))

    @property
    def web_texture_size(self) -> int:
        if self.request["texture_quality"] == "extreme":
            return EXTREME_TEXTURE_SIZE
        return 2048 if self.entry["kind"] == "viewmodel" else 1024

    def state(self) -> dict[str, Any]:
        return {"key": self.key, "status": self.status, "source": self.source, "tasks": self.tasks,
                "done": sorted(self.done), "files": self.files, "credits": self.credits,
                "riggable": self.riggable, "rig_type": self.rig_type, "normalization": self.normalization,
                "notes": self.notes, "error": self.error, "estimate": self.estimate,
                "static_reason": self.static_reason, "store_key": self.store_key,
                "web_texture_size": self.web_texture_size}

    def restore(self, saved: Mapping[str, Any]) -> None:
        for name in ("status", "source", "tasks", "files", "credits", "riggable", "rig_type", "normalization",
                     "notes", "error", "static_reason", "store_key"):
            if name in saved:
                setattr(self, name, saved[name])
        self.done = set(saved.get("done", []))


def _jobs(design: Mapping[str, Any], quality_profile: str = "manifest",
          original_characters: bool = False) -> list[_Job]:
    entries = design.get("asset_manifest")
    issues = validate_asset_manifest(design, required=False)
    jobs, seen = [], set()
    for order, raw in enumerate(entries if isinstance(entries, list) else []):
        job = _Job(entry=dict(raw) if isinstance(raw, Mapping) else {"id": f"entry-{order}"}, order=order)
        jobs.append(job)
        problem = ""
        if not isinstance(job.entry.get("id"), str) or not ASSET_ID.fullmatch(job.entry["id"]):
            problem = "id must be 1-64 chars of a-z, 0-9, '_' or '-'"
        elif job.id in seen:
            problem = f"duplicate id {job.id}"
        elif job.entry.get("kind") not in ASSET_KINDS:
            problem = "kind must be one of " + ", ".join(ASSET_KINDS)
        elif not isinstance(job.entry.get("prompt"), str) or len(job.entry["prompt"].strip()) < 12:
            problem = "no usable prompt"
        seen.add(job.id)
        prefixes = (f"asset_manifest.{job.id}.", f"asset_manifest.{job.id}:", f"asset_manifest[{order}]")
        job.issues = [issue for issue in issues if issue.startswith(prefixes)]
        if problem:
            job.status, job.error = "invalid", problem
            continue
        job.entry = _effective(job.entry)
        job.request = generation_request(job.entry, quality_profile=quality_profile,
                                         original_characters=original_characters)
        job.key = _digest(job.request, 24)
        job.estimate = estimate_credits(job.request)
    return jobs


def _reference_crop(package: Path, references: Any, destination: Path) -> dict | None:
    """Crop the clearest reference observation for image-to-image concept art."""
    from PIL import Image, ImageOps, ImageStat

    for reference in references[:3] if isinstance(references, list) else []:
        if not isinstance(reference, Mapping):
            continue
        frame = (package / str(reference.get("frame_path") or "")).resolve()
        box = reference.get("bbox_xyxy")
        if (not frame.is_relative_to(package) or not frame.is_file() or not isinstance(box, list) or len(box) != 4
                or not all(isinstance(v, (int, float)) for v in box) or box[2] <= box[0] or box[3] <= box[1]):
            continue
        with Image.open(frame) as image:
            image = image.convert("RGB")
            pad = .12 * max(box[2] - box[0], box[3] - box[1])
            crop = image.crop((max(0, round(box[0] - pad)), max(0, round(box[1] - pad)),
                               min(image.width, round(box[2] + pad)), min(image.height, round(box[3] + pad))))
        if min(crop.size) < 16:
            continue
        if max(crop.size) < 512:
            factor = 512 / max(crop.size)
            crop = crop.resize((round(crop.width * factor), round(crop.height * factor)), Image.Resampling.LANCZOS)
        # Night-time footage reads as a blob to the image model; stretch its levels first.
        brightened = ImageStat.Stat(crop.convert("L")).mean[0] < 90
        if brightened:
            crop = ImageOps.autocontrast(crop, cutoff=1)
        destination.parent.mkdir(parents=True, exist_ok=True)
        crop.save(destination)
        return {"frame_path": reference.get("frame_path"), "timestamp_seconds": reference.get("timestamp_seconds"),
                "bbox_xyxy": box, "brightened": brightened}
    return None


class _Pregeneration:
    def __init__(self, *, run_dir: Path, candidate: Path, design: Mapping[str, Any], library: AssetLibrary,
                 service: TripoService, optimizer: Callable[[Path, int], Any], package: Path):
        self.run_dir, self.candidate, self.design = run_dir, candidate, design
        self.library, self.service, self.optimizer, self.package = library, service, optimizer, package
        self.folder_root = candidate / "assets" / "tripo"
        self.state_path = run_dir / "tripo" / "pregen.json"

    def relative(self, path: Path) -> str:
        return path.relative_to(self.candidate).as_posix()

    # -- Tripo steps
    def next_steps(self, job: _Job) -> list[tuple[str, Callable[[], dict]]]:
        request, name, tasks = job.request, job.id, job.tasks
        if "concept" in request and "concept" not in tasks:
            crop = None if request["concept"].get("reference") == "none" else _reference_crop(
                self.package, job.entry.get("references"), self.folder_root / name / "reference-crop.png")
            if crop is not None:
                job.files["reference_crop"] = f"assets/tripo/{name}/reference-crop.png"
                job.files["reference_crop_source"] = crop
            return [("concept", lambda: self.service.concept_image(
                name=name, prompt=request["concept"]["prompt"], template=request["concept"]["template"],
                reference_image_path=job.files.get("reference_crop", "")))]
        if "model" not in tasks:
            options = {"series": request["series"], "face_limit": request["face_limit"],
                       "texture_quality": request["texture_quality"], "smart_low_poly": request["smart_low_poly"]}
            if "concept" in request:
                return [("model", lambda: self.service.generate_model(
                    name=name, image_task_id=tasks["concept"], **options))]
            return [("model", lambda: self.service.generate_model(
                name=name, prompt=request["prompt"], negative_prompt=request["negative_prompt"], **options))]
        if "rig" not in request or job.static_reason:
            return []
        if "rig_check" not in tasks:
            return [("rig_check", lambda: self.service.rig_check(tasks["model"]))]
        if not job.riggable:
            return []
        if "rig" not in tasks:
            return [("rig", lambda: self.service.rig(name=name, model_task_id=tasks["model"], rig_type=job.rig_type))]
        return [(f"anim:{preset}", lambda preset=preset: self.service.animate(
                    name=name, rig_task_id=tasks["rig"], animation=preset, in_place=preset in _IN_PLACE))
                for preset in request["rig"]["animations"] if f"anim:{preset}" not in tasks]

    def record(self, job: _Job, step: str, info: Mapping[str, Any]) -> None:
        job.done.add(step)
        job.credits += float(info.get("credits_consumed") or 0)
        files = [str(path) for path in info.get("files") or []]
        glb = next((path for path in files if path.endswith(".glb")), "")
        if step == "concept":
            job.files["concept_image"] = next(iter(files), "")
        elif step == "model":
            job.files["raw"] = glb
            job.files["preview"] = next((p for p in files if "rendered-image" in p), "")
        elif step == "rig_check":
            output = info.get("output") or {}
            job.riggable = bool(output.get("riggable"))
            job.rig_type = str(output.get("rig_type") or "biped")
            if not job.riggable:
                job.notes.append("Tripo's rig check found the model not riggable; it is delivered static")
        elif step == "rig":
            job.files["unrigged"] = job.files.get("raw", "")
            job.files["raw"] = glb
            job.files["preview"] = next((p for p in files if "rendered-image" in p), job.files.get("preview", ""))
        elif step.startswith("anim:"):
            job.files.setdefault("animations", {})[step[5:]] = glb

    # -- library
    def store_generated(self, job: _Job) -> None:
        folder = self.folder_root / job.id
        roles = {role: Path(path).name for role, path in job.files.items()
                 if role in {"raw", "preview", "concept_image", "unrigged"} and path}
        roles["animations"] = {k: Path(v).name for k, v in job.files.get("animations", {}).items() if v}
        request = job.request
        if job.static_reason:  # A later run with budget for the rig should not hit this static copy.
            request = {k: v for k, v in request.items() if k != "rig"}
        job.store_key = _digest(request, 24)
        # A Continue may upgrade an existing asset in place. Cache only this request's
        # outputs, otherwise a previous generation's rig or optimized model travels with it.
        names = {name for role, name in roles.items() if role != "animations"}
        names.update(roles["animations"].values())
        for task_file in folder.glob("*.task.json"):
            record = _read(task_file)
            if record.get("task_id") in job.tasks.values():
                names.add(task_file.name)
                for path in record.get("files", []):
                    output = self.candidate / path
                    if output.parent == folder and output.is_file():
                        names.add(output.name)
        if job.files.get("raw") and names:
            self.library.store(job.store_key, {
                "version": PREGEN_VERSION, "game": self.library.root.name, "id": job.id, "kind": job.entry["kind"],
                "request": request, "roles": roles, "credits": job.credits, "tasks": job.tasks,
                "rig": {"riggable": job.riggable, "rig_type": job.rig_type},
                "notes": [n for n in job.notes if "library" not in n]}, folder, sorted(names))

    def from_library(self, job: _Job, meta: Mapping[str, Any]) -> None:
        folder = self.folder_root / job.id
        self.library.materialize(job.key, folder)
        base = f"assets/tripo/{job.id}/"
        roles = meta.get("roles", {})
        job.files.update({role: base + name for role, name in roles.items() if role != "animations" and name})
        job.files["animations"] = {k: base + v for k, v in roles.get("animations", {}).items()}
        job.riggable, job.rig_type = meta.get("rig", {}).get("riggable"), meta.get("rig", {}).get("rig_type", "biped")
        job.tasks = dict(meta.get("tasks", {}))
        job.source, job.status, job.credits, job.store_key = "library", "generated", 0.0, job.key
        job.notes.append("reused from the per-game asset library (no credits)")

    # -- normalization (worker threads; returns changes for the main thread)
    def postprocess(self, job: _Job) -> dict[str, Any]:
        raw = self.candidate / job.files["raw"]
        preview = self.candidate / job.files["preview"] if job.files.get("preview") else None
        entry = job.entry
        size = {k: entry["expected_size_m"][k] for k in ("width", "height", "depth", "primary")
                if k in entry["expected_size_m"]}
        texture = job.web_texture_size
        variant = _digest({"normalizer": glb_normalize.NORMALIZER_VERSION, "file": raw.name, "kind": entry["kind"],
                           "forward": entry["forward"], "pivot": entry["pivot"], "size": size,
                           "texture": texture}, 16)
        normalized = raw.with_name(raw.stem + ".normalized.glb")
        web = normalized.with_name(normalized.stem + ".web.glb")
        key = job.store_key or job.key
        stored = self.library.variant(key, variant)
        if stored is not None:
            for name in (normalized.name, web.name):
                if (stored / name).is_file():
                    shutil.copy2(stored / name, raw.parent / name)
                else:
                    (raw.parent / name).unlink(missing_ok=True)
            normalization = _read(stored / "normalization.json")
        else:
            normalization = glb_normalize.analyze(raw, kind=entry["kind"], forward=entry["forward"],
                                                  pivot=entry["pivot"], expected_size_m=size, preview=preview)
            glb_normalize.write_normalized(raw, normalized, normalization)
            if not _bounds_match(glb_normalize.measure(normalized), normalization["bounds"]):
                normalization["uncertain"].append("the written file's bounds differ from the analysis")
            try:
                self.optimizer(normalized, texture)
                if not _bounds_match(glb_normalize.measure(web), normalization["bounds"], tolerance=.03):
                    normalization["uncertain"].append("web optimization moved the model's bounds")
            except (TripoError, OSError, subprocess.SubprocessError, glb_normalize.GlbError) as exc:
                web.unlink(missing_ok=True)
                normalization["notes"].append(f"web optimization failed ({exc}); files.model is the full-size GLB")
            self.library.store_variant(key, variant, raw.parent,
                                       [p.name for p in (normalized, web) if p.is_file()], normalization)
        return {"normalization": normalization,
                "files": {"normalized": self.relative(normalized),
                          "model": self.relative(web if web.is_file() else normalized)}}

    # -- bookkeeping
    def save_state(self, jobs: list[_Job], extra: Mapping[str, Any]) -> None:
        _write(self.state_path, {"version": PREGEN_VERSION, "updated_at": _now(), **extra,
                                 "jobs": {job.id: job.state() for job in jobs if job.status != "invalid"}})


def _bounds_match(measured: Mapping[str, list[float]], expected: Mapping[str, list[float]],
                  tolerance: float = .01) -> bool:
    span = max(max(measured["size"]), 1e-6)
    return all(abs(a - b) <= tolerance * span + 1e-4
               for key in ("min", "max") for a, b in zip(measured[key], expected[key]))


def pregenerate_assets(*, run_dir: Path, candidate: Path, library_root: Path, fallback_game: str = "",
                       quality_profile: str = "manifest", service: TripoService | None = None,
                       credit_cap: float | None = None, timeout_seconds: float | None = None, concurrency: int | None = None,
                       poll_seconds: int = 15, optimizer: Callable[[Path, int], Any] | None = None,
                       cancel_requested: Callable[[], bool] | None = None,
                       original_characters: bool = False) -> dict[str, Any]:
    """Generate, normalize and index the run's asset manifest; idempotent per run."""
    run_dir, candidate = Path(run_dir).resolve(), Path(candidate).resolve()
    contract = run_dir / CONTRACT_PATH
    design = json.loads(contract.read_text(encoding="utf-8"))
    service = service or TripoService(run_dir, candidate)
    game = game_key(design, fallback_game)
    work = _Pregeneration(run_dir=run_dir, candidate=candidate, design=design,
                          library=AssetLibrary(library_root, game), service=service,
                          optimizer=optimizer or (lambda path, size: optimize_glb(path, size)),
                          package=contract.parent.parent)
    cancelled = cancel_requested or (lambda: False)
    concurrency = max(1, min(40, int(concurrency or _env_number("GBB_TRIPO_PREGEN_CONCURRENCY", DEFAULT_CONCURRENCY))))
    timeout = float(timeout_seconds if timeout_seconds is not None else
                    _env_number("GBB_TRIPO_PREGEN_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
    deadline = time.monotonic() + timeout
    cap = float(credit_cap if credit_cap is not None else
                _env_number("GBB_TRIPO_PREGEN_CREDITS", service.budget * DEFAULT_CAP_SHARE))
    check_quality_profile(quality_profile)
    if service.quality_profile == "extreme":
        quality_profile = "extreme"
    jobs = _jobs(design, quality_profile, original_characters)
    state = _read(work.state_path)
    saved = state.get("jobs", {})
    # Preserve the cost of superseded requests when the manifest or quality changes.
    previous_task_ids = set(state.get("prior_task_ids", []))
    for old in saved.values():
        if old.get("source") == "tripo":
            previous_task_ids.update(old.get("tasks", {}).values())
    for job in jobs:
        previous = saved.get(job.id) if job.status != "invalid" else None
        if isinstance(previous, Mapping) and previous.get("key") == job.key:
            job.restore(previous)
            if job.status == "ready" and (not (candidate / str(job.files.get("model") or "")).is_file()
                    or (job.request["texture_quality"] == "extreme"
                        and previous.get("web_texture_size") != job.web_texture_size)):
                job.status = "generated" if job.files.get("raw") else "planned"
            elif job.status == "skipped_budget" and not job.tasks:
                job.status, job.error = "planned", ""
            elif job.status == "planned" and job.tasks:
                job.status = "generating"
            elif job.status in {"pending_tripo", "postprocessing"}:
                job.status = "generating" if job.status == "pending_tripo" else "generated"
    # Library hits are free and materialize first; the rest share the pre-generation cap.
    for job in jobs:
        if job.status == "planned" and (meta := work.library.lookup(job.key)) is not None:
            work.from_library(job, meta)
    commitments = service.task_commitments()
    committed = sum(commitments.get(t, 0) for t in previous_task_ids)
    # Pending multi-step jobs still need their rig/animation budget after Continue.
    reserved = sum(max(0, job.estimate - sum(commitments.get(t, 0) for t in job.tasks.values()))
                   for job in jobs if job.source == "tripo" and job.status == "generating")
    available = max(0.0, min(cap - committed, service.budget - sum(commitments.values())) - reserved)
    planned_credits = 0
    rank = {name: index for index, name in enumerate(PRIORITIES)}
    for job in sorted((j for j in jobs if j.status == "planned"), key=lambda j: (rank[j.entry["priority"]], j.order)):
        if planned_credits + job.estimate <= available:
            planned_credits += job.estimate
            job.status = "generating"
        else:
            job.status = "skipped_budget"
            job.error = (f"pre-generation budget: needs about {job.estimate} credits, "
                         f"{max(0, available - planned_credits):.0f} left of the {cap:.0f}-credit cap")
    budget = {"pregeneration_cap_credits": round(cap), "planned_credits": planned_credits,
              "run_budget_credits": service.budget}
    extra = {"game": game, "library": str(work.library.root), "budget": budget,
             "prior_task_ids": sorted(previous_task_ids)}
    work.save_state(jobs, extra)

    futures: dict[Future, _Job] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="asset-normalize") as pool:
        def start_postprocess(job: _Job) -> None:
            if job.files.get("raw"):
                job.status = "postprocessing"
                futures[pool.submit(work.postprocess, job)] = job
            else:
                job.status, job.error = "failed", job.error or "Tripo returned no model file"

        def collect(block: bool) -> None:
            for future in [f for f in futures if block or f.done()]:
                job = futures.pop(future)
                try:
                    result = future.result()
                except Exception as exc:  # Normalization is best effort; the raw GLB still loads.
                    job.files["model"] = job.files["raw"]
                    job.normalization = {"confidence": "low", "notes": [],
                                         "uncertain": [f"not normalized ({type(exc).__name__}: {exc}); "
                                                       "files.model is Tripo's raw output"]}
                else:
                    job.files.update(result["files"])
                    job.normalization = result["normalization"]
                job.status = "ready"

        for job in jobs:
            if job.status == "generated":
                start_postprocess(job)
        in_flight: dict[str, tuple[_Job, str]] = {}
        for job in jobs:  # Resume tasks a previous attempt left running on Tripo.
            if job.status == "generating":
                for step, task_id in job.tasks.items():
                    if step not in job.done:
                        in_flight[task_id] = (job, step)
                        job.waiting.add(task_id)
        failures = 0
        while not cancelled():
            for job in sorted((j for j in jobs if j.status == "generating" and not j.waiting),
                              key=lambda j: (rank[j.entry["priority"]], j.order)):
                if len(in_flight) >= concurrency:
                    break
                steps = work.next_steps(job)
                if not steps:
                    work.store_generated(job)
                    start_postprocess(job)
                    continue
                for step, submit in steps:
                    try:
                        created = submit()
                    except TripoCreditsExhausted:
                        raise  # No later job can be paid for; the Harness ends the round before its first turn.
                    except (TripoError, OSError) as exc:
                        if "model" in job.done:  # Rigging is optional: deliver the static model.
                            job.static_reason = f"{step} not created: {exc}"
                            job.notes.append(job.static_reason)
                        else:
                            job.status = "skipped_budget" if "budget" in str(exc).casefold() else "failed"
                            job.error = f"{step}: {exc}"
                        break
                    job.tasks[step] = created["task_id"]
                    job.waiting.add(created["task_id"])
                    in_flight[created["task_id"]] = (job, step)
            work.save_state(jobs, extra)
            collect(block=False)
            if not in_flight:  # Every remaining job was just finished, failed or handed to post-processing.
                if any(j.status == "generating" and not j.waiting for j in jobs):
                    continue  # Rigging was abandoned this round; finish those jobs next round.
                break
            if time.monotonic() >= deadline:
                break
            try:
                result = service.wait(list(in_flight)[:50], timeout_seconds=poll_seconds)
                failures = 0
            except TripoError as exc:
                failures += 1
                if failures >= 5:
                    for job, _step in in_flight.values():
                        job.error = f"Tripo polling failed: {exc}"
                    break
                time.sleep(min(30, 2 ** failures))
                continue
            for task_id, info in result["tasks"].items():
                if info.get("status") in _PENDING or task_id not in in_flight:
                    continue
                job, step = in_flight.pop(task_id)
                job.waiting.discard(task_id)
                reason = f"{step} failed: {info.get('error') or info.get('status')}"
                if info.get("status") == "success":
                    work.record(job, step, info)
                elif step.startswith("anim:"):  # A missing clip should not cost the character.
                    job.done.add(step)
                    job.notes.append(reason)
                elif step in {"rig_check", "rig"}:
                    job.done.add(step)
                    job.static_reason = reason
                    job.notes.append(reason)
                elif job.status == "generating":
                    job.status, job.error = "failed", reason
        for job in jobs:  # Left by the deadline or a cancel; a Continue resumes from the saved state.
            if job.status == "generating":
                job.status = "pending_tripo" if job.waiting else "planned"
        collect(block=True)
    work.save_state(jobs, extra)
    pregen_ids = previous_task_ids.union(t for job in jobs if job.source == "tripo" for t in job.tasks.values())
    paid = service.task_commitments(include_pending=False)
    budget["spent_credits"] = round(sum(paid.get(t, 0) for t in pregen_ids), 2)
    index = _index(work, jobs, game, budget, cancelled())
    _write(candidate / INDEX_PATH, index)
    return {"status": "cancelled" if cancelled() else "complete", "summary": index["summary"],
            "index": INDEX_PATH.as_posix()}


def _index(work: _Pregeneration, jobs: list[_Job], game: str, budget: Mapping[str, Any],
           cancelled: bool) -> dict[str, Any]:
    assets, uncertain = [], []
    for job in jobs:
        entry = job.entry
        row: dict[str, Any] = {
            "id": job.id, "kind": entry.get("kind"), "status": job.status, "source": job.source,
            "priority": entry.get("priority"), "type_ids": entry.get("type_ids", []),
            "references": entry.get("references", []), "prompt": entry.get("prompt", ""),
            "generation": entry.get("generation"), "forward": entry.get("forward"), "pivot": entry.get("pivot"),
            "expected_size_m": entry.get("expected_size_m", {}), "instancing": entry.get("instancing", {}),
            "files": {k: v for k, v in job.files.items() if v and k not in {"reference_crop_source", "unrigged"}},
            "credits": round(job.credits, 2), "estimated_credits": job.estimate,
        }
        if job.request:
            row["requested_quality"] = {"model": SERIES[job.request["series"]],
                                        "texture_quality": job.request["texture_quality"],
                                        "face_limit": job.request["face_limit"],
                                        "web_texture_size": job.web_texture_size}
        if job.normalization:
            norm = job.normalization
            row["size_m"] = norm.get("size_m")
            row["normalization"] = {k: norm.get(k) for k in ("forward_native", "yaw_degrees", "scale", "scale_from",
                                                            "translation", "confidence", "sources", "uncertain",
                                                            "notes") if k in norm}
            uncertain += [f"{job.id}: {reason}" for reason in norm.get("uncertain", [])]
        if job.tasks:  # e.g. tripo_animate(rig_task_id=tripo_tasks["rig"]) adds a clip without regenerating.
            row["tripo_tasks"] = job.tasks
        if job.status == "pending_tripo":
            row["next"] = "Still running on Tripo: call tripo_wait with tripo_tasks, then tripo_optimize the GLB."
        for name in ("error", "notes", "issues"):
            value = getattr(job, name)
            if value:
                row[name if name != "issues" else "manifest_issues"] = value
        assets.append(row)
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job.status] = counts.get(job.status, 0) + 1
    counts["library_hits"] = sum(job.source == "library" for job in jobs)
    return {
        "version": PREGEN_VERSION, "generated_at": _now(), "game": game, "cancelled": cancelled,
        "conventions": CONVENTIONS,
        "budget": dict(budget),
        "summary": counts, "uncertain": uncertain, "assets": assets,
    }


def prepare_asset_pregeneration(prompt: str, *, run_dir: Path, candidate: Path, plugin_id: str, runs_root: Path,
                                fallback_game: str = "", quality_profile: str = "manifest",
                                original_characters: bool = False,
                                ) -> tuple[str, Callable[..., dict] | None]:
    """Point the Builder prompt at assets.json and return the host step that writes it.

    Returns the prompt unchanged and no step when Tripo is not configured, the
    harness cannot use host MCP tools, or the run has no asset manifest.
    """
    if plugin_id not in TRIPO_HARNESSES or not pregeneration_enabled() or not tripo_configured():
        return prompt, None
    entries = _read(Path(run_dir) / CONTRACT_PATH).get("asset_manifest")
    if not isinstance(entries, list) or not entries:
        return prompt, None

    def run(cancel_requested: Callable[[], bool] | None = None) -> dict:
        try:
            return pregenerate_assets(run_dir=run_dir, candidate=candidate, library_root=library_root(runs_root),
                                      fallback_game=fallback_game, quality_profile=quality_profile,
                                      cancel_requested=cancel_requested,
                                      original_characters=original_characters)
        except Exception as exc:  # The Builder can still generate on demand; never fail the build here.
            message = f"{type(exc).__name__}: {exc}"
            _write(Path(candidate) / INDEX_PATH, {"version": PREGEN_VERSION, "generated_at": _now(),
                                                  "error": f"pre-generation failed: {message}", "assets": [],
                                                  "conventions": CONVENTIONS})
            return {"status": "failed", "error": message}

    return prompt + PROMPT_SECTION, run
