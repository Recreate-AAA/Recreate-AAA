"""Every frame's camera, the lens and depth from a feed-forward geometry model, in one pass over the frames.

    python ff_cameras.py FRAMES_DIR OUT.npz --weights MODEL.safetensors --src PI3_CHECKOUT [--chunk 96] [--overlap 16]

For a recording that came without an input trace: nothing says where the camera was, and reading its motion off
the picture by hand (tracked corners, pairs of frames) broke on a blank wall, a plane filling the view, open
water. A model trained for it returns all cameras at once and gets through those (tried on four recordings with
known paths, 2026-11-15: heading within 1 to 3 degrees before any adjustment, 10 in the middle of a half turn
over a dark sea, where pairs of frames lost 77). The model is Pi3X (github.com/yyfz/Pi3: code BSD-3-Clause,
weights CC BY-NC 4.0, so not for commercial use); it runs on a CUDA machine (scripts/splat/ff_remote.sh).

Frames that do not fit the card at once go in overlapping chunks, each laid over what is there already on the
frames they share (the turn from their cameras, the size from their depths, the shift from their centres).
Writes names, c2w (N, 4, 4; camera axes right, down, ahead; the model's own unit, roughly metres), hfov_deg,
depth and conf (N, h, w; half the model's size). Needs torch and the model's checkout."""
import argparse, math, os, sys, time
import numpy as np, torch

parser = argparse.ArgumentParser(); parser.add_argument("frames"); parser.add_argument("out")
parser.add_argument("--chunk", type=int, default=96); parser.add_argument("--overlap", type=int, default=16)
parser.add_argument("--weights", required=True); parser.add_argument("--src", required=True)
args = parser.parse_args()
sys.path.insert(0, args.src)
from pi3.models.pi3x import Pi3X                      # noqa: E402
from pi3.utils.basic import load_images_as_tensor     # noqa: E402
from safetensors.torch import load_file               # noqa: E402

dev = torch.device("cuda"); model = Pi3X().to(dev).eval(); model.load_state_dict(load_file(args.weights))
names = sorted(x for x in os.listdir(args.frames) if x.lower().endswith((".png", ".jpg", ".jpeg")))
images = load_images_as_tensor(args.frames, interval=1)          # (N, 3, H, W) in 0..1, on the processor
N, _, H, W = images.shape; kind = torch.bfloat16 if torch.cuda.get_device_capability()[0] >= 8 else torch.float16


def run(first, last):
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=kind):
        out = model(images[first:last].to(dev)[None])
    pose = out["camera_poses"][0].float().cpu().numpy(); local = out["local_points"][0].float(); conf = torch.sigmoid(out["conf"][0, ..., 0].float())
    u = (torch.arange(W, device=dev) + 0.5 - W / 2)[None, None, :].expand_as(local[..., 0]); ok = (conf > 0.5) & (local[..., 0].abs() > 0.2 * local[..., 2]) & (local[..., 2] > 0)
    focal = float((u[ok] * local[..., 2][ok] / local[..., 0][ok]).median()) if ok.any() else float("nan")
    half = lambda x: torch.nn.functional.avg_pool2d(x[:, None], 2)[:, 0].cpu().numpy()
    return pose, half(local[..., 2]), half(conf), focal


size = args.chunk or N; started = time.time()
while True:
    try:
        spans = [(a, min(N, a + size)) for a in range(0, max(1, N - args.overlap), max(1, size - args.overlap))] if size < N else [(0, N)]
        parts = [run(a, b) for a, b in spans]; break
    except torch.OutOfMemoryError:
        torch.cuda.empty_cache(); size = max(24, size // 2); print(f"out of memory: chunks of {size}", flush=True)
c2w, depth, conf = np.zeros((N, 4, 4)), None, None; focals = []
for (a, b), (pose, z, sure, focal) in zip(spans, parts):
    if depth is None:
        depth, conf = np.zeros((N, *z.shape[1:]), np.float32), np.zeros((N, *z.shape[1:]), np.float32)
    turn, scale, shift = np.eye(3), 1.0, np.zeros(3)
    if a > 0:                                            # onto what is there, by the frames both have
        both = range(a, min(b, done))
        M = sum(c2w[k][:3, :3] @ pose[k - a][:3, :3].T for k in both); U, _S, Vt = np.linalg.svd(M); turn = U @ np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))]) @ Vt
        sizes = [np.median(depth[k][conf[k] > 0.5]) / np.median(z[k - a][sure[k - a] > 0.5]) for k in both
                 if (conf[k] > 0.5).sum() > 100 and (sure[k - a] > 0.5).sum() > 100]
        scale = float(np.median(sizes)) if sizes else 1.0     # (frames of open water or sky have no depth to go by: the model's own size is kept)
        shift = np.mean([c2w[k][:3, 3] - scale * turn @ pose[k - a][:3, 3] for k in both], 0)
    for k in range(a if a == 0 else done, b):
        c2w[k] = np.eye(4); c2w[k][:3, :3] = turn @ pose[k - a][:3, :3]; c2w[k][:3, 3] = scale * turn @ pose[k - a][:3, 3] + shift
        depth[k], conf[k] = z[k - a] * scale, sure[k - a]
    done = b; focals.append(focal)
hfov = 2 * math.degrees(math.atan(W / 2 / float(np.nanmedian(focals))))
np.savez_compressed(args.out, names=np.array(names), c2w=c2w, hfov_deg=hfov, depth=depth.astype(np.float16), conf=(conf * 255).astype(np.uint8), size=np.array([W, H]))
print(f"{N} frames at {W}x{H} in {len(spans)} chunk(s) of up to {size}, {time.time() - started:.0f} s; lens {hfov:.2f} degrees; "
      f"peak memory {torch.cuda.max_memory_allocated() / 2 ** 30:.1f} GB", flush=True)
