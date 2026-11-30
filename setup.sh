#!/usr/bin/env bash
# Prepare this folder: the Python environment, the browser the judge replays in, the three.js the pages load,
# and the skills for Claude Code and Codex. `--cv` also makes the CV runtime (cameras, depth, poses, detection).
set -euo pipefail
cd "$(dirname "$0")"

uv sync
uv run playwright install chromium

# The scripts take three.js from runs/agent-toolchain/*/node_modules/three (as the benchmark's toolchain lays it out).
three=runs/agent-toolchain/vendored/node_modules/three
rm -rf "$three" && mkdir -p "$(dirname "$three")" && cp -R vendor/three "$three"

for home in .claude/skills .agents/skills; do
  mkdir -p "$home"
  for skill in skills/*/; do
    name=$(basename "$skill"); rm -rf "$home/$name"; cp -R "$skill" "$home/$name"
  done
done

if [ "${1:-}" = "--cv" ]; then
  uv venv --python 3.12 runs/cv-runtime
  uv pip install --python runs/cv-runtime/bin/python numpy scipy opencv-python pillow pycolmap rtmlib onnxruntime \
    torch torchvision transformers "ultralytics==8.4.142"
fi

echo "ready. Open this folder with your coding agent and ask it to rebuild a recording as a game."
