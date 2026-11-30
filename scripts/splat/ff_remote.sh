#!/bin/bash
# The cameras of a folder of frames from the feed-forward geometry model, on a GPU machine reached over ssh
# (through Slurm when $GBB_GPU_SBATCH is set). For recordings without an input trace:
#
#   scripts/splat/ff_remote.sh FRAMES OUT.npz
#   for scripts.direct_build / scripts.splat_build:  GBB_SPLAT_GEOMETRY="scripts/splat/ff_remote.sh {frames} {out}"
#
#   GBB_GPU_SSH      the ssh command that reaches the machine
#   GBB_GPU_DIR      a work folder there
#   GBB_GPU_SBATCH   sbatch options (account, partition, one GPU, a tight --time); unset runs it directly
#   GBB_FF_SETUP    shell run there first: puts the model's environment in place
#   GBB_FF_PYTHON   a python there with torch
#   GBB_FF_ARGS     "--weights /path/model.safetensors --src /path/to/Pi3" as they are there
set -euo pipefail
frames=$1; out=$2
remote=$GBB_GPU_DIR/jobs/ff-$(date +%m%d-%H%M%S)-$$
here=$(cd "$(dirname "$0")" && pwd)
$GBB_GPU_SSH "mkdir -p '$remote/frames'"
tar -C "$frames" -cf - . | $GBB_GPU_SSH "tar -C '$remote/frames' -xf -"
$GBB_GPU_SSH "cat > '$remote/ff_cameras.py'" < "$here/ff_cameras.py"
run="${GBB_FF_SETUP:-true}; $GBB_FF_PYTHON $remote/ff_cameras.py $remote/frames $remote/cameras.npz $GBB_FF_ARGS"
if [ -n "${GBB_GPU_SBATCH:-}" ]; then
  printf '#!/bin/bash\n%s\n' "$run" | $GBB_GPU_SSH "cat > '$remote/job.sh'"
  $GBB_GPU_SSH "cd '$remote' && sbatch --wait $GBB_GPU_SBATCH --job-name=cameras-ff --output=log.txt job.sh" > /dev/null || true
else
  $GBB_GPU_SSH "cd '$remote' && $run > log.txt 2>&1" || true
fi
$GBB_GPU_SSH "tail -1 '$remote/log.txt'"
$GBB_GPU_SSH "cat '$remote/cameras.npz'" > "$out"
$GBB_GPU_SSH "rm -rf '$remote/frames'"
