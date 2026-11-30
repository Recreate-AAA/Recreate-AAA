"""How close a replay is to the recording, frame by frame, at full frame and useful resolution.

    uv run python scripts/splat/psnr.py RECORDING REPLAY START END

PSNR (dB; +6 dB = half the error) and SSIM (1 = identical structure) at 640x360, one frame per second."""
import subprocess, sys, tempfile
import numpy as np
from PIL import Image

def frame(video, t):
    with tempfile.NamedTemporaryFile(suffix=".png") as f:
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", video, "-frames:v", "1", "-vf", "scale=640:360:flags=area", f.name], check=True)
        return np.asarray(Image.open(f.name).convert("RGB"), np.float64) / 255

def box(a, k=3):
    p = np.pad(a, ((k, k), (k, k)), mode="edge"); c = np.pad(p.cumsum(0).cumsum(1), ((1, 0), (1, 0))); n = 2 * k + 1
    return (c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]) / n ** 2

def ssim(a, b):
    a, b = a @ [0.2126, 0.7152, 0.0722], b @ [0.2126, 0.7152, 0.0722]
    ma, mb = box(a), box(b); va, vb, cov = box(a * a) - ma * ma, box(b * b) - mb * mb, box(a * b) - ma * mb
    return float((((2 * ma * mb + 1e-4) * (2 * cov + 9e-4)) / ((ma * ma + mb * mb + 1e-4) * (va + vb + 9e-4))).mean())

def measure(recording, replay, start, end):
    psnr, s = [], []
    for t in np.arange(start + 1.0, end - 0.4, 1.0):
        a, b = frame(recording, t), frame(replay, t)
        psnr.append(10 * np.log10(1 / max(((a - b) ** 2).mean(), 1e-10))); s.append(ssim(a, b))
    return float(np.mean(psnr)), float(np.mean(s))

if __name__ == "__main__":
    p, s = measure(sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4]))
    print(f"PSNR {p:.1f} dB, SSIM {s:.3f}")
