# Prepare this folder on Windows: the Python environment, the browser the judge replays in, the three.js the pages
# load, and the skills for Claude Code and Codex. `-Cv` also makes the CV runtime (cameras, depth, poses, detection).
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

foreach ($home_ in ".claude/skills", ".agents/skills") {
    New-Item -ItemType Directory -Force $home_ | Out-Null
    foreach ($skill in Get-ChildItem skills -Directory) {
        $target = Join-Path $home_ $skill.Name
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
        Copy-Item -Recurse $skill.FullName $target
    }
}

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
