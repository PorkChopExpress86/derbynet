"""The source probe_stream_bitrate.py plays, a 1280x720 30 fps y4m loop for
Chromium's fake camera:
a detailed static track, three textured cars crossing it fast, light sensor
noise, and the frame index in 12 black/white blocks along the top left.
`luma(k)` regenerates frame k's Y plane for scoring."""

import numpy as np

W, H, FPS, N = 1280, 720, 30, 60
BLOCK, BITS = 48, 12
CARS = [  # y, width, height, speed px/frame, start x
    (200, 220, 90, 22, 0),
    (360, 200, 80, 30, 500),
    (520, 240, 100, 38, 900),
]


def _smooth(a, k):
    for axis in (0, 1):
        a = sum(np.roll(a, s, axis=axis) for s in range(-k, k + 1)) / (2 * k + 1)
    return a


def _base():
    rng = np.random.default_rng(1)
    bg = 128 + 50 * _smooth(rng.standard_normal((H, W)), 3) * 3
    bg += 8 * rng.standard_normal((H, W))  # fine grain: asphalt
    for y in (170, 330, 490, 650):  # lane lines
        bg[y : y + 8, :] = 230
    textures = [
        110
        + 70 * _smooth(rng.standard_normal((h, w)), 2) * 2
        + 8 * rng.standard_normal((h, w))
        for (_, w, h, _, _) in CARS
    ]
    return np.clip(bg, 16, 235), [np.clip(t, 16, 235) for t in textures]


BG, TEXTURES = _base()


def luma(k):
    y = BG.copy()
    for (cy, w, h, v, x0), tex in zip(CARS, TEXTURES, strict=True):
        x = (x0 + v * k) % (W + w) - w
        lo, hi = max(x, 0), min(x + w, W)
        if hi > lo:
            y[cy : cy + h, lo:hi] = tex[:, lo - x : hi - x]
    y += 1.5 * np.random.default_rng(100 + k).standard_normal((H, W))
    for b in range(BITS):
        y[0:BLOCK, b * BLOCK : (b + 1) * BLOCK] = 235 if (k >> b) & 1 else 16
    return np.clip(y, 16, 235).astype(np.uint8)


def chroma(k):
    u = np.full((H // 2, W // 2), 128, np.uint8)
    v = u.copy()
    for i, (cy, w, h, sp, x0) in enumerate(CARS):
        x = (x0 + sp * k) % (W + w) - w
        lo, hi = max(x, 0) // 2, min(x + w, W) // 2
        if hi > lo:
            u[cy // 2 : (cy + h) // 2, lo:hi] = (90, 170, 128)[i]
            v[cy // 2 : (cy + h) // 2, lo:hi] = (170, 90, 200)[i]
    return u, v


def write(path):
    with open(path, "wb") as f:
        f.write(f"YUV4MPEG2 W{W} H{H} F{FPS}:1 Ip A1:1 C420jpeg\n".encode())
        for k in range(N):
            f.write(b"FRAME\n")
            f.write(luma(k).tobytes())
            u, v = chroma(k)
            f.write(u.tobytes())
            f.write(v.tobytes())
