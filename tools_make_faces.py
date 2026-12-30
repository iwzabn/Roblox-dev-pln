"""Generates the cartoon face decal PNGs (transparent, 4x supersampled).

Run: python3 tools_make_faces.py
Writes assets/faces/eyes_*.png and assets/faces/mouth_*.png
"""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets" / "faces"
OUT.mkdir(parents=True, exist_ok=True)

S = 4                      # supersample factor
EW, EH = 512, 260          # eyes sheet (covers the top of the head)
MW, MH = 300, 200          # mouth sheet
BLACK = (12, 10, 14, 255)
WHITE = (255, 255, 255, 255)
BLUSH = (255, 138, 160, 210)
PINK = (232, 74, 104, 255)
DARKRED = (86, 18, 30, 255)
TONGUE = (240, 108, 124, 255)


def canvas(w, h):
    im = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def finish(im, w, h, name):
    im.resize((w, h), Image.LANCZOS).save(OUT / name)
    print("wrote", OUT / name)


def ellipse(d, cx, cy, rx, ry, fill=None, outline=None, width=0):
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill, outline=outline, width=width)


def eye_open(d, cx, cy, rx, ry, ow, look=(0, 0), lid=None, shine=True):
    """Big cartoon eye: white sclera, thick outline, big pupil, shine dots."""
    ellipse(d, cx, cy, rx, ry, fill=WHITE)
    ellipse(d, cx, cy, rx, ry, outline=BLACK, width=ow)
    px, py = cx + look[0] * rx * 0.30, cy + look[1] * ry * 0.30
    ellipse(d, px, py, rx * 0.62, ry * 0.66, fill=BLACK)
    if shine:
        ellipse(d, px - rx * 0.24, py - ry * 0.30, rx * 0.20, ry * 0.22, fill=WHITE)
        ellipse(d, px + rx * 0.22, py + ry * 0.28, rx * 0.11, ry * 0.12, fill=WHITE)
    if lid == "half":
        d.rectangle([cx - rx - ow, cy - ry - ow, cx + rx + ow, cy - ry * 0.10], fill=(0, 0, 0, 0))
        d.line([cx - rx, cy - ry * 0.10, cx + rx, cy - ry * 0.10], fill=BLACK, width=ow)


def brow(d, cx, cy, w, thick, tilt, curve=0.0):
    """Thick cartoon brow drawn as a rounded bar with a tilt in radians."""
    import math
    hw = w / 2.0
    x0, y0 = cx - hw, cy
    x1, y1 = cx + hw, cy - math.tan(tilt) * w
    ym = (y0 + y1) / 2.0 - curve
    pts = []
    steps = 24
    for i in range(steps + 1):
        t = i / steps
        x = x0 + (x1 - x0) * t
        y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * ym + t ** 2 * y1
        pts.append((x, y - thick / 2))
    for i in range(steps, -1, -1):
        t = i / steps
        x = x0 + (x1 - x0) * t
        y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * ym + t ** 2 * y1
        pts.append((x, y + thick / 2))
    d.polygon(pts, fill=BLACK)
    d.line(pts[: steps + 1] + [(p[0], p[1] + thick) for p in reversed(pts[: steps + 1])], fill=BLACK, width=1)


def eyes_sheet(name, kind):
    im, d = canvas(EW, EH)
    w, h = EW * S, EH * S
    ow = int(11 * S)
    cx_l, cx_r = w * 0.27, w * 0.73
    cy = h * 0.52
    rx, ry = w * 0.155, h * 0.30

    # blush
    if kind in ("happy", "neutral", "smug"):
        ellipse(d, w * 0.13, h * 0.88, w * 0.075, h * 0.075, fill=BLUSH)
        ellipse(d, w * 0.87, h * 0.88, w * 0.075, h * 0.075, fill=BLUSH)

    if kind == "happy":
        # upward curved closed-happy eyes (arcs) + big shine
        for cx in (cx_l, cx_r):
            d.arc([cx - rx, cy - ry * 0.85, cx + rx, cy + ry * 0.85], 200, 340, fill=BLACK, width=ow + 3)
        brow(d, cx_l, h * 0.13, rx * 1.5, ow * 1.25, 0.16)
        brow(d, cx_r, h * 0.13, rx * 1.5, ow * 1.25, -0.16)
    elif kind == "worried":
        for cx, look in ((cx_l, (0.10, 0.10)), (cx_r, (-0.10, 0.10))):
            eye_open(d, cx, cy + h * 0.04, rx, ry * 0.92, ow, look)
        brow(d, cx_l, h * 0.10, rx * 1.45, ow * 1.2, -0.30)
        brow(d, cx_r, h * 0.10, rx * 1.45, ow * 1.2, 0.30)
    elif kind == "shocked":
        for cx in (cx_l, cx_r):
            eye_open(d, cx, cy, rx * 1.12, ry * 1.18, ow, (0, 0))
        brow(d, cx_l, h * 0.03, rx * 1.4, ow * 1.15, 0.22, curve=-h * 0.05)
        brow(d, cx_r, h * 0.03, rx * 1.4, ow * 1.15, -0.22, curve=-h * 0.05)
    elif kind == "angry":
        for cx in (cx_l, cx_r):
            eye_open(d, cx, cy + h * 0.05, rx, ry * 0.78, ow, (0, 0.12))
        brow(d, cx_l, h * 0.16, rx * 1.6, ow * 1.45, 0.42)
        brow(d, cx_r, h * 0.16, rx * 1.6, ow * 1.45, -0.42)
    elif kind == "blink":
        for cx in (cx_l, cx_r):
            d.line([cx - rx, cy, cx + rx, cy], fill=BLACK, width=ow + 2)
            d.arc([cx - rx, cy - ry * 0.5, cx + rx, cy + ry * 0.35], 20, 160, fill=BLACK, width=ow // 2)
        brow(d, cx_l, h * 0.11, rx * 1.5, ow * 1.2, 0.10)
        brow(d, cx_r, h * 0.11, rx * 1.5, ow * 1.2, -0.10)
    elif kind == "smug":
        for cx, lid in ((cx_l, "half"), (cx_r, "half")):
            eye_open(d, cx, cy + h * 0.03, rx, ry * 0.86, ow, (0.16, 0.05), lid=lid)
        brow(d, cx_l, h * 0.11, rx * 1.5, ow * 1.2, 0.26)
        brow(d, cx_r, h * 0.11, rx * 1.5, ow * 1.2, -0.10)
    else:  # neutral
        for cx in (cx_l, cx_r):
            eye_open(d, cx, cy, rx, ry, ow, (0, 0))
        brow(d, cx_l, h * 0.11, rx * 1.5, ow * 1.2, 0.10)
        brow(d, cx_r, h * 0.11, rx * 1.5, ow * 1.2, -0.10)
    finish(im, EW, EH, f"eyes_{name}.png")


def mouth_sheet(name, kind):
    im, d = canvas(MW, MH)
    w, h = MW * S, MH * S
    ow = int(9 * S)
    cx, cy = w * 0.5, h * 0.5
    if kind == "closed":
        d.line([cx - w * 0.22, cy, cx + w * 0.22, cy], fill=BLACK, width=ow)
        d.arc([cx - w * 0.10, cy - h * 0.02, cx + w * 0.10, cy + h * 0.22], 20, 160, fill=BLACK, width=ow // 2)
    elif kind == "half":
        ellipse(d, cx, cy + h * 0.04, w * 0.20, h * 0.16, fill=DARKRED, outline=BLACK, width=ow)
        ellipse(d, cx, cy + h * 0.16, w * 0.13, h * 0.07, fill=TONGUE)
    elif kind == "open":
        ellipse(d, cx, cy + h * 0.06, w * 0.24, h * 0.30, fill=DARKRED, outline=BLACK, width=ow)
        ellipse(d, cx, cy + h * 0.28, w * 0.16, h * 0.11, fill=TONGUE)
        d.rectangle([cx - w * 0.20, cy - h * 0.26, cx + w * 0.20, cy - h * 0.16], fill=WHITE)
    elif kind == "smile":
        d.arc([cx - w * 0.30, cy - h * 0.26, cx + w * 0.30, cy + h * 0.30], 10, 170, fill=BLACK, width=ow)
    elif kind == "shock":
        ellipse(d, cx, cy + h * 0.06, w * 0.17, h * 0.30, fill=DARKRED, outline=BLACK, width=ow)
        ellipse(d, cx, cy + h * 0.26, w * 0.11, h * 0.09, fill=TONGUE)
    finish(im, MW, MH, f"mouth_{name}.png")


for n in ("neutral", "happy", "worried", "shocked", "angry", "smug", "blink"):
    eyes_sheet(n, n)
for n in ("closed", "half", "open", "smile", "shock"):
    mouth_sheet(n, n)
