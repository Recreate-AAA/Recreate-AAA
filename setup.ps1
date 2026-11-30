# Prepare this checkout on Windows: the Python environment, the browser the judge replays in, the three.js the pages
# load, the pages `recreate serve` shows, and the recording-to-game skill for every coding agent on this machine.
# `-Cv` also makes the CV runtime (cameras, depth, poses, detection).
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

# One entry, recording-to-game, where coding agents look in every folder: ~/.agents/skills and each installed
# agent's own skills folder, with this checkout's path in CHECKOUT so the skill finds the pipeline. The other skills
# are handed to the analysis and the build where they apply; copies an earlier setup put in this folder are removed.
foreach ($old in ".claude/skills", ".agents/skills") {
    foreach ($name in "recording-to-game", "recreate-aaa", "video-to-game-understanding", "builder-progress", "tripo3d") {
        $target = Join-Path $old $name
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    }
}
foreach ($agent in ".agents", ".claude", ".cursor", ".gemini", ".copilot", ".config/opencode") {
    if ($agent -ne ".agents" -and -not (Test-Path (Join-Path $HOME $agent))) { continue }
    $skill = Join-Path (Join-Path (Join-Path $HOME $agent) "skills") "recording-to-game"
    if (Test-Path $skill) { Remove-Item -Recurse -Force $skill }
    New-Item -ItemType Directory -Force (Split-Path $skill) | Out-Null
    Copy-Item -Recurse skills/recording-to-game $skill
    [IO.File]::WriteAllText((Join-Path $skill "CHECKOUT"), "$PSScriptRoot`n")
    Write-Output "skill: $skill"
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

Write-Output "ready. In any folder, ask your coding agent to recreate a gameplay video as a game."
