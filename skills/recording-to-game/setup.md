Reference for the recording-to-game skill: what a machine needs before the reconstruction runs, and how to check each.

# Setting up a machine

Nothing here is installed by the scripts. Check each line before the first run; a missing piece shows up as a failed
stage half an hour in.

| What | Where it is looked for | Check |
|---|---|---|
| The project's own environment (the judge: Playwright with Chromium) | `uv run` | `uv run python -c "import playwright, bench_builder"` |
| ffmpeg and ffprobe | `PATH` | `ffmpeg -version` |
| The CV runtime: Python 3.12 with numpy, scipy, opencv-python, pillow, pycolmap (cameras), rtmlib and onnxruntime (people, poses) | `runs/cv-runtime/bin/python` | `runs/cv-runtime/bin/python -c "import cv2, scipy, pycolmap, rtmlib, onnxruntime"` |
| three.js for the pages | `runs/agent-toolchain/*/node_modules/three` (the pipeline's agent toolchain) | `ls runs/agent-toolchain/*/node_modules/three/build/three.module.js` |
| A graphics card for training and for following what moves | `runs/gpu.env`, from `scripts/splat/gpu.env.example` | below |
| A graphics card for replays (a splat page cannot be replayed in software) | this machine: `GBB_GL_BACKEND=auto` | `scripts.mirror` on any reconstructed build ends in a minute or two, not an hour |
| A Tripo key, only for figures with bodies (`--characters`, `scripts.model`) | as `bench_builder.tripo_tools` reads it | `scripts.model` says so when there is none |

The CV runtime, where it does not exist yet:

```bash
uv venv --python 3.12 runs/cv-runtime
uv pip install --python runs/cv-runtime/bin/python numpy scipy opencv-python pillow pycolmap rtmlib onnxruntime
```

## The graphics card for training

Copy `scripts/splat/gpu.env.example` to `runs/gpu.env` (the `runs/` folder is not in git: the file names your
machine, account and key) and fill it in; every line is explained there and in `scripts/splat/remote.sh`. The other
machine needs a Python with numpy, scipy, cv2, PIL, torch, transformers and gsplat, ffmpeg, and for what moves a
second environment with SAM 2.1 and its weights. Then:

```bash
source runs/gpu.env && $GBB_GPU_SSH true && echo reached        # (zsh: ${=GBB_GPU_SSH} true)
```

For the scripts, `source runs/gpu.env` first. For the pipeline, start its server with `GBB_SPLAT_ENV=runs/gpu.env`
(the `backend-reconstruction` entry of `.claude/launch.json` does), and it is sourced for each reconstruction.
On a shared cluster: one card per job, no work on the login node, and do not touch jobs that are not yours.

## A first run that proves the setup

The shortest whole pass is the place alone, no builder: any recording with its input trace, about half an hour.

```bash
source runs/gpu.env
uv run python -m scripts.direct_build SESSION --out runs/first --about "what the recording shows" --rounds 0
```

Healthy: the log ends with `place: scene ..., control ...; delayed inputs ...; off the path 1.0` and
`runs/first/build/index.html` opens as the place. Read the lines before it against `stages.md`.
