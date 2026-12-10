"""The y4m loop probe_stream_bitrate.py plays from Chromium's fake camera,
and the frame stamp it scores frames by."""

from typing import NamedTuple

import numpy as np

W, H, FPS, N = 1280, 720, 30, 60
BLOCK, BITS = 48, 12
LANE_YS = (170, 330, 490, 650)
GRAIN = 8


class Car(NamedTuple):
    y: int
    width: int
    height: int
    speed: int
    start_x: int


CARS = [
    Car(200, 220, 90, 22, 0),
    Car(360, 200, 80, 30, 500),
    Car(520, 240, 100, 38, 900),
]


def _smooth(a, k):
    for axis in (0, 1):
        a = sum(np.roll(a, s, axis=axis) for s in range(-k, k + 1)) / (2 * k + 1)
    return a


def _base():
    rng = np.random.default_rng(1)
    bg = 128 + 50 * _smooth(rng.standard_normal((H, W)), 3) * 3
    bg += GRAIN * rng.standard_normal((H, W))
    for y in LANE_YS:
        bg[y : y + 8, :] = 230
    textures = [
        110
        + 70 * _smooth(rng.standard_normal((car.height, car.width)), 2) * 2
        + GRAIN * rng.standard_normal((car.height, car.width))
        for car in CARS
    ]
    return np.clip(bg, 16, 235), [np.clip(t, 16, 235) for t in textures]


BG, TEXTURES = _base()


def _x(car, k):
    return (car.start_x + car.speed * k) % (W + car.width) - car.width


def stamp(y, k):
    for b in range(BITS):
        y[0:BLOCK, b * BLOCK : (b + 1) * BLOCK] = 235 if (k >> b) & 1 else 16


def read_stamp(y):
    """Frame k of a decoded luma plane, or None when the stamp is no frame."""
    bits = [
        y[8 : BLOCK - 8, b * BLOCK + 8 : (b + 1) * BLOCK - 8].mean() > 125
        for b in range(BITS)
    ]
    k = sum(1 << b for b, on in enumerate(bits) if on)
    return k if k < N else None


def luma(k):
    y = BG.copy()
    for car, tex in zip(CARS, TEXTURES, strict=True):
        x = _x(car, k)
        lo, hi = max(x, 0), min(x + car.width, W)
        if hi > lo:
            y[car.y : car.y + car.height, lo:hi] = tex[:, lo - x : hi - x]
    y += 1.5 * np.random.default_rng(100 + k).standard_normal((H, W))
    stamp(y, k)
    return np.clip(y, 16, 235).astype(np.uint8)


def chroma(k):
    u = np.full((H // 2, W // 2), 128, np.uint8)
    v = u.copy()
    for i, car in enumerate(CARS):
        x = _x(car, k)
        lo, hi = max(x, 0) // 2, min(x + car.width, W) // 2
        rows = slice(car.y // 2, (car.y + car.height) // 2)
        if hi > lo:
            u[rows, lo:hi] = (90, 170, 128)[i]
            v[rows, lo:hi] = (170, 90, 200)[i]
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
