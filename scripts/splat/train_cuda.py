"""Train the splats on a CUDA machine with gsplat (the local trainer is Brush; this one is for a GPU server).

    python train_cuda.py DATA OUT [--steps 30000] [--sh 0] [--cap 1500000] [--strategy mcmc|default]
                         [--depth 0.0] [--needles 0.0] [--holdout 0] [--views VIEWS.json]

DATA holds images/, mask.png, poses.json and points.npz as cameras.py writes them (black in the mask is what
is fixed on the screen, a HUD: those pixels teach nothing; ignore/NAME.png is the same for one frame, for a
banner that is there only part of the time) and sky/ and depth/ as depth.py does (where a frame
shows sky the splats are to be empty: the page draws the sky behind them); OUT gets splat.ply (the usual 3DGS
layout, read by pack.py), splat.pt and stats.json. Needs only torch, gsplat, numpy and Pillow.

--depth W     pulls the rendered depth to the triangulated points each image sees (weight W, in disparity), or
              to DATA/depth/NAME.npy where depth_prior.py has put a dense depth per image
--needles W   weighs against splats much longer than they are wide: a needle along the line of sight looks
              right from where it was filmed and like a streak from anywhere else
--holdout K   keeps every K-th image out of training and reports how well it is predicted
--views       a list of {"image": path, "centre": [x, y, z], "rotation": world-from-camera 3x3} from anywhere
              (another walk through the place): rendered and compared, never trained on
"""
import argparse, json, math, time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
from gsplat import rasterization
from gsplat.strategy import DefaultStrategy, MCMCStrategy

parser = argparse.ArgumentParser()
parser.add_argument("data", type=Path); parser.add_argument("out", type=Path)
parser.add_argument("--steps", type=int, default=30000); parser.add_argument("--sh", type=int, default=0)
parser.add_argument("--cap", type=int, default=1_500_000); parser.add_argument("--strategy", default="mcmc")
parser.add_argument("--depth", type=float, default=0.0); parser.add_argument("--holdout", type=int, default=0)
parser.add_argument("--needles", type=float, default=0.0)
parser.add_argument("--renders", action="store_true")
parser.add_argument("--views", type=Path, default=None); parser.add_argument("--save-views", type=int, default=0)
args = parser.parse_args()
dev = torch.device("cuda"); torch.manual_seed(0); np.random.seed(0)
args.out.mkdir(parents=True, exist_ok=True)
C0 = 0.28209479177387814


def viewmat(centre, rotation):
    """World-to-camera 4x4 from a camera centre and its world-from-camera rotation (columns right, down, ahead)."""
    R = np.asarray(rotation, np.float64).T
    M = np.eye(4); M[:3, :3] = R; M[:3, 3] = -R @ np.asarray(centre, np.float64)
    return torch.tensor(M, dtype=torch.float32, device=dev)


def picture(path, size):
    return torch.from_numpy(np.asarray(Image.open(path).convert("RGB").resize(size, Image.LANCZOS))).to(dev)


def ssim(a, b):
    """a, b: [1, 3, H, W] in 0..1."""
    g = torch.exp(-(torch.arange(11, device=dev) - 5.0) ** 2 / (2 * 1.5 ** 2)); g = (g / g.sum())
    w = (g[:, None] * g[None, :])[None, None].repeat(3, 1, 1, 1)
    blur = lambda x: F.conv2d(x, w, padding=5, groups=3)
    ma, mb = blur(a), blur(b); va, vb, cov = blur(a * a) - ma * ma, blur(b * b) - mb * mb, blur(a * b) - ma * mb
    return (((2 * ma * mb + 1e-4) * (2 * cov + 9e-4)) / ((ma * ma + mb * mb + 1e-4) * (va + vb + 9e-4))).mean()


meta = json.loads((args.data / "poses.json").read_text())
W, H, focal = int(meta["width"]), int(meta["height"]), float(meta["focal"])
K = torch.tensor([[focal, 0, W / 2], [0, focal, H / 2], [0, 0, 1]], dtype=torch.float32, device=dev)
frames = meta["poses"]
shown = torch.from_numpy(np.asarray(Image.open(args.data / "mask.png").convert("L").resize((W, H))) > 127).to(dev)[..., None].float() \
    if (args.data / "mask.png").is_file() else torch.ones(H, W, 1, device=dev)
images = [picture(args.data / "images" / f["name"], (W, H)) for f in frames]
views = torch.stack([viewmat(f["centre"], f["rotation"]) for f in frames])
empty = [torch.from_numpy(np.asarray(Image.open(p).convert("L").resize((W, H), Image.NEAREST)) > 127).to(dev) if p.is_file() else None
         for p in (args.data / "sky" / (Path(f["name"]).stem + ".png") for f in frames)]
seen = []                                                # per frame: what of it is the place (the mask, less what is drawn on that frame alone)
for f in frames:                                         # ignore/: drawn on the screen for a while; moved/: something that moves (moving.py)
    place = shown
    for own in (args.data / folder / (Path(f["name"]).stem + ".png") for folder in ("ignore", "moved")):
        if own.is_file():
            place = place * torch.from_numpy(np.asarray(Image.open(own).convert("L").resize((W, H), Image.NEAREST)) > 127).to(dev)[..., None].float()
    seen.append(place)
held = [i for i in range(len(frames)) if args.holdout and i % args.holdout == args.holdout // 2]
train = [i for i in range(len(frames)) if i not in set(held)]
centres = np.array([f["centre"] for f in frames]); scene_scale = float(np.linalg.norm(centres - centres.mean(0), axis=1).max()) * 1.1
pts = np.load(args.data / "points.npz")
dense = args.data / "depth"
print(f"{len(train)} training images, {len(held)} held out, {len(pts['points'])} points, scene scale {scene_scale:.2f}", flush=True)

points = torch.tensor(pts["points"], dtype=torch.float32, device=dev)
near = torch.cat([torch.cdist(points[i:i + 4096], points).topk(4, largest=False).values[:, 1:] for i in range(0, len(points), 4096)])
N = len(points)
splats = torch.nn.ParameterDict({
    "means": torch.nn.Parameter(points.clone()),
    "scales": torch.nn.Parameter(torch.log(near.pow(2).mean(1).sqrt().clamp_min(1e-4))[:, None].repeat(1, 3)),
    "quats": torch.nn.Parameter(torch.rand(N, 4, device=dev)),
    "opacities": torch.nn.Parameter(torch.logit(torch.full((N,), 0.5 if args.strategy == "mcmc" else 0.1, device=dev))),
    "sh0": torch.nn.Parameter(((torch.tensor(pts["colours"], dtype=torch.float32, device=dev) / 255 - 0.5) / C0)[:, None, :]),
    "shN": torch.nn.Parameter(torch.zeros(N, (args.sh + 1) ** 2 - 1, 3, device=dev)),
})
rates = {"means": 1.6e-4 * scene_scale, "scales": 5e-3, "quats": 1e-3, "opacities": 5e-2, "sh0": 2.5e-3, "shN": 2.5e-3 / 20}
optimizers = {k: torch.optim.Adam([{"params": splats[k], "lr": rates[k], "name": k}], eps=1e-15) for k in splats}
decay = torch.optim.lr_scheduler.ExponentialLR(optimizers["means"], gamma=0.01 ** (1 / args.steps))
if args.strategy == "mcmc":
    strategy = MCMCStrategy(cap_max=args.cap, refine_stop_iter=int(args.steps * 25 / 30)); state = strategy.initialize_state()
else:
    strategy = DefaultStrategy(refine_stop_iter=int(args.steps / 2), reset_every=3000); state = strategy.initialize_state(scene_scale=scene_scale)
strategy.check_sanity(splats, optimizers)


def render(view, degree, depth=False):
    colours = torch.cat([splats["sh0"], splats["shN"]], 1)
    out, alpha, info = rasterization(splats["means"], splats["quats"], torch.exp(splats["scales"]), torch.sigmoid(splats["opacities"]),
                                     colours, view[None], K[None], W, H, sh_degree=degree, packed=False,
                                     render_mode="RGB+ED" if depth else "RGB", rasterize_mode="antialiased",
                                     absgrad=isinstance(strategy, DefaultStrategy) and strategy.absgrad)
    return out, alpha, info


def sparse_depth(i):
    """Pixels and depths of the triangulated points image ``i`` sees."""
    index = torch.tensor(pts["seen_point"][pts["seen_image"] == i], dtype=torch.long, device=dev)
    cam = points[index] @ views[i, :3, :3].T + views[i, :3, 3]
    uv = cam[:, :2] / cam[:, 2:3] * focal + torch.tensor([W / 2, H / 2], device=dev)
    ok = (cam[:, 2] > 0.05) & (uv[:, 0] > 0) & (uv[:, 0] < W - 1) & (uv[:, 1] > 0) & (uv[:, 1] < H - 1)
    return uv[ok], cam[ok, 2]


def compare(view, image, degree, save=None, place=shown):
    with torch.no_grad():
        out = render(view, degree)[0][0, ..., :3].clamp(0, 1) * place
        truth = image.float() / 255 * place
        if save:
            Image.fromarray((torch.cat([truth, out], 1) * 255).byte().cpu().numpy()).resize((W, H // 2)).save(save, quality=85)
        return (-10 * torch.log10(F.mse_loss(out, truth))).item(), ssim(out.permute(2, 0, 1)[None], truth.permute(2, 0, 1)[None]).item()


started = time.time()
for step in range(args.steps):
    i = train[np.random.randint(len(train))]
    degree = min(step // 1000, args.sh)
    out, alpha, info = render(views[i], degree, depth=args.depth > 0)
    place = seen[i] if empty[i] is None else seen[i] * (~empty[i])[..., None]
    colour, truth = out[0, ..., :3] * place, images[i].float() / 255 * place
    strategy.step_pre_backward(splats, optimizers, state, step, info)
    loss = 0.8 * F.l1_loss(colour, truth) + 0.2 * (1 - ssim(colour.permute(2, 0, 1)[None], truth.permute(2, 0, 1)[None]))
    if args.depth > 0:
        prior = dense / (Path(frames[i]["name"]).stem + ".npy")
        if prior.is_file():
            wanted = torch.from_numpy(np.load(prior)).to(dev).float()
            if wanted.shape != (H, W):
                wanted = F.interpolate(wanted[None, None], (H, W), mode="bilinear")[0, 0]
            ok = (wanted > 0) & (alpha[0, ..., 0].detach() > 0.5)        # where nothing is drawn yet there is no depth to pull
            loss = loss + args.depth * scene_scale * (1 / out[0, ..., 3].clamp_min(1e-3) - 1 / wanted.clamp_min(1e-3))[ok].abs().mean()
        else:
            uv, z = sparse_depth(i)
            if len(z):
                grid = (uv / torch.tensor([W - 1, H - 1], device=dev) * 2 - 1)[None, None]
                got = F.grid_sample(out[..., 3][None], grid, align_corners=True)[0, 0, 0]
                loss = loss + args.depth * scene_scale * (1 / got.clamp_min(1e-3) - 1 / z).abs().mean()
    if empty[i] is not None:
        loss = loss + 0.2 * alpha[0, ..., 0][empty[i]].mean()
    if args.needles > 0:
        longest = torch.exp(splats["scales"]).sort(dim=1, descending=True).values
        loss = loss + args.needles * torch.relu(longest[:, 0] / longest[:, 1] - 3).mean()
    if args.strategy == "mcmc":
        loss = loss + 0.01 * torch.sigmoid(splats["opacities"]).mean() + 0.01 * torch.exp(splats["scales"]).mean()
    loss.backward()
    for optimizer in optimizers.values():
        optimizer.step(); optimizer.zero_grad(set_to_none=True)
    decay.step()
    if args.strategy == "mcmc":
        strategy.step_post_backward(splats, optimizers, state, step, info, lr=decay.get_last_lr()[0])
    else:
        strategy.step_post_backward(splats, optimizers, state, step, info, packed=False)
    if step % 2000 == 0 or step == args.steps - 1:
        print(f"step {step} loss {loss.item():.4f} splats {len(splats['means'])} {time.time() - started:.0f}s", flush=True)

stats = {"splats": len(splats["means"]), "steps": args.steps, "seconds": round(time.time() - started), "sh": args.sh, "antialiased": True}
for name, chosen in (("train", train[::8]), ("heldout", held)):
    if chosen:
        scores = np.array([compare(views[i], images[i], args.sh, place=seen[i] if empty[i] is None else seen[i] * (~empty[i])[..., None]) for i in chosen])
        stats[name] = {"psnr": round(float(scores[:, 0].mean()), 2), "ssim": round(float(scores[:, 1].mean()), 3)}
if args.views:
    listed = json.loads(args.views.read_text()); scores = []
    for n, v in enumerate(listed):
        save = args.out / f"view-{n:03d}.jpg" if args.save_views and n % max(1, len(listed) // args.save_views) == 0 else None
        scores.append(compare(viewmat(v["centre"], v["rotation"]), picture(args.views.parent / v["image"], (W, H)), args.sh, save))
    scores = np.array(scores)
    stats["views"] = {"psnr": round(float(scores[:, 0].mean()), 2), "ssim": round(float(scores[:, 1].mean()), 3), "count": len(listed)}
if args.renders:                                         # every frame as the splats alone show it: what they cannot explain moves (moving.py)
    (args.out / "renders").mkdir(exist_ok=True)
    with torch.no_grad():
        for i, f in enumerate(frames):
            Image.fromarray((render(views[i], args.sh)[0][0, ..., :3].clamp(0, 1) * 255).byte().cpu().numpy()).save(
                args.out / "renders" / (Path(f["name"]).stem + ".jpg"), quality=92)
(args.out / "stats.json").write_text(json.dumps(stats, indent=1))
print(json.dumps(stats), flush=True)

with torch.no_grad():
    n = len(splats["means"]); rest = splats["shN"].permute(0, 2, 1).reshape(n, -1)       # channels first, as the 3DGS layout has it
    table = torch.cat([splats["means"], torch.zeros(n, 3, device=dev), splats["sh0"][:, 0], rest, splats["opacities"][:, None],
                       splats["scales"], splats["quats"]], 1).cpu().numpy().astype("<f4")
names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2", *[f"f_rest_{k}" for k in range(rest.shape[1])], "opacity",
         "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
with open(args.out / "splat.ply", "wb") as f:
    f.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % n + "".join(f"property float {k}\n" for k in names) + "end_header\n").encode())
    f.write(table.tobytes())
torch.save({k: v.detach().cpu() for k, v in splats.items()}, args.out / "splat.pt")
