#!/usr/bin/env bash
# Prepare this folder: the Python environment, the browser the judge replays in, the three.js the pages load,
# the recording-to-game skill where coding agents look for skills, and the pages `recreate serve` shows. `--cv` also makes the CV runtime (cameras,
# depth, poses, detection).
set -euo pipefail
cd "$(dirname "$0")"

uv sync
uv run playwright install chromium

# The scripts take three.js from runs/agent-toolchain/*/node_modules/three (as the benchmark's toolchain lays it out).
three=runs/agent-toolchain/vendored/node_modules/three
rm -rf "$three" && mkdir -p "$(dirname "$three")" && cp -R vendor/three "$three"

# One entry: recording-to-game. The other skills are handed to the analysis and the build where they apply, so
# copies an earlier setup put here (and the old recreate-aaa entry) are removed.
mkdir -p .claude/skills .agents/skills
rm -rf .claude/skills/{recording-to-game,recreate-aaa,video-to-game-understanding,builder-progress,tripo3d}
rm -rf .agents/skills/{recording-to-game,recreate-aaa,video-to-game-understanding,builder-progress,tripo3d}
cp -R skills/recording-to-game .claude/skills/recording-to-game
cp -R skills/recording-to-game .agents/skills/recording-to-game

# The pages `recreate serve` shows: frontend/dist, built from the locked dependencies.
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run build

if [ "${1:-}" = "--cv" ]; then
  uv venv --python 3.12 runs/cv-runtime
  uv pip install --python runs/cv-runtime/bin/python numpy scipy opencv-python pillow pycolmap rtmlib onnxruntime \
    torch torchvision transformers "ultralytics==8.4.142"
fi

echo "ready. Open this folder with your coding agent and ask it to rebuild a recording as a game."
