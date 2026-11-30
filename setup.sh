#!/usr/bin/env bash
# Prepare this checkout: the Python environment, the browser the judge replays in, the three.js the pages load,
# the pages `recreate serve` shows, and the recording-to-game skill for every coding agent on this machine. `--cv`
# also makes the CV runtime (cameras, depth, poses, detection).
set -euo pipefail
cd "$(dirname "$0")"

uv sync
uv run playwright install chromium

# The scripts take three.js from runs/agent-toolchain/*/node_modules/three (as the benchmark's toolchain lays it out).
three=runs/agent-toolchain/vendored/node_modules/three
rm -rf "$three" && mkdir -p "$(dirname "$three")" && cp -R vendor/three "$three"

# One entry, recording-to-game, where coding agents look in every folder: ~/.agents/skills and each installed
# agent's own skills folder, with this checkout's path in CHECKOUT so the skill finds the pipeline. The other skills
# are handed to the analysis and the build where they apply; copies an earlier setup put in this folder are removed.
rm -rf .claude/skills/{recording-to-game,recreate-aaa,video-to-game-understanding,builder-progress,tripo3d}
rm -rf .agents/skills/{recording-to-game,recreate-aaa,video-to-game-understanding,builder-progress,tripo3d}
checkout=$(pwd -W 2>/dev/null || pwd)
for agent in .agents .claude .cursor .gemini .copilot .config/opencode; do
  [ "$agent" = .agents ] || [ -d "$HOME/$agent" ] || continue
  skill="$HOME/$agent/skills/recording-to-game"
  rm -rf "$skill" && mkdir -p "$(dirname "$skill")" && cp -R skills/recording-to-game "$skill"
  printf '%s\n' "$checkout" > "$skill/CHECKOUT"
  echo "skill: $skill"
done

# The pages `recreate serve` shows: frontend/dist, built from the locked dependencies.
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run build

if [ "${1:-}" = "--cv" ]; then
  uv venv --python 3.12 runs/cv-runtime
  uv pip install --python runs/cv-runtime/bin/python numpy scipy opencv-python pillow pycolmap rtmlib onnxruntime \
    torch torchvision transformers "ultralytics==8.4.142"
fi

echo "ready. In any folder, ask your coding agent to recreate a gameplay video as a game."
