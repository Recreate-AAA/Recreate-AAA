#!/bin/bash
# The part of scripts.splat_build that needs a graphics card, on a machine reached over ssh (through Slurm when
# $GBB_GPU_SBATCH is set): depths, the splats, what moves, packing. One connection: the frames with the cameras
# found here and these scripts go up, scripts.splat_build carries on there (--retrain --reconstruct), and the
# build comes back.
#
#   scripts/splat/remote.sh BUILD [splat_build options]
#   for scripts.splat_build:  GBB_SPLAT_REMOTE="scripts/splat/remote.sh"
#
#   GBB_GPU_SSH     the ssh command that reaches the machine, e.g. "ssh -i $HOME/.ssh/key -l user host"
#   GBB_GPU_DIR     a work folder there
#   GBB_GPU_PYTHON  a python there with numpy, scipy, cv2, PIL, torch, transformers and gsplat
#   GBB_GPU_SETUP   shell run there first (load modules, unpack environments: ffmpeg and ffprobe on PATH); optional
#   GBB_GPU_SBATCH  sbatch options (account, partition, one GPU, --time); unset runs it on the host itself
#   GBB_SPLAT_*     scripts.splat_build's own settings (TRAINER, SEGMENT), as commands for that machine
set -euo pipefail
build=$(cd "$1" && pwd); shift
name=$(basename "$build"); remote=$GBB_GPU_DIR/jobs/$(date +%m%d-%H%M%S)-$$
root=$(cd "$(dirname "$0")/../.." && pwd)
job=$(mktemp -d); mkdir -p "$job/runs/cv-runtime/bin"
printf '#!/bin/bash\nexec %s "$@"\n' "$GBB_GPU_PYTHON" > "$job/runs/cv-runtime/bin/python"; chmod +x "$job/runs/cv-runtime/bin/python"
{
  # The work is done on the machine's own disk: a shared one is slow with thousands of small files.
  printf '#!/bin/bash\n%s\nwork=$(mktemp -d /tmp/splat-XXXXXX); trap "rm -rf $work" EXIT; cd $work && tar --ignore-zeros -xf %q/up.tar\n' "${GBB_GPU_SETUP:-true}" "$remote"
  printf '[ -d build ] || mv %q build\n' "$name"
  for setting in $(compgen -e | grep '^GBB_SPLAT_' | grep -v '^GBB_SPLAT_REMOTE$'); do printf 'export %s=%q\n' "$setting" "${!setting}"; done
  printf 'runs/cv-runtime/bin/python -m scripts.splat_build build --out build --retrain --reconstruct %s &&\n' "$*"
  printf "  tar -cf %q/build.tar --exclude='build/.*' --exclude=recording.mp4 build\n" "$remote"      # without its working files, and the recording is here already
} > "$job/job.sh"
run="bash job.sh > log.txt 2>&1"
[ -n "${GBB_GPU_SBATCH:-}" ] && run="sbatch --wait $GBB_GPU_SBATCH --job-name=splat --output=log.txt job.sh >&2"
sent=""                                 # the recording, its inputs, the frames and their cameras, and what an earlier run already made of them
for item in controller.json input.jsonl recording.mp4 gamepad.jsonl frame_timestamps.jsonl exposure.json .splat/data/images .splat/data/poses.json \
            .splat/data/points.npz .splat/data/mask.png .splat/data/ignore .splat/data/images_as_filmed .splat/data/depth .splat/data/sky .splat/data/people; do
  [ -e "$build/$item" ] && sent="$sent $name/$item"
done
# Up: three archives end to end (tar --ignore-zeros reads through them). Back: splat_build's own lines, then the build.
{ tar --no-xattrs -C "$root" -cf - $(cd "$root" && find scripts bench_builder -name '*.py'); tar --no-xattrs -C "$(dirname "$build")" -cf - $sent; tar --no-xattrs -C "$job" -cf - runs; } \
  | $GBB_GPU_SSH "mkdir -p '$remote' && cd '$remote' && cat > up.tar && cat > job.sh <<'JOB' && { $run || true; }; { grep -E '^[0-9:]{8} ' log.txt || tail -5 log.txt; } >&2; cat build.tar
$(cat "$job/job.sh")
JOB" \
  | tar -C "$build" --strip-components=1 -xf -
rm -rf "$job"
