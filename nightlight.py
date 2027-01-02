"""Night in the village: lamps throw real pools of light, and when they die only the moon is left."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

LAMPLIT = (0.50, 0.53, 0.76)   # what an unlit spot keeps while the village lamps burn
MOONLIT = (0.38, 0.47, 0.76)   # every lamp out: dark and blue, with faces still readable
FADE_SEC = 0.35                # how fast the lamps die


def lamps_of(frame: Path) -> list[list]:
    """Lamps Blender saw in each frame of a shot: [[x, y, radius, strength, r, g, b], ...] per frame."""
    path = Path(frame).parent / "lamps.json"
    return json.loads(path.read_text()) if path.is_file() else []


def between(a: list, b: list, k: float) -> list:
    """Lamps at a moment between two rendered frames."""
    if len(a) != len(b):
        return a if k < 0.5 else b
    return [[p + (q - p) * k for p, q in zip(x, y)] for x, y in zip(a, b)]


def relight(img: Image.Image, lamps: list, moon: float) -> Image.Image:
    """Turn a day-lit frame into night. moon: 0 with the village lamps burning, 1 with moonlight only."""
    rgb = np.asarray(img.convert("RGB"), np.float32)
    h, w = rgb.shape[:2]
    cell = max(8, round(min(w, h) / 135))
    sw, sh = max(8, w // cell), max(8, h // cell)
    ys, xs = np.mgrid[0:sh, 0:sw].astype(np.float32)
    xs, ys = (xs + 0.5) / sw, (ys + 0.5) / sh
    light = np.zeros((sh, sw, 3), np.float32)
    flare = np.zeros((sh, sw, 3), np.float32)
    for x, y, r, strength, *colour in lamps:
        d2 = ((xs - x) ** 2 + ((ys - y) * h / w) ** 2) / max(1e-4, r) ** 2
        colour = np.array(colour, np.float32)
        light += (np.clip(1.0 - d2, 0, 1) ** 2)[..., None] * strength * colour
        flare += (np.exp(-d2 * 28.0) * min(1.0, strength))[..., None] * colour
    grow = lambda a: np.stack([np.asarray(Image.fromarray(a[..., c]).resize((w, h), Image.BILINEAR)) for c in range(3)], -1)
    base = np.array([a + (b - a) * moon for a, b in zip(LAMPLIT, MOONLIT)], np.float32)
    grey = rgb.mean(-1, keepdims=True)  # colours fade in the dark, except near a lamp
    drab = 0.10 + 0.18 * moon
    rgb = rgb * (1 - drab) + grey * drab
    if lamps:  # a lit face looks like day again, never brighter
        out = rgb * np.minimum(base + grow(light), (1.06, 0.98, 0.92)) + 75.0 * grow(flare)
    else:
        out = rgb * base
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
