"""Blender side of staging.py: builds the things a line mentions and checks they can be seen."""
from __future__ import annotations

import math
import textwrap

import bpy
from mathutils import Matrix, Vector

import staging

WOOD, DARK, STONE, IRON, GOLD = "#8A5A33", "#4A3020", "#8D8A84", "#3A3C42", "#FFC83D"
PAPER, RED, GLOW, LEAF = "#F3E3B8", "#C23B33", "#FFB347", "#3FA34D"

# Small things, built around the point where a hand grips them. Each part is
# (shape, size, place, colour) plus an optional turn; B box, C cylinder (r bottom, r top, height), S ball.
SMALL_PARTS = {
    "scroll": [("B", (0.62, 0.03, 0.72), (0, 0, 0.3), PAPER), ("C", (0.06, 0.06, 0.74), (0, 0, 0.68), WOOD, (0, 1.571, 0)),
               ("C", (0.06, 0.06, 0.74), (0, 0, -0.08), WOOD, (0, 1.571, 0)), ("B", (0.42, 0.02, 0.04), (0, -0.02, 0.5), DARK),
               ("B", (0.42, 0.02, 0.04), (0, -0.02, 0.38), DARK), ("B", (0.3, 0.02, 0.04), (-0.06, -0.02, 0.26), DARK),
               ("S", 0.07, (0.14, -0.03, 0.1), RED)],
    "torch": [("C", (0.05, 0.07, 0.75), (0, 0, 0.15), DARK), ("S", 0.17, (0, 0, 0.62), "#FF7A1A*"), ("C", (0.13, 0.0, 0.42), (0, 0, 0.82), "#FFD04A*")],
    "sword": [("B", (0.12, 0.04, 1.05), (0, 0, 0.68), "#DCE6F0"), ("B", (0.42, 0.09, 0.09), (0, 0, 0.14), GOLD), ("B", (0.08, 0.08, 0.28), (0, 0, 0), DARK)],
    "shield": [("C", (0.48, 0.48, 0.08), (0, -0.1, 0.1), "#3D6FB5", (1.571, 0, 0)), ("C", (0.15, 0.15, 0.14), (0, -0.13, 0.1), GOLD, (1.571, 0, 0))],
    "key": [("C", (0.2, 0.2, 0.07), (0, 0, 0.5), GOLD, (1.571, 0, 0)), ("B", (0.08, 0.07, 0.62), (0, 0, 0.08), GOLD), ("B", (0.2, 0.07, 0.08), (0.12, 0, -0.18), GOLD),
            ("B", (0.16, 0.07, 0.08), (0.1, 0, -0.03), GOLD), ("C", (0.1, 0.1, 0.09), (0, 0, 0.5), DARK, (1.571, 0, 0))],
    "crown": [("C", (0.3, 0.33, 0.2), (0, 0, 0.15), GOLD)] + [("C", (0.08, 0.0, 0.24), (0.26 * math.cos(a), 0.26 * math.sin(a), 0.36), GOLD) for a in (0, 1.05, 2.1, 3.14, 4.19, 5.24)]
             + [("S", 0.06, (0, -0.32, 0.15), RED)],
    "book": [("B", (0.5, 0.14, 0.64), (0, 0, 0.25), "#7A2E3A"), ("B", (0.46, 0.1, 0.58), (0.04, 0, 0.25), PAPER), ("B", (0.2, 0.02, 0.2), (0, -0.08, 0.3), GOLD)],
    "candle": [("C", (0.1, 0.1, 0.42), (0, 0, 0.15), "#F7F1DF"), ("C", (0.07, 0.0, 0.22), (0, 0, 0.48), "#FFC04A*"), ("C", (0.2, 0.16, 0.05), (0, 0, -0.07), GOLD)],
    "rope": [("C", (0.3, 0.3, 0.1), (0, 0, z), "#C9A566") for z in (0.0, 0.11, 0.22)] + [("C", (0.16, 0.16, 0.04), (0, 0, 0.28), DARK)],
    "bucket": [("C", (0.2, 0.28, 0.42), (0, 0, 0.0), WOOD), ("C", (0.29, 0.29, 0.05), (0, 0, 0.14), IRON), ("C", (0.24, 0.24, 0.02), (0, 0, 0.21), "#3B8FD6")],
    "bread": [("S", 0.3, (0, 0, 0.12), "#C98A3F"), ("B", (0.05, 0.3, 0.05), (-0.1, -0.05, 0.39), PAPER), ("B", (0.05, 0.3, 0.05), (0.1, -0.05, 0.39), PAPER)],
    "apple": [("S", 0.23, (0, 0, 0.15), "#D8342B"), ("C", (0.02, 0.02, 0.14), (0, 0, 0.42), DARK), ("B", (0.14, 0.03, 0.07), (0.08, 0, 0.44), LEAF)],
    "potion": [("S", 0.24, (0, 0, 0.1), "#8E44EC*"), ("C", (0.08, 0.08, 0.24), (0, 0, 0.38), "#D9ECFF"), ("C", (0.09, 0.09, 0.1), (0, 0, 0.53), WOOD)],
    "coin": [("C", (0.26, 0.26, 0.07), (0, 0, 0.2), GOLD, (1.571, 0, 0)), ("C", (0.17, 0.17, 0.09), (0, 0, 0.2), "#E0A21B", (1.571, 0, 0))],
    "stone": [("S", 0.28, (0, 0, 0.1), STONE), ("S", 0.18, (0.16, 0, 0.02), "#77746E")],
    "bone": [("B", (0.44, 0.4, 0.34), (0, 0, 0.28), "#F2ECDA"), ("B", (0.28, 0.3, 0.16), (0, -0.04, 0.05), "#F2ECDA"), ("B", (0.11, 0.03, 0.12), (-0.1, -0.2, 0.28), "#1B1B1F"), ("B", (0.11, 0.03, 0.12), (0.1, -0.2, 0.28), "#1B1B1F")],
    "hammer": [("C", (0.045, 0.045, 0.8), (0, 0, 0.25), WOOD), ("B", (0.48, 0.22, 0.24), (0, 0, 0.68), IRON)],
    "axe": [("C", (0.045, 0.045, 0.95), (0, 0, 0.3), WOOD), ("B", (0.36, 0.07, 0.36), (0.2, 0, 0.66), "#C8D2DC"), ("B", (0.06, 0.05, 0.46), (0.4, 0, 0.66), "#EEF3F8")],
    "shovel": [("C", (0.045, 0.045, 1.0), (0, 0, 0.1), WOOD), ("B", (0.34, 0.06, 0.42), (0, 0, -0.55), IRON)],
    "amulet": [("C", (0.28, 0.28, 0.04), (0, 0, 0.42), GOLD, (1.571, 0, 0)), ("C", (0.23, 0.23, 0.05), (0, 0, 0.42), DARK, (1.571, 0, 0)), ("S", 0.16, (0, -0.03, 0.08), "#35E0C8*")],
    "mask": [("B", (0.5, 0.1, 0.6), (0, 0, 0.25), "#F4F1EA"), ("B", (0.14, 0.03, 0.08), (-0.12, -0.06, 0.34), "#1B1B1F"), ("B", (0.14, 0.03, 0.08), (0.12, -0.06, 0.34), "#1B1B1F"), ("B", (0.26, 0.03, 0.05), (0, -0.06, 0.1), RED)],
    "crystal": [("C", (0.18, 0.0, 0.5), (0, 0, 0.42), "#5FD9FF*"), ("C", (0.0, 0.18, 0.28), (0, 0, 0.03), "#5FD9FF*")],
    "egg": [("S", 0.26, (0, 0, 0.18), "#F6E7C8"), ("S", 0.07, (0.1, -0.2, 0.25), "#8E44EC")],
    "flower": [("C", (0.03, 0.03, 0.6), (0, 0, 0.1), LEAF), ("S", 0.1, (0, -0.03, 0.46), GOLD)] + [("S", 0.11, (0.17 * math.cos(a), 0, 0.46 + 0.17 * math.sin(a)), "#FF6F91") for a in (0, 1.26, 2.51, 3.77, 5.03)],
    "bag": [("S", 0.32, (0, 0, 0.1), "#A9814F"), ("C", (0.1, 0.18, 0.2), (0, 0, 0.45), "#A9814F"), ("C", (0.12, 0.12, 0.06), (0, 0, 0.36), RED)],
    "hat": [("C", (0.42, 0.42, 0.05), (0, 0, 0.05), "#5A3FA0"), ("C", (0.26, 0.0, 0.62), (0, 0, 0.36), "#5A3FA0"), ("C", (0.27, 0.25, 0.08), (0, 0, 0.11), GOLD)],
    "horn": [("C", (0.2, 0.05, 0.75), (0, 0, 0.25), "#EBDDBB", (0, 0.7, 0)), ("C", (0.21, 0.21, 0.06), (-0.22, 0, -0.01), GOLD, (0, 0.7, 0))],
    "clock": [("C", (0.4, 0.4, 0.14), (0, 0, 0.35), WOOD, (1.571, 0, 0)), ("C", (0.33, 0.33, 0.16), (0, 0, 0.35), "#FFFBEF", (1.571, 0, 0)), ("B", (0.04, 0.03, 0.26), (0, -0.09, 0.46), DARK), ("B", (0.18, 0.03, 0.04), (0.08, -0.09, 0.35), RED)],
}

# A whole house round a doorway, its front wall on y = 0. "@" colours use the village's own painted surfaces.
HOUSE = (
    [("B", (1.45, 0.24, 3.3), (sx * 1.575, 0.05, 1.65), "@plaster0") for sx in (-1, 1)] + [("B", (1.72, 0.24, 0.3), (0, 0.05, 3.18), "@plaster0")]
    + [("B", (0.24, 3.6, 3.3), (sx * 2.18, 1.85, 1.65), "@plaster0") for sx in (-1, 1)] + [("B", (4.5, 0.2, 3.3), (0, 3.6, 1.65), "@plaster0")]
    + [("B", (4.2, 0.1, 3.3), (0, 2.1, 1.65), "#4A3222"), ("B", (4.3, 3.4, 0.06), (0, 1.8, 0.03), WOOD), ("B", (4.3, 3.4, 0.06), (0, 1.8, 3.3), "#4A3222")]
    + [("B", (1.5, 0.3, 0.42), (sx * 1.6, 0.0, 0.21), "@stone") for sx in (-1, 1)]
    + [("B", (0.2, 0.32, 3.3), (sx * 2.2, 0.02, 1.65), "@beam") for sx in (-1, 1)] + [("B", (4.6, 0.34, 0.2), (0, 0.0, 3.35), "@beam")]
    + [("P", (4.5, 3.7, 2.1), (0, 1.8, 3.4), "@plaster0")]
    + [("B", (0.46, 4.5, 0.12), (sx * 2.65 * (1 - (r + 0.5) / 7), 1.75, 3.1 + 2.42 * (r + 0.5) / 7 + 0.1), "@roof0", (0, sx * 0.66, 0)) for sx in (-1, 1) for r in range(7)]
    + [("B", (3.6, 0.16, 0.2), (sx * 1.33, -0.5, 4.3), "@beam", (0, sx * 0.74, 0)) for sx in (-1, 1)] + [("B", (0.26, 4.6, 0.2), (0, 1.75, 5.62), "@beam")]
    + [("B", (0.8, 0.12, 0.8), (0, -0.08, 4.25), "@glass"), ("B", (0.08, 0.16, 0.9), (0, -0.12, 4.25), "@beam"), ("B", (0.9, 0.16, 0.08), (0, -0.12, 4.25), "@beam"), ("B", (1.05, 0.24, 0.1), (0, -0.12, 3.78), "@beam")]
    + [p for sx in (-1, 1) for p in (
        ("B", (0.74, 0.1, 0.84), (sx * 1.5, -0.1, 1.9), "@glass"), ("B", (0.06, 0.14, 0.84), (sx * 1.5, -0.14, 1.9), "@beam"), ("B", (0.74, 0.14, 0.06), (sx * 1.5, -0.14, 1.9), "@beam"),
        ("B", (0.9, 0.16, 0.1), (sx * 1.5, -0.12, 2.36), "@beam"), ("B", (0.96, 0.3, 0.1), (sx * 1.5, -0.18, 1.44), "@beam"),
        ("B", (0.2, 0.08, 0.88), (sx * 1.5 - 0.5, -0.11, 1.9), "#3D6FA8"), ("B", (0.2, 0.08, 0.88), (sx * 1.5 + 0.5, -0.11, 1.9), "#3D6FA8"),
        ("B", (0.86, 0.26, 0.2), (sx * 1.5, -0.28, 1.3), "@wood"), ("S", 0.14, (sx * 1.5 - 0.27, -0.3, 1.46), "#FF6F91"), ("S", 0.14, (sx * 1.5, -0.3, 1.48), "#FFD166"), ("S", 0.14, (sx * 1.5 + 0.27, -0.3, 1.46), "#FF6F91"))]
    + [("B", (0.55, 0.55, 1.7), (1.35, 2.6, 5.0), "@stone"), ("B", (0.7, 0.7, 0.14), (1.35, 2.6, 5.86), "@stone"), ("B", (1.9, 0.7, 0.12), (0, -0.25, 0.06), "@stone")])
FRAME = [("B", (0.2, 0.3, 2.9), (sx * 0.75, 0, 1.45), DARK) for sx in (-1, 1)] + [("B", (1.9, 0.34, 0.24), (0, 0, 2.95), DARK)]
TOWN = {"plaster0": "#EFE3C6", "plaster1": "#E8D2B0", "plaster2": "#F4EBDD", "roof0": "#A4452F", "roof1": "#5B6B8A", "roof2": "#7A5230", "stone": "#8D8A84", "beam": "#4A3020", "wood": "#8A5A33", "barnred": "#9E3B2E", "glass": "#FFD98A"}


def surface(kit, name: str):
    """(material, metres per repeat) for a village surface: the painted one when the town is built, else plain colour."""
    painted = bpy.data.materials.get(f"real_md_{name}_0")
    if painted is not None:
        import town_realism
        return painted, town_realism.SURFACES[f"md_{name}"][2]
    glass = name == "glass"
    return kit.make_mat(f"md_{name}", TOWN[name], roughness=0.3 if glass else 0.75, emission=1.2 if glass else 0.0), None


def build_parts(kit, parts: list, col, tag: str, parent=None, at=(0.0, 0.0, 0.0), scale: float = 1.0, swap: dict | None = None) -> list:
    """Build a list of parts; returns [(object, glows)]."""
    made = []
    for i, part in enumerate(parts):
        shape, size, where, colour = part[:4]
        colour = (swap or {}).get(colour, colour)
        turn = part[4] if len(part) > 4 else (0.0, 0.0, 0.0)
        glow, metres, name = colour.endswith("*"), None, f"{tag}_{i}"
        if colour.startswith("@"):
            mat, metres = surface(kit, colour[1:])
        else:
            mat = kit.make_mat(f"stage_{colour.strip('#*')}{'_glow' if glow else ''}", colour.rstrip("*"),
                               roughness=0.6, emission=2.0 if glow else 0.0, pattern="solid")
        size = size * scale if shape == "S" else tuple(s * scale for s in size)
        where = tuple(o + w * scale for o, w in zip(at, where))
        if shape == "B":
            obj = kit.create_box(name, size, where, mat, col, bevel=min(0.03, min(size) * 0.25), parent=parent, rotation=turn)
        elif shape == "C":
            obj = kit.create_cylinder(name, size[0], size[2], where, mat, col, segs=18, parent=parent, rotation=turn, radius_top=size[1])
        elif shape == "P":
            obj = kit._prism(name, *size, where, mat, col)
            obj.parent = parent
        else:
            obj = kit.create_sphere(name, size, where, mat, col, segs=16, rings=10, parent=parent)
        if metres:
            import town_realism
            town_realism._uv(obj, metres)
        made.append((obj, glow))
    return made


BIG_PARTS = {
    "bell": [("B", (0.2, 0.2, 5.5), (sx * 1.35, sy * 0.95, 2.75), DARK) for sx in (-1, 1) for sy in (-1, 1)]
            + [("B", (3.0, 2.2, 0.16), (0, 0, 1.98), WOOD), ("B", (2.9, 0.18, 0.2), (0, -0.3, 5.1), DARK), ("B", (3.1, 2.3, 0.14), (0, 0, 5.55), WOOD),
               ("C", (2.3, 0.0, 1.5), (0, 0, 6.35), RED), ("B", (0.1, 0.1, 2.2), (0.45, -1.2, 1.05), WOOD), ("B", (0.1, 0.1, 2.2), (1.0, -1.2, 1.05), WOOD)]
            + [("B", (0.55, 0.08, 0.08), (0.72, -1.2, 0.3 + i * 0.38), WOOD) for i in range(5)],
    "bell.swing": [("C", (0.1, 0.1, 0.3), (0, 0, -0.1), IRON), ("C", (0.62, 0.3, 0.95), (0, 0, -0.7), GOLD), ("C", (0.68, 0.64, 0.12), (0, 0, -1.18), "#E0A21B"), ("S", 0.3, (0, 0, -0.26), GOLD), ("S", 0.14, (0, 0, -1.27), IRON)],
    "well": [("C", (0.95, 0.9, 0.9), (0, 0, 0.45), STONE), ("C", (0.74, 0.74, 0.04), (0, 0, 0.9), "#17354A")]
            + [("B", (0.42, 0.26, 0.18), (0.87 * math.cos(i * 0.5236), 0.87 * math.sin(i * 0.5236), 0.92), "#A5A29B" if i % 2 else "#77746E", (0, 0, i * 0.5236 + 1.571)) for i in range(12)]
            + [("B", (0.14, 0.14, 2.0), (sx * 0.85, 0, 1.6), DARK) for sx in (-1, 1)]
            + [("C", (0.07, 0.07, 1.8), (0, 0, 2.1), WOOD, (0, 1.571, 0)), ("B", (0.04, 0.04, 0.75), (0, 0, 1.75), PAPER), ("C", (0.17, 0.22, 0.32), (0, 0, 1.3), WOOD),
               ("B", (1.35, 1.3, 0.09), (-0.55, 0, 2.85), RED, (0, -0.62, 0)), ("B", (1.35, 1.3, 0.09), (0.55, 0, 2.85), RED, (0, 0.62, 0))],
    "gate": [("B", (0.8, 0.8, 4.0), (sx * 2.15, 0, 2.0), "@stone") for sx in (-1, 1)] + [("B", (1.0, 1.0, 0.25), (sx * 2.15, 0, 4.1), "#77746E") for sx in (-1, 1)]
            + [("B", (5.1, 0.5, 0.45), (0, 0, 4.4), "@stone")]
            # the town wall it opens through, running off past both edges of the frame
            + [("B", (4.6, 0.6, 3.1), (sx * 4.8, 0.05, 1.55), "@stone") for sx in (-1, 1)] + [("B", (4.6, 0.8, 0.18), (sx * 4.8, 0.05, 3.15), "#77746E") for sx in (-1, 1)]
            + [("B", (0.55, 0.62, 0.5), (sx * (2.95 + i * 0.95), 0.05, 3.45), "@stone") for sx in (-1, 1) for i in range(5)],
    "gate.leaf": [("B", (0.09, 0.09, 3.5), (0.12 + i * 0.3, 0, 1.8), IRON) for i in range(6)] + [("B", (1.68, 0.1, 0.13), (0.87, 0, z), IRON) for z in (0.4, 1.9, 3.3)],
    "door": [*FRAME, *HOUSE],
    "house": [*FRAME, *HOUSE],
    "door.leaf": [("B", (1.28, 0.12, 2.7), (0.65, 0, 1.45), "#9C5F2E"), ("B", (1.3, 0.15, 0.12), (0.65, 0, 0.6), IRON), ("B", (1.3, 0.15, 0.12), (0.65, 0, 2.3), IRON), ("S", 0.09, (1.1, -0.12, 1.35), GOLD)],
    "barn": [("B", (1.5, 0.3, 4.2), (sx * 2.2, 0, 2.1), "@barnred") for sx in (-1, 1)] + [("B", (6.0, 0.3, 1.2), (0, 0, 4.1), "@barnred"), ("B", (3.1, 0.34, 0.16), (0, 0, 3.52), "#F4F1EA"),
             ("B", (3.9, 5.2, 0.16), (-1.65, 2.0, 5.35), "@roof2", (0, -0.45, 0)), ("B", (3.9, 5.2, 0.16), (1.65, 2.0, 5.35), "@roof2", (0, 0.45, 0)), ("B", (2.9, 0.1, 3.4), (0, 1.9, 1.7), "#2A1B12"),
             ("B", (0.3, 4.4, 4.6), (-2.82, 2.1, 2.3), "@barnred"), ("B", (0.3, 4.4, 4.6), (2.82, 2.1, 2.3), "@barnred"), ("B", (5.9, 0.3, 4.6), (0, 4.2, 2.3), "@barnred"), ("P", (5.9, 4.3, 1.42), (0, 2.1, 4.65), "@barnred"),
             ("B", (1.0, 0.1, 0.9), (0, -0.18, 4.95), DARK), ("B", (1.25, 0.08, 0.1), (0, -0.22, 4.95), "#F4F1EA", (0, 0.73, 0)), ("B", (1.25, 0.08, 0.1), (0, -0.22, 4.95), "#F4F1EA", (0, -0.73, 0)),
             ("B", (2.2, 0.7, 0.9), (0, 0.8, 0.45), "#D9B35B")],
    "barn.leaf": [("B", (1.42, 0.12, 3.4), (0.72, 0, 1.72), "#B5483A"), ("B", (1.42, 0.16, 0.14), (0.72, 0, 0.15), "#F4F1EA"), ("B", (1.42, 0.16, 0.14), (0.72, 0, 3.3), "#F4F1EA"), ("B", (0.14, 0.16, 3.4), (0.72, 0, 1.72), "#F4F1EA", (0, 0.38, 0))],
    "lantern": [("C", (0.07, 0.09, 2.5), (0.25, 0, 1.25), DARK), ("B", (0.6, 0.09, 0.09), (0, 0, 2.5), DARK), ("B", (0.5, 0.5, 0.1), (-0.2, 0, 2.3), IRON), ("B", (0.5, 0.5, 0.1), (-0.2, 0, 1.66), IRON)]
               + [("B", (0.05, 0.05, 0.56), (-0.2 + sx * 0.2, sy * 0.2, 1.98), IRON) for sx in (-1, 1) for sy in (-1, 1)],
    "tree": [("C", (0.34, 0.24, 2.6), (0, 0, 1.3), DARK), ("S", 1.3, (0, 0, 3.5), LEAF), ("S", 0.95, (-0.85, 0, 3.0), "#2F8F46"), ("S", 0.95, (0.85, 0.1, 3.1), "#6BBF59")],
    "cart": [("B", (1.9, 1.1, 0.14), (0, 0, 0.8), WOOD), ("B", (1.9, 0.08, 0.45), (0, -0.55, 1.05), WOOD), ("B", (1.9, 0.08, 0.45), (0, 0.55, 1.05), WOOD), ("C", (0.55, 0.55, 0.12), (0, -0.68, 0.55), DARK, (1.571, 0, 0)),
             ("C", (0.14, 0.14, 0.16), (0, -0.7, 0.55), GOLD, (1.571, 0, 0)), ("S", 0.5, (-0.3, 0, 1.15), "#D9B35B"), ("S", 0.45, (0.4, 0, 1.1), "#D9B35B")],
    "barrel": [("C", (0.5, 0.5, 1.35), (0, 0, 0.68), WOOD), ("C", (0.53, 0.53, 0.1), (0, 0, 0.25), IRON), ("C", (0.53, 0.53, 0.1), (0, 0, 1.1), IRON)],
    "chest": [("B", (1.2, 0.75, 0.6), (0, 0, 0.3), WOOD), ("B", (1.24, 0.79, 0.1), (0, 0, 0.12), GOLD), ("B", (0.22, 0.06, 0.26), (0, -0.4, 0.55), GOLD), ("B", (1.05, 0.6, 0.06), (0, 0, 0.6), GOLD)],
    "chest.lid": [("B", (1.24, 0.79, 0.26), (0, -0.39, 0.13), "#9C6536"), ("B", (0.12, 0.82, 0.3), (-0.4, -0.39, 0.13), GOLD), ("B", (0.12, 0.82, 0.3), (0.4, -0.39, 0.13), GOLD)],
    "statue": [("B", (1.1, 1.1, 0.7), (0, 0, 0.35), "#77746E"), ("B", (0.7, 0.4, 0.9), (0, 0, 1.95), STONE), ("B", (0.3, 0.36, 0.85), (-0.18, 0, 1.1), STONE), ("B", (0.3, 0.36, 0.85), (0.18, 0, 1.1), STONE), ("B", (0.5, 0.48, 0.5), (0, 0, 2.68), STONE),
               ("B", (0.24, 0.28, 0.9), (-0.5, 0, 1.95), STONE), ("B", (0.24, 0.28, 0.9), (0.5, -0.2, 2.1), STONE, (-0.9, 0, 0))],
    "grave": [("B", (1.0, 0.25, 1.3), (0, 0, 0.65), STONE), ("C", (0.5, 0.5, 0.25), (0, 0, 1.3), STONE, (1.571, 0, 0)), ("B", (0.12, 0.05, 0.6), (0, -0.14, 1.05), DARK), ("B", (0.4, 0.05, 0.12), (0, -0.14, 1.15), DARK), ("B", (1.1, 1.5, 0.16), (0, -0.8, 0.06), "#6B4A2F")],
    "ladder": [("B", (0.11, 0.11, 3.6), (sx * 0.38, 0, 1.8), WOOD) for sx in (-1, 1)] + [("B", (0.75, 0.09, 0.09), (0, 0, 0.35 + i * 0.42), WOOD) for i in range(8)] + [("B", (4.6, 0.4, 3.4), (0, 0.4, 1.7), "@stone"), ("B", (4.7, 0.6, 0.16), (0, 0.4, 3.45), "#77746E")] + [("B", (0.5, 0.42, 0.42), (-1.9 + i * 0.95, 0.4, 3.72), "@stone") for i in range(5)],
    "table": [("B", (1.9, 1.0, 0.14), (0, 0, 1.0), WOOD)] + [("B", (0.14, 0.14, 0.95), (sx * 0.8, sy * 0.38, 0.48), DARK) for sx in (-1, 1) for sy in (-1, 1)] + [("C", (0.12, 0.14, 0.26), (-0.5, 0, 1.2), IRON), ("C", (0.3, 0.24, 0.08), (0.3, 0, 1.11), PAPER)],
    "bonfire": [("C", (0.1, 0.1, 1.3), (0, 0, 0.18), DARK, (1.571, 0, a)) for a in (0, 1.05, 2.1)] + [("C", (0.48, 0.0, 1.3), (0, 0, 0.9), "#FF7A1A*"), ("C", (0.3, 0.0, 0.95), (0.05, -0.22, 0.75), "#FFD04A*")]
               + [("S", 0.17, (0.75 * math.cos(i * 0.785), 0.75 * math.sin(i * 0.785), 0.08), STONE) for i in range(8)],
    "throne": [("B", (1.2, 1.0, 0.7), (0, 0, 0.35), "#7A2E3A"), ("B", (1.2, 0.25, 2.3), (0, 0.45, 1.3), GOLD), ("B", (0.9, 0.1, 1.5), (0, 0.3, 1.5), "#A33A4A"), ("B", (0.22, 0.95, 0.5), (-0.62, 0, 0.9), GOLD), ("B", (0.22, 0.95, 0.5), (0.62, 0, 0.9), GOLD), ("S", 0.16, (0, 0.45, 2.55), RED)],
    "cage": [("B", (1.5, 1.5, 0.14), (0, 0, z), IRON) for z in (0.07, 2.5)] + [("B", (0.07, 0.07, 2.4), (-0.7 + i * 0.28, sy * 0.7, 1.28), IRON) for i in range(6) for sy in (-1, 1)],
    "signpost": [("B", (0.16, 0.16, 2.3), (0, 0, 1.15), DARK), ("B", (1.5, 0.12, 0.8), (0, -0.1, 1.9), WOOD), ("B", (1.0, 0.03, 0.09), (0, -0.17, 2.05), PAPER), ("B", (1.0, 0.03, 0.09), (0, -0.17, 1.85), PAPER), ("B", (0.6, 0.03, 0.09), (-0.2, -0.17, 1.66), PAPER)],
    "scarecrow": [("B", (0.12, 0.12, 2.2), (0, 0, 1.1), DARK), ("B", (1.7, 0.12, 0.12), (0, 0, 1.6), DARK), ("B", (0.7, 0.35, 0.8), (0, 0, 1.4), "#8C5A9E"), ("S", 0.3, (0, 0, 2.1), "#D9B35B"), ("C", (0.45, 0.45, 0.05), (0, 0, 2.3), DARK), ("C", (0.26, 0.0, 0.5), (0, 0, 2.55), DARK)],
    "cauldron": [("S", 0.62, (0, 0, 0.68), "#2E3036"), ("C", (0.58, 0.58, 0.12), (0, 0, 1.12), "#2E3036"), ("C", (0.5, 0.5, 0.06), (0, 0, 1.17), "#58E06B*"), ("S", 0.12, (0.15, -0.1, 1.22), "#8CFF9B*"), ("S", 0.09, (-0.2, 0.05, 1.22), "#8CFF9B*")],
    "mirror": [("B", (1.25, 0.14, 2.5), (0, 0.04, 1.35), GOLD), ("B", (1.0, 0.05, 2.2), (0, -0.06, 1.35), "#BFE3F5"), ("B", (0.1, 0.02, 1.2), (-0.2, -0.1, 1.5), "#F2FBFF", (0, 0.5, 0)), ("B", (1.5, 0.5, 0.14), (0, 0, 0.07), DARK)],
    "trapdoor": [("B", (1.8, 1.5, 0.12), (0, 0, 0.06), STONE), ("B", (1.4, 1.1, 0.05), (0, 0, 0.13), "#120C08"), ("B", (1.4, 0.12, 1.25), (0, 0.6, 0.7), WOOD, (-0.25, 0, 0)), ("B", (1.42, 0.15, 0.1), (0, 0.52, 0.45), IRON, (-0.25, 0, 0)), ("B", (1.42, 0.15, 0.1), (0, 0.66, 1.0), IRON, (-0.25, 0, 0))],
    "puff": [("S", 0.34, (0.5 * math.cos(i * 1.05), 0.3 * math.sin(i * 1.05), 0.5 + 0.3 * i), "#E9E4F5") for i in range(6)],
    "ice": [("C", (0.34, 0.0, h), (x, y, h / 2), "#9FE8FF") for x, y, h in ((-0.62, -0.25, 1.1), (0.62, -0.2, 1.4), (-0.25, -0.55, 0.7), (0.3, -0.55, 0.6), (0.0, 0.5, 1.7))],
    "crate": [("B", (0.8, 0.8, 0.85), (0, 0, 0.43), WOOD), ("B", (0.84, 0.84, 0.1), (0, 0, 0.1), DARK), ("B", (0.84, 0.84, 0.1), (0, 0, 0.8), DARK)],
}
SPEC = {**SMALL_PARTS, **BIG_PARTS}


# How much of each building the camera must hold: (metres either side of its opening, height).
WIDE = {"barn": (2.9, 4.7), "gate": (3.1, 4.7), "door": (2.0, 3.6), "house": (1.9, 3.6), "ladder": (1.1, 3.6)}
# What a burning thing throws on its surroundings: reach in metres, strength, colour.
LAMPS = {"lantern": (3.4, 0.85), "torch": (3.6, 0.95), "candle": (2.4, 0.75), "bonfire": (5.5, 1.0)}
WARM = (1.0, 0.72, 0.38)


class Stage:
    """The props for one shot. place(t) moves them; remove() clears them away."""

    def __init__(self, kit, scene, shot: dict, origin: tuple, number: int):
        self.kit, self.scene, self.shot, self.origin = kit, scene, shot, Vector(origin)
        self.col = bpy.data.collections.new(f"stage_{number}")
        scene.collection.children.link(self.col)
        self.spots = staging.layout(shot)
        self.glow: dict = {}  # thing -> its flames
        self.tag, self.roots, self.parts, self.crates, self.owned = f"sg{number}", {}, {}, {}, {}
        for name, at in self.spots["things"].items():
            self._add(name, at)
        for mv in shot["stage"]["moves"]:
            if mv["do"] in ("vanish", "appear"):
                self._add("puff", self.spots["people"][mv["who"]])
            if mv["do"] == "freeze":
                self._add("ice", self.spots["people"][mv["who"]])

    def _build(self, spec: str, parent, owner: str):
        for obj, glow in build_parts(self.kit, SPEC[spec], self.col, f"{self.tag}_{spec}", parent):
            self.owned.setdefault(owner, set()).add(obj.name)
            if glow:
                self.glow.setdefault(owner, []).append(obj)

    def _write(self, name: str, root):
        """Put the story's words on the paper or the sign, in place of the scribbles."""
        for n in sorted(self.owned[name]):
            if any(n.endswith(f"_{i}") for i in ((3, 4, 5) if name == "scroll" else (2, 3, 4))):
                bpy.data.objects.remove(bpy.data.objects[n], do_unlink=True)
                self.owned[name].discard(n)
        wide, high, mid = (0.54, 0.5, (0, -0.022, 0.32)) if name == "scroll" else (1.36, 0.68, (0, -0.17, 1.9))
        words = self.shot["words"].upper()
        lines = min((textwrap.wrap(words, n) for n in range(6, 30)), key=lambda w: max(max(map(len, w)) * 0.66 / wide, len(w) / high))
        font = bpy.data.curves.new(f"{self.tag}_words_{name}", "FONT")
        font.body, font.align_x, font.align_y = "\n".join(lines), "CENTER", "CENTER"
        font.size = min(wide / (max(map(len, lines)) * 0.66), high / len(lines))
        font.offset = 0.008 * font.size  # a little bolder
        font.materials.append(self.kit.make_mat("stage_ink", "#2A1A12" if name == "scroll" else PAPER, roughness=0.9, pattern="solid"))
        obj = bpy.data.objects.new(font.name, font)
        self.col.objects.link(obj)
        obj.parent, obj.location, obj.rotation_euler = root, mid, (math.pi / 2, 0.0, 0.0)
        self.owned[name].add(obj.name)

    def _add(self, name: str, at):
        root = self.kit.create_empty(f"{self.tag}_{name}", tuple(self.origin + Vector(at)), col=self.col)
        self.roots[name] = root
        self._build(name, root, name)
        pivots = {"bell": [("bell.swing", (-0.45, -0.3, 5.0), 0)], "gate": [("gate.leaf", (-1.74, 0, 0), 0), ("gate.leaf", (1.74, 0, 0), 180)],
                  "door": [("door.leaf", (-0.65, 0, 0), 0)], "house": [("door.leaf", (-0.65, 0, 0), 0)], "barn": [("barn.leaf", (-1.45, -0.1, 0), 0), ("barn.leaf", (1.45, -0.1, 0), 180)],
                  "chest": [("chest.lid", (0, 0.39, 0.6), 0)]}.get(name, [])
        for n, (spec, where, turn) in enumerate(pivots):
            pivot = self.kit.create_empty(f"{self.tag}_{spec}_{n}", where, col=self.col, parent=root)
            self.parts.setdefault(name, []).append((pivot, turn))
            self._build(spec, pivot, name)
        if name == "lantern":
            self.flames = []
            for lit, colour in ((True, "#FFD04A"), (False, "#23252B")):
                mat = self.kit.make_mat(f"stage_lamp_{lit}", colour, roughness=0.5, emission=2.5 if lit else 0.0, pattern="solid")
                obj = self.kit.create_box(f"{self.tag}_lamp_{lit}", (0.34, 0.34, 0.5), (-0.2, 0, 1.98), mat, self.col, parent=root)
                self.owned[name].add(obj.name)
                self.flames.append((lit, obj))
        if name in ("scroll", "signpost") and self.shot.get("words"):
            self._write(name, root)
        if name in staging.SMALL and abs(at[2]) > 0.01:  # pinned to something: big enough to read
            root.scale = (1.5,) * 3
        if name in staging.SMALL:
            crate = self.kit.create_empty(f"{self.tag}_crate_{name}", tuple(self.origin + Vector(at)), col=self.col)
            self._build("crate", crate, f"crate {name}")
            self.crates[name] = crate

    def person(self, who: str, t: float, dur: float) -> dict:
        state = staging.actor(self.shot, self.spots, who, t, dur)
        state["pos"] = tuple(self.origin + Vector(state["pos"]))
        return state

    def place(self, t: float, dur: float, rigs: dict):
        """Move every prop to where it belongs at time t. Call after the characters are posed."""
        bpy.context.view_layer.update()

        def hand(who):
            rig = rigs.get(who)
            if rig is None:
                return self.origin + Vector((0, 0, 1))
            return rig["elbows"]["R"].matrix_world @ Vector((0.0, -0.12, -0.42))

        for name, root in self.roots.items():
            at = self.spots["things"].get(name)
            state = staging.thing_state(self.shot, name, t, dur)
            if name in staging.SMALL:
                spot, st = self.origin + Vector(at) + Vector((0, 0, 1.0)), staging.item(self.shot, name, t, dur)
                used = any(mv.get("thing") == name and mv["do"] in ("throw", "read", "drink", "drop", "dig") for mv in self.shot["stage"]["moves"])
                spin = 0.0
                if "hand" in st:
                    spot = hand(st["hand"])
                elif "fly" in st:
                    k, a = st["fly"], hand(st["from"])
                    b = hand(st["to"]) if st.get("to") else a + Vector((2.2, 0, -1.0))
                    spot, spin = a.lerp(b, k) + Vector((0, -0.25, 1.1 * math.sin(math.pi * k))), k * 2 * math.pi
                elif "fall" in st:
                    a = hand(st["from"]) + Vector((0, -0.35, 0))
                    spot, spin = Vector((a.x, a.y, self.origin.z + 0.15 + (a.z - self.origin.z - 0.15) * (1 - st["fall"] ** 2))), 1.3 * st["fall"]
                root.location, root.rotation_euler = spot, (0.0, spin, 0.0)
                self._show(f"crate {name}", not used and abs(at[2]) < 0.01)
            else:
                root.rotation_euler = (-1.35 * state["fallen"], 0.0, 0.0)
            if name == "puff":
                mv = next(m for m in self.shot["stage"]["moves"] if m["do"] in ("vanish", "appear"))
                k = t - staging.clock(mv, dur)
                self._show("puff", 0.0 <= k < 0.75)
                root.scale = (0.7 + 1.1 * max(0.0, k),) * 3
                root.location = Vector(self.person(mv["who"], t, dur)["pos"])
            if name == "ice":
                mv = next(m for m in self.shot["stage"]["moves"] if m["do"] == "freeze")
                k = staging.ease((t - staging.clock(mv, dur)) / 0.35)
                self._show("ice", k > 0.02)
                size = staging.SCALE.get(mv["who"], 1.0)
                root.scale = (size, size, max(0.05, k) * size)
            for pivot, turn in self.parts.get(name, []):
                if name == "bell":
                    pivot.rotation_euler = (0.0, state["swing"], 0.0)
                elif name == "chest":
                    pivot.rotation_euler = (-1.7 * state["open"], 0.0, 0.0)
                else:
                    swing = math.radians(78.0) * state["open"]
                    pivot.rotation_euler = (0.0, 0.0, math.radians(turn) + (swing if turn == 0 else -swing))
            if name == "lantern":
                for lit, obj in self.flames:
                    obj.hide_render = obj.hide_viewport = lit != state["lit"]
            elif name in ("torch", "candle", "bonfire"):
                for obj in self.glow.get(name, []):
                    obj.hide_render = obj.hide_viewport = not state["lit"]
        bpy.context.view_layer.update()

    def lamps(self, t: float, dur: float) -> list:
        """Everything burning at time t: (place, reach, strength, colour)."""
        out = []
        for name, (reach, strength) in LAMPS.items():
            if name not in self.roots or not staging.thing_state(self.shot, name, t, dur)["lit"]:
                continue
            at = self.roots[name].matrix_world @ Vector((-0.2, -0.2, 1.98)) if name == "lantern" else self.glow[name][0].matrix_world.translation
            out.append((at, reach, strength * (1.0 + 0.06 * math.sin(t * 17.0) * math.sin(t * 7.3)), WARM))
        return out

    def _show(self, owner: str, on: bool):
        for n in self.owned.get(owner, ()):
            obj = bpy.data.objects.get(n)
            if obj:
                obj.hide_render = obj.hide_viewport = not on

    def key_points(self, name: str) -> list:
        """Points of a thing that should be seen (the bell itself, not its tower's feet)."""
        if name == "bell":
            pivot = self.parts[name][0][0]
            return [pivot.matrix_world @ Vector(p) for p in ((0, -0.45, -0.7), (-0.4, -0.3, -1.0), (0.4, -0.3, -1.0), (0, -0.3, -0.3))]
        pts, mid = [], self.roots[name].matrix_world.translation
        for n in self.owned[name]:
            obj = bpy.data.objects.get(n)
            if obj and not obj.hide_render and (name not in WIDE or abs(obj.matrix_world.translation.x - mid.x) < WIDE[name][0]):
                pts.append(obj.matrix_world.translation.copy())
        return pts

    def frame_points(self, name: str) -> list:
        if name == "bell":
            climbs = any(m["do"] in ("climb", "strike") for m in self.shot["stage"]["moves"])
            top = self.roots[name].matrix_world.translation
            return self.key_points(name) + [top + Vector((0, 0, 5.3)), top + Vector((-1.2, 0, 4.0)), top + Vector((1.2, 0, 4.0))] + ([top + Vector((0.7, -1.2, 0.2))] if climbs else [])
        pts = []
        for n in self.owned[name]:
            obj = bpy.data.objects.get(n)
            if obj and not obj.hide_render:
                pts += [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        if name in WIDE:  # the opening matters, the walls can run out of frame
            mid, (wide, high) = self.roots[name].matrix_world.translation, WIDE[name]
            pts = [p for p in pts if abs(p.x - mid.x) < wide and p.z - mid.z < high]
        return pts

    def remove(self):
        for obj in list(self.col.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.collections.remove(self.col)


def sight(scene, camera, point, own: set) -> bool:
    """True when nothing stands between the camera and a point, apart from the thing itself."""
    start, end = Vector(camera), Vector(point)
    ray, graph = end - start, bpy.context.evaluated_depsgraph_get()
    left = ray.length
    ray.normalize()
    hit, _w, _n, _i, obj, _m = scene.ray_cast(graph, start, ray, distance=max(0.01, left - 0.02))
    return not hit or obj.name in own
