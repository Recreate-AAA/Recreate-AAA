# Prepare this folder on Windows: the Python environment, the browser the judge replays in, the three.js the pages
# load, the recording-to-game skill where coding agents look for skills, and the pages `recreate serve` shows. `-Cv` also makes the CV runtime
# (cameras, depth, poses, detection).
param([switch]$Cv)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

uv sync
if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run playwright install chromium
if ($LASTEXITCODE) { exit $LASTEXITCODE }

# The scripts take three.js from runs/agent-toolchain/*/node_modules/three (as the benchmark's toolchain lays it out).
$three = "runs/agent-toolchain/vendored/node_modules/three"
if (Test-Path $three) { Remove-Item -Recurse -Force $three }
New-Item -ItemType Directory -Force (Split-Path $three) | Out-Null
Copy-Item -Recurse vendor/three $three

# One entry: recording-to-game. The other skills are handed to the analysis and the build where they apply, so
# copies an earlier setup put here (and the old recreate-aaa entry) are removed.
foreach ($home_ in ".claude/skills", ".agents/skills") {
    New-Item -ItemType Directory -Force $home_ | Out-Null
    foreach ($name in "recording-to-game", "recreate-aaa", "video-to-game-understanding", "builder-progress", "tripo3d") {
        $target = Join-Path $home_ $name
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    }
    Copy-Item -Recurse skills/recording-to-game (Join-Path $home_ "recording-to-game")
}

# The pages `recreate serve` shows: frontend/dist, built from the locked dependencies.
npm --prefix frontend ci --no-audit --no-fund
if ($LASTEXITCODE) { exit $LASTEXITCODE }
npm --prefix frontend run build
if ($LASTEXITCODE) { exit $LASTEXITCODE }

if ($Cv) {
    uv venv --python 3.12 runs/cv-runtime
    uv pip install --python runs/cv-runtime/Scripts/python.exe numpy scipy opencv-python pillow pycolmap rtmlib onnxruntime `
        torch torchvision transformers "ultralytics==8.4.142"
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
# The scripts start the CV runtime as runs/cv-runtime/bin/python; Windows keeps it in Scripts/.
if (Test-Path runs/cv-runtime/Scripts/python.exe) {
    New-Item -ItemType Directory -Force runs/cv-runtime/bin | Out-Null
    Copy-Item -Force runs/cv-runtime/Scripts/python.exe runs/cv-runtime/bin/python.exe
}

Write-Output "ready. Open this folder with your coding agent and ask it to rebuild a recording as a game."
