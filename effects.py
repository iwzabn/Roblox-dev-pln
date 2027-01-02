"""Screen effects drawn over rendered frames (2D, no Blender needed).

Name format: kind.strength.motion.colour   e.g. rain.heavy.windy.natural
20 kinds x 5 strengths x 4 motions x 5 colours = 2000 combinations.
Trailing parts are optional: "snow" means snow.medium.calm.natural.
"""
from __future__ import annotations

import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter

STRENGTHS = {"faint": 0.35, "light": 0.6, "medium": 1.0, "heavy": 1.6, "extreme": 2.4}
# name: (speed multiplier, sideways drift as a share of fall speed)
MOTIONS = {"calm": (0.75, 0.03), "breeze": (1.0, 0.16), "windy": (1.25, -0.45), "gusty": (1.6, 0.35)}
COLOURS = {"natural": None, "ice": (150, 215, 255), "warm": (255, 175, 90),
           "neon": (215, 90, 255), "crimson": (255, 60, 70)}

# kind: (count, size, fall speed in screen heights per second, base colour, style)
KINDS = {
    "rain": (260, 0.055, 1.60, (200, 222, 255), "streak"),
    "snow": (190, 0.006, 0.11, (245, 250, 255), "dot"),
    "ash": (110, 0.005, 0.07, (150, 145, 145), "flake"),
    "dust": (90, 0.004, 0.015, (255, 232, 190), "dot"),
    "leaves": (30, 0.016, 0.17, (205, 125, 45), "flake"),
    "petals": (45, 0.011, 0.13, (255, 170, 200), "flake"),
    "confetti": (130, 0.010, 0.28, (255, 215, 60), "confetti"),
    "embers": (80, 0.006, -0.14, (255, 140, 40), "glow"),
    "sparks": (70, 0.022, -0.55, (255, 205, 90), "streak"),
    "bubbles": (35, 0.018, -0.10, (200, 240, 255), "ring"),
    "fireflies": (30, 0.006, -0.01, (215, 255, 110), "glow"),
    "stars": (80, 0.004, 0.0, (255, 255, 235), "glow"),
    "hearts": (25, 0.016, -0.11, (255, 90, 140), "heart"),
    "fog": (22, 0.20, 0.0, (205, 212, 222), "cloud"),
    "smoke": (20, 0.13, -0.06, (100, 100, 108), "cloud"),
    "lightning": (1, 0.0, 0.0, (215, 232, 255), "lightning"),
    "godrays": (7, 0.0, 0.0, (255, 235, 180), "rays"),
    "speedlines": (70, 0.0, 0.0, (255, 255, 255), "speed"),
    "vignette": (1, 0.0, 0.0, (0, 0, 0), "vignette"),
    "glitch": (14, 0.0, 0.0, (60, 255, 235), "glitch"),
}

MOOD_DEFAULTS = {
    "storm": ["rain.medium.breeze", "lightning.light"],
    "horror": ["fog.light"],
    "reveal": ["godrays.light"],
    "sunset": ["dust.light"],
    "gold_epic": ["sparks.light"],
    "lab_alert": ["embers.faint"],
}


def parse(name: str):
    parts = str(name).strip().lower().split(".")
    defaults = ["", "medium", "calm", "natural"]
    if not parts[0] or len(parts) > 4:
        return None
    kind, strength, motion, colour = parts + defaults[len(parts):]
    if kind not in KINDS or strength not in STRENGTHS or motion not in MOTIONS or colour not in COLOURS:
        return None
    return kind, strength, motion, colour


def all_names() -> list[str]:
    return [f"{k}.{s}.{m}.{c}" for k in KINDS for s in STRENGTHS for m in MOTIONS for c in COLOURS]


OUTDOOR_ROOMS = {"city_street", "rooftop", "alleyway", "park", "medieval_town"}
WEATHER = {"rain", "snow", "leaves", "petals", "lightning"}


def effects_for(shot: dict) -> list[str]:
    """Which effects a shot gets: FX env var, then the shot's "fx", then its mood."""
    chosen = os.getenv("FX", "").strip() or shot.get("fx")
    if chosen is None:
        if os.getenv("FX_AUTO", "1") == "0":
            return []
        chosen = MOOD_DEFAULTS.get(shot.get("mood", ""), [])
    if isinstance(chosen, str):
        chosen = chosen.split(",")
    good = []
    for name in chosen:
        if parse(name):
            good.append(str(name).strip().lower())
        elif str(name).strip().lower() not in ("", "none"):
            _warn(str(name))
    # The overlay covers the whole screen, so weather only belongs outdoors.
    room = str(shot.get("room", "")).strip().lower()
    if room and room not in OUTDOOR_ROOMS:
        good = [name for name in good if parse(name)[0] not in WEATHER]
    if room == "medieval_town":  # its painted sky is sunny, so no rain falls from it
        good = [name for name in good if parse(name)[0] not in {"rain", "lightning"}]
    return good


@lru_cache(maxsize=64)
def _warn(name: str) -> None:
    print(f"WARN: unknown effect {name!r}, skipped")


@lru_cache(maxsize=256)
def _seeds(kind: str, n: int):
    rng = random.Random(f"fx-{kind}")
    return tuple(tuple(rng.random() for _ in range(6)) for _ in range(n))


@lru_cache(maxsize=8)
def _puff(radius: int):
    mask = Image.new("L", (radius * 4, radius * 4), 0)
    ImageDraw.Draw(mask).ellipse((radius, radius, radius * 3, radius * 3), fill=255)
    return mask.filter(ImageFilter.GaussianBlur(radius * 0.55))


@lru_cache(maxsize=8)
def _vignette_mask(w: int, h: int):
    mask = Image.new("L", (w, h), 255)
    ImageDraw.Draw(mask).ellipse((-w * 0.08, -h * 0.12, w * 1.08, h * 1.12), fill=0)
    return mask.filter(ImageFilter.GaussianBlur(h * 0.16))


def _draw(w: int, h: int, name: str, t: float) -> Image.Image:
    kind, strength, motion, colour = parse(name)
    count, size, fall, base, style = KINDS[kind]
    amount = STRENGTHS[strength]
    speed, drift = MOTIONS[motion]
    rgb = COLOURS[colour] or base
    layer = Image.new("RGBA", (w, h), (*rgb, 0))
    d = ImageDraw.Draw(layer)
    n = max(1, int(count * amount))
    a = lambda v: max(0, min(255, int(v)))

    if style == "vignette":
        pulse = 0.85 + 0.15 * math.sin(t * 2.0 * speed)
        layer.putalpha(_vignette_mask(w, h).point(lambda p: a(p * 0.55 * amount * pulse)))
    elif style == "lightning":
        period = 5.0 / (speed * math.sqrt(amount))
        cycle, local = int(t // period), t % period
        if local < 0.35:
            rng = random.Random(f"bolt-{cycle}")
            fade = 1.0 - local / 0.35
            x, y, points = rng.uniform(0.15, 0.85) * w, 0.0, []
            while y < h * 0.55:
                points.append((x, y))
                x += rng.uniform(-0.04, 0.04) * w
                y += rng.uniform(0.04, 0.09) * h
            layer.paste((*rgb, a(45 * fade * amount)), (0, 0, w, h))
            d = ImageDraw.Draw(layer)
            d.line(points, fill=(*rgb, a(235 * fade)), width=max(2, h // 180))
    elif style == "rays":
        for x0, x1, p, *_ in _seeds(kind, n):
            top = x0 * w * 1.2 - w * 0.1
            lean = (0.18 + drift * 0.3) * h
            spread = (0.02 + 0.05 * x1) * w
            glow = 0.6 + 0.4 * math.sin(t * speed + p * 6.3)
            d.polygon([(top, 0), (top + spread * 0.5, 0), (top + lean + spread * 2, h), (top + lean, h)],
                      fill=(*rgb, a(34 * glow)))
        layer = layer.filter(ImageFilter.GaussianBlur(h * 0.012))
    elif style == "speed":
        cx, cy, step = w / 2, h / 2, int(t * 12 * speed)
        rng = random.Random(f"speed-{step}")
        for _ in range(n):
            ang, r = rng.uniform(0, 6.283), rng.uniform(0.42, 0.62) * w
            ca, sa = math.cos(ang), math.sin(ang)
            d.line((cx + ca * r, cy + sa * r, cx + ca * w, cy + sa * w),
                   fill=(*rgb, a(rng.uniform(40, 130))), width=rng.randint(1, 3))
    elif style == "glitch":
        rng = random.Random(f"glitch-{int(t * 9 * speed)}")
        if rng.random() < 0.45:
            for _ in range(n):
                x, y = rng.uniform(-0.1, 1) * w, rng.random() * h
                d.rectangle((x, y, x + rng.uniform(0.05, 0.35) * w, y + rng.uniform(1, h * 0.012)),
                            fill=(*rgb, a(rng.uniform(40, 120))))
    elif style == "cloud":
        mask = Image.new("L", (w, h), 0)
        radius = max(4, int(size * h))
        puff = _puff(radius)
        for px, py, pz, ps, pp, _ in _seeds(kind, n):
            x = ((px + t * speed * (0.015 + drift * 0.05) * (0.5 + ps)) % 1.4 - 0.2) * w
            if fall < 0:   # smoke climbs and thins out
                y = h * (1.15 - ((py + t * -fall * speed) % 1.3))
            else:          # fog hugs the ground
                y = h * (0.62 + 0.45 * py)
            strength_here = puff.point(lambda p: int(p * (0.11 + 0.09 * pz)))
            x0, y0 = int(x - radius * 2), int(y - radius * 2)
            mask.paste(255, (x0, y0), strength_here)
        layer.putalpha(mask.point(lambda p: min(p, 145)))
    else:
        for i, (px, py, pz, ps, pp, pq) in enumerate(_seeds(kind, n)):
            depth = 0.35 + 0.65 * pz * pz          # most particles are far away
            v = fall * speed * (0.6 + 0.6 * depth)
            y = ((py + t * v) % 1.2 - 0.1) * h
            wobble = 0.0 if style == "streak" else math.sin(t * (0.8 + ps * 2) + pp * 6.3) * 0.015
            x = ((px + t * (abs(fall) + 0.04) * speed * drift * (0.6 + 0.6 * depth) * h / w + wobble) % 1.2 - 0.1) * w
            r = max(0.7, size * h * depth)
            alpha = a(235 * (0.25 + 0.75 * depth))
            if style == "streak":
                # fading tail that points back along the direction of travel
                ln = size * h * depth * (0.8 + ps * 0.5)
                sign = 1 if fall >= 0 else -1
                tx, ty = x - ln * drift * sign, y - ln * sign
                mx, my = (x + tx) / 2, (y + ty) / 2
                width = 2 if depth > 0.75 else 1
                d.line((tx, ty, mx, my), fill=(*rgb, a(alpha * 0.20)), width=width)
                d.line((mx, my, x, y), fill=(*rgb, a(alpha * 0.55)), width=width)
                if kind == "rain" and i % 6 == 0:  # splash rings on the ground
                    age = (t * 2.6 * speed + pq) % 1.0
                    sx, sy = px * w, h * (0.86 + 0.13 * py)
                    sr = h * 0.016 * (0.3 + age)
                    d.arc((sx - sr, sy - sr * 0.35, sx + sr, sy + sr * 0.35), 180, 360,
                          fill=(*rgb, a(130 * (1 - age))), width=1)
            elif style in ("dot", "glow"):
                if style == "glow":
                    alpha = a(alpha * (0.55 + 0.45 * math.sin(t * (2 + ps * 4) + pq * 6.3)))
                    d.ellipse((x - r * 3, y - r * 3, x + r * 3, y + r * 3), fill=(*rgb, alpha // 6))
                d.ellipse((x - r, y - r, x + r, y + r), fill=(*rgb, alpha))
            elif style == "ring":
                d.ellipse((x - r, y - r, x + r, y + r), outline=(*rgb, a(alpha * 0.7)), width=1)
                d.ellipse((x - r * 0.5, y - r * 0.55, x - r * 0.15, y - r * 0.2), fill=(255, 255, 255, alpha))
            elif style == "heart":
                d.ellipse((x - r, y - r * 0.7, x, y + r * 0.3), fill=(*rgb, alpha))
                d.ellipse((x, y - r * 0.7, x + r, y + r * 0.3), fill=(*rgb, alpha))
                d.polygon([(x - r * 0.97, y), (x + r * 0.97, y), (x, y + r)], fill=(*rgb, alpha))
            else:  # tumbling flakes, leaves, petals and confetti
                spin = t * (1.5 + ps * 3) + pp * 6.3
                ca, sa = math.cos(spin) * r, math.sin(spin) * r
                thin = 0.25 + 0.55 * abs(math.sin(t * 2.3 + pq * 6.3))
                shade = rgb
                if style == "confetti" and COLOURS[colour] is None:
                    shade = ((255, 80, 90), (255, 215, 60), (70, 200, 255), (110, 225, 110))[i % 4]
                d.polygon([(x + ca, y + sa), (x - sa * thin, y + ca * thin),
                           (x - ca, y - sa), (x + sa * thin, y - ca * thin)], fill=(*shade, alpha))
    return layer


def render(size: tuple[int, int], names: list[str], t: float) -> Image.Image:
    """All of a shot's effects at time t (seconds) as one transparent overlay."""
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    half = (size[0] // 2, size[1] // 2)   # half size is faster and looks softer
    for name in names:
        out = Image.alpha_composite(out, _draw(*half, name, t).resize(size, Image.BILINEAR))
    return out


if __name__ == "__main__":
    print("\n".join(all_names()))
