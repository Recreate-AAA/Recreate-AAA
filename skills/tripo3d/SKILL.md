---
name: tripo3d
description: Generate textured, rigged and animated 3D models (GLB) with the host-side Tripo3D tools for a AAA-quality web game turned from gameplay video — characters/NPCs with walk/run/idle/shoot/hurt clips, first-person weapons, vehicles and hero props. Use when primitives or hand-written geometry cannot match the reference footage.
---

# Tripo3D asset skill

A host-side MCP server named `tripo3d` wraps the Tripo3D API (v3). The API key lives on the host; you never see,
read or print it. All tools are `mcp__tripo3d__tripo_*`. Generated files are written into this project under
`assets/tripo/<name>/` and can be loaded by the game directly.

## Pre-generated assets

If `assets/tripo/assets.json` exists, the host already generated the Video Agent's asset manifest before your
first turn. Read it before generating anything: ready entries list `files.model` (normalized and web-optimized),
the reference crops, measured `size_m`, instancing hints and their Tripo task ids (`tripo_tasks.rig` lets
`tripo_animate` add a clip without regenerating). Only generate what is missing, failed or skipped there, and check
the entries under `uncertain` in a screenshot.

When the build selects `tripo_quality_profile=extreme`, both pre-generation and on-demand models request extreme
textures and PBR. The local optimizer retains textures up to 4096 px. Check `requested_quality` in the index or
the model request's texture tier in `tripo_assets` before reusing an older asset, then verify its appearance in game.

## When to use it

- **Use it** for things the player looks at and recognises: the companion and enemy characters, the weapon held in
  first person, cars, distinctive props (elevator panel, security door, vending machine, neon sign geometry).
- **Don't use it** for walls, floors, corridors, simple boxes, or anything that is easier to build procedurally.
- Match the reference footage: describe what you *see* (silhouette, clothing, materials, colours, wear), not the
  franchise. **Never put game, brand, character or company names in prompts** — they get rejected and add nothing.

## Tools

| Tool | Cost (credits) | What it does |
|---|---|---|
| `tripo_balance()` | 0 | Account balance and this run's committed credits / budget |
| `tripo_concept_image(name, prompt, reference_image_path="", template="t_pose")` | 5 | Clean concept image. With `reference_image_path` (a PNG/JPEG/WebP **inside this project**, e.g. a crop of a reference frame) it restyles that picture; `t_pose` gives a rig-ready full-body pose |
| `tripo_generate_model(name, prompt=…\|image_path=…\|image_task_id=…, series="h3.1", face_limit=20000, texture_quality="standard", smart_low_poly=False, negative_prompt="", model_seed=None, texture_seed=None)` | text 20, image 30 (h3.1 standard); `none` texture −10; `detailed` +10; `extreme` +20; `smart_low_poly` +10; `p1` ≈40–50; `p2` ≈110 | Text- or image-to-3D. Exactly one of `prompt`, `image_path`, `image_task_id` (a concept-image task id) |
| `tripo_retexture_model(name, model_task_id, texture_quality="standard", reference_image_path="")` | standard 10, detailed 20, extreme 30 | Reuse a previous model's geometry. Repeated identical requests within a run reuse their task. Download with `tripo_wait`, then check position/UV alignment before transferring maps to an existing skinned mesh. Original rig and animation files stay in place. |
| `tripo_rig_check(model_task_id)` | 0 | Whether a model can be rigged (`output.riggable`, `output.rig_type`) |
| `tripo_rig(name, model_task_id, rig_type="biped")` | 25 | Humanoid skeleton (Mixamo bone names) + skin → `rig.glb` (mesh, no clips) |
| `tripo_animate(name, rig_task_id, animation, in_place=False)` | 10 | One clip on that rig → `anim-<animation>.glb` (skeleton + clip, no mesh). Presets: `idle walk run dive climb jump slash shoot hurt fall turn` (no dedicated death clip: use `fall` or `hurt`) |
| `tripo_wait(task_ids, timeout_seconds=90)` | 0 | Poll up to ~90 s, **download results as soon as they finish**, return file paths. Call again for ids still pending |
| `tripo_optimize(path, texture_size=1024)` | 0 | Local glTF-Transform pass → `<file>.web.glb` (quantized geometry + WebP textures). Default 1024; 2048 for first-person assets; extreme builds use 4096 |
| `tripo_assets()` | 0 | Everything generated in this run, with statuses and files |

Tasks run in parallel on Tripo: start several `tripo_generate_model` calls, then pass all their ids to one
`tripo_wait`. Generation takes ~1–3 min, rigging ~30 s, clips ~10 s. Never re-submit a task just because it is still
running — wait again. Failed tasks are not charged; change the prompt/image before retrying.

Concept-image templates are `t_pose`, `character_completion`, `3d_enhance`, `variants`, `figure`, or an empty
string. For an isolated prop extraction, use `template=""` and describe the extraction in the prompt;
the provider rejects the obsolete `asset_extraction` template before creating a task.

## Recipes

### Character (companion or enemy) — ≈ 85–125 credits

1. Pick 1–3 clear reference frames of the character (front view if possible). Crop the character into a PNG inside
   the project (e.g. `verification/crops/companion.png`) with ffmpeg or a small script.
2. `tripo_concept_image(name="companion", reference_image_path="verification/crops/companion.png",
   prompt="full-body character, T-pose, arms straight out, neutral studio lighting, plain background, <clothing, hair,
   skin, colours you see>", template="t_pose")` → wait → **look at the downloaded image** before spending more.
3. `tripo_generate_model(name="companion", image_task_id=<concept task id>, face_limit=20000)` → wait → look at
   `model-rendered-image.webp`.
4. `tripo_rig_check` → `tripo_rig(name="companion", model_task_id=<model task id>)` → wait.
5. One `tripo_animate` per clip you need (`idle`, `walk` with `in_place=True`, `run` with `in_place=True`, `shoot`,
   `hurt`, `fall`) → wait.
6. `tripo_optimize("assets/tripo/companion/rig.glb")`; the animation files are already small.

### First-person weapon — ≈ 30–40 credits

`tripo_generate_model(name="pistol", prompt="<compact semi-automatic pistol, materials, colours, details from the
footage>, isolated, no hands, no background", face_limit=15000, texture_quality="detailed")`, then
`tripo_optimize(..., texture_size=2048)`. Attach it to the camera rig in code; animate recoil, reload and sway
procedurally. Hands/arms can be simple procedural geometry or a second generated model.

### Props and vehicles — ≈ 20–40 credits each

- Prop: `prompt="<object>, isolated, no people, no background, flat bottom"`, `face_limit` 2000–8000, optionally
  `smart_low_poly=True`.
- Flat, texture-heavy objects (doors, wall panels, signs): crop a straight-on reference frame and use
  `image_path=…`.
- Car: `face_limit` 20000–40000.

## Using the files in three.js

```js
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
const loader = new GLTFLoader();
const rig = await loader.loadAsync('assets/tripo/companion/rig.web.glb');
const companion = rig.scene;                       // mesh + skeleton, metres (auto_size)
const mixer = new THREE.AnimationMixer(companion);
const clips = {};
for (const name of ['idle', 'walk', 'run']) {      // every clip comes from the same rig task,
  const anim = await loader.loadAsync(`assets/tripo/companion/anim-${name}.glb`);
  clips[name] = mixer.clipAction(anim.animations[0]);   // so bone names match the rig
}
clips.idle.play();                                 // crossFadeTo() between clips; mixer.update(dt) each frame
```

- **Orientation:** pre-generated files are already turned to face -Z with +Y up. Raw Tripo models are Y-up but their
  yaw follows the source image: the side shown in it faces +X (characters, vehicles, doors), while weapons lie
  side-on with the barrel along +Z or -Z. Check the first raw model in a screenshot and fix it once with a root
  rotation (`rotation.y = Math.PI / 2` turns +X to -Z).
- **Pivot:** pre-generated files already sit on their pivot. For raw models put the feet on the ground in code
  (compute the bounding box, offset by `-box.min.y`).
- **Lighting:** the models have PBR materials (`MeshStandardMaterial`); they need scene lights or an environment map
  to read correctly, so match the footage's lighting rather than relying on emissive tricks.
- **Budget the page:** load each GLB once and clone (`SkeletonUtils.clone`) for repeated enemies; keep the total
  download reasonable (optimize everything that is shown).

## Rules

- Check `tripo_balance()` before a batch; the run budget is enforced by the tools — reuse assets instead of
  regenerating when it gets tight.
- Inspect every preview image before chaining paid steps (rig, clips). Re-roll with a different `model_seed` or a
  better crop if the result does not match the reference.
- Keep a short note of what each asset is for (e.g. in your build notes); the tools already record task ids,
  requests and files in the run ledger.
