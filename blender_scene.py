"""
blender_scene.py - Hardened headless Blender 3D Roblox-inspired stylized renderer.
Compatible with Blender 3.6, 4.x, and 5.x on CPU-only runners (Workbench or Eevee).
Executed by make_episode.py:
    blender --background --python blender_scene.py -- manifest.json [options]
"""
from __future__ import annotations

import argparse
import json
import re
import math
from array import array
import sys
import time
import traceback
from pathlib import Path

import os
import random
import bpy
import bmesh
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camera_clear
import stage_props
import window_peek

# ---------------------------------------------------------------------------
# UTILITIES & VERSION-SAFE HELPERS
# ---------------------------------------------------------------------------

_TEX_DIR: Path | None = None
_USE_TEXTURES = True
_MAT_CACHE: dict = {}
_IMG_CACHE: dict = {}
_HEX_CHARS = frozenset("0123456789ABCDEF")
_VALID_PROC_PATTERNS = frozenset({
    "solid", "planks", "brick", "asphalt", "tile", "concrete",
    "metal", "chalkboard", "fabric", "scanlines", "hazard", "window_grid",
})


def log(msg: str):
    print(f"[BLENDER] {msg}", flush=True)


def safe_int(val, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        if val is None or isinstance(val, bool):
            out = default
        else:
            f = float(val)
            out = int(round(f)) if math.isfinite(f) else default
    except (TypeError, ValueError):
        out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def safe_float(val, default: float = 0.0, lo: float | None = None, hi: float | None = None) -> float:
    try:
        if val is None or isinstance(val, bool):
            out = default
        else:
            f = float(val)
            out = f if math.isfinite(f) else default
    except (TypeError, ValueError):
        out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def srgb_ch_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, safe_float(c, 0.5)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _normalize_hex(hex_str: str | None, fallback: str = "888888") -> tuple[str, float | None]:
    """Returns (6-char uppercase RGB hex, optional alpha 0..1); never crashes on bad input."""
    raw = str(hex_str if hex_str is not None else "").strip().lstrip("#").upper()
    if len(raw) == 3 and all(ch in _HEX_CHARS for ch in raw):
        return "".join(c * 2 for c in raw), None
    if len(raw) == 6 and all(ch in _HEX_CHARS for ch in raw):
        return raw, None
    if len(raw) == 8 and all(ch in _HEX_CHARS for ch in raw):
        return raw[:6], int(raw[6:8], 16) / 255.0
    log(f"WARN: Invalid hex color {hex_str!r}; falling back to #{fallback}")
    return fallback, None


def hex_to_rgba(hex_str: str | None, alpha: float = 1.0, linear: bool = True) -> tuple:
    h, hex_alpha = _normalize_hex(hex_str)
    a = clamp(alpha if hex_alpha is None else alpha * hex_alpha, 0.0, 1.0)
    r = int(h[0:2], 16) / 255.0
    g = int(h[2:4], 16) / 255.0
    b = int(h[4:6], 16) / 255.0
    if linear:
        return (srgb_ch_to_linear(r), srgb_ch_to_linear(g), srgb_ch_to_linear(b), a)
    return (r, g, b, a)


def wrap_deg(deg: float) -> float:
    return (safe_float(deg) + 180.0) % 360.0 - 180.0


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def ease_in_out_sine(u: float) -> float:
    u = clamp(safe_float(u), 0.0, 1.0)
    return 0.5 - 0.5 * math.cos(math.pi * u)


def ease_out_back(u: float, overshoot: float = 1.35) -> float:
    u = clamp(safe_float(u), 0.0, 1.0)
    t = u - 1.0
    return 1.0 + (overshoot + 1.0) * (t ** 3) + overshoot * (t ** 2)


def clear_scene():
    for attr in ("objects", "meshes", "materials", "images", "cameras", "lights", "armatures", "actions", "collections"):
        block = getattr(bpy.data, attr, None)
        if block is None:
            continue
        for item in list(block):
            try:
                if attr == "objects":
                    block.remove(item, do_unlink=True)
                else:
                    block.remove(item)
            except Exception as exc:
                log(f"WARN: Could not remove {attr} item {getattr(item, 'name', '?')}: {exc}")
    _MAT_CACHE.clear()
    _IMG_CACHE.clear()


def set_bsdf_input(bsdf, names, value):
    for n in names:
        if n in bsdf.inputs:
            try:
                bsdf.inputs[n].default_value = value
                return True
            except Exception:
                return False
    return False


def _hash2d(x: int, y: int, seed: int = 17) -> float:
    """Deterministic integer hash returning [0.0, 1.0) for seamless tile textures."""
    n = (x * 374761393 + y * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65536.0


def _infer_texture_pattern(name: str, emission: float = 0.0, alpha: float = 1.0) -> str:
    """Auto-assigns stylized procedural surface pattern for room/prop materials."""
    nm = str(name or "").lower().strip()
    if alpha < 0.85:
        return "solid"
    # Keep character rig materials clean and graphic (Roblox-inspired).
    char_suffixes = (
        "_skin", "_hair", "_torso", "_acc", "_slv", "_emb", "_pants",
        "_shoe", "_trim", "_white", "_black", "_eye", "_brow", "_mouth",
        "_tongue", "_blush", "_gframe", "_glens", "_clip",
    )
    if nm.endswith(char_suffixes):
        return "solid"
    if any(k in nm for k in ("hazard", "safety", "caution")):
        return "hazard"
    if any(k in nm for k in ("bwin", "tw_win", "win_grid")):
        return "window_grid"
    if any(k in nm for k in ("mon", "scr", "sign", "alarm_face", "map_scr")):
        return "scanlines"
    if emission >= 2.0 and not any(k in nm for k in ("win", "bwin")):
        return "solid"
    if "brick" in nm:
        return "brick"
    if "board" in nm:
        return "chalkboard"
    if any(k in nm for k in ("blanket", "pillow", "rug", "curt", "fabric", "banner")):
        return "fabric"
    if any(k in nm for k in ("plank", "wood", "br_floor", "cl_floor", "desk", "crate", "rf_wt", "frame", "door", "podium", "bench_w", "ties")):
        return "planks"
    if any(k in nm for k in ("road", "asph", "rf_deck", "deck")):
        return "asphalt"
    if any(k in nm for k in ("tile", "hl_floor", "lb_floor", "sb_plat", "sb_wall")):
        return "tile"
    if any(k in nm for k in ("metal", "lock", "pole", "srv", "hvac", "ant", "train", "dump", "fire", "rail", "pipe", "can", "leg", "duct", "vent", "dish")):
        return "metal"
    if any(k in nm for k in ("wall", "walk", "para", "ceil", "_bw", "_lw", "_rw", "bldg", "col", "conc", "stair", "sb_curb")):
        return "concrete"
    return "solid"


def _generate_procedural_pixels(pattern: str, hex_color: str, alpha: float = 1.0, size: int = 64) -> tuple[int, int, list[float]]:
    """Generates flat RGBA float pixels in sRGB [0, 1] for seamless tileable patterns."""
    pat = pattern if pattern in _VALID_PROC_PATTERNS else "solid"
    r0, g0, b0, a0 = hex_to_rgba(f"#{_normalize_hex(hex_color)[0]}", alpha=alpha, linear=False)
    if pat == "solid":
        return 2, 2, [r0, g0, b0, a0] * 4

    out: list[float] = [0.0] * (size * size * 4)
    idx = 0
    for y in range(size):
        ym = y % size
        for x in range(size):
            xm = x % size
            rr, gg, bb = r0, g0, b0
            if pat == "planks":
                plank_h = 16
                row = ym // plank_h
                ry = ym % plank_h
                joint_x = (xm + row * 29) % size
                if ry == 0 or joint_x == 0:
                    mult = 0.56
                elif ry == 1 or joint_x == 1:
                    mult = 0.80
                else:
                    grain = (math.sin((ym + _hash2d(0, row, 5) * 9.0) * 1.35 + math.sin(xm * 0.22) * 1.6) * 0.045)
                    tone = (_hash2d(row, (xm + row * 29) // size, 11) - 0.5) * 0.14
                    noise = (_hash2d(xm // 2, ym, 3) - 0.5) * 0.04
                    mult = 1.0 + grain + tone + noise
                rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "brick":
                bh, bw = 16, 32
                row = ym // bh
                ry = ym % bh
                sx = (xm + (row % 2) * (bw // 2)) % size
                col_i = sx // bw
                rx = sx % bw
                if ry <= 1 or rx <= 1:
                    # Mortar seam (slightly cooler gray tint).
                    rr = r0 * 0.45 + 0.14
                    gg = g0 * 0.45 + 0.15
                    bb = b0 * 0.45 + 0.17
                else:
                    brick_var = (_hash2d(col_i, row, 23) - 0.5) * 0.24
                    speck = (_hash2d(xm // 2, ym // 2, 29) - 0.5) * 0.09
                    bevel = 0.07 if ry == 2 else (-0.08 if ry == bh - 1 else 0.0)
                    mult = 1.0 + brick_var + speck + bevel
                    rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "asphalt":
                n1 = (_hash2d(xm, ym, 31) - 0.5) * 0.18
                n2 = (_hash2d(xm // 4, ym // 4, 37) - 0.5) * 0.12
                speck = 0.16 if _hash2d(xm, ym, 41) > 0.96 else 0.0
                # Subtle diagonal wear band.
                band = math.sin((xm + ym) * (2.0 * math.pi / size)) * 0.03
                mult = 1.0 + n1 + n2 + speck + band
                rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "tile":
                ts = 32
                tx, ty = xm % ts, ym % ts
                ti, tj = xm // ts, ym // ts
                if tx <= 1 or ty <= 1:
                    mult = 0.62
                else:
                    checker = 0.05 if (ti + tj) % 2 == 0 else -0.04
                    edge = 0.04 if (tx == 2 or ty == 2) else 0.0
                    grit = (_hash2d(xm // 2, ym // 2, 43) - 0.5) * 0.04
                    mult = 1.0 + checker + edge + grit
                rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "concrete":
                # Subtle panel seam + plaster grain.
                panel = 0.78 if (xm == 0 or ym == 0) else 1.0
                blotch = (_hash2d(xm // 8, ym // 8, 47) - 0.5) * 0.10
                fine = (_hash2d(xm // 2, ym // 2, 53) - 0.5) * 0.06
                mult = panel * (1.0 + blotch + fine)
                rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "metal":
                streak = (_hash2d(xm // 8, ym, 59) - 0.5) * 0.08
                sheen = math.sin(ym * (2.0 * math.pi / size) + 0.6) * 0.06
                seam = 0.72 if (xm == 0 or ym == 0) else 1.0
                rivet = 0.74 if (xm in (4, size - 5) and ym in (4, size - 5)) else 1.0
                mult = seam * rivet * (1.0 + streak + sheen)
                rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "chalkboard":
                smudge = math.sin(xm * 0.22 + math.cos(ym * 0.17) * 2.0) * 0.045
                dust = (_hash2d(xm // 4, ym // 4, 61) - 0.5) * 0.08
                chalk = 0.0
                if (ym in (18, 19, 34, 48) and 6 < xm < size - 8 and _hash2d(xm // 2, ym // 2, 67) > 0.35):
                    chalk = 0.28
                elif (10 < xm < 26 and 12 < ym < 24 and abs((xm - 18) ** 2 + (ym - 18) ** 2 - 22) < 5):
                    chalk = 0.24
                rr = r0 * (1.0 + smudge + dust) + chalk * 0.85
                gg = g0 * (1.0 + smudge + dust) + chalk * 0.90
                bb = b0 * (1.0 + smudge + dust) + chalk * 0.86
            elif pat == "fabric":
                warp = 0.06 if (xm // 2) % 2 == 0 else -0.05
                weft = 0.05 if (ym // 2) % 2 == 0 else -0.04
                checker = 0.04 if ((xm // 4) + (ym // 4)) % 2 == 0 else -0.03
                mult = 1.0 + warp + weft + checker
                rr, gg, bb = r0 * mult, g0 * mult, b0 * mult
            elif pat == "scanlines":
                scan = 0.78 if (ym % 4 == 0) else (1.08 if (ym % 4 == 2) else 1.0)
                grid = 0.88 if (xm % 16 == 0) else 1.0
                bar = 0.16 if ((ym // 6) in (2, 5, 7) and 6 < xm < 48 and _hash2d(xm // 4, ym // 6, 71) > 0.32) else 0.0
                rr = r0 * scan * grid + bar
                gg = g0 * scan * grid + bar
                bb = b0 * scan * grid + bar
            elif pat == "hazard":
                stripe = ((xm + ym) // 12) % 2
                if stripe == 0:
                    rr, gg, bb = r0, g0, b0
                else:
                    rr, gg, bb = 0.08, 0.09, 0.11
                wear = 1.0 + (_hash2d(xm // 2, ym // 2, 73) - 0.5) * 0.10
                rr, gg, bb = rr * wear, gg * wear, bb * wear
            elif pat == "window_grid":
                px, py = xm % 16, ym % 16
                if px <= 1 or py <= 1:
                    rr, gg, bb = r0 * 0.16, g0 * 0.18, b0 * 0.24
                else:
                    lit = _hash2d(xm // 16, ym // 16, 79)
                    mult = 1.12 if lit > 0.45 else (0.65 if lit > 0.2 else 0.24)
                    rr, gg, bb = r0 * mult, g0 * mult, b0 * mult

            out[idx] = clamp(rr, 0.0, 1.0)
            out[idx + 1] = clamp(gg, 0.0, 1.0)
            out[idx + 2] = clamp(bb, 0.0, 1.0)
            out[idx + 3] = a0
            idx += 4
    return size, size, out


def _load_or_make_image(tex_name: str | None, hex_color: str, alpha: float = 1.0, pattern: str = "solid"):
    """Returns a bpy.types.Image for Workbench TEXTURE mode (external PNG or procedural tile)."""
    if tex_name and _TEX_DIR is not None:
        key = ("file", tex_name)
        if key in _IMG_CACHE:
            return _IMG_CACHE[key]
        fp = _TEX_DIR / tex_name
        if fp.exists():
            try:
                img = bpy.data.images.load(str(fp), check_existing=True)
            except Exception as exc:
                log(f"WARN: Failed to load texture {fp}: {exc}")
                img = None
            if img is not None:
                try:
                    img.pack()
                except Exception as exc:
                    log(f"WARN: Could not pack texture {fp.name}: {exc}")
                _IMG_CACHE[key] = img
                return img

    norm_hex, hex_alpha = _normalize_hex(hex_color)
    eff_alpha = clamp(alpha if hex_alpha is None else alpha * hex_alpha, 0.0, 1.0)
    pat = pattern if pattern in _VALID_PROC_PATTERNS else "solid"
    key = (pat, norm_hex, round(eff_alpha, 2))
    if key in _IMG_CACHE:
        return _IMG_CACHE[key]

    w, h, pixels = _generate_procedural_pixels(pat, f"#{norm_hex}", alpha=eff_alpha, size=64)
    img = bpy.data.images.new(
        name=f"proc_{pat}_{norm_hex}_{int(round(eff_alpha * 100))}",
        width=w,
        height=h,
        alpha=True,
        float_buffer=False,
    )
    try:
        img.colorspace_settings.name = "sRGB"
    except Exception:
        pass
    try:
        img.pixels.foreach_set(pixels)
    except Exception:
        try:
            img.pixels[:] = pixels
        except Exception:
            pass
    try:
        img.pack()
    except Exception:
        pass
    _IMG_CACHE[key] = img
    return img


# ---------------------------------------------------------------- CC0 textures
_CC0_CACHE: dict = {}

# material-name keyword -> assets/textures/<key>.jpg (all CC0, see fetch_assets.py)
_CC0_RULES = (
    ("asphalt", ("road", "asphalt", "tarmac")),
    ("concrete", ("walk", "sidewalk", "concrete", "kerb", "curb", "stripe")),
    ("plaster", ("wall", "plaster", "ceiling")),
    ("wood", ("wood", "br_floor", "cl_floor", "hh_floor", "desk", "table", "door", "shelf", "cabinet")),
    ("metal", ("locker", "metal", "pole", "steel", "fridge", "trim")),
    ("brick", ("brick",)),
    ("grass", ("grass", "leaf", "foliage", "hedge", "trunk")),
)


def _cc0_image(key: str):
    """Load a CC0 texture once, or None when it is not on disk."""
    if key in _CC0_CACHE:
        return _CC0_CACHE[key]
    img = None
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "textures", f"{key}.jpg")
    if os.path.exists(path):
        try:
            img = bpy.data.images.load(path, check_existing=True)
        except Exception:
            img = None
    _CC0_CACHE[key] = img
    return img


def _cc0_key_for(mat_name: str) -> str | None:
    low = mat_name.lower()
    for key, words in _CC0_RULES:
        if any(w in low for w in words):
            return key
    return None


def bind_cc0_textures(col) -> int:
    """Give flat room materials a real photographed surface (CC0, no key).

    Safe by design: any material without a matching texture, or any Blender that
    refuses the node setup, simply keeps the colour it already had.
    """
    bound = 0
    _CC0_CACHE.setdefault("_done", set())
    for obj in col.objects:
        for slot in getattr(obj, "material_slots", []):
            mat = slot.material
            if mat is None or mat.name in _CC0_CACHE["_done"]:
                continue
            key = _cc0_key_for(mat.name)
            img = _cc0_image(key) if key else None
            if img is None:
                continue
            try:
                if not mat.use_nodes:
                    mat.use_nodes = True
                nt = mat.node_tree
                bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
                if bsdf is None:
                    continue
                tex = nt.nodes.new("ShaderNodeTexImage")
                tex.image = img
                tex.location = (-420, 240)
                uvn = next((n for n in nt.nodes if n.type == "UVMAP"), None)
                if uvn is not None:
                    nt.links.new(uvn.outputs["UV"], tex.inputs["Vector"])
                nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
                
                # UPGRADE: Force texture active so Workbench renders it
                nt.nodes.active = tex
                # UPGRADE: Register material so it doesn't infinitely stack duplicates
                _CC0_CACHE["_done"].add(mat.name)
                
                bound += 1
            except Exception:
                continue
    return bound


def make_mat(
    name: str,
    hex_color: str,
    roughness: float = 0.35,
    metallic: float = 0.0,
    emission: float = 0.0,
    alpha: float = 1.0,
    tex_name: str | None = None,
    pattern: str | None = None,
) -> bpy.types.Material:
    norm_hex, hex_alpha = _normalize_hex(hex_color)
    eff_alpha = clamp(alpha if hex_alpha is None else alpha * hex_alpha, 0.0, 1.0)
    eff_pattern = pattern if (pattern in _VALID_PROC_PATTERNS) else _infer_texture_pattern(name, emission=emission, alpha=eff_alpha)
    key = (
        name,
        norm_hex,
        round(roughness, 2),
        round(metallic, 2),
        round(emission, 2),
        round(eff_alpha, 2),
        tex_name or "",
        eff_pattern,
        _USE_TEXTURES,
    )
    if key in _MAT_CACHE:
        return _MAT_CACHE[key]

    mat = bpy.data.materials.new(name=name)
    rgba = hex_to_rgba(f"#{norm_hex}", alpha=eff_alpha, linear=True)
    # Workbench reads mat.diffuse_color when color_type == 'MATERIAL'
    try:
        mat.diffuse_color = rgba
    except Exception:
        pass
    try:
        mat.roughness = roughness
        mat.metallic = metallic
    except Exception:
        pass

    if bpy.app.version < (5, 0, 0) and hasattr(mat, "use_nodes") and not mat.use_nodes:
        try:
            mat.use_nodes = True
        except Exception:
            pass

    nt = getattr(mat, "node_tree", None)
    if nt is not None:
        bsdf = next((n for n in nt.nodes if getattr(n, "type", None) == "BSDF_PRINCIPLED"), None)
        if bsdf is not None:
            set_bsdf_input(bsdf, ["Base Color"], rgba)
            set_bsdf_input(bsdf, ["Roughness"], roughness)
            set_bsdf_input(bsdf, ["Metallic"], metallic)
            set_bsdf_input(bsdf, ["Specular IOR Level", "Specular"], 0.65)
            set_bsdf_input(bsdf, ["Alpha"], eff_alpha)
            if emission > 0.0:
                set_bsdf_input(bsdf, ["Emission Color", "Emission"], rgba)
                set_bsdf_input(bsdf, ["Emission Strength"], emission)

            if _USE_TEXTURES:
                img = _load_or_make_image(tex_name, f"#{norm_hex}", alpha=eff_alpha, pattern=eff_pattern)
                if img is not None:
                    try:
                        tex_node = nt.nodes.new("ShaderNodeTexImage")
                        tex_node.image = img
                        tex_node.location = (-360, 260)
                        if "Base Color" in bsdf.inputs:
                            nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
                        if tex_name and eff_alpha < 0.99 and "Alpha" in bsdf.inputs:
                            nt.links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])
                        if emission > 0.0 and (tex_name or eff_pattern in ("scanlines", "window_grid")):
                            em_sock = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
                            if em_sock is not None:
                                nt.links.new(tex_node.outputs["Color"], em_sock)
                        nt.nodes.active = tex_node
                    except Exception as exc:
                        log(f"WARN: Failed linking texture on {name}: {exc}")

    if eff_alpha < 0.99:
        if hasattr(mat, "surface_render_method"):
            try:
                mat.surface_render_method = "BLENDED"
            except Exception:
                pass
        elif hasattr(mat, "blend_method"):
            try:
                mat.blend_method = "BLEND"
            except Exception:
                pass

    _MAT_CACHE[key] = mat
    return mat


def make_collection(name: str):
    col = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(col)
    return col


def link_obj(obj, col):
    target = col if col is not None else bpy.context.scene.collection
    target.objects.link(obj)
    return obj


def set_collection_visible(col, visible: bool):
    if col is None:
        return
    try:
        col.hide_render = not visible
        col.hide_viewport = not visible
    except Exception:
        pass
    objs = getattr(col, "all_objects", None)
    if objs is None:
        objs = col.objects
    # Snapshot first: toggling visibility while iterating a live collection
    # invalidates the iterator and can take Blender down mid-render.
    for obj in list(objs):
        try:
            obj.hide_render = not visible
            obj.hide_viewport = not visible
        except Exception:
            pass


def _assign_box_uvs(
    bm,
    sx: float,
    sy: float,
    sz: float,
    uv_scale: float = 1.0,
    uv_fit_front: bool = False,
    pivot_offset: tuple = (0.0, 0.0, 0.0),
):
    uv_layer = bm.loops.layers.uv.verify()
    inv_s = 1.0 / max(0.05, float(uv_scale))
    ox, oy, oz = pivot_offset
    for f in bm.faces:
        n = f.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in f.loops:
            co = loop.vert.co
            lx, ly, lz = co.x - ox, co.y - oy, co.z - oz
            if uv_fit_front and ay >= ax and ay >= az:
                u = (lx / max(1e-4, sx)) + 0.5
                if n.y > 0.0:
                    u = 1.0 - u
                v = (lz / max(1e-4, sz)) + 0.5
            elif az >= ax and az >= ay:
                u = lx * inv_s
                v = ly * inv_s
            elif ax >= ay:
                u = ly * inv_s
                v = lz * inv_s
            else:
                u = lx * inv_s
                v = lz * inv_s
            loop[uv_layer].uv = (u, v)


def _finalize_mesh(name, bm, mat, col, location, rotation, parent):
    bm.normal_update()
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


def create_box(
    name: str,
    size: tuple,
    location: tuple,
    mat: bpy.types.Material,
    col,
    bevel: float = 0.03,
    bevel_segs: int = 2,
    pivot_offset: tuple = (0.0, 0.0, 0.0),
    parent=None,
    rotation: tuple = (0.0, 0.0, 0.0),
    uv_scale: float = 2.0,
    uv_fit_front: bool = False,
):
    sx, sy, sz = size
    ox, oy, oz = pivot_offset
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co.x = v.co.x * sx + ox
        v.co.y = v.co.y * sy + oy
        v.co.z = v.co.z * sz + oz
    if bevel > 0.0 and min(sx, sy, sz) > bevel * 2.5:
        try:
            res = bmesh.ops.bevel(
                bm,
                geom=list(bm.edges),
                offset=bevel,
                segments=bevel_segs,
                profile=0.5,
                affect="EDGES",
                clamp_overlap=True,
            )
        except TypeError:
            res = bmesh.ops.bevel(
                bm,
                geom=list(bm.edges),
                offset=bevel,
                segments=bevel_segs,
                affect="EDGES",
            )
        if bevel_segs >= 2:
            for f in (res or {}).get("faces", ()):
                f.smooth = True
    bm.faces.ensure_lookup_table()
    bm.normal_update()
    _assign_box_uvs(bm, sx, sy, sz, uv_scale=uv_scale, uv_fit_front=uv_fit_front, pivot_offset=pivot_offset)
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_cylinder(
    name: str,
    radius: float,
    depth: float,
    location: tuple,
    mat: bpy.types.Material,
    col,
    segs: int = 16,
    parent=None,
    rotation: tuple = (0.0, 0.0, 0.0),
    radius_top: float | None = None,
):
    r2 = radius if radius_top is None else radius_top
    bm = bmesh.new()
    try:
        bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=segs,
            radius1=radius,
            radius2=r2,
            depth=depth,
            calc_uvs=True,
        )
    except TypeError:
        bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=segs,
            radius1=radius,
            radius2=r2,
            depth=depth,
        )
    bm.normal_update()
    for f in bm.faces:
        f.smooth = len(f.verts) <= 4 and abs(f.normal.z) < 0.99
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_sphere(
    name: str,
    radius: float,
    location: tuple,
    mat: bpy.types.Material,
    col,
    scale: tuple = (1.0, 1.0, 1.0),
    segs: int = 16,
    rings: int = 10,
    parent=None,
    rotation: tuple = (0.0, 0.0, 0.0),
):
    bm = bmesh.new()
    try:
        bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=radius, calc_uvs=True)
    except TypeError:
        bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=radius)
    sx, sy, sz = scale
    for v in bm.verts:
        v.co.x *= sx
        v.co.y *= sy
        v.co.z *= sz
    for f in bm.faces:
        f.smooth = True
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_ring(
    name: str,
    major_r: float,
    minor_r: float,
    location: tuple,
    mat: bpy.types.Material,
    col,
    major_segs: int = 28,
    minor_segs: int = 8,
    parent=None,
    rotation: tuple = (0.0, 0.0, 0.0),
):
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.verify()
    ring_verts = []
    for i in range(major_segs):
        theta = 2.0 * math.pi * i / major_segs
        ct, st = math.cos(theta), math.sin(theta)
        loop = []
        for j in range(minor_segs):
            phi = 2.0 * math.pi * j / minor_segs
            cp, sp = math.cos(phi), math.sin(phi)
            x = (major_r + minor_r * cp) * ct
            y = minor_r * sp
            z = (major_r + minor_r * cp) * st
            loop.append(bm.verts.new((x, y, z)))
        ring_verts.append(loop)
    for i in range(major_segs):
        ni = (i + 1) % major_segs
        u0, u1 = i / major_segs, (i + 1) / major_segs
        for j in range(minor_segs):
            nj = (j + 1) % minor_segs
            v0, v1 = j / minor_segs, (j + 1) / minor_segs
            face = bm.faces.new((ring_verts[i][j], ring_verts[ni][j], ring_verts[ni][nj], ring_verts[i][nj]))
            face.smooth = True
            for loop, uv in zip(face.loops, ((u0, v0), (u1, v0), (u1, v1), (u0, v1))):
                loop[uv_layer].uv = uv
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_empty(name: str, location=(0.0, 0.0, 0.0), col=None, parent=None):
    obj = bpy.data.objects.new(name, None)
    obj.location = location
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


# ---- BACKGROUND_PROPS: low-poly set dressing downloaded by fetch_backgrounds.py ----
# backgrounds.py plans the placements (no bpy); this file imports, scales and
# links them. No-ops when assets/backgrounds/manifest.json is absent.
try:
    _root_dir = os.path.dirname(os.path.abspath(__file__))
    if _root_dir not in sys.path:
        sys.path.insert(0, _root_dir)
    import backgrounds as _backgrounds
except Exception as _bg_exc:  # pragma: no cover - never break a render
    _backgrounds = None
    print("[props] planner unavailable:", _bg_exc)

_PROP_CACHE: dict = {}


# ---------------------------------------------------------------------------
# LOCKED RECURRING CHARACTER DEFINITIONS (100% consistent across all episodes)
# ---------------------------------------------------------------------------
CHAR_ALIASES = {
    # Locked main cast. Old names map onto the new three so every existing
    # episode keeps rendering with the same consistent characters.
    "KAI": "ZANE", "MAIN": "ZANE", "HERO": "ZANE",
    "JAX": "JAKE", "LEO": "JAKE", "BESTFRIEND": "JAKE", "BEST_FRIEND": "JAKE", "FRIEND": "JAKE",
    "NOVA": "MAYA", "MIA": "MAYA", "CRUSH": "MAYA", "GIRL": "MAYA",
    "SCIENTIST": "DOC",
    "TEACHER": "DOC",
    "GIANT": "TITAN",
    "SHADOW": "TITAN",
    "GOD": "ENTITY",
}

CHARACTER_DEFS = {
    # ---- MAIN CHARACTER: Zane (black PRO tee, rainbow glitch streaks, antlers) ----
    "ZANE": {
        "scale": 1.0,
        "skin": "#F4D3B2",
        "hair": "#1A1620",
        "hair_style": "glitch_antlers",
        "streaks": ["#FF2D55", "#2DE86B", "#2D8CFF", "#FFD60A"],
        "antler": "#2A2A22",
        "torso": "#25262B",
        "torso_accent": "#F6F6F6",   # white "PRO" tag
        "sleeve": "#25262B",
        "emblem": "#F6F6F6",
        "pants": "#1D1E23",
        "shoe": "#15161A",
        "shoe_trim": "#F6F6F6",
        "eye_color": "#3A2A22",
        "brow_color": "#1A1620",
        "accessory": "pro_tee",
        "cuff": "#F4D3B2",
    },
    # ---- BEST FRIEND: Jake (blond swoop, sunglasses, red hoodie) ----
    "JAKE": {
        "scale": 1.03,
        "skin": "#F0C8A4",
        "hair": "#EBD28E",
        "hair_style": "blond_shades",
        "shades": "#0E0E12",
        "torso": "#E23B3F",
        "torso_accent": "#F4F4F4",   # white drawstrings
        "sleeve": "#E23B3F",
        "emblem": "#15161A",         # black chest print
        "pants": "#23262E",
        "shoe": "#F4F4F4",
        "shoe_trim": "#E23B3F",
        "eye_color": "#3A2A22",
        "brow_color": "#B89A52",
        "accessory": "hoodie_print",
    },
    # ---- CRUSH: Maya (long brown hair, pink clips, pink top, white cargo pants) ----
    "MAYA": {
        "scale": 0.97,
        "skin": "#C98E68",
        "hair": "#6B4130",
        "hair_style": "long_clips",
        "clip_color": "#F7A8C0",
        "torso": "#F6D4DC",
        "torso_accent": "#F2B5C4",
        "sleeve": "#C98E68",         # bare arms (top has thin straps)
        "emblem": "#F2C14E",         # gold heart necklace
        "pants": "#F3F0E8",
        "shoe": "#C98E68",           # barefoot like the reference render
        "shoe_trim": "#C98E68",
        "eye_color": "#3A2418",
        "brow_color": "#4A2C1E",
        "accessory": "cami_cargo",
    },
    # ---- VILLAIN: Vex (grey skin, horn crown, black outfit with blood-red trim) ----
    "VEX": {
        "scale": 1.05,
        "skin": "#8E93A3",
        "hair": "#15111C",
        "hair_style": "horn_crown",
        "torso": "#241E2E",
        "torso_accent": "#C22A4A",
        "sleeve": "#1B1724",
        "emblem": "#FF3355",
        "pants": "#171420",
        "shoe": "#0E0C14",
        "shoe_trim": "#C22A4A",
        "eye_color": "#FF3A4E",
        "brow_color": "#0F0D14",
        "accessory": "hoodie_print",
    },
    "DOC": {
        "scale": 1.06,
        "skin": "#EAC0A2",
        "hair": "#606875",
        "hair_style": "neat_glasses",
        "torso": "#F2F5F8",         # Crisp white lab coat
        "torso_accent": "#186E7A",  # Teal shirt underneath
        "sleeve": "#E5EBF0",
        "emblem": "#186E7A",
        "pants": "#2B303A",
        "shoe": "#1E222A",
        "shoe_trim": "#4A5260",
        "eye_color": "#3B5978",
        "brow_color": "#3F4550",
        "accessory": "labcoat",
    },
    "TITAN": {
        "scale": 3.05,
        "skin": "#172030",
        "hair": "#0F1522",
        "hair_style": "horn_crown",
        "torso": "#101827",
        "torso_accent": "#1E293B",
        "sleeve": "#162033",
        "emblem": "#38E8FF",        # Glowing obsidian core
        "pants": "#0F172A",
        "shoe": "#0B111E",
        "shoe_trim": "#38E8FF",
        "eye_color": "#52F0FF",
        "brow_color": "#38E8FF",
        "accessory": "titan",
        "emissive_eyes": 6.0,
    },
    "ENTITY": {
        "scale": 1.32,
        "skin": "#182438",
        "hair": "#0E1729",
        "hair_style": "halo_crown",
        "torso": "#1E3A5F",
        "torso_accent": "#38BDF8",
        "sleeve": "#1E3A5F",
        "emblem": "#38E8FF",
        "pants": "#162840",
        "shoe": "#101C2E",
        "shoe_trim": "#38E8FF",
        "eye_color": "#7DF9FF",
        "brow_color": "#7DF9FF",
        "accessory": "entity",
        "emissive_eyes": 7.0,
    },
}

ENTITY_VARIANTS = {
    "storm": {"primary": "#1D4ED8", "accent": "#60EFFF"},
    "solar": {"primary": "#B45309", "accent": "#FFE14D"},
    "ocean": {"primary": "#0E7490", "accent": "#43F5E4"},
    "crimson": {"primary": "#991B1B", "accent": "#FF5C72"},
    "shadow": {"primary": "#4C1D95", "accent": "#C084FC"},
}


# ---- FOUNDRY_BRIDGE: published characters extend CHARACTER_DEFS by id ----
# Reads assets/characters/registry.json through scripts/import_foundry_assets.py.
# No-ops when the registry or the bridge is absent, so nothing else changes.
try:
    _foundry_scripts = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")
    if _foundry_scripts not in sys.path:
        sys.path.insert(0, _foundry_scripts)
    import import_foundry_assets as _foundry

    _foundry.register_characters(sys.modules[__name__])
except Exception as _foundry_exc:
    print("[foundry] characters not registered:", _foundry_exc)


def resolve_char_id(raw_id) -> str:
    cid = str(raw_id or "ZANE").upper().strip()
    cid = CHAR_ALIASES.get(cid, cid)
    return cid if cid in CHARACTER_DEFS else "ZANE"


# CHARACTER_STYLE=anime brings back the big-eyed look.
CLASSIC_STYLE = os.getenv("CHARACTER_STYLE", "classic").strip().lower() != "anime"


def build_character_rig(name: str, char_id: str, variant: str = ""):
    """
    Build a reusable articulated Roblox-style blocky character rig.
    Convention: +X right, +Y into background, +Z up; front face points toward -Y.
    Feet sit accurately at local z = 0.0 when standing.
    """
    base_def = dict(CHARACTER_DEFS[char_id])
    if char_id == "ENTITY" and variant in ENTITY_VARIANTS:
        vc = ENTITY_VARIANTS[variant]
        base_def["torso"] = vc["primary"]
        base_def["sleeve"] = vc["primary"]
        base_def["pants"] = vc["primary"]
        base_def["torso_accent"] = vc["accent"]
        base_def["emblem"] = vc["accent"]
        base_def["shoe_trim"] = vc["accent"]
        base_def["eye_color"] = vc["accent"]
        base_def["brow_color"] = vc["accent"]

    is_glow_char = char_id in ("TITAN", "ENTITY")
    classic = CLASSIC_STYLE and not is_glow_char
    em_accent = float(base_def.get("emissive_eyes", 0.0))
    em_body = 1.6 if char_id == "ENTITY" else (0.5 if char_id == "TITAN" else 0.0)

    col = make_collection(f"char_{name}")
    root = create_empty(f"{name}_root", (0.0, 0.0, 0.0), col=col)
    s = base_def["scale"]
    root.scale = (s, s, s)

    m_skin = make_mat(f"{name}_skin", base_def["skin"], roughness=0.28, emission=0.15 if char_id == "ENTITY" else 0.0)
    m_hair = make_mat(f"{name}_hair", base_def["hair"], roughness=0.42)
    m_torso = make_mat(f"{name}_torso", base_def["torso"], roughness=0.35, emission=em_body * 0.25)
    m_accent = make_mat(f"{name}_acc", base_def["torso_accent"], roughness=0.30, emission=em_accent * 0.45)
    m_sleeve = make_mat(f"{name}_slv", base_def["sleeve"], roughness=0.35)
    m_emblem = make_mat(f"{name}_emb", base_def["emblem"], roughness=0.20, emission=max(0.4, em_accent * 0.7))
    m_pants = make_mat(f"{name}_pants", base_def["pants"], roughness=0.42)
    m_shoe = make_mat(f"{name}_shoe", base_def["shoe"], roughness=0.32)
    m_trim = make_mat(f"{name}_trim", base_def["shoe_trim"], roughness=0.28, emission=em_accent * 0.45)
    m_white = make_mat(f"{name}_white", "#FFFFFF", roughness=0.15, emission=0.35)
    m_black = make_mat(f"{name}_black", "#11131A", roughness=0.20)
    m_eye = make_mat(f"{name}_eye", base_def["eye_color"], roughness=0.12, emission=em_accent if is_glow_char else 0.25)
    m_brow = make_mat(f"{name}_brow", base_def["brow_color"], roughness=0.35, emission=em_accent * 0.6)
    m_mouth = make_mat(f"{name}_mouth", "#3A1218", roughness=0.45)
    # Lips take a darkened, warmed version of the skin tone so the mouth reads
    # as a 3D form on every character instead of a painted line.
    try:
        _sk = str(base_def.get("skin") or "#F2C3A0").lstrip("#")
        _r, _g, _b = (int(_sk[i:i + 2], 16) for i in (0, 2, 4))
        _lip = "#%02X%02X%02X" % (
            int(min(255, _r * 0.78 + 26)), int(min(255, _g * 0.58 + 10)), int(min(255, _b * 0.62 + 14))
        )
    except Exception:
        _lip = "#C4736B"
    m_lip = make_mat(f"{name}_lip", _lip, roughness=0.38)
    m_tongue = make_mat(f"{name}_tongue", "#E85B6B", roughness=0.45)
    m_blush = make_mat(f"{name}_blush", "#F28B95", roughness=0.55)
    # Glitch fringe: two offset shells behind the silhouette so the edge reads
    # with the magenta/cyan chromatic split of the reference art.
    m_fringe_m = make_mat(f"{name}_fringe_m", "#FF2FA8", roughness=0.30, emission=1.4)
    m_fringe_c = make_mat(f"{name}_fringe_c", "#22E8FF", roughness=0.30, emission=1.4)

    # Body container (lets us bob/breathe/tilt torso cleanly)
    body = create_empty(f"{name}_body", (0.0, 0.0, 0.92), col=col, parent=root)

    # Pelvis & Torso
    create_box(f"{name}_pelvis", (0.64, 0.35, 0.16), (0.0, 0.0, -0.02), m_pants, col, bevel=0.025, parent=body)
    create_box(f"{name}_torso", (0.68, 0.38, 0.74), (0.0, 0.0, 0.41), m_torso, col, bevel=0.04, parent=body)
    # collar, hem and shoulder seams: real garment structure instead of one slab
    create_box(f"{name}_collar", (0.44, 0.30, 0.075), (0.0, -0.02, 0.775), m_accent, col,
               bevel=0.028, bevel_segs=2, parent=body)
    create_box(f"{name}_hem", (0.70, 0.40, 0.070), (0.0, 0.0, 0.055), m_accent, col,
               bevel=0.022, bevel_segs=2, parent=body)
    for _sd in ("L", "R"):
        _sx = -1.0 if _sd == "L" else 1.0
        create_box(f"{name}_seam_{_sd}", (0.045, 0.395, 0.60), (_sx * 0.335, 0.0, 0.44), m_accent, col,
                   bevel=0.018, bevel_segs=2, parent=body)

    # Outfit details (front faces -Y)
    acc = base_def["accessory"]
    if acc == "hoodie":
        create_box(f"{name}_pocket", (0.44, 0.05, 0.22), (0.0, -0.195, 0.18), m_accent, col, bevel=0.02, parent=body)
        create_box(f"{name}_zip", (0.04, 0.03, 0.68), (0.0, -0.195, 0.40), m_accent, col, bevel=0.008, parent=body)
        create_box(f"{name}_collar", (0.52, 0.36, 0.14), (0.0, 0.04, 0.79), m_accent, col, bevel=0.04, parent=body)
        create_box(f"{name}_draw_l", (0.03, 0.03, 0.24), (-0.09, -0.20, 0.62), m_white, col, bevel=0.008, parent=body)
        create_box(f"{name}_draw_r", (0.03, 0.03, 0.24), (0.09, -0.20, 0.62), m_white, col, bevel=0.008, parent=body)
        create_box(
            f"{name}_emblem", (0.17, 0.035, 0.17), (0.0, -0.205, 0.46), m_emblem, col,
            bevel=0.012, parent=body, rotation=(0.0, math.pi / 4.0, 0.0),
        )
    elif acc == "varsity":
        create_box(f"{name}_stripe", (0.69, 0.39, 0.08), (0.0, 0.0, 0.09), m_accent, col, bevel=0.015, parent=body)
        create_box(f"{name}_vcol", (0.44, 0.40, 0.08), (0.0, 0.0, 0.75), m_accent, col, bevel=0.02, parent=body)
        create_box(f"{name}_btn_stripe", (0.09, 0.03, 0.66), (0.0, -0.195, 0.41), m_accent, col, bevel=0.01, parent=body)
        create_box(f"{name}_patch", (0.15, 0.03, 0.15), (0.19, -0.205, 0.51), m_emblem, col, bevel=0.02, parent=body)
    elif acc == "bomber":
        create_box(f"{name}_hem", (0.69, 0.39, 0.09), (0.0, 0.0, 0.09), m_accent, col, bevel=0.015, parent=body)
        create_box(f"{name}_zip", (0.05, 0.035, 0.66), (0.0, -0.195, 0.41), m_accent, col, bevel=0.01, parent=body)
        create_box(f"{name}_pocket_l", (0.16, 0.04, 0.06), (-0.19, -0.195, 0.24), m_accent, col, bevel=0.01, parent=body)
        create_box(f"{name}_pocket_r", (0.16, 0.04, 0.06), (0.19, -0.195, 0.24), m_accent, col, bevel=0.01, parent=body)
    elif acc == "labcoat":
        create_box(f"{name}_shirt_in", (0.24, 0.04, 0.68), (0.0, -0.19, 0.41), m_accent, col, bevel=0.01, parent=body)
        create_box(f"{name}_coat_tail", (0.71, 0.40, 0.34), (0.0, 0.0, -0.08), m_torso, col, bevel=0.03, parent=body)
        create_box(f"{name}_tie", (0.07, 0.03, 0.36), (0.0, -0.205, 0.44), m_black, col, bevel=0.01, parent=body)
    elif acc == "pro_tee":
        # Zane: black tee with a white "PRO" name tag, faint seam line like the reference
        create_box(f"{name}_tag", (0.30, 0.035, 0.10), (0.0, -0.200, 0.55), m_accent, col, bevel=0.012, parent=body)
        create_box(f"{name}_tag_t1", (0.05, 0.03, 0.055), (-0.08, -0.220, 0.55), m_black, col, bevel=0.004, parent=body)
        create_box(f"{name}_tag_t2", (0.05, 0.03, 0.055), (0.0, -0.220, 0.55), m_black, col, bevel=0.004, parent=body)
        create_box(f"{name}_tag_t3", (0.05, 0.03, 0.055), (0.08, -0.220, 0.55), m_black, col, bevel=0.004, parent=body)
        create_box(f"{name}_seam", (0.68, 0.39, 0.014), (0.0, 0.0, 0.27), m_pants, col, bevel=0.003, parent=body)
    elif acc == "hoodie_print":
        # Jake: red hoodie, white drawstrings, black chest print
        create_box(f"{name}_pocket", (0.46, 0.05, 0.20), (0.0, -0.195, 0.16), m_torso, col, bevel=0.02, parent=body)
        create_box(f"{name}_hood", (0.54, 0.36, 0.14), (0.0, 0.05, 0.80), m_torso, col, bevel=0.05, parent=body)
        create_box(f"{name}_draw_l", (0.03, 0.03, 0.26), (-0.09, -0.20, 0.64), m_accent, col, bevel=0.008, parent=body)
        create_box(f"{name}_draw_r", (0.03, 0.03, 0.26), (0.09, -0.20, 0.64), m_accent, col, bevel=0.008, parent=body)
        for i, (px, pw) in enumerate([(-0.20, 0.07), (-0.10, 0.05), (0.0, 0.08), (0.11, 0.05), (0.21, 0.07)]):
            create_box(f"{name}_print_{i}", (pw, 0.03, 0.045), (px, -0.205, 0.44), m_emblem, col, bevel=0.006, parent=body)
        create_box(f"{name}_print_u", (0.44, 0.03, 0.022), (0.0, -0.205, 0.385), m_emblem, col, bevel=0.005, parent=body)
    elif acc == "cami_cargo":
        # Maya: pink cami with straps + gold heart necklace; cargo pockets on the pants
        create_box(f"{name}_cami_trim", (0.69, 0.39, 0.07), (0.0, 0.0, 0.73), m_accent, col, bevel=0.015, parent=body)
        create_box(f"{name}_neck_skin", (0.50, 0.04, 0.16), (0.0, -0.196, 0.70), m_skin, col, bevel=0.02, parent=body)
        for sx in (-0.17, 0.17):
            create_box(f"{name}_strap_{sx}", (0.045, 0.40, 0.20), (sx, 0.0, 0.76), m_accent, col, bevel=0.01, parent=body)
        create_box(f"{name}_heart", (0.06, 0.03, 0.06), (0.0, -0.215, 0.56), m_emblem, col, bevel=0.012, parent=body, rotation=(0.0, math.pi / 4.0, 0.0))
        create_box(f"{name}_chain", (0.16, 0.025, 0.012), (0.0, -0.205, 0.63), m_emblem, col, bevel=0.004, parent=body)
        create_box(f"{name}_waist", (0.70, 0.40, 0.06), (0.0, 0.0, 0.07), m_pants, col, bevel=0.015, parent=body)
    elif acc in ("titan", "entity"):
        create_box(f"{name}_core", (0.14, 0.05, 0.56), (0.0, -0.20, 0.42), m_emblem, col, bevel=0.02, parent=body)
        create_box(f"{name}_pauldron_l", (0.34, 0.44, 0.20), (-0.48, 0.0, 0.72), m_accent, col, bevel=0.04, parent=body, rotation=(0.0, -0.22, 0.0))
        create_box(f"{name}_pauldron_r", (0.34, 0.44, 0.20), (0.48, 0.0, 0.72), m_accent, col, bevel=0.04, parent=body, rotation=(0.0, 0.22, 0.0))
        if acc == "entity":
            create_ring(f"{name}_halo", 0.78, 0.055, (0.0, 0.34, 1.15), m_emblem, col, parent=body)
            create_cylinder(f"{name}_staff", 0.038, 2.35, (0.72, -0.08, 0.55), m_accent, col, segs=12, parent=body)
            create_sphere(f"{name}_orb", 0.14, (0.72, -0.08, 1.78), m_emblem, col, segs=14, rings=10, parent=body)

    # Arms (shoulder pivot on body)
    arms, elbows = {}, {}
    for side, sx in (("L", -0.49), ("R", 0.49)):
        arm_p = create_empty(f"{name}_arm_{side}", (sx, 0.0, 0.68), col=col, parent=body)
        create_box(f"{name}_armbox_{side}", (0.25, 0.26, 0.33), (0.0, 0.0, -0.095), m_sleeve, col, bevel=0.04, parent=arm_p)
        elbow = create_empty(f"{name}_elbow_{side}", (0.0, 0.0, -0.25), col=col, parent=arm_p)
        # Zane's forearms are bare skin below a short black sleeve, like the reference
        create_box(f"{name}_forearm_{side}", (0.245, 0.255, 0.33), (0.0, 0.0, -0.155),
                   m_skin if base_def.get("cuff") else m_sleeve, col, bevel=0.04, parent=elbow)
        create_box(f"{name}_cuff_{side}", (0.265, 0.275, 0.085), (0.0, 0.0, -0.285), m_accent, col,
                   bevel=0.025, bevel_segs=2, parent=elbow)
        create_box(f"{name}_hand_{side}", (0.21, 0.21, 0.18), (0.0, 0.0, -0.38), m_skin, col, bevel=0.04, parent=elbow)
        elbows[side] = elbow
        arms[side] = arm_p

    # Legs (hip pivot on root at z=0.88, with true knee pivots!)
    legs = {}
    knees = {}
    for side, sx in (("L", -0.175), ("R", 0.175)):
        hip_p = create_empty(f"{name}_hip_{side}", (sx, 0.0, 0.88), col=col, parent=root)
        create_box(f"{name}_thigh_{side}", (0.27, 0.28, 0.38), (0.0, 0.0, 0.0), m_pants, col, bevel=0.03, pivot_offset=(0.0, 0.0, -0.19), parent=hip_p)
        knee_p = create_empty(f"{name}_knee_{side}", (0.0, 0.0, -0.37), col=col, parent=hip_p)
        create_box(f"{name}_shin_{side}", (0.26, 0.27, 0.38), (0.0, 0.0, 0.0), m_pants, col, bevel=0.03, pivot_offset=(0.0, 0.0, -0.18), parent=knee_p)
        create_box(f"{name}_shoe_{side}", (0.29, 0.41, 0.18), (0.0, -0.07, -0.42), m_shoe, col, bevel=0.04, parent=knee_p)
        create_box(f"{name}_sole_{side}", (0.30, 0.43, 0.055), (0.0, -0.07, -0.505), m_white, col,
                   bevel=0.02, bevel_segs=2, parent=knee_p)
        for _li in range(3):
            create_box(f"{name}_lace_{side}_{_li}", (0.16, 0.028, 0.020),
                       (0.0, -0.24 + _li * 0.055, -0.375), m_white, col,
                       bevel=0.006, bevel_segs=1, parent=knee_p)
        create_box(f"{name}_sole_{side}", (0.30, 0.42, 0.06), (0.0, -0.07, -0.48), m_trim, col, bevel=0.015, parent=knee_p)
        legs[side] = hip_p
        knees[side] = knee_p

    # Neck & Head pivot (on body)
    create_cylinder(f"{name}_neck", 0.14, 0.14, (0.0, 0.0, 0.82), m_skin, col, segs=12, parent=body)
    head_p = create_empty(f"{name}_head_pivot", (0.0, 0.0, 0.86), col=col, parent=body)
    create_box(f"{name}_head", (0.64, 0.58, 0.58), (0.0, 0.0, 0.32), m_skin, col,
               bevel=0.20 if classic else 0.14, bevel_segs=4 if classic else 3, parent=head_p)
    # ears: two small beveled slabs, the cheapest way to stop the head reading
    # as a crate from the side and three-quarter angles
    for _sd in (() if classic else ("L", "R")):
        _sx = -1.0 if _sd == "L" else 1.0
        create_box(f"{name}_ear_{_sd}", (0.07, 0.16, 0.20), (_sx * 0.325, 0.02, 0.30), m_skin, col,
                   bevel=0.03, bevel_segs=2, parent=head_p)

    # Hair & Signature Accessories
    hs = base_def["hair_style"]
    if hs == "spiky_goggles":
        create_box(f"{name}_hcap", (0.68, 0.61, 0.24), (0.0, 0.03, 0.54), m_hair, col, bevel=0.07, parent=head_p)
        create_box(f"{name}_hback", (0.66, 0.20, 0.42), (0.0, 0.22, 0.35), m_hair, col, bevel=0.06, parent=head_p)
        for i, (tx, tz, ry) in enumerate([(-0.18, 0.68, -0.35), (0.0, 0.72, 0.0), (0.18, 0.67, 0.35)]):
            create_box(f"{name}_spike_{i}", (0.20, 0.24, 0.22), (tx, -0.04, tz), m_hair, col, bevel=0.04, parent=head_p, rotation=(-0.28, ry, 0.0))
        m_gframe = make_mat(f"{name}_gframe", base_def["goggle_frame"], roughness=0.3)
        m_glens = make_mat(f"{name}_glens", base_def["goggle_lens"], roughness=0.12, emission=0.85)
        create_box(f"{name}_gstrap", (0.71, 0.64, 0.08), (0.0, 0.01, 0.50), m_gframe, col, bevel=0.02, parent=head_p)
        for gx in (-0.14, 0.14):
            create_cylinder(f"{name}_gring_{gx}", 0.105, 0.08, (gx, -0.30, 0.51), m_gframe, col, segs=16, parent=head_p, rotation=(math.pi / 2.0, 0.0, 0.0))
            create_cylinder(f"{name}_glens_{gx}", 0.080, 0.09, (gx, -0.31, 0.51), m_glens, col, segs=16, parent=head_p, rotation=(math.pi / 2.0, 0.0, 0.0))
    elif hs == "glitch_antlers":
        # Zane: dark base, rainbow glitch streaks swept forward, two branching antlers
        create_box(f"{name}_hcap", (0.68, 0.62, 0.22), (0.0, 0.03, 0.54), m_hair, col, bevel=0.07, parent=head_p)
        create_box(f"{name}_hback", (0.66, 0.20, 0.40), (0.0, 0.22, 0.36), m_hair, col, bevel=0.06, parent=head_p)
        for i, (tx, tz, ry, ci) in enumerate([(-0.22, 0.66, -0.45, 0), (-0.08, 0.71, -0.15, 1), (0.08, 0.72, 0.15, 2), (0.22, 0.67, 0.45, 3)]):
            m_st = make_mat(f"{name}_streak_{i}", base_def["streaks"][ci], roughness=0.3, emission=0.35)
            create_box(f"{name}_streak_{i}", (0.15, 0.30, 0.17), (tx, -0.08, tz), m_st, col, bevel=0.035, parent=head_p, rotation=(-0.35, ry, 0.0))
        m_ant = make_mat(f"{name}_antler", base_def["antler"], roughness=0.5)
        for sd in (-1.0, 1.0):
            create_box(f"{name}_ant_main_{sd}", (0.07, 0.07, 0.52), (sd * 0.28, 0.06, 0.92), m_ant, col, bevel=0.02, parent=head_p, rotation=(0.0, sd * 0.30, 0.0))
            create_box(f"{name}_ant_b1_{sd}", (0.06, 0.06, 0.28), (sd * 0.40, 0.06, 1.00), m_ant, col, bevel=0.02, parent=head_p, rotation=(0.0, sd * 0.85, 0.0))
            create_box(f"{name}_ant_b2_{sd}", (0.06, 0.06, 0.24), (sd * 0.33, 0.06, 1.12), m_ant, col, bevel=0.02, parent=head_p, rotation=(0.0, sd * 0.25, 0.0))
            create_box(f"{name}_ant_tip_{sd}", (0.05, 0.05, 0.20), (sd * 0.47, 0.06, 1.16), m_ant, col, bevel=0.015, parent=head_p, rotation=(0.0, sd * 0.55, 0.0))
    elif hs == "blond_shades":
        # Jake: swept-up blond quiff and dark sunglasses
        create_box(f"{name}_hcap", (0.68, 0.62, 0.22), (0.0, 0.03, 0.54), m_hair, col, bevel=0.07, parent=head_p)
        create_box(f"{name}_hback", (0.66, 0.20, 0.42), (0.0, 0.22, 0.35), m_hair, col, bevel=0.06, parent=head_p)
        create_box(f"{name}_quiff", (0.40, 0.34, 0.24), (0.06, -0.06, 0.70), m_hair, col, bevel=0.07, parent=head_p, rotation=(-0.25, 0.18, 0.12))
        create_box(f"{name}_quiff2", (0.22, 0.24, 0.20), (-0.16, -0.10, 0.66), m_hair, col, bevel=0.05, parent=head_p, rotation=(-0.30, -0.25, -0.1))
        create_box(f"{name}_fringe", (0.26, 0.10, 0.12), (-0.18, -0.29, 0.52), m_hair, col, bevel=0.03, parent=head_p, rotation=(0.0, 0.0, 0.25))
        m_sh = make_mat(f"{name}_shades", base_def["shades"], roughness=0.08)
        for gx in (-0.15, 0.15):
            create_box(f"{name}_lens_{gx}", (0.22, 0.05, 0.15), (gx, -0.312, 0.34), m_sh, col, bevel=0.035, parent=head_p)
        create_box(f"{name}_sh_bridge", (0.09, 0.05, 0.03), (0.0, -0.312, 0.37), m_sh, col, bevel=0.01, parent=head_p)
        create_box(f"{name}_sh_arm", (0.66, 0.06, 0.03), (0.0, -0.05, 0.37), m_sh, col, bevel=0.01, parent=head_p)
    elif hs == "long_clips":
        # Maya: long brown hair falling past the shoulders with a centre part and two pink clips
        m_clip = make_mat(f"{name}_clip", base_def["clip_color"], roughness=0.22, emission=0.25)
        create_box(f"{name}_hcap", (0.70, 0.64, 0.26), (0.0, 0.02, 0.54), m_hair, col, bevel=0.08, parent=head_p)
        create_box(f"{name}_hlong_l", (0.15, 0.40, 0.86), (-0.325, 0.05, 0.05), m_hair, col, bevel=0.05, parent=head_p)
        create_box(f"{name}_hlong_r", (0.15, 0.40, 0.86), (0.325, 0.05, 0.05), m_hair, col, bevel=0.05, parent=head_p)
        create_box(f"{name}_hback", (0.72, 0.22, 1.00), (0.0, 0.24, -0.02), m_hair, col, bevel=0.06, parent=head_p)
        create_box(f"{name}_part_l", (0.30, 0.12, 0.20), (-0.20, -0.27, 0.52), m_hair, col, bevel=0.04, parent=head_p, rotation=(0.0, 0.0, -0.25))
        create_box(f"{name}_part_r", (0.30, 0.12, 0.20), (0.20, -0.27, 0.52), m_hair, col, bevel=0.04, parent=head_p, rotation=(0.0, 0.0, 0.25))
        for sd in (-1.0, 1.0):
            create_box(f"{name}_clip_{sd}", (0.15, 0.05, 0.07), (sd * 0.20, -0.30, 0.50), m_clip, col, bevel=0.015, parent=head_p, rotation=(0.0, 0.0, sd * 0.45))
    elif hs == "bob_clip":
        m_clip = make_mat(f"{name}_clip", base_def["clip_color"], roughness=0.22, emission=0.25)
        create_box(f"{name}_hcap", (0.70, 0.64, 0.26), (0.0, 0.02, 0.54), m_hair, col, bevel=0.08, parent=head_p)
        create_box(f"{name}_hbob_l", (0.16, 0.42, 0.48), (-0.31, 0.06, 0.30), m_hair, col, bevel=0.06, parent=head_p)
        create_box(f"{name}_hbob_r", (0.16, 0.42, 0.48), (0.31, 0.06, 0.30), m_hair, col, bevel=0.06, parent=head_p)
        create_box(f"{name}_hback", (0.70, 0.22, 0.50), (0.0, 0.23, 0.31), m_hair, col, bevel=0.07, parent=head_p)
        create_box(f"{name}_bangs", (0.52, 0.14, 0.16), (-0.04, -0.25, 0.51), m_hair, col, bevel=0.04, parent=head_p)
        create_box(f"{name}_clip", (0.16, 0.06, 0.07), (0.20, -0.295, 0.49), m_clip, col, bevel=0.015, parent=head_p, rotation=(0.0, 0.18, 0.0))
    elif hs == "curly":
        create_box(f"{name}_hcap", (0.68, 0.60, 0.22), (0.0, 0.02, 0.53), m_hair, col, bevel=0.08, parent=head_p)
        for i, (cx, cy, cz) in enumerate([
            (-0.22, -0.10, 0.62), (0.0, -0.14, 0.65), (0.22, -0.10, 0.62),
            (-0.26, 0.10, 0.56), (0.26, 0.10, 0.56), (0.0, 0.14, 0.66),
        ]):
            create_sphere(f"{name}_curl_{i}", 0.14, (cx, cy, cz), m_hair, col, segs=12, rings=8, parent=head_p)
    elif hs == "neat_glasses":
        create_box(f"{name}_hcap", (0.67, 0.60, 0.20), (0.0, 0.03, 0.55), m_hair, col, bevel=0.07, parent=head_p)
        create_box(f"{name}_hside_l", (0.10, 0.34, 0.24), (-0.31, 0.08, 0.44), m_hair, col, bevel=0.03, parent=head_p)
        create_box(f"{name}_hside_r", (0.10, 0.34, 0.24), (0.31, 0.08, 0.44), m_hair, col, bevel=0.03, parent=head_p)
        for gx in (-0.14, 0.14):
            create_ring(f"{name}_gl_{gx}", 0.105, 0.016, (gx, -0.32, 0.32), m_black, col, major_segs=18, minor_segs=6, parent=head_p)
        create_box(f"{name}_bridge", (0.09, 0.02, 0.02), (0.0, -0.32, 0.32), m_black, col, bevel=0.004, parent=head_p)
    elif hs == "horn_crown":
        for side_s in (-1.0, 1.0):
            create_box(f"{name}_horn_{side_s}", (0.11, 0.14, 0.42), (side_s * 0.26, 0.0, 0.72), m_accent, col, bevel=0.02, parent=head_p, rotation=(0.15, side_s * 0.38, 0.0))
    elif hs == "halo_crown":
        for i, cx in enumerate((-0.19, 0.0, 0.19)):
            hh = 0.28 if i == 1 else 0.19
            create_box(f"{name}_crn_{i}", (0.11, 0.09, hh), (cx, -0.06, 0.68), m_emblem, col, bevel=0.02, parent=head_p)

    # ------------------------------------------------------------------
    # FULLY 3D FACE
    # Every feature is real geometry parented to the head pivot, so it
    # rotates with the head, catches the studio light, casts contact
    # shadows and reads as a solid object from any camera angle.
    #   eyes  : bold dark rim + white sclera + iris + pupil + glint
    #   brows : beveled 3D bars that tilt per expression
    #   nose  : beveled wedge so the face has a silhouette break
    #   mouth : a rigged cavity with lips, teeth and tongue that opens on
    #           the narration envelope instead of swapping flat pictures
    # ------------------------------------------------------------------
    eye_parts = []
    blink_bars = []
    brows = {}
    for side, ex in (("L", -0.145), ("R", 0.145)):
        if is_glow_char:
            ey = create_box(f"{name}_eye_{side}", (0.17, 0.05, 0.065), (ex, -0.295, 0.33), m_eye, col, bevel=0.015, parent=head_p)
            eye_parts.append(ey)
            bl = create_box(f"{name}_blink_{side}", (0.18, 0.05, 0.015), (ex, -0.30, 0.33), m_eye, col, bevel=0.004, parent=head_p)
            bl.hide_render = True
            bl.hide_viewport = True
            blink_bars.append(bl)
        elif classic:
            # Small dark oval with one glint, like the classic Roblox face.
            ex *= 0.88
            ey = create_sphere(f"{name}_eye_{side}", 0.052, (ex, -0.292, 0.335), m_black, col,
                               scale=(1.0, 0.34, 1.45), segs=16, rings=10, parent=head_p)
            gl = create_sphere(f"{name}_glint_{side}", 0.017, (ex + 0.015, -0.312, 0.362), m_white, col,
                               scale=(1.0, 0.30, 1.0), segs=10, rings=6, parent=head_p)
            eye_parts.extend([ey, gl])
            bl = create_box(f"{name}_blink_{side}", (0.11, 0.045, 0.022), (ex, -0.300, 0.335), m_black, col,
                            bevel=0.008, bevel_segs=2, parent=head_p)
            bl.hide_render = True
            bl.hide_viewport = True
            blink_bars.append(bl)
        else:
            # Dark rim sits a hair behind the sclera and reads as a bold
            # cartoon outline in 3D instead of a painted edge.
            # Anime-style eye: tall rim, wide iris that nearly fills the white,
            # two glints, plus a thick lash line along the top lid.
            rim = create_sphere(f"{name}_rim_{side}", 0.128, (ex, -0.288, 0.328), m_black, col,
                                scale=(1.0, 0.30, 1.24), segs=16, rings=10, parent=head_p)
            sc = create_sphere(f"{name}_sclera_{side}", 0.116, (ex, -0.298, 0.328), m_white, col,
                               scale=(1.0, 0.32, 1.20), segs=16, rings=10, parent=head_p)
            ir = create_sphere(f"{name}_iris_{side}", 0.094, (ex, -0.316, 0.320), m_eye, col,
                               scale=(1.0, 0.34, 1.14), segs=14, rings=9, parent=head_p)
            pu = create_sphere(f"{name}_pupil_{side}", 0.052, (ex, -0.330, 0.318), m_black, col,
                               scale=(1.0, 0.34, 1.08), segs=12, rings=8, parent=head_p)
            gl = create_sphere(f"{name}_glint_{side}", 0.028, (ex + 0.030, -0.342, 0.356), m_white, col,
                               scale=(1.0, 0.30, 1.0), segs=10, rings=6, parent=head_p)
            gl2 = create_sphere(f"{name}_glint2_{side}", 0.014, (ex - 0.030, -0.344, 0.300), m_white, col,
                                scale=(1.0, 0.30, 1.0), segs=10, rings=6, parent=head_p)
            lash = create_box(f"{name}_lash_{side}", (0.28, 0.055, 0.045), (ex, -0.300, 0.418), m_black, col,
                              bevel=0.012, bevel_segs=2, parent=head_p)
            eye_parts.extend([rim, sc, ir, pu, gl, gl2, lash])
            bl = create_box(f"{name}_blink_{side}", (0.20, 0.045, 0.030), (ex, -0.322, 0.318), m_brow, col,
                            bevel=0.014, bevel_segs=2, parent=head_p)
            bl.hide_render = True
            bl.hide_viewport = True
            blink_bars.append(bl)
            create_sphere(f"{name}_blush_{side}", 0.078, (ex * 1.46, -0.292, 0.222), m_blush, col,
                          scale=(1.28, 0.30, 0.78), segs=12, rings=7, parent=head_p)

        br = create_box(f"{name}_brow_{side}", (0.13, 0.045, 0.028) if classic else (0.17, 0.045, 0.040), (ex, -0.302, 0.44), m_brow, col,
                        bevel=0.012, bevel_segs=2, parent=head_p)
        brows[side] = br

    if not is_glow_char and not classic:
        # Two thin slabs sit just behind the head: only their rim escapes the
        # silhouette, which is exactly the fringe look in the reference.
        create_box(f"{name}_fringe_m", (0.74, 0.06, 0.80), (0.016, 0.075, 0.335), m_fringe_m, col,
                   bevel=0.02, bevel_segs=2, parent=head_p)
        create_box(f"{name}_fringe_c", (0.80, 0.05, 0.86), (-0.018, 0.105, 0.335), m_fringe_c, col,
                   bevel=0.02, bevel_segs=2, parent=head_p)

    # 3D nose: a small beveled wedge, the cheapest big win for depth.
    nose = None
    if not is_glow_char and not classic:
        nose = create_box(f"{name}_nose", (0.070, 0.060, 0.065), (0.0, -0.300, 0.275), m_skin, col,
                          bevel=0.022, bevel_segs=3, parent=head_p)

    # ---- rigged 3D mouth ------------------------------------------------
    # A real cavity with solid lips, teeth and tongue. Nothing here is a
    # painted plane: the lips physically part and the cavity opens, so the
    # mouth reads as a 3D form from any angle.
    mouths = {}
    mouth_rig = lips = mouth_cavity = teeth = tongue = None
    smile_corners = {}
    mouth_rest_z = 0.0
    if not is_glow_char:
        mouth_rest_z = 0.170
        mouth_rig = create_empty(f"{name}_mouth_rig", (0.0, -0.292, mouth_rest_z), col=col, parent=head_p)
        mouth_cavity = create_box(f"{name}_m_cavity", (0.235, 0.070, 0.100), (0.0, 0.028, 0.0), m_mouth,
                                  col, bevel=0.028, bevel_segs=3, parent=mouth_rig)
        teeth = create_box(f"{name}_m_teeth", (0.190, 0.055, 0.038), (0.0, 0.012, 0.030), m_white,
                           col, bevel=0.012, bevel_segs=2, parent=mouth_rig)
        tongue = create_sphere(f"{name}_m_tongue", 0.052, (0.0, 0.020, -0.026), m_tongue,
                               col, scale=(1.25, 0.42, 0.55), segs=12, rings=8, parent=mouth_rig)
        if classic:
            m_lip = m_mouth  # a dark outline instead of thick coloured lips
        lip_u = create_box(f"{name}_lip_u", (0.275, 0.060, 0.018 if classic else 0.030), (0.0, 0.002, 0.058), m_lip,
                           col, bevel=0.013, bevel_segs=3, parent=mouth_rig)
        lip_l = create_box(f"{name}_lip_l", (0.275, 0.060, 0.020 if classic else 0.034), (0.0, 0.002, -0.052), m_lip,
                           col, bevel=0.015, bevel_segs=3, parent=mouth_rig)
        lips = {"U": lip_u, "L": lip_l}
        for side_s, sx in (("L", -1.0), ("R", 1.0)):
            smile_corners[side_s] = create_box(
                f"{name}_mcorner_{side_s}", (0.050, 0.055, 0.050), (sx * 0.132, 0.002, 0.0),
                m_lip, col, bevel=0.016, bevel_segs=3, parent=mouth_rig,
            )

    if classic:
        _classic_proportions(name, col, body, head_p, arms, legs, elbows)

    return {
        "name": name,
        "char_id": char_id,
        "col": col,
        "root": root,
        "body": body,
        "head": head_p,
        "arms": arms,
        "elbows": elbows,
        "legs": legs,
        "knees": knees,
        "eye_parts": eye_parts,
        "blink_bars": blink_bars,
        "brows": brows,
        "mouths": mouths,
        "blink_seed": float(sum((i + 1) * ord(c) for i, c in enumerate(str(char_id))) % 997) / 97.0,
        "scale": s,
        "is_glow": is_glow_char,
        "nose": nose,
        "mouth_rig": mouth_rig,
        "lips": lips,
        "mouth_cavity": mouth_cavity,
        "teeth": teeth,
        "tongue": tongue,
        "smile_corners": smile_corners,
        "mouth_rest_z": mouth_rest_z,
    }


def _classic_proportions(name, col, body, head_p, arms, legs, elbows):
    """Reshape the rig to blocky Roblox proportions: smaller head, wide square
    torso, thick arms and legs, no visible neck."""
    head_p.scale = (0.82, 0.82, 0.82)
    head_p.location = (0.0, 0.0, 0.79)

    def widen(obj, fx, fy):
        obj.scale = (obj.scale[0] * fx, obj.scale[1] * fy, obj.scale[2])
        obj.location = (obj.location[0] * fx, obj.location[1] * fy, obj.location[2])

    keep = [head_p, *arms.values()]
    for obj in list(col.objects):
        if obj.parent == body and obj not in keep:
            widen(obj, 1.15, 1.08)
        elif obj.parent in elbows.values() or (obj.parent in arms.values() and obj not in elbows.values()):
            widen(obj, 1.36, 1.25)
    for side, sx in (("L", -1.0), ("R", 1.0)):
        arms[side].location = (sx * 0.57, 0.0, 0.68)
        legs[side].location = (sx * 0.196, 0.0, 0.88)
    for obj in list(col.objects):
        if obj.name.startswith((f"{name}_thigh_", f"{name}_shin_", f"{name}_shoe_",
                                f"{name}_sole_", f"{name}_lace_")):
            widen(obj, 1.38, 1.15)


def _h01(x: float) -> float:
    v = math.sin(x * 12.9898 + 78.233) * 43758.5453
    return v - math.floor(v)


def blink_at(t: float, seed: float) -> bool:
    """Organic blink schedule: irregular gaps, occasional double blinks."""
    acc = 0.0
    for k in range(64):
        span = 2.6 + 2.4 * _h01(seed + k * 1.7)
        start = acc + 0.45 * span * _h01(seed + k * 3.3)
        if start <= t < start + 0.13:
            return True
        if _h01(seed + k * 5.5) > 0.74 and start + 0.30 <= t < start + 0.41:
            return True
        acc += span
        if acc > t:
            break
    return False


GESTURES = frozenset({"shock", "wave", "point", "reach", "cheer", "talk"})
GESTURE_SECONDS = 0.3


def separate(points: list, radii: list, limit: float) -> list:
    """Nudge characters apart so no two ever stand inside each other (mostly sideways, so both stay visible)."""
    pts = [list(p) for p in points]
    for _ in range(12):
        moved = False
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                need = radii[i] + radii[j]
                dx, dy = pts[j][0] - pts[i][0], (pts[j][1] - pts[i][1]) * 1.4
                gap = math.hypot(dx, dy)
                if gap >= need - 0.01:
                    continue
                side = 1.0 if dx > 0 else -1.0 if dx < 0 else (1.0 if pts[i][0] <= 0 else -1.0)
                ux, uy = (dx / gap, dy / gap) if abs(dx) > 0.35 else (side, 0.0)
                push = (need - gap) / 2.0
                for k, sign in ((i, -1.0), (j, 1.0)):
                    x = pts[k][0] + sign * ux * push
                    pts[k][0] = clamp(x, -max(limit, abs(points[k][0])), max(limit, abs(points[k][0])))
                    pts[k][1] += sign * uy * push / 1.4
                moved = True
        if not moved:
            break
    return [tuple(p) for p in pts]


def heading_deg(src, dst) -> float:
    """rot_z that turns a character (front = -Y) from src toward dst."""
    return math.degrees(math.atan2(dst[0] - src[0], -(dst[1] - src[1])))


def fit_under_ceiling(rig, room_col, floating: bool) -> float:
    """Shrink factor (<= 1) that keeps a posed character below the room's ceiling."""
    bpy.context.view_layer.update()
    root = rig["root"]
    base_z = root.matrix_world.translation.z
    x, y = root.matrix_world.translation.x, root.matrix_world.translation.y
    top = max((o.matrix_world @ Vector(c)).z
              for o in rig["col"].objects if o.type == "MESH" for c in o.bound_box)
    factor = 1.0
    for ceil in room_col.objects:
        if not ceil.name.endswith("_ceil"):
            continue
        loc, dim = ceil.matrix_world.translation, ceil.dimensions
        if abs(x - loc.x) > dim.x / 2 or abs(y - loc.y) > dim.y / 2:
            continue  # standing outside the room, e.g. a giant beyond the window
        limit = loc.z - dim.z / 2 - 0.1 - (0.25 if floating else 0.0)
        if top > limit > base_z:
            factor = min(factor, (limit - base_z) / (top - base_z))
    return factor


def smooth_joints(rig, memory: dict, blend: float):
    """Ease joints toward this frame's pose so changes don't pop."""
    parts = [rig["head"], rig["body"], *rig["arms"].values(), *rig["elbows"].values()]
    for part in parts:
        target = tuple(part.rotation_euler)
        last = memory.get(part.name)
        if last is not None:
            target = tuple(a + (b - a) * blend for a, b in zip(last, target))
            part.rotation_euler = target
        memory[part.name] = target


def animate_set(col, clock: float):
    """Background life: traffic on the right lane and slowly drifting clouds."""
    for obj in col.objects:
        if obj.name == "st_car_1":
            obj.location.y = 4.0 + (13.5 - 4.0 - 5.0 * clock) % 34.0
        elif obj.name.startswith("st_cloud_"):
            base = obj.get("base_x")
            if base is None:
                base = obj["base_x"] = obj.location.x
            obj.location.x = base + 0.35 * clock


def pose_character(rig, slot_pos, rot_z_deg, action, eyes, mouth_state, t, energy, blink,
                   mouth_open: float = 0.0, mouth_wide: float = 0.5,
                   shot_t: float = 10.0, variant: int = 0):
    root = rig["root"]
    body = rig["body"]
    head = rig["head"]
    armL, armR = rig["arms"]["L"], rig["arms"]["R"]
    hipL, hipR = rig["legs"]["L"], rig["legs"]["R"]
    kneeL, kneeR = rig["knees"]["L"], rig["knees"]["R"]

    px, py, pz = slot_pos
    root.rotation_euler = (0.0, 0.0, math.radians(safe_float(rot_z_deg, 0.0)))
    energy = safe_float(energy, 0.0, 0.0, 2.0)
    t = safe_float(t, 0.0)

    # Defaults (standing, relaxed)
    phase = rig.get("blink_seed", 0.0)  # so characters don't breathe in sync
    body_z = 0.92 + math.sin(t * 2.1 + phase) * 0.014
    weight = math.sin(t * 0.85 + rig.get("blink_seed", 0.0))
    body_rx, body_ry = 0.0, 0.0
    head_rx, head_ry, head_rz = math.sin(t * 1.4 + phase) * 0.03, 0.0, math.sin(t * 0.9 + phase) * 0.05
    armL_e = (0.08 + math.sin(t * 2.0) * 0.04, 0.0, -0.08)
    armR_e = (0.08 - math.sin(t * 2.0) * 0.04, 0.0, 0.08)
    hipL_e, hipR_e = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    kneeL_e, kneeR_e = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    root_dz = 0.0

    act = str(action or "idle").lower().strip()
    rest = (armL_e, armR_e, body_rx, head_rx)
    elL, elR, elR_side = -0.12, -0.12, 0.0  # elbow bend (negative = forearm forward/up)
    if act == "sit":
        root_dz = -0.34
        hipL_e = (-1.45, 0.0, 0.0)
        hipR_e = (-1.45, 0.0, 0.0)
        kneeL_e = (1.42, 0.0, 0.0)
        kneeR_e = (1.42, 0.0, 0.0)
        armL_e = (-0.35, 0.0, -0.08)
        armR_e = (-0.35, 0.0, 0.08)
        elL = elR = -0.8
    elif act == "talk":
        # Head and hands follow the syllable envelope instead of a fixed sine.
        mo = clamp(safe_float(mouth_open, 0.0), 0.0, 1.0)
        body_z += energy * 0.025 + mo * 0.012
        head_rx = -0.05 * energy - 0.09 * mo + math.sin(t * 5.0) * 0.02
        head_rz = math.sin(t * 2.6) * 0.08 + 0.05 * math.sin(t * 7.3) * mo
        armR_e = (-0.55 - 0.35 * math.sin(t * 6.5) * (0.4 + energy) - 0.30 * mo, 0.0, 0.20)
        armL_e = (-0.25 + 0.18 * math.cos(t * 5.2) + 0.12 * mo, 0.0, -0.14)
        armR_e = (armR_e[0] * 0.5, 0.0, 0.20)
        elR = -0.85 - 0.35 * math.sin(t * 3.4 + phase)
        elL = -0.40 - 0.20 * math.sin(t * 2.3 + phase)
        beat = math.sin(t * 5.4 + phase)
        style = variant % 4
        if style == 1:  # both hands open, explaining
            armL_e = (-0.55 - 0.12 * beat, 0.0, -0.38 - 0.1 * mo)
            armR_e = (-0.55 + 0.12 * beat, 0.0, 0.38 + 0.1 * mo)
            elL, elR = -1.05 - 0.25 * beat, -1.05 + 0.25 * beat
        elif style == 2:  # leaning in, hand to chest
            armR_e, elR = (-0.35, 0.0, -0.12), -1.9 - 0.15 * beat
            body_rx = -0.1 - 0.04 * mo
        elif style == 3:  # punching the words out with one finger
            armR_e, elR = (-1.0 - 0.25 * max(0.0, beat), 0.0, 0.18), -0.75 + 0.45 * max(0.0, beat)
            armL_e, elL = (0.08, 0.0, -0.12), -0.2
        head_rx -= 0.11 * max(0.0, math.sin(t * 3.1 + phase)) ** 3  # nod on the stress
        head_ry = 0.06 * math.sin(t * 1.9 + phase)
    elif act == "shock":
        body_rx = 0.16
        head_rx = -0.18
        armL_e = (-1.15, 0.0, -0.45)
        armR_e = (-1.15, 0.0, 0.45)
        elL = elR = -1.1
        root_dz = math.sin(min(shot_t * 9.0, math.pi)) * 0.12 if shot_t < 0.35 else 0.0
    elif act == "wave":
        armR_e = (-2.15, 0.0, 0.45)
        elR, elR_side = -0.55, math.sin(t * 7.0) * 0.55
        armL_e = (0.05, 0.0, -0.10)
        head_ry = 0.08
    elif act == "point":
        armR_e = (-1.52, 0.0, 0.08)
        armL_e = (0.12, 0.0, -0.14)
        body_rx = -0.08
    elif act == "reach":
        armR_e = (-1.62, 0.0, 0.02)
        armL_e = (-1.20, 0.0, -0.12)
        body_rx = -0.15
        elL = -0.35
    elif act == "cheer":
        hop = abs(math.sin(t * 6.5)) * 0.16
        root_dz = hop
        armL_e = (-2.70, 0.0, -0.25)
        armR_e = (-2.70, 0.0, 0.25)
        elL = elR = -0.25 - 0.5 * abs(math.cos(t * 6.5))
        head_rx = -0.12
    elif act == "walk":
        sw = math.sin(t * 7.2) * 0.55
        hipL_e = (sw, 0.0, 0.0)
        hipR_e = (-sw, 0.0, 0.0)
        kneeL_e = (max(0.0, -sw) * 0.65, 0.0, 0.0)
        kneeR_e = (max(0.0, sw) * 0.65, 0.0, 0.0)
        armL_e = (-sw * 0.85, 0.0, -0.08)
        armR_e = (sw * 0.85, 0.0, 0.08)
        elL = -0.25 - max(0.0, sw) * 0.9
        elR = -0.25 - max(0.0, -sw) * 0.9
        body_rx = -0.06
        body_z += abs(math.sin(t * 7.2)) * 0.05
    elif act == "loom":
        body_rx = -0.12 + math.sin(t * 1.1) * 0.03
        head_rx = 0.16
        armL_e = (-0.55, 0.0, -0.28)
        armR_e = (-0.55, 0.0, 0.28)
        body_z += math.sin(t * 1.1) * 0.05
    elif act == "float":
        root_dz = 0.45 + math.sin(t * 1.8) * 0.22
        armL_e = (-0.42, 0.0, -0.62)
        armR_e = (-0.42, 0.0, 0.62)
        hipL_e = (0.18, 0.0, 0.0)
        hipR_e = (-0.12, 0.0, 0.0)

    elif act in ("shove", "punch", "windup"):
        lean = {"shove": -1.55, "punch": -1.55, "windup": 0.55}[act]
        armR_e, elR = (lean, 0.0, 0.0), (-0.05 if act != "windup" else -1.5)
        armL_e, elL = ((lean, 0.0, 0.0), elR) if act == "shove" else ((-0.5, 0.0, -0.1), -1.3)
        body_rx = 0.20 if act != "windup" else -0.12
        hipL_e, hipR_e, kneeR_e = (-0.45, 0.0, 0.0), (0.45, 0.0, 0.0), (0.25, 0.0, 0.0)
    elif act == "kick":
        hipR_e, hipL_e, body_rx = (-1.35, 0.0, 0.0), (0.1, 0.0, 0.0), -0.28
        armL_e, armR_e = (-0.7, 0.0, -0.6), (0.3, 0.0, 0.6)
    elif act == "floor":  # sitting where they landed, propped on both arms
        root_dz, body_rx, head_rx = -0.72, -0.28, 0.12
        hipL_e, hipR_e = (-1.45, 0.0, -0.16), (-1.30, 0.0, 0.16)
        kneeL_e, kneeR_e = (0.25, 0.0, 0.0), (0.75, 0.0, 0.0)
        armL_e, armR_e = (0.75, 0.0, -0.35), (0.75, 0.0, 0.35)
        elL = elR = -0.05
    elif act == "flail":
        armL_e, armR_e = (-2.3, 0.0, -0.8), (-2.0, 0.0, 0.8)
        hipL_e, hipR_e, head_rx = (-0.7, 0.0, 0.0), (-0.25, 0.0, 0.0), -0.2
    elif act == "stagger":
        armL_e, armR_e, body_rx = (-0.6, 0.0, -0.7), (-0.3, 0.0, 0.7), -0.18
        hipL_e, hipR_e = (-0.35, 0.0, 0.0), (0.3, 0.0, 0.0)
    elif act in ("run", "climb"):
        sw = math.sin(t * (11.0 if act == "run" else 8.0))
        hipL_e, hipR_e = (sw * 0.95, 0.0, 0.0), (-sw * 0.95, 0.0, 0.0)
        kneeL_e, kneeR_e = (0.3 + max(0.0, sw) * 1.1, 0.0, 0.0), (0.3 + max(0.0, -sw) * 1.1, 0.0, 0.0)
        armL_e, armR_e, elL, elR = (-sw * 1.1, 0.0, -0.08), (sw * 1.1, 0.0, 0.08), -1.45, -1.45
        body_rx = 0.22
        if act == "climb":
            armL_e, armR_e, elL, elR = (-2.3 - 0.5 * sw, 0.0, 0.0), (-2.3 + 0.5 * sw, 0.0, 0.0), -0.4, -0.4
            hipL_e, hipR_e, body_rx = (-0.6 + 0.5 * sw, 0.0, 0.0), (-0.6 - 0.5 * sw, 0.0, 0.0), 0.0
        else:
            body_z += abs(math.cos(t * 11.0)) * 0.09
    elif act in ("crouch", "kneel"):
        root_dz = -0.42
        hipL_e, kneeL_e = (-1.45, 0.0, 0.0), (1.5, 0.0, 0.0)
        hipR_e, kneeR_e = (0.0, 0.0, 0.0), (1.5, 0.0, 0.0)
        body_rx, head_rx = (0.12, -0.1) if act == "crouch" else (0.28, 0.35)
        armL_e, armR_e, elL, elR = (-0.5, 0.0, 0.0), (-0.5, 0.0, 0.0), -0.9, -0.9
    elif act == "peek":
        body_ry, armR_e, elR = 0.3, (-1.1, 0.0, 0.1), -0.9
        head_rz = 0.15 * math.sin(t * 2.5)
    elif act == "hug":
        armL_e, armR_e, elL, elR, body_rx = (-1.35, 0.0, 0.35), (-1.35, 0.0, -0.35), -0.5, -0.5, 0.1
    elif act == "laugh":
        ha = abs(math.sin(t * 10.0))
        body_rx, head_rx, body_z = -0.14 + 0.10 * ha, -0.28 + 0.12 * ha, body_z + 0.035 * ha
        armL_e, armR_e, elL, elR = (-0.45, 0.0, 0.1), (-0.45, 0.0, -0.1), -1.75, -1.75
    elif act == "cry":
        body_rx, head_rx = 0.16, 0.34 + 0.05 * math.sin(t * 9.0)
        armL_e, armR_e, elL, elR = (-1.35, 0.0, 0.25), (-1.35, 0.0, -0.25), -1.75, -1.75
    elif act == "dance":
        sw = math.sin(t * 6.5)
        root_dz, body_ry, head_rz = abs(sw) * 0.1, 0.16 * sw, 0.15 * sw
        armL_e, armR_e, elL, elR = (-1.6 - 0.9 * sw, 0.0, -0.5), (-1.6 + 0.9 * sw, 0.0, 0.5), -0.7, -0.7
        hipL_e, hipR_e = (-0.5 * max(0.0, sw), 0.0, 0.0), (-0.5 * max(0.0, -sw), 0.0, 0.0)
    elif act == "dig":
        sw = math.sin(t * 5.0)
        body_rx, head_rx = 0.38 + 0.18 * sw, 0.1
        armL_e, armR_e, elL, elR = (-1.0 + 0.45 * sw, 0.0, 0.2), (-0.8 + 0.45 * sw, 0.0, -0.1), -0.5, -0.5
    elif act == "lie":
        root_dz, head_rx = 0.25, 0.1 + 0.03 * math.sin(t * 1.6)
    elif act == "summon":
        up = math.sin(t * 4.0) * 0.08
        armL_e, armR_e, elL, elR = (-2.55 + up, 0.0, -0.5), (-2.55 - up, 0.0, 0.5), -0.2, -0.2
        body_rx, head_rx = -0.10, -0.25
    elif act == "pickup":
        armR_e, elR, body_rx = (-1.25, 0.0, 0.35), -0.1, 0.3
    elif act == "hold":
        armR_e, elR = (-1.05, 0.0, 0.18), -0.75
    elif act == "readit":
        armL_e, armR_e, elL, elR, head_rx = (-0.8, 0.0, 0.2), (-0.8, 0.0, 0.0), -1.0, -1.0, 0.2
    elif act == "drinkit":
        armR_e, elR, head_rx = (-1.35, 0.0, -0.25), -1.45, -0.12

    if act == "idle":  # listeners shift about and nod along instead of freezing
        head_rx -= 0.13 * max(0.0, math.sin(t * 2.2 + phase * 1.7)) ** 6
        sway = math.sin(t * 1.15 + phase)
        armL_e = (armL_e[0] + 0.07 * sway, armL_e[1], armL_e[2])
        armR_e = (armR_e[0] - 0.07 * sway, armR_e[1], armR_e[2])
        elL, elR = -0.16 - 0.1 * max(0.0, sway), -0.16 - 0.1 * max(0.0, -sway)

    # Gestures swing up from rest (slight overshoot) instead of snapping.
    if act in GESTURES and shot_t < GESTURE_SECONDS:
        k = ease_out_back(shot_t / GESTURE_SECONDS)
        mix = lambda a, b: a + (b - a) * k
        armL_e = tuple(mix(a, b) for a, b in zip(rest[0], armL_e))
        armR_e = tuple(mix(a, b) for a, b in zip(rest[1], armR_e))
        body_rx = mix(rest[2], body_rx)
        head_rx = mix(rest[3], head_rx)
        elL, elR = mix(-0.12, elL), mix(-0.12, elR)

    # Slow weight shift on the hips with a counter-lean in the shoulders.
    hipL_e = (hipL_e[0], hipL_e[1], hipL_e[2] + weight * 0.03)
    hipR_e = (hipR_e[0], hipR_e[1], hipR_e[2] - weight * 0.03)
    body_ry += weight * 0.022
    head_rz += -weight * 0.03

    root.location = (px, py, pz + root_dz * rig["scale"])
    body.location = (0.0, 0.0, body_z)
    body.rotation_euler = (body_rx, body_ry, 0.0)
    head.rotation_euler = (head_rx, head_ry, head_rz)
    armL.rotation_euler = armL_e
    armR.rotation_euler = armR_e
    rig["elbows"]["L"].rotation_euler = (elL, 0.0, 0.0)
    rig["elbows"]["R"].rotation_euler = (elR, elR_side, 0.0)
    hipL.rotation_euler = hipL_e
    hipR.rotation_euler = hipR_e
    kneeL.rotation_euler = kneeL_e
    kneeR.rotation_euler = kneeR_e

    for ep in rig["eye_parts"]:
        ep.hide_render = blink
        ep.hide_viewport = blink
    for bp in rig["blink_bars"]:
        bp.hide_render = not blink
        bp.hide_viewport = not blink

    ey = str(eyes or "open").lower().strip()
    bL, bR = rig["brows"]["L"], rig["brows"]["R"]
    if ey == "worried":
        bL.location.z, bR.location.z = 0.46, 0.46
        bL.rotation_euler = (0.0, -0.32, 0.0)
        bR.rotation_euler = (0.0, 0.32, 0.0)
    elif ey == "angry":
        bL.location.z, bR.location.z = 0.42, 0.42
        bL.rotation_euler = (0.0, 0.36, 0.0)
        bR.rotation_euler = (0.0, -0.36, 0.0)
    elif ey == "shock":
        bL.location.z, bR.location.z = 0.50, 0.50
        bL.rotation_euler = (0.0, 0.0, 0.0)
    elif ey == "happy":
        bL.location.z, bR.location.z = 0.47, 0.47
        bL.rotation_euler = (0.0, -0.10, 0.0)
    elif ey == "smug":
        bL.location.z, bR.location.z = 0.42, 0.48
        bL.rotation_euler = (0.0, 0.14, 0.0)
    elif ey in ("sad", "upset"):
        bL.location.z, bR.location.z = 0.465, 0.465
        bL.rotation_euler = (0.0, -0.42, 0.0)
        bR.rotation_euler = (0.0, 0.42, 0.0)
    elif ey == "confused":
        bL.location.z, bR.location.z = 0.485, 0.425
        bL.rotation_euler = (0.0, -0.30, 0.0)
        bR.rotation_euler = (0.0, -0.12, 0.0)
    elif ey in ("scared", "fear"):
        bL.location.z, bR.location.z = 0.505, 0.505
        bL.rotation_euler = (0.0, -0.46, 0.0)
        bR.rotation_euler = (0.0, 0.46, 0.0)
    elif ey in ("suspicious", "skeptical"):
        bL.location.z, bR.location.z = 0.415, 0.465
        bL.rotation_euler = (0.0, 0.34, 0.0)
        bR.rotation_euler = (0.0, -0.06, 0.0)
    elif ey in ("excited", "thrilled"):
        bL.location.z, bR.location.z = 0.495, 0.495
        bL.rotation_euler = (0.0, -0.14, 0.0)
        bR.rotation_euler = (0.0, 0.14, 0.0)
    else:
        bL.location.z, bR.location.z = 0.44, 0.44
        bL.rotation_euler = (0.0, 0.0, 0.0)

    # Body language that goes with the face: a sad head drops, a confused one
    # cocks sideways, a scared one pulls back. Added on top of the action pose.
    try:
        _hx, _hy, _hz = head.rotation_euler
        if ey in ("sad", "upset"):
            head.rotation_euler = (_hx + 0.11, _hy, _hz + 0.05)
        elif ey == "confused":
            head.rotation_euler = (_hx - 0.03, _hy, _hz + 0.17)
        elif ey in ("scared", "fear"):
            head.rotation_euler = (_hx - 0.06, _hy, _hz - 0.06)
        elif ey in ("suspicious", "skeptical"):
            head.rotation_euler = (_hx + 0.05, _hy + 0.11, _hz - 0.09)
        elif ey in ("excited", "thrilled"):
            head.rotation_euler = (_hx - 0.07, _hy, _hz)
    except Exception:
        pass

    # ---- 3D mouth: lips part, cavity opens, teeth and tongue appear ----
    mr = rig.get("mouth_rig")
    if mr is not None:
        openness = clamp(safe_float(mouth_open, 0.0), 0.0, 1.0)
        wideness = clamp(safe_float(mouth_wide, 0.5), 0.0, 1.0)
        ms = str(mouth_state or "").lower().strip()
        shock = ms == "shock"
        smiling = ms == "smile" or ey in ("happy", "excited", "thrilled")

        if shock:
            openness = max(openness, 0.55)
        # Mouth width follows the vowel (wide on 'ee', round on 'oh'/'oo').
        width = 0.86 + 0.46 * wideness
        if smiling and openness < 0.25:
            width = max(width, 1.10)
        mr.scale = (width, 1.0, 1.0)

        lips = rig.get("lips") or {}
        lip_u, lip_l = lips.get("U"), lips.get("L")
        cav = rig.get("mouth_cavity")
        teeth = rig.get("teeth")
        tongue = rig.get("tongue")
        corners = rig.get("smile_corners") or {}

        # Jaw drop is continuous, so the mouth tracks the syllable envelope
        # instead of snapping between a handful of pictures.
        # A jaw drop of ~7% of the head height keeps the chin on the face at
        # full shout while still reading as a wide open mouth.
        gap = 0.004 + 0.070 * openness
        if lip_l is not None:
            lip_l.location.z = -0.012 - gap
        if lip_u is not None:
            lip_u.location.z = 0.014 + (0.010 if smiling else 0.0)
        if cav is not None:
            cav.scale = (1.0, 1.0, 0.30 + 1.45 * openness)
            cav.location.z = -0.012 - gap * 0.45
        if teeth is not None:
            t_on = openness > 0.10 or smiling
            teeth.hide_render = not t_on
            teeth.hide_viewport = not t_on
            teeth.location.z = 0.030 - gap * 0.15
        if tongue is not None:
            g_on = openness > 0.22
            tongue.hide_render = not g_on
            tongue.hide_viewport = not g_on
            tongue.location.z = -0.026 - gap * 0.55

        # Smile pulls the corners up and rounds the lip ends.
        for side_s, cobj in corners.items():
            up = 0.052 if smiling else 0.012
            cobj.location.z = (0.010 + up) if not smiling else (0.020 + up)
            cobj.location.z -= gap * 0.35
            cobj.scale = (1.0, 1.0, 1.0 if not smiling else 1.15)
            cobj.hide_render = False
            cobj.hide_viewport = False

        # Shock stretches the whole mouth taller and rounder.
        if shock:
            mr.scale = (0.80, 1.0, 1.0 + 0.35 * openness)


# ---------------------------------------------------------------------------
# 8 REUSABLE 3D ROOMS / SETS
# ---------------------------------------------------------------------------

def _add_skyline(col, prefix: str, y_min: float, y_max: float, x_span: float, count: int, seed: int = 7):
    m_bldg_a = make_mat(f"{prefix}_bldg_a", "#1C2942", roughness=0.55)
    m_bldg_b = make_mat(f"{prefix}_bldg_b", "#243554", roughness=0.55)
    m_win = make_mat(f"{prefix}_bwin", "#FFE27A", roughness=0.2, emission=3.8)
    m_win_c = make_mat(f"{prefix}_bwinc", "#5CE8FF", roughness=0.2, emission=3.4)
    for i in range(count):
        ang = ((i * 37 + seed * 13) % 100) / 100.0
        bx = -x_span + (2.0 * x_span) * (i / max(1, count - 1)) + (ang - 0.5) * 1.4
        by = y_min + (((i * 53 + seed) % 100) / 100.0) * (y_max - y_min)
        bw = 2.6 + ((i * 19) % 10) * 0.25
        bd = 2.6 + ((i * 23) % 8) * 0.25
        bh = 10.0 + ((i * 41 + seed * 7) % 18) * 1.15
        mat = m_bldg_a if i % 2 == 0 else m_bldg_b
        create_box(f"{prefix}_tw_{i}", (bw, bd, bh), (bx, by, bh * 0.5 - 2.0), mat, col, bevel=0.05)
        wmat = m_win if (i % 3 != 0) else m_win_c
        for wz in range(2, int(bh) - 2, 2):
            for wx_i in (-0.65, 0.0, 0.65):
                if (i + wz + int(wx_i * 10)) % 3 == 0:
                    continue
                create_box(
                    f"{prefix}_w_{i}_{wz}_{wx_i}",
                    (0.45, 0.12, 0.72),
                    (bx + wx_i * (bw * 0.36), by - bd * 0.5 - 0.03, wz - 1.5),
                    wmat, col, bevel=0.01,
                )


def _prop_bbox(objects):
    """World-space (min, max) corners of every mesh in the group."""
    lo = [math.inf, math.inf, math.inf]
    hi = [-math.inf, -math.inf, -math.inf]
    found = False
    for obj in objects:
        if getattr(obj, "type", "") != "MESH":
            continue
        try:
            matrix = obj.matrix_world
            for corner in obj.bound_box:
                v = matrix @ Vector((corner[0], corner[1], corner[2]))
                found = True
                for axis in range(3):
                    lo[axis] = min(lo[axis], v[axis])
                    hi[axis] = max(hi[axis], v[axis])
        except Exception:
            continue
    if not found:
        return None, None
    return tuple(lo), tuple(hi)


def _prop_material_colors(objects) -> int:
    """Make imported materials read correctly in Workbench too.

    Workbench shades by TEXTURE or MATERIAL; imported glTF materials keep their
    colour in the Principled node, so copy it to the viewport colour as well.
    """
    touched = 0
    for obj in objects:
        for slot in getattr(obj, "material_slots", []):
            mat = slot.material
            if mat is None or mat.name in _PROP_CACHE.get("_tinted", set()):
                continue
            color = None
            try:
                if mat.use_nodes:
                    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
                    if bsdf is not None:
                        value = bsdf.inputs["Base Color"].default_value
                        color = (float(value[0]), float(value[1]), float(value[2]), 1.0)
            except Exception:
                color = None
            if color is None:
                continue
            try:
                mat.diffuse_color = color
                touched += 1
            except Exception:
                pass
            _PROP_CACHE.setdefault("_tinted", set()).add(mat.name)
    return touched


_GLTF_DIAGNOSED = {"done": False}


def _import_glb(path: str) -> None:
    """Import a .glb, working around add-on registration differences.

    Blender 4.x/5.x ship the glTF importer as a bundled extension; in some
    packages the operator is registered while its modules are not importable
    until the add-on is enabled by name.
    """
    try:
        bpy.ops.import_scene.gltf(filepath=path)
        return
    except Exception:
        for module in ("io_scene_gltf2", "bl_ext.blender_org.io_scene_gltf2"):
            try:
                bpy.ops.preferences.addon_enable(module=module)
            except Exception:
                continue
            try:
                bpy.ops.import_scene.gltf(filepath=path)
                return
            except Exception:
                continue
        raise


def _gltf_import_diagnostic(path: str) -> None:
    """Print why the glTF importer failed, once per run, for the CI log."""
    if _GLTF_DIAGNOSED["done"]:
        return
    _GLTF_DIAGNOSED["done"] = True
    import traceback
    log(f"props: glTF import diagnostic for {os.path.basename(path)}")
    log(f"props: blender {bpy.app.version_string}")
    log(traceback.format_exc().replace("\n", " | ")[:1800])
    for module in ("io_scene_gltf2", "io_scene_gltf2.blender", "io_scene_gltf2.blender.imp"):
        try:
            __import__(module)
            log(f"props: import {module}: ok")
        except Exception as exc:
            log(f"props: import {module}: {type(exc).__name__}: {exc}")
    try:
        enabled = [a.module for a in bpy.context.preferences.addons]
        log(f"props: addons enabled: {', '.join(sorted(enabled)) or 'none'}")
    except Exception as exc:
        log(f"props: addon list unavailable: {exc}")


def import_background_props(room_key: str, col, seed: str = "", limit=None, fast: bool = False) -> int:
    """Dress one set with the downloaded low-poly props.

    Every failure is local: a prop that will not import is skipped and the room
    renders exactly as it did before. Returns how many props were placed.
    """
    if _backgrounds is None or fast:
        return 0
    # Measure the set before dressing it: the planner needs the real footprint so
    # a prop cannot land behind a back wall or off the edge of frame.
    room_min = room_max = None
    try:
        room_min, room_max = _prop_bbox(list(getattr(col, "all_objects", [])))
        if room_min and room_max:
            room_min = (room_min[0], room_min[1])
            room_max = (room_max[0], room_max[1])
    except Exception:
        room_min = room_max = None
    try:
        manifest = _backgrounds.load_manifest()
        placements = _backgrounds.plan(
            room_key, manifest, limit=limit, seed=seed or room_key,
            room_min=room_min, room_max=room_max,
        )
    except Exception as exc:
        log(f"props: planning failed for {room_key}: {exc}")
        return 0
    if not placements:
        return 0

    placed = 0
    for index, item in enumerate(placements):
        path = str(item.get("path") or "")
        if not path or not os.path.exists(path):
            continue
        before = set(bpy.data.objects)
        try:
            _import_glb(path)
        except Exception as exc:
            log(f"props: {item.get('title')} failed to import: {exc}")
            _gltf_import_diagnostic(path)
            continue
        imported = [obj for obj in bpy.data.objects if obj not in before]
        roots = [obj for obj in imported if obj.parent is None]
        if not imported or not roots:
            continue

        holder = bpy.data.objects.new(f"prop_{room_key}_{index}", None)
        holder.empty_display_size = 0.4
        col.objects.link(holder)
        for root in roots:
            try:
                root.parent = holder
                root.matrix_parent_inverse = Matrix.Identity(4)
            except Exception:
                pass

        try:
            bpy.context.view_layer.update()
        except Exception:
            pass

        lo, hi = _prop_bbox(imported)
        height = (hi[2] - lo[2]) if (lo and hi) else 0.0
        target = float(item.get("target_height") or 1.8)
        scale = (target / height) if height > 1e-4 else 1.0
        scale = max(0.02, min(40.0, scale))

        holder.scale = (scale, scale, scale)
        holder.rotation_euler = (0.0, 0.0, math.radians(float(item.get("yaw") or 0.0)))
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass

        lo, hi = _prop_bbox(imported)
        if not lo or not hi:
            bpy.data.objects.remove(holder, do_unlink=True)
            continue
        tx, ty, _tz = item.get("location") or (0.0, 10.0, 0.0)
        center_x = (lo[0] + hi[0]) * 0.5
        center_y = (lo[1] + hi[1]) * 0.5
        holder.location = (tx - center_x, ty - center_y, -lo[2])
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass

        for obj in imported:
            for owner in list(getattr(obj, "users_collection", [])):
                try:
                    owner.objects.unlink(obj)
                except Exception:
                    pass
            try:
                col.objects.link(obj)
            except Exception:
                pass
        _prop_material_colors(imported)
        placed += 1

    if placed:
        log(f"props: {placed} background props placed in {room_key}")
    return placed


def build_bedroom_window():
    col = make_collection("room_bedroom_window")
    m_floor = make_mat("br_floor", "#B98A57", roughness=0.30)
    m_wall = make_mat("br_wall", "#BFD6EE", roughness=0.60)
    m_trim = make_mat("br_trim", "#E6ECF5", roughness=0.35)
    m_bed = make_mat("br_bed", "#4C8FD6", roughness=0.55)
    m_wood = make_mat("br_wood", "#A8744A", roughness=0.40)
    m_glow = make_mat("br_mon", "#4AE8FF", roughness=0.15, emission=3.5)
    m_lamp = make_mat("br_lamp", "#FFD966", roughness=0.2, emission=4.0)
    m_moon = make_mat("br_moon", "#DCEEFF", roughness=0.15, emission=4.5)
    m_glass = make_mat("br_glass", "#7EC8FF", roughness=0.1, alpha=0.12)

    create_box("br_floor", (14.0, 14.0, 0.2), (0.0, 0.0, -0.1), m_floor, col, bevel=0.01)
    m_plank = make_mat("br_plank", "#A27547", roughness=0.35)
    for fx in range(-6, 7, 2):
        create_box(f"br_plank_{fx}", (0.03, 13.5, 0.012), (fx, 0.0, 0.006), m_plank, col, bevel=0.0)
    create_box("br_wall_l", (0.3, 12.0, 6.2), (-5.5, 0.5, 3.1), m_wall, col, bevel=0.02)
    create_box("br_wall_r", (0.3, 12.0, 6.2), (5.5, 0.5, 3.1), m_wall, col, bevel=0.02)
    create_box("br_ceil", (14.0, 12.0, 0.3), (0.0, 0.5, 6.1), m_wall, col, bevel=0.02)
    create_box("br_bw_l", (2.8, 0.32, 6.2), (-4.2, 3.8, 3.1), m_wall, col, bevel=0.02)
    create_box("br_bw_r", (2.8, 0.32, 6.2), (4.2, 3.8, 3.1), m_wall, col, bevel=0.02)
    create_box("br_bw_b", (5.8, 0.32, 1.15), (0.0, 3.8, 0.575), m_wall, col, bevel=0.02)
    create_box("br_bw_t", (5.8, 0.32, 1.3), (0.0, 3.8, 5.55), m_wall, col, bevel=0.02)
    create_box("br_wsill", (6.0, 0.58, 0.16), (0.0, 3.68, 1.12), m_trim, col, bevel=0.03)
    create_box("br_wtop", (6.0, 0.45, 0.16), (0.0, 3.74, 4.92), m_trim, col, bevel=0.03)
    create_box("br_wmull_v", (0.14, 0.18, 3.85), (0.0, 3.78, 3.0), m_trim, col, bevel=0.02)
    create_box("br_wmull_h", (5.7, 0.16, 0.14), (0.0, 3.78, 3.05), m_trim, col, bevel=0.02)
    create_box("br_wglass", (5.6, 0.04, 3.75), (0.0, 3.82, 3.02), m_glass, col, bevel=0.0)
    create_box("br_bed_fr", (2.1, 3.0, 0.55), (-3.6, 1.6, 0.275), m_wood, col, bevel=0.04)
    create_box("br_matt", (1.92, 2.75, 0.38), (-3.6, 1.6, 0.68), m_trim, col, bevel=0.08)
    create_box("br_blanket", (1.98, 1.9, 0.42), (-3.6, 1.15, 0.72), m_bed, col, bevel=0.08)
    create_box("br_pillow", (1.35, 0.65, 0.24), (-3.6, 2.55, 0.96), m_trim, col, bevel=0.08)
    create_box("br_desk", (2.2, 1.1, 0.12), (3.6, 2.7, 1.05), m_wood, col, bevel=0.03)
    for lx in (2.7, 4.5):
        create_box(f"br_dl_{lx}", (0.12, 0.9, 1.0), (lx, 2.7, 0.5), m_wood, col, bevel=0.02)
    create_box("br_mon", (1.25, 0.08, 0.72), (3.6, 2.85, 1.58), m_glow, col, bevel=0.03)
    create_box("br_stand", (0.20, 0.12, 0.22), (3.6, 2.85, 1.16), m_trim, col, bevel=0.02)
    create_cylinder("br_lbase", 0.18, 0.08, (4.35, 2.5, 1.15), m_trim, col, segs=12)
    create_cylinder("br_lpole", 0.04, 0.42, (4.35, 2.5, 1.38), m_trim, col, segs=10)
    create_sphere("br_lbulb", 0.20, (4.35, 2.5, 1.62), m_lamp, col, segs=12, rings=8)
    # Lightweight dressing: curtains, rug, framed poster, baseboard, bedside alarm clock
    m_curt = make_mat("br_curt", "#E9B8C8", roughness=0.72, pattern="fabric")
    m_rug = make_mat("br_rug", "#F2D9A6", roughness=0.75, pattern="fabric")
    m_poster = make_mat("br_poster", "#FF7B54", roughness=0.4, pattern="scanlines")
    m_clock = make_mat("br_mon_clk", "#4AE8FF", roughness=0.15, emission=3.2, pattern="scanlines")
    for sx in (-3.05, 3.05):
        create_box(f"br_curt_{sx}", (0.58, 0.22, 4.15), (sx, 3.55, 2.95), m_curt, col, bevel=0.05)
    create_box("br_curt_rod", (6.8, 0.08, 0.08), (0.0, 3.52, 5.05), m_trim, col, bevel=0.02)
    create_box("br_rug", (4.0, 2.6, 0.03), (0.0, 0.65, 0.015), m_rug, col, bevel=0.01)
    create_box("br_poster_fr", (0.08, 1.5, 2.0), (-5.32, 1.4, 3.2), m_trim, col, bevel=0.01)
    create_box("br_poster_art", (0.04, 1.32, 1.82), (-5.27, 1.4, 3.2), m_poster, col, bevel=0.0)
    create_box("br_nstand", (0.85, 0.85, 0.72), (-2.1, 2.75, 0.36), m_wood, col, bevel=0.03)
    create_box("br_clk_body", (0.34, 0.20, 0.18), (-2.1, 2.68, 0.81), m_wall, col, bevel=0.02)
    create_box("br_clk_scr", (0.28, 0.03, 0.12), (-2.1, 2.57, 0.81), m_clock, col, bevel=0.0)
    create_box("br_base_l", (0.08, 11.8, 0.18), (-5.32, 0.5, 0.09), m_trim, col, bevel=0.01)
    create_box("br_base_r", (0.08, 11.8, 0.18), (5.32, 0.5, 0.09), m_trim, col, bevel=0.01)
    create_sphere("br_moon", 2.3, (-4.2, 26.0, 9.2), m_moon, col, segs=20, rings=12)
    _add_skyline(col, "br_sky", 15.0, 26.0, 14.0, 12, seed=11)
    return col



def apply_cc0_world(mood: str) -> bool:
    """Image-based lighting from a CC0 HDRI (Eevee only; Workbench ignores it)."""
    key = "night" if mood in ("night_neon", "horror", "storm") else ("sunset" if mood == "sunset" else "day_clear")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "hdri", f"{key}.hdr")
    if not os.path.exists(path):
        return False
    try:
        world = bpy.context.scene.world or bpy.data.worlds.new("World")
        bpy.context.scene.world = world
        world.use_nodes = True
        nt = world.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputWorld")
        bg = nt.nodes.new("ShaderNodeBackground")
        env = nt.nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(path, check_existing=True)
        # Keep the sky as bounce light, not the main source: the mood lights stay
        # dominant so colours remain saturated instead of washing out to grey.
        bg.inputs["Strength"].default_value = 0.35
        nt.links.new(env.outputs["Color"], bg.inputs["Color"])
        nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
        return True
    except Exception:
        return False


def _street_greenery(col):
    """Trees, bushes, grass verges, flower planters and benches on both pavements."""
    rng = random.Random(41)
    bark = make_mat("st_gbark", "#7A4E2D", roughness=0.8)
    leaves = [make_mat(f"st_gleaf{i}", c, roughness=0.6)
              for i, c in enumerate(("#3FA34D", "#2F8F46", "#6BBF59"))]
    grass = make_mat("st_grass", "#4E9A43", roughness=0.85)
    pot = make_mat("st_planter", "#A9654A", roughness=0.7)
    blooms = [make_mat(f"st_bloom{i}", c, roughness=0.5)
              for i, c in enumerate(("#FF6F91", "#FFD166", "#F4F1EA", "#B388EB"))]

    def ball(name, r, at, mat, squash=1.0):
        create_sphere(name, r, at, mat, col, scale=(1.0, 1.0, squash), segs=12, rings=8)

    for side, sx in enumerate((-1.0, 1.0)):
        create_box(f"st_verge_{side}", (1.1, 34.0, 0.08), (sx * 7.9, 16.0, 0.25), grass, col, bevel=0.02)
        for i in range(7):  # street trees
            x, y, k = sx * (5.5 + rng.uniform(-0.2, 0.3)), 3.2 + i * 4.3 + side * 1.6, rng.uniform(0.85, 1.25)
            create_cylinder(f"st_gtrunk_{side}_{i}", 0.17 * k, 2.0 * k, (x, y, 1.0 * k + 0.2), bark, col, segs=8)
            mat = leaves[(i + side) % 3]
            for j, (dx, dz, r) in enumerate(((0.0, 2.9, 0.95), (-0.55, 2.45, 0.65), (0.55, 2.5, 0.68), (0.05, 3.65, 0.6))):
                ball(f"st_gcrown_{side}_{i}_{j}", r * k, (x + dx * k, y, dz * k), mat, 0.92)
        for i in range(22):  # shrubs along the building line
            y, r = 0.6 + i * 1.4 + rng.uniform(-0.3, 0.3), rng.uniform(0.28, 0.5)
            ball(f"st_shrub_{side}_{i}", r, (sx * (8.1 + rng.uniform(-0.35, 0.35)), y, 0.25 + r * 0.6),
                 leaves[i % 3], 0.8)
        for i in range(6):  # flower planters by the kerb
            x, y = sx * 4.6, 1.6 + i * 4.3 - side * 0.5
            create_box(f"st_planter_{side}_{i}", (0.6, 1.3, 0.42), (x, y, 0.44), pot, col, bevel=0.05)
            for j in range(5):
                ball(f"st_pleaf_{side}_{i}_{j}", 0.18, (x, y - 0.48 + j * 0.24, 0.7), leaves[j % 3])
                ball(f"st_flower_{side}_{i}_{j}", 0.085,
                     (x + rng.uniform(-0.15, 0.15), y - 0.48 + j * 0.24, 0.89), blooms[(i + j) % 4])
        for i, y in enumerate((5.4, 14.0, 22.6)):  # benches
            create_box(f"st_bench_seat_{side}_{i}", (0.55, 1.7, 0.12), (sx * 6.6, y, 0.72), bark, col, bevel=0.03)
            create_box(f"st_bench_back_{side}_{i}", (0.12, 1.7, 0.6), (sx * 6.9, y, 1.1), bark, col, bevel=0.03)
            for j, dy in enumerate((-0.7, 0.7)):
                create_box(f"st_bench_leg_{side}_{i}_{j}", (0.45, 0.1, 0.45), (sx * 6.6, y + dy, 0.45), pot, col, bevel=0.02)


def build_city_street():
    col = make_collection("room_city_street")
    m_road = make_mat("st_road", "#222938", roughness=0.42)
    m_walk = make_mat("st_walk", "#4C586E", roughness=0.58)
    m_stripe = make_mat("st_stripe", "#F3F6FA", roughness=0.45)
    m_pole = make_mat("st_pole", "#1F2633", roughness=0.35, metallic=0.4)
    m_lamp = make_mat("st_lamp", "#FFF09E", roughness=0.15, emission=4.2)
    m_car1 = make_mat("st_car1", "#E04A5A", roughness=0.22)
    m_car2 = make_mat("st_car2", "#22A6B8", roughness=0.22)
    m_car3 = make_mat("st_car3", "#F0B429", roughness=0.22)
    m_win = make_mat("st_win", "#9CE4FF", roughness=0.15, emission=0.8)
    m_wheel = make_mat("st_wheel", "#111318", roughness=0.6)
    m_orb = make_mat("st_orb", "#FFE680", roughness=0.15, emission=4.5)

    _street_greenery(col)
    # Wide ground under the whole street so no camera sees past the pavement.
    create_box("st_base", (160.0, 70.0, 0.2), (0.0, 16.0, -0.25), m_walk, col, bevel=0.0)
    create_box("st_road", (18.0, 62.0, 0.2), (0.0, 18.0, -0.1), m_road, col, bevel=0.01)
    for sx in (-6.6, 6.6):
        create_box(f"st_walk_{sx}", (5.2, 62.0, 0.34), (sx, 18.0, 0.06), m_walk, col, bevel=0.04)
    for i in range(-3, 4):
        create_box(f"st_cross_{i}", (0.62, 2.2, 0.03), (i * 1.12, 3.2, 0.015), m_stripe, col, bevel=0.005)
    for y_d in range(8, 38, 5):
        create_box(f"st_dash_{y_d}", (0.20, 2.0, 0.03), (0.0, y_d, 0.015), m_stripe, col, bevel=0.005)
    for y_l in (2.5, 11.5, 20.5, 29.5):
        for sx in (-4.4, 4.4):
            create_cylinder(f"st_lp_{sx}_{y_l}", 0.08, 4.8, (sx, y_l, 2.4), m_pole, col, segs=10)
            arm_x = sx * 0.80
            create_box(f"st_la_{sx}_{y_l}", (1.1, 0.14, 0.14), (arm_x, y_l, 4.78), m_pole, col, bevel=0.02)
            create_sphere(f"st_lb_{sx}_{y_l}", 0.28, (sx * 0.70, y_l, 4.62), m_lamp, col, segs=12, rings=8)
    for idx, (cx, cy, cm, rz) in enumerate([(-3.5, 8.2, m_car1, 0.0), (3.5, 13.5, m_car2, math.pi), (-3.5, 19.0, m_car3, 0.0)]):
        c_emp = create_empty(f"st_car_{idx}", (cx, cy, 0.0), col=col)
        c_emp.rotation_euler = (0.0, 0.0, rz)
        create_box(f"st_cb_{idx}", (1.85, 3.8, 0.82), (0.0, 0.0, 0.68), cm, col, bevel=0.09, parent=c_emp)
        create_box(f"st_cc_{idx}", (1.62, 1.9, 0.68), (0.0, 0.1, 1.38), cm, col, bevel=0.10, parent=c_emp)
        create_box(f"st_cw_{idx}", (1.50, 1.96, 0.44), (0.0, 0.1, 1.38), m_win, col, bevel=0.04, parent=c_emp)
        for wx in (-0.9, 0.9):
            for wy in (-1.15, 1.15):
                create_cylinder(f"st_wh_{idx}_{wx}_{wy}", 0.34, 0.24, (wx, wy, 0.34), m_wheel, col, segs=14, parent=c_emp, rotation=(0.0, math.pi / 2.0, 0.0))
    # Lightweight dressing: blocky stylized trees, fire hydrant, street sign, glowing awning trims
    m_hyd = make_mat("st_hyd", "#D93848", roughness=0.30, metallic=0.3, pattern="metal")
    m_sign = make_mat("st_sign_c", "#3CE8FF", roughness=0.18, emission=2.8, pattern="scanlines")
    create_cylinder("st_hyd", 0.16, 0.72, (4.85, 4.4, 0.56), m_hyd, col, segs=10)
    create_cylinder("st_hyd_cap", 0.19, 0.14, (4.85, 4.4, 0.94), m_hyd, col, segs=10)
    create_cylinder("st_sg_pole", 0.05, 2.5, (-4.9, 4.6, 1.45), m_pole, col, segs=8)
    create_box("st_sg_box", (0.95, 0.10, 0.42), (-4.9, 4.6, 2.75), m_sign, col, bevel=0.02)
    _add_skyline(col, "st_far", 38.0, 48.0, 20.0, 10, seed=29)
    create_sphere("st_sun_orb", 3.6, (7.0, 46.0, 15.0), m_orb, col, segs=20, rings=12)
    # ---- realistic street dressing: sky, trees, traffic light, buildings ----
    m_sky = make_mat("st_sky", "#8FD3FF", roughness=0.9)
    m_sky2 = make_mat("st_sky2", "#CDEEFF", roughness=0.9)
    m_cloud = make_mat("st_cloud", "#FFFFFF", roughness=0.95)
    m_trunk = make_mat("st_trunk", "#6B4A32", roughness=0.75)
    m_leaf1 = make_mat("st_leaf1", "#3FA34D", roughness=0.7)
    m_leaf2 = make_mat("st_leaf2", "#59C169", roughness=0.7)
    m_bldg = make_mat("st_bldg", "#D9DEE8", roughness=0.6)
    m_bldg2 = make_mat("st_bldg2", "#C4CCDA", roughness=0.6)
    m_glass = make_mat("st_glass", "#A9E4FF", roughness=0.18, emission=0.6)
    m_red = make_mat("st_red", "#E23B3B", roughness=0.35, emission=1.8)
    m_amber = make_mat("st_amber", "#FFB020", roughness=0.35, emission=1.8)
    m_green = make_mat("st_green", "#35D06A", roughness=0.35, emission=1.8)

    # bright sky wall with a few soft clouds
    create_box("st_skywall", (500.0, 0.6, 500.0), (0.0, 46.0, 15.0), m_sky, col, bevel=0.0)
    # The backdrop must not throw a shadow across the whole street.
    col.objects["st_skywall"].visible_shadow = False
    create_box("st_skywall_lo", (500.0, 0.5, 9.0), (0.0, 45.6, 3.0), m_sky2, col, bevel=0.0)
    for i, (cx, cz, cw) in enumerate([(-14.0, 21.0, 7.0), (-2.0, 24.5, 9.0),
                                     (11.0, 20.0, 6.0), (20.0, 25.5, 8.0), (-22.0, 26.5, 7.5)]):
        create_sphere(f"st_cloud_{i}", cw * 0.5, (cx, 44.8, cz), m_cloud, col,
                      scale=(1.5, 0.16, 0.55), segs=14, rings=8)

    # buildings with window grids down both sides of the street
    for bi, (bx, by, bw, bd, bh, mat) in enumerate([
        (-13.0, 16.0, 8.0, 9.0, 11.0, m_bldg), (-13.5, 27.0, 8.0, 9.0, 14.0, m_bldg2),
        (13.0, 15.0, 8.0, 9.0, 12.0, m_bldg2), (13.6, 27.5, 8.0, 9.0, 10.0, m_bldg)]):
        create_box(f"st_bldg_{bi}", (bw, bd, bh), (bx, by, bh * 0.5), mat, col, bevel=0.06)
        for wy in range(3):
            for wz in range(3):
                create_box(f"st_win_{bi}_{wy}_{wz}", (bw * 0.62, 0.18, 1.5),
                           (bx, by - bd * 0.5 - 0.10, 2.4 + wz * 3.0), m_glass, col, bevel=0.03)
                side = -1.0 if bx > 0 else 1.0
                create_box(f"st_win_side_{bi}_{wy}_{wz}", (0.18, bd * 0.22, 1.5),
                           (bx + side * (bw * 0.5 + 0.10), by + (wy - 1) * bd * 0.3, 2.4 + wz * 3.0),
                           m_glass, col, bevel=0.03)

    # street trees: trunk + layered foliage
    for ti, (tx, ty, s) in enumerate([(-8.6, 12.0, 1.0), (-8.8, 21.0, 1.15),
                                      (8.6, 13.0, 1.05), (8.9, 22.0, 0.95), (-8.7, 30.0, 1.1)]):
        create_cylinder(f"st_trunk_{ti}", 0.22 * s, 2.4 * s, (tx, ty, 1.2 * s), m_trunk, col,
                        segs=12)
        for li, (dz, rr, mat) in enumerate([(2.9, 1.5, m_leaf1), (3.7, 1.2, m_leaf2),
                                            (4.4, 0.85, m_leaf1)]):
            create_sphere(f"st_leaf_{ti}_{li}", rr * s, (tx, ty, dz * s), mat, col,
                          scale=(1.15, 1.15, 0.95), segs=16, rings=10)

    # traffic light on the corner
    create_cylinder("st_tl_pole", 0.12, 5.2, (7.4, 6.0, 2.6), m_pole, col, segs=12)
    create_box("st_tl_box", (0.52, 0.42, 1.5), (7.4, 5.7, 5.3), m_pole, col, bevel=0.05)
    for li, (lz, mat) in enumerate([(5.82, m_red), (5.30, m_amber), (4.78, m_green)]):
        create_sphere(f"st_tl_light_{li}", 0.17, (7.4, 5.44, lz), mat, col,
                      scale=(1.0, 0.55, 1.0), segs=12, rings=8)


    return col


def build_lab_interior():
    col = make_collection("room_lab_interior")
    m_floor = make_mat("lb_floor", "#263144", roughness=0.28, metallic=0.3)
    m_wall = make_mat("lb_wall", "#1C2638", roughness=0.45)
    m_metal = make_mat("lb_metal", "#4C5C78", roughness=0.3, metallic=0.6)
    m_cyan = make_mat("lb_cyan", "#38E8FF", roughness=0.12, emission=4.2)
    m_amber = make_mat("lb_amber", "#FFB02E", roughness=0.12, emission=3.8)
    m_red = make_mat("lb_red", "#FF4B6E", roughness=0.12, emission=3.8)
    m_glass = make_mat("lb_glass", "#6CEEFF", roughness=0.08, alpha=0.24, emission=1.2)

    create_box("lb_floor", (16.0, 16.0, 0.2), (0.0, 1.5, -0.1), m_floor, col, bevel=0.01)
    create_box("lb_bw", (16.0, 0.3, 6.2), (0.0, 6.2, 3.1), m_wall, col, bevel=0.02)
    create_box("lb_lw", (0.3, 16.0, 6.2), (-6.8, 1.5, 3.1), m_wall, col, bevel=0.02)
    create_box("lb_rw", (0.3, 16.0, 6.2), (6.8, 1.5, 3.1), m_wall, col, bevel=0.02)
    create_box("lb_ceil", (16.0, 16.0, 0.3), (0.0, 1.5, 6.1), m_wall, col, bevel=0.02)
    create_cylinder("lb_ped", 1.65, 0.34, (0.0, 3.4, 0.17), m_metal, col, segs=24)
    create_ring("lb_pring", 1.48, 0.08, (0.0, 3.4, 0.36), m_cyan, col, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_cylinder("lb_pod_glass", 1.25, 3.6, (0.0, 3.4, 2.15), m_glass, col, segs=24)
    create_cylinder("lb_pod_cap", 1.60, 0.38, (0.0, 3.4, 4.10), m_metal, col, segs=24)
    create_ring("lb_tring", 1.45, 0.08, (0.0, 3.4, 3.92), m_cyan, col, rotation=(math.pi / 2.0, 0.0, 0.0))
    for sx in (-3.6, 3.6):
        create_box(f"lb_desk_{sx}", (2.1, 1.0, 1.1), (sx, 3.6, 0.55), m_metal, col, bevel=0.05)
        create_box(f"lb_scr_{sx}", (1.75, 0.12, 0.92), (sx, 3.9, 1.65), m_cyan if sx < 0 else m_amber, col, bevel=0.03, rotation=(0.18, 0.0, -0.22 if sx > 0 else 0.22))
    for sx in (-5.7, 5.7):
        for ry in (0.6, 2.4, 4.2):
            create_box(f"lb_srv_{sx}_{ry}", (0.85, 1.35, 3.8), (sx, ry, 1.9), m_metal, col, bevel=0.04)
            for iz, mled in enumerate((m_cyan, m_amber, m_red, m_cyan)):
                create_box(f"lb_led_{sx}_{ry}_{iz}", (0.08, 0.65, 0.09), (sx - (0.44 if sx > 0 else -0.44), ry, 0.9 + iz * 0.78), mled, col, bevel=0.01)
    # Lightweight dressing: hazard caution ring, core energy rings, overhead beacons & conduit pipes
    m_haz = make_mat("lb_hazard", "#F2C12E", roughness=0.45, pattern="hazard")
    create_ring("lb_haz_ring", 2.02, 0.14, (0.0, 3.4, 0.04), m_haz, col, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_ring("lb_core_r1", 0.72, 0.05, (0.0, 3.4, 1.55), m_cyan, col, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_ring("lb_core_r2", 0.92, 0.04, (0.0, 3.4, 2.45), m_amber, col, rotation=(math.pi / 2.0 + 0.35, 0.22, 0.0))
    for sx in (-4.8, 4.8):
        create_cylinder(f"lb_pipe_{sx}", 0.14, 5.6, (sx, 5.8, 2.9), m_metal, col, segs=10)
        create_sphere(f"lb_bcn_{sx}", 0.20, (sx * 0.72, 5.6, 5.42), m_red, col, segs=10, rings=6)
    for ly in (-0.8, 1.6, 4.0):
        create_box(f"lb_cl_{ly}", (6.5, 0.28, 0.10), (0.0, ly, 5.88), m_cyan, col, bevel=0.02)
    return col


def build_classroom():
    """Realistic classroom: warm wood floor, painted wall with wainscot, whiteboard,
    big daylight windows, student desks, posters, cubbies and ceiling panels."""
    col = make_collection("room_classroom")
    m_floor = make_mat("cl_floor", "#C99660", roughness=0.30)
    m_plank = make_mat("cl_plank", "#A7794A", roughness=0.35)
    m_wall = make_mat("cl_wall", "#FFE9B8", roughness=0.62)
    m_wain = make_mat("cl_wain", "#3A8EE0", roughness=0.42)
    m_trim = make_mat("cl_trim", "#FAF7EF", roughness=0.45)
    m_board = make_mat("cl_board", "#F8FAFC", roughness=0.18, emission=0.25)
    m_frame = make_mat("cl_frame", "#8A8F98", roughness=0.35, metallic=0.4)
    m_desk = make_mat("cl_desk", "#D9A566", roughness=0.40)
    m_leg = make_mat("cl_leg", "#4A5668", roughness=0.30, metallic=0.4)
    m_chair = make_mat("cl_chair", "#2FB5A8", roughness=0.35)
    m_sky = make_mat("cl_sky", "#BFE6FF", roughness=0.12, emission=3.0)
    m_sill = make_mat("cl_sill", "#F7F4EC", roughness=0.4)
    m_note = make_mat("cl_note", "#FFE47A", roughness=0.45)
    m_ceil = make_mat("cl_ceil", "#F4F1E8", roughness=0.7)
    m_light = make_mat("cl_light", "#FFFDF0", roughness=0.15, emission=4.0)
    m_cub = make_mat("cl_cub", "#E8B14A", roughness=0.45)
    m_pink = make_mat("cl_pink", "#FF7AA8", roughness=0.5)
    m_blue = make_mat("cl_blue", "#4DA3FF", roughness=0.5)
    m_red = make_mat("cl_red", "#E5484D", roughness=0.5, pattern="fabric")

    create_box("cl_floor", (14.0, 14.0, 0.2), (0.0, 1.0, -0.1), m_floor, col, bevel=0.01)
    for fx in range(-6, 7, 2):
        create_box(f"cl_plank_{fx}", (0.03, 13.5, 0.012), (fx, 1.0, 0.006), m_plank, col, bevel=0.0)
    create_box("cl_bw", (14.0, 0.3, 5.4), (0.0, 5.2, 2.7), m_wall, col, bevel=0.02)
    create_box("cl_rw", (0.3, 14.0, 5.4), (6.0, 1.0, 2.7), m_wall, col, bevel=0.02)
    create_box("cl_lw", (0.3, 14.0, 5.4), (-6.0, 1.0, 2.7), m_wall, col, bevel=0.02)
    create_box("cl_ceil", (14.0, 14.0, 0.3), (0.0, 1.0, 5.35), m_ceil, col, bevel=0.02)
    # wainscot band + rail on three walls
    create_box("cl_wain_b", (13.8, 0.10, 1.05), (0.0, 5.02, 0.55), m_wain, col, bevel=0.01)
    create_box("cl_wain_r", (0.10, 13.8, 1.05), (5.82, 1.0, 0.55), m_wain, col, bevel=0.01)
    create_box("cl_rail_b", (13.8, 0.12, 0.08), (0.0, 5.0, 1.12), m_trim, col, bevel=0.005)
    create_box("cl_rail_r", (0.12, 13.8, 0.08), (5.80, 1.0, 1.12), m_trim, col, bevel=0.005)
    # whiteboard with tray
    create_box("cl_bf", (5.8, 0.18, 2.25), (0.0, 5.0, 2.85), m_frame, col, bevel=0.03)
    create_box("cl_b", (5.45, 0.08, 1.92), (0.0, 4.94, 2.85), m_board, col, bevel=0.01)
    create_box("cl_tray", (5.5, 0.22, 0.07), (0.0, 4.86, 1.88), m_frame, col, bevel=0.01)
    for i, bx in enumerate((-1.8, -0.6, 0.7)):
        create_box(f"cl_marker_{i}", (0.28, 0.05, 0.05), (bx, 4.84, 1.93), [m_red, m_blue, m_chair][i], col, bevel=0.01)
    # big daylight windows with frames + sills on the left wall
    for wy in (0.5, 3.0):
        create_box(f"cl_winf_{wy}", (0.16, 2.05, 2.6), (-5.84, wy, 2.8), m_trim, col, bevel=0.02)
        create_box(f"cl_win_{wy}", (0.14, 1.85, 2.4), (-5.80, wy, 2.8), m_sky, col, bevel=0.02)
        create_box(f"cl_mull_{wy}", (0.17, 0.05, 2.4), (-5.78, wy, 2.8), m_trim, col, bevel=0.005)
        create_box(f"cl_sill_{wy}", (0.34, 2.2, 0.08), (-5.70, wy, 1.46), m_sill, col, bevel=0.01)
    # bulletin board + posters on the right wall
    create_box("cl_cork", (0.08, 2.4, 1.35), (5.84, 2.6, 2.75), m_desk, col, bevel=0.02)
    for i, (py, pz, pm) in enumerate([(1.8, 3.0, m_note), (2.4, 2.5, m_pink), (3.0, 3.0, m_blue), (3.5, 2.55, m_note)]):
        create_box(f"cl_n_{i}", (0.04, 0.42, 0.50), (5.80, py, pz), pm, col, bevel=0.005)
    # desks + chairs
    for dx in (-1.45, 1.45):
        for dy in (0.05, 2.4):
            create_box(f"cl_dtop_{dx}_{dy}", (1.55, 0.82, 0.10), (dx, dy - 0.58, 1.06), m_desk, col, bevel=0.025)
            for lx in (-0.65, 0.65):
                create_box(f"cl_dleg_{dx}_{dy}_{lx}", (0.07, 0.65, 1.02), (dx + lx, dy - 0.58, 0.52), m_leg, col, bevel=0.01)
            create_box(f"cl_ch_{dx}_{dy}", (0.72, 0.65, 0.10), (dx, dy + 0.08, 0.44), m_chair, col, bevel=0.025)
            create_box(f"cl_cb_{dx}_{dy}", (0.72, 0.09, 0.62), (dx, dy + 0.36, 0.78), m_chair, col, bevel=0.02)
    # cubbies along the back-right
    for i in range(4):
        create_box(f"cl_cubby_{i}", (0.7, 0.6, 0.9), (3.0 + i * 0.75, 4.6, 0.45), m_cub, col, bevel=0.03)
    # clock, banner, books, podium
    m_clock = make_mat("cl_clock", "#F8FAFC", roughness=0.25, emission=0.35)
    m_book1 = make_mat("cl_book1", "#D94B5A", roughness=0.5, pattern="fabric")
    m_book2 = make_mat("cl_book2", "#2F7DC4", roughness=0.5, pattern="fabric")
    create_cylinder("cl_clk_rim", 0.38, 0.10, (0.0, 5.0, 4.45), m_leg, col, segs=16, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_cylinder("cl_clk_face", 0.32, 0.11, (0.0, 4.99, 4.45), m_clock, col, segs=16, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_box("cl_clk_h1", (0.04, 0.03, 0.20), (0.0, 4.92, 4.53), m_leg, col, bevel=0.0)
    create_box("cl_clk_h2", (0.16, 0.03, 0.04), (0.07, 4.92, 4.45), m_leg, col, bevel=0.0)
    create_box("cl_pod", (1.25, 0.72, 1.15), (-3.85, 3.95, 0.575), m_desk, col, bevel=0.03)
    create_box("cl_book_a", (0.42, 0.30, 0.09), (-1.85, -0.52, 1.16), m_book1, col, bevel=0.01)
    create_box("cl_book_b", (0.38, 0.28, 0.08), (1.80, 1.82, 1.15), m_book2, col, bevel=0.01)
    create_box("cl_banner", (3.2, 0.05, 0.42), (-3.5, 5.0, 4.35), m_book2, col, bevel=0.01)
    # ceiling light panels
    for lx in (-3.0, 0.0, 3.0):
        for ly in (-1.5, 1.8, 4.0):
            create_box(f"cl_ltf_{lx}_{ly}", (1.9, 0.95, 0.06), (lx, ly, 5.18), m_trim, col, bevel=0.01)
            create_box(f"cl_lt_{lx}_{ly}", (1.7, 0.75, 0.06), (lx, ly, 5.14), m_light, col, bevel=0.01)
    return col


def build_hallway():
    """Realistic school hallway: teal lockers, blue wall panel band, glossy tile,
    recessed ceiling lights, yellow floor markers, classroom doors and posters."""
    col = make_collection("room_hallway")
    m_floor = make_mat("hl_floor", "#E4E8EE", roughness=0.12)
    m_tile = make_mat("hl_tile", "#C8CFD8", roughness=0.18)
    m_wall = make_mat("hl_wall", "#FFF8EA", roughness=0.62)
    m_band = make_mat("hl_band", "#3A86DA", roughness=0.40)
    m_trim = make_mat("hl_trim", "#F7F4EC", roughness=0.45)
    m_locker = make_mat("hl_lock", "#35B8AE", roughness=0.30)
    m_locker2 = make_mat("hl_lock2", "#2CA399", roughness=0.30)
    m_vent = make_mat("hl_vent", "#1B5F5A", roughness=0.45)
    m_handle = make_mat("hl_handle", "#D9DEE4", roughness=0.20, metallic=0.6)
    m_door = make_mat("hl_door", "#A56B3C", roughness=0.42)
    m_glass = make_mat("hl_glass", "#BFE9FF", roughness=0.12, emission=2.2)
    m_light = make_mat("hl_light", "#FFFDF0", roughness=0.15, emission=4.2)
    m_ceil = make_mat("hl_ceil", "#FFFFFF", roughness=0.7, emission=0.55)
    m_mark = make_mat("hl_mark", "#FFD21F", roughness=0.35, emission=0.5)
    m_board = make_mat("hl_board", "#C9A06A", roughness=0.7, pattern="fabric")
    m_paper = make_mat("hl_paper", "#FFFFFF", roughness=0.6)
    m_pink = make_mat("hl_pink", "#FF7AA8", roughness=0.5)
    m_yel = make_mat("hl_yel", "#FFD23F", roughness=0.5)
    m_blue = make_mat("hl_blue", "#4DA3FF", roughness=0.5)

    # shell
    create_box("hl_floor", (7.6, 22.0, 0.2), (0.0, 6.0, -0.1), m_floor, col, bevel=0.01)
    for ty in range(-4, 17, 2):
        create_box(f"hl_seam_{ty}", (7.4, 0.03, 0.012), (0.0, ty, 0.006), m_tile, col, bevel=0.0)
    for tx in (-2.4, -0.8, 0.8, 2.4):
        create_box(f"hl_seamx_{tx}", (0.03, 21.0, 0.012), (tx, 6.0, 0.006), m_tile, col, bevel=0.0)
    create_box("hl_lw", (0.3, 22.0, 4.8), (-3.6, 6.0, 2.4), m_wall, col, bevel=0.02)
    create_box("hl_rw", (0.3, 22.0, 4.8), (3.6, 6.0, 2.4), m_wall, col, bevel=0.02)
    create_box("hl_bw", (7.8, 0.3, 4.8), (0.0, 15.0, 2.4), m_wall, col, bevel=0.02)
    create_box("hl_ceil", (7.8, 22.0, 0.3), (0.0, 6.0, 4.75), m_ceil, col, bevel=0.02)

    # blue wall band above the lockers + white trim, both sides
    for sx in (-3.44, 3.44):
        create_box(f"hl_band_{sx}", (0.10, 22.0, 0.95), (sx, 6.0, 3.55), m_band, col, bevel=0.01)
        create_box(f"hl_trimlo_{sx}", (0.12, 22.0, 0.10), (sx, 6.0, 3.02), m_trim, col, bevel=0.005)
        create_box(f"hl_trimhi_{sx}", (0.12, 22.0, 0.10), (sx, 6.0, 4.05), m_trim, col, bevel=0.005)
        create_box(f"hl_base_{sx}", (0.12, 22.0, 0.18), (sx, 6.0, 0.09), m_trim, col, bevel=0.005)

    # lockers: alternating teal tones, louvre vents, handles and number plates
    for ly in range(-1, 13, 2):
        for sx in (-3.1, 3.1):
            face = -1.0 if sx > 0 else 1.0
            mm = m_locker if (ly // 2) % 2 == 0 else m_locker2
            create_box(f"hl_lk_{sx}_{ly}", (0.68, 1.65, 2.9), (sx, ly, 1.45), mm, col, bevel=0.04)
            for vz in (2.55, 2.40, 2.25):
                create_box(f"hl_vent_{sx}_{ly}_{vz}", (0.03, 0.80, 0.04), (sx + face * 0.35, ly, vz), m_vent, col, bevel=0.005)
            for vz in (0.45, 0.32):
                create_box(f"hl_ventl_{sx}_{ly}_{vz}", (0.03, 0.80, 0.04), (sx + face * 0.35, ly, vz), m_vent, col, bevel=0.005)
            create_box(f"hl_hd_{sx}_{ly}", (0.05, 0.07, 0.34), (sx + face * 0.36, ly + 0.55, 1.45), m_handle, col, bevel=0.01)
            create_box(f"hl_np_{sx}_{ly}", (0.03, 0.18, 0.10), (sx + face * 0.35, ly - 0.45, 2.05), m_handle, col, bevel=0.004)
            create_box(f"hl_split_{sx}_{ly}", (0.03, 0.025, 2.9), (sx + face * 0.35, ly + 0.83, 1.45), m_vent, col, bevel=0.002)

    # posters and a bulletin board on the wall band above lockers
    for i, (py, pm) in enumerate([(0.5, m_pink), (3.4, m_yel), (7.0, m_blue), (10.4, m_pink)]):
        create_box(f"hl_poster_{i}", (0.03, 0.72, 0.62), (-3.40, py, 3.55), pm, col, bevel=0.004)
        create_box(f"hl_poster_w_{i}", (0.03, 0.52, 0.08), (-3.39, py, 3.65), m_paper, col, bevel=0.002)
    create_box("hl_bb", (0.05, 2.4, 0.85), (3.40, 4.6, 3.55), m_board, col, bevel=0.01)
    for i, (py, pz) in enumerate([(3.8, 3.7), (4.4, 3.45), (5.0, 3.7), (5.5, 3.5)]):
        create_box(f"hl_bbp_{i}", (0.03, 0.32, 0.30), (3.37, py, pz), m_paper if i % 2 == 0 else m_yel, col, bevel=0.003)

    # yellow floor markers (like the reference)
    for ty in (0.2, 3.0, 5.8, 8.6, 11.4):
        for tx in (-1.2, 1.2):
            create_box(f"hl_mk_{tx}_{ty}", (0.62, 0.16, 0.014), (tx, ty, 0.012), m_mark, col, bevel=0.0)

    # end door with window panes and EXIT sign
    create_box("hl_door", (2.6, 0.16, 3.1), (0.0, 14.8, 1.55), m_door, col, bevel=0.03)
    create_box("hl_door_frame", (2.9, 0.12, 3.3), (0.0, 14.86, 1.65), m_trim, col, bevel=0.02)
    for gx in (-0.58, 0.58):
        create_box(f"hl_dg_{gx}", (0.72, 0.08, 1.25), (gx, 14.70, 2.15), m_glass, col, bevel=0.02)
    create_box("hl_dhandle", (0.07, 0.10, 0.34), (0.95, 14.68, 1.35), m_handle, col, bevel=0.01)
    m_exit = make_mat("hl_exit_sign", "#2CE88A", roughness=0.18, emission=3.8, pattern="scanlines")
    m_mat_f = make_mat("hl_mat", "#3A4A63", roughness=0.75, pattern="fabric")
    create_box("hl_exit_box", (0.95, 0.18, 0.36), (0.0, 14.62, 3.75), m_exit, col, bevel=0.02)
    create_box("hl_dmat", (2.8, 1.1, 0.025), (0.0, 13.9, 0.012), m_mat_f, col, bevel=0.005)

    # recessed ceiling light panels in frames, plus ceiling ribs
    for ry in (1.2, 5.8, 10.2):
        create_box(f"hl_rib_{ry}", (7.2, 0.24, 0.16), (0.0, ry, 4.58), m_trim, col, bevel=0.02)
    for cy in (-1.0, 2.2, 5.4, 8.6, 11.8):
        create_box(f"hl_ltf_{cy}", (2.0, 1.2, 0.06), (0.0, cy, 4.58), m_trim, col, bevel=0.01)
        create_box(f"hl_lt_{cy}", (1.8, 1.0, 0.06), (0.0, cy, 4.54), m_light, col, bevel=0.01)
    return col


def build_rooftop():
    col = make_collection("room_rooftop")
    m_deck = make_mat("rf_deck", "#4B5565", roughness=0.58)
    m_wall = make_mat("rf_wall", "#333D4E", roughness=0.52)
    m_metal = make_mat("rf_metal", "#68768B", roughness=0.35, metallic=0.5)
    m_wood = make_mat("rf_wood", "#7C5234", roughness=0.55)
    m_red = make_mat("rf_red", "#FF4050", roughness=0.2, emission=4.5)

    create_box("rf_deck", (16.0, 14.0, 0.35), (0.0, 1.0, -0.175), m_deck, col, bevel=0.04)
    create_box("rf_para_b", (16.0, 0.45, 0.85), (0.0, 7.6, 0.42), m_wall, col, bevel=0.03)
    create_box("rf_para_l", (0.45, 14.0, 0.85), (-7.8, 1.0, 0.42), m_wall, col, bevel=0.03)
    create_box("rf_para_r", (0.45, 14.0, 0.85), (7.8, 1.0, 0.42), m_wall, col, bevel=0.03)
    create_box("rf_hvac", (2.4, 1.8, 1.35), (4.6, 4.2, 0.675), m_metal, col, bevel=0.06)
    for lx in (-5.6, -4.0):
        for ly in (3.2, 4.8):
            create_cylinder(f"rf_wtl_{lx}_{ly}", 0.12, 2.6, (lx, ly, 1.3), m_metal, col, segs=8)
    create_cylinder("rf_wt", 1.35, 2.4, (-4.8, 4.0, 3.65), m_wood, col, segs=18)
    create_cylinder("rf_ant", 0.08, 5.2, (5.5, 5.8, 2.6), m_metal, col, segs=8)
    # Lightweight dressing: AC vents, stairwell bulkhead, caution edge, string lights & dish
    m_bulb = make_mat("rf_bulb", "#FFE88A", roughness=0.12, emission=4.2)
    m_haz = make_mat("rf_hazard", "#F2C12E", roughness=0.45, pattern="hazard")
    m_conc = make_mat("rf_conc", "#586274", roughness=0.62, pattern="concrete")
    create_box("rf_hvac2", (1.6, 1.2, 0.95), (2.2, 5.2, 0.475), m_metal, col, bevel=0.05)
    create_box("rf_duct", (2.6, 0.42, 0.36), (3.4, 4.8, 0.88), m_metal, col, bevel=0.03)
    create_box("rf_stair", (2.6, 3.0, 2.5), (-6.0, 0.2, 1.25), m_conc, col, bevel=0.04)
    create_box("rf_haz_b", (15.4, 0.36, 0.04), (0.0, 7.15, 0.02), m_haz, col, bevel=0.0)
    create_cylinder("rf_dish_p", 0.07, 1.4, (-2.6, 6.6, 1.1), m_metal, col, segs=8)
    create_cylinder("rf_dish", 0.72, 0.14, (-2.6, 6.6, 1.9), m_metal, col, segs=14, rotation=(0.9, 0.2, 0.0))
    for i in range(9):
        t = i / 8.0
        bx = -5.2 + 10.6 * t
        by = 4.2 + 1.6 * t
        bz = 4.05 - 0.55 * math.sin(t * math.pi)
        create_sphere(f"rf_str_b_{i}", 0.11, (bx, by, bz), m_bulb, col, segs=8, rings=6)
    create_sphere("rf_beacon", 0.18, (5.5, 5.8, 5.3), m_red, col, segs=12, rings=8)
    _add_skyline(col, "rf_sky", 14.0, 34.0, 22.0, 14, seed=23)
    return col




def build_alleyway():
    """Narrow brick urban alley with puddles, fire escape, dumpster, crates & neon signs."""
    col = make_collection("room_alleyway")
    m_road = make_mat("al_road", "#222938", roughness=0.45, pattern="asphalt")
    m_puddle = make_mat("al_puddle", "#3C6E9C", roughness=0.06, metallic=0.25, emission=0.22)
    m_curb = make_mat("al_curb", "#4A5468", roughness=0.60, pattern="concrete")
    m_brick_l = make_mat("al_brick_l", "#683C3A", roughness=0.72, pattern="brick")
    m_brick_r = make_mat("al_brick_r", "#3B4254", roughness=0.72, pattern="brick")
    m_metal = make_mat("al_metal", "#4A566B", roughness=0.35, metallic=0.60, pattern="metal")
    m_dump = make_mat("al_dump_m", "#2B5B4A", roughness=0.45, metallic=0.35, pattern="metal")
    m_lid = make_mat("al_lid_m", "#1E2530", roughness=0.55, pattern="metal")
    m_crate = make_mat("al_crate_w", "#8A623F", roughness=0.58, pattern="planks")
    m_cyan = make_mat("al_sign_c", "#32F0FF", roughness=0.12, emission=4.2, pattern="scanlines")
    m_pink = make_mat("al_sign_p", "#FF4E8C", roughness=0.12, emission=4.0, pattern="scanlines")
    m_amber = make_mat("al_sign_a", "#FFD15C", roughness=0.15, emission=3.8)
    m_win = make_mat("al_win", "#6FB8FF", roughness=0.15, emission=1.1, pattern="window_grid")

    # Ground + curbs + glossy puddle patches
    create_box("al_road", (10.0, 34.0, 0.2), (0.0, 10.0, -0.1), m_road, col, bevel=0.01)
    for sx in (-3.6, 3.6):
        create_box(f"al_curb_{sx}", (1.6, 34.0, 0.26), (sx, 10.0, 0.08), m_curb, col, bevel=0.03)
    create_box("al_puddle_1", (2.6, 3.2, 0.015), (-0.4, 3.2, 0.008), m_puddle, col, bevel=0.01)
    create_box("al_puddle_2", (1.9, 2.6, 0.015), (0.8, 10.2, 0.008), m_puddle, col, bevel=0.01)

    # Tall canyon brick walls
    create_box("al_wall_l", (0.8, 34.0, 14.0), (-4.6, 10.0, 7.0), m_brick_l, col, bevel=0.03)
    create_box("al_wall_r", (0.8, 34.0, 14.0), (4.6, 10.0, 7.0), m_brick_r, col, bevel=0.03)
    # Recessed lit apartment windows on upper walls
    for wy in (2.5, 7.0, 11.5, 16.0):
        for wz in (3.6, 6.8):
            create_box(f"al_wl_{wy}_{wz}", (0.14, 1.3, 1.65), (-4.18, wy, wz), m_win, col, bevel=0.02)
            create_box(f"al_wr_{wy}_{wz}", (0.14, 1.3, 1.65), (4.18, wy, wz), m_win, col, bevel=0.02)

    # Fire escape landings + railings along left brick wall
    for fz in (3.0, 6.2):
        create_box(f"al_fe_pl_{fz}", (1.15, 4.8, 0.14), (-3.65, 5.2, fz), m_metal, col, bevel=0.02)
        create_box(f"al_fe_rail_{fz}", (0.08, 4.8, 0.08), (-3.12, 5.2, fz + 0.85), m_metal, col, bevel=0.01)
        for py in (2.9, 5.2, 7.5):
            create_box(f"al_fe_p_{fz}_{py}", (0.08, 0.08, 0.88), (-3.12, py, fz + 0.44), m_metal, col, bevel=0.01)
    create_box("al_fe_stair", (0.12, 3.6, 0.14), (-3.28, 8.6, 4.6), m_metal, col, bevel=0.01, rotation=(0.82, 0.0, 0.0))

    # Dumpster + stacked crates + trash cans + wall conduit pipes
    create_box("al_dump", (1.65, 2.8, 1.35), (3.1, 6.6, 0.88), m_dump, col, bevel=0.05)
    create_box("al_dump_lid", (1.72, 2.88, 0.14), (3.1, 6.6, 1.60), m_lid, col, bevel=0.03)
    create_box("al_crate_1", (1.05, 1.05, 1.05), (-3.15, 2.0, 0.72), m_crate, col, bevel=0.04)
    create_box("al_crate_2", (0.92, 0.92, 0.88), (-3.15, 3.25, 0.64), m_crate, col, bevel=0.04)
    create_box("al_crate_3", (0.78, 0.78, 0.74), (-3.12, 2.15, 1.60), m_crate, col, bevel=0.04)
    create_cylinder("al_can_1", 0.34, 0.92, (3.25, 2.2, 0.66), m_metal, col, segs=12)
    create_cylinder("al_can_2", 0.34, 0.92, (3.18, 3.1, 0.66), m_metal, col, segs=12)
    create_cylinder("al_pipe_r", 0.11, 13.0, (4.05, 10.5, 6.5), m_metal, col, segs=8)

    # Neon signs + overhead string bulbs
    create_box("al_sign_1", (0.18, 1.85, 0.72), (4.02, 5.2, 3.65), m_cyan, col, bevel=0.03)
    create_box("al_sign_2", (0.18, 1.45, 1.10), (-3.98, 9.5, 4.45), m_pink, col, bevel=0.03)
    create_box("al_sign_3", (0.16, 1.60, 0.65), (4.02, 13.2, 4.10), m_pink, col, bevel=0.03)
    for by in (1.5, 6.0, 10.5, 15.0):
        for i in range(5):
            t = i / 4.0
            bx = -3.8 + 7.6 * t
            bz = 5.45 - 0.50 * math.sin(t * math.pi)
            create_sphere(f"al_bulb_{by}_{i}", 0.12, (bx, by, bz), m_amber, col, segs=8, rings=6)

    # Distant alley gate + skyline silhouettes peeking above far end
    create_box("al_back_l", (2.4, 0.6, 8.0), (-3.2, 23.5, 4.0), m_brick_r, col, bevel=0.02)
    create_box("al_back_r", (2.4, 0.6, 8.0), (3.2, 23.5, 4.0), m_brick_l, col, bevel=0.02)
    _add_skyline(col, "al_sky", 26.0, 38.0, 12.0, 8, seed=37)
    return col


def build_subway_platform():
    """Underground metro platform with tiled walls, yellow hazard edge, rails & glowing train."""
    col = make_collection("room_subway_platform")
    m_plat = make_mat("sb_plat", "#6D788A", roughness=0.45, pattern="tile")
    m_wall = make_mat("sb_wall", "#3A4961", roughness=0.52, pattern="tile")
    m_ceil = make_mat("sb_ceil", "#232B3A", roughness=0.60, pattern="concrete")
    m_haz = make_mat("sb_hazard", "#F5C428", roughness=0.45, pattern="hazard")
    m_pit = make_mat("sb_pit", "#1A202C", roughness=0.72, pattern="asphalt")
    m_metal = make_mat("sb_metal", "#5C6B82", roughness=0.30, metallic=0.65, pattern="metal")
    m_tie = make_mat("sb_tie_w", "#523B2B", roughness=0.65, pattern="planks")
    m_train = make_mat("sb_train", "#2B69A8", roughness=0.25, metallic=0.40, pattern="metal")
    m_stripe = make_mat("sb_stripe", "#FF5447", roughness=0.25)
    m_win = make_mat("sb_twin", "#FFF0B3", roughness=0.14, emission=3.4, pattern="scanlines")
    m_light = make_mat("sb_light", "#E0F4FF", roughness=0.15, emission=3.8)
    m_sign = make_mat("sb_sign", "#38E8FF", roughness=0.15, emission=3.2, pattern="scanlines")
    m_wood = make_mat("sb_bench_w", "#8C623B", roughness=0.50, pattern="planks")

    # Platform floor + yellow hazard edge strip along back edge
    create_box("sb_plat", (20.0, 10.6, 0.4), (0.0, -0.7, -0.2), m_plat, col, bevel=0.02)
    create_box("sb_hazard", (20.0, 0.58, 0.03), (0.0, 4.30, 0.015), m_haz, col, bevel=0.005)
    create_box("sb_curb_wall", (20.0, 0.25, 1.3), (0.0, 4.55, -0.65), m_ceil, col, bevel=0.02)

    # Recessed track pit + steel rails + wooden ties
    create_box("sb_pit", (20.0, 5.2, 0.2), (0.0, 7.1, -1.2), m_pit, col, bevel=0.0)
    for ry in (5.65, 7.45):
        create_box(f"sb_rail_{ry}", (20.0, 0.14, 0.16), (0.0, ry, -0.98), m_metal, col, bevel=0.01)
    for tx in range(-9, 10, 1):
        create_box(f"sb_tie_{tx}", (0.28, 2.35, 0.10), (tx * 1.0, 6.55, -1.07), m_tie, col, bevel=0.01)

    # Parked subway train spanning behind platform edge
    create_box("sb_train_body", (16.5, 2.65, 3.35), (0.5, 6.65, 0.85), m_train, col, bevel=0.14)
    create_box("sb_train_stripe", (16.56, 2.70, 0.28), (0.5, 6.65, 0.42), m_stripe, col, bevel=0.02)
    for wx in (-5.8, -3.5, -1.2, 1.1, 3.4, 5.7, 7.8):
        create_box(f"sb_tw_{wx}", (1.65, 0.12, 1.05), (wx, 5.31, 1.35), m_win, col, bevel=0.03)
    for dx in (-2.35, 2.25, 6.8):
        create_box(f"sb_td_{dx}", (0.95, 0.10, 2.25), (dx, 5.31, 0.72), m_metal, col, bevel=0.02)
    create_sphere("sb_headlight", 0.24, (-7.78, 6.1, 0.22), m_light, col, segs=10, rings=8)

    # Station back/side walls, ceiling & structural columns (kept wide of center framing)
    create_box("sb_bw", (20.0, 0.4, 6.8), (0.0, 9.6, 2.4), m_wall, col, bevel=0.02)
    create_box("sb_lw", (0.4, 16.0, 6.8), (-9.8, 2.0, 2.4), m_wall, col, bevel=0.02)
    create_box("sb_rw", (0.4, 16.0, 6.8), (9.8, 2.0, 2.4), m_wall, col, bevel=0.02)
    create_box("sb_ceil", (20.0, 16.0, 0.35), (0.0, 2.0, 5.75), m_ceil, col, bevel=0.02)
    for cx in (-5.2, 5.2):
        create_box(f"sb_col_{cx}", (0.78, 0.78, 5.8), (cx, 3.2, 2.9), m_wall, col, bevel=0.04)
        create_box(f"sb_col_b_{cx}", (0.86, 0.86, 0.38), (cx, 3.2, 0.19), m_metal, col, bevel=0.02)
    # Ceiling beams + light troughs + hanging station sign
    for by in (-2.0, 1.4, 4.8):
        create_box(f"sb_beam_{by}", (20.0, 0.38, 0.42), (0.0, by, 5.45), m_ceil, col, bevel=0.02)
    for lx in (-4.8, 0.0, 4.8):
        create_box(f"sb_lt_{lx}", (3.2, 0.55, 0.12), (lx, 1.2, 5.52), m_light, col, bevel=0.02)
    create_box("sb_sign_h", (3.6, 0.16, 0.65), (0.0, 3.2, 4.45), m_sign, col, bevel=0.02)
    for sx in (-1.35, 1.35):
        create_cylinder(f"sb_sr_{sx}", 0.04, 1.1, (sx, 3.2, 5.2), m_metal, col, segs=8)

    # Platform benches on outer sides
    for bx in (-4.2, 4.2):
        create_box(f"sb_bn_top_{bx}", (2.2, 0.68, 0.12), (bx, 0.2, 0.52), m_wood, col, bevel=0.03)
        for lx in (-0.85, 0.85):
            create_box(f"sb_bn_l_{bx}_{lx}", (0.12, 0.58, 0.48), (bx + lx, 0.2, 0.24), m_metal, col, bevel=0.02)
    return col


# ---------------------------------------------------------------------------
# EXTRA REUSABLE ENVIRONMENTS
# Each one is a full set: shell, trim, floor detail, furniture and decor, so a
# scene never opens on an empty box. All built from the same box/sphere helpers
# so they stay cheap enough for Workbench on integrated graphics.
# ---------------------------------------------------------------------------

def _shell(prefix, col, w, d, h, wall, floor, ceil="#FFFFFF", m_wall=None, m_floor=None):
    """Floor, four walls and a ceiling with trim, shared by every new room."""
    m_wall = m_wall or make_mat(f"{prefix}_wall", wall, roughness=0.62)
    m_floor = m_floor or make_mat(f"{prefix}_floor", floor, roughness=0.30)
    m_ceil = make_mat(f"{prefix}_ceil", ceil, roughness=0.72, emission=0.40)
    m_trim = make_mat(f"{prefix}_trim", "#F4F1EA", roughness=0.45)
    create_box(f"{prefix}_floor", (w, d, 0.2), (0.0, d * 0.30, -0.1), m_floor, col, bevel=0.01)
    create_box(f"{prefix}_lw", (0.3, d, h), (-w * 0.5, d * 0.30, h * 0.5), m_wall, col, bevel=0.02)
    create_box(f"{prefix}_rw", (0.3, d, h), (w * 0.5, d * 0.30, h * 0.5), m_wall, col, bevel=0.02)
    create_box(f"{prefix}_bw", (w, 0.3, h), (0.0, d * 0.30 + d * 0.5, h * 0.5), m_wall, col, bevel=0.02)
    # No front wall: these are film sets shot from the front, exactly like the
    # original rooms. A fourth wall would sit between the camera and the action
    # (and could block a following shot if a set ever stayed visible).
    create_box(f"{prefix}_ceil", (w, d, 0.3), (0.0, d * 0.30, h), m_ceil, col, bevel=0.02)
    for sx in (-w * 0.5 + 0.17, w * 0.5 - 0.17):
        create_box(f"{prefix}_base_{sx:.2f}", (0.12, d, 0.20), (sx, d * 0.30, 0.10), m_trim, col, bevel=0.005)
    return m_wall, m_floor


def _ceiling_panels(prefix, col, w, d, z, count=4, hex_col="#FFFDF2"):
    m = make_mat(f"{prefix}_panel", hex_col, roughness=0.15, emission=3.6)
    for i in range(count):
        y = d * 0.05 + i * (d * 0.55 / max(1, count - 1))
        create_box(f"{prefix}_panel_{i}", (w * 0.22, 0.55, 0.06), (0.0, y, z - 0.05), m, col, bevel=0.02)
    return m


def _window_wall(prefix, col, x, y, z, w=2.6, h=1.9, curtain="#E8E2D6"):
    m_frame = make_mat(f"{prefix}_wfr", "#F2EFE7", roughness=0.40)
    m_glass = make_mat(f"{prefix}_wgl", "#CFEFFF", roughness=0.08, emission=2.4)
    m_cur = make_mat(f"{prefix}_wcur", curtain, roughness=0.75)
    create_box(f"{prefix}_wglass", (w, 0.06, h), (x, y, z), m_glass, col, bevel=0.01)
    create_box(f"{prefix}_wfrt", (w + 0.16, 0.10, 0.10), (x, y, z + h * 0.5), m_frame, col, bevel=0.01)
    create_box(f"{prefix}_wfrb", (w + 0.16, 0.10, 0.10), (x, y, z - h * 0.5), m_frame, col, bevel=0.01)
    create_box(f"{prefix}_wfrl", (0.10, 0.10, h), (x - w * 0.5, y, z), m_frame, col, bevel=0.01)
    create_box(f"{prefix}_wfrr", (0.10, 0.10, h), (x + w * 0.5, y, z), m_frame, col, bevel=0.01)
    create_box(f"{prefix}_wmul", (0.06, 0.08, h), (x, y, z), m_frame, col, bevel=0.005)
    for sx in (-1.0, 1.0):
        create_box(f"{prefix}_wcur_{sx}", (0.16, 0.08, h + 0.3), (x + sx * (w * 0.5 + 0.10), y - 0.06, z), m_cur, col, bevel=0.02)


def build_hospital():
    """Ward: mint walls, glossy vinyl floor, bed, IV stand, monitor, curtain rail."""
    col = make_collection("room_hospital")
    _shell("hs", col, 8.0, 12.0, 3.2, "#E8F4F1", "#DCE8EC")
    _ceiling_panels("hs", col, 8.0, 12.0, 3.2, count=4)
    m_bed = make_mat("hs_bed", "#F4F7FA", roughness=0.42)
    m_sheet = make_mat("hs_sheet", "#BFE3EA", roughness=0.70)
    m_metal = make_mat("hs_metal", "#B9C4CC", roughness=0.22, metallic=0.7)
    m_curtain = make_mat("hs_cur", "#9FD8D0", roughness=0.78)
    m_screen = make_mat("hs_scr", "#123C46", roughness=0.10, emission=1.4)
    m_cross = make_mat("hs_cross", "#E8455A", roughness=0.35, emission=0.5)
    m_white = make_mat("hs_white", "#FFFFFF", roughness=0.40)
    m_dark = make_mat("hs_dark", "#5A6B74", roughness=0.35)
    # bed
    create_box("hs_bedframe", (2.0, 3.0, 0.22), (-1.5, 3.0, 0.55), m_metal, col, bevel=0.04)
    create_box("hs_mattress", (1.9, 2.9, 0.26), (-1.5, 3.0, 0.80), m_bed, col, bevel=0.10)
    create_box("hs_pillow", (1.0, 0.55, 0.20), (-1.5, 1.9, 0.98), m_white, col, bevel=0.09)
    create_box("hs_blanket", (1.9, 1.9, 0.12), (-1.5, 3.5, 0.95), m_sheet, col, bevel=0.06)
    for lx, ly in ((-2.35, 1.6), (-0.65, 1.6), (-2.35, 4.4), (-0.65, 4.4)):
        create_cylinder(f"hs_leg_{lx}_{ly}", 0.055, 0.55, (lx, ly, 0.27), m_metal, col, segs=10)
    create_box("hs_headboard", (2.0, 0.14, 1.0), (-1.5, 1.45, 0.95), m_bed, col, bevel=0.05)
    # IV stand + monitor
    create_cylinder("hs_ivpole", 0.045, 1.85, (0.05, 1.7, 0.92), m_metal, col, segs=10)
    create_box("hs_ivbag", (0.24, 0.10, 0.42), (0.05, 1.7, 1.80), m_sheet, col, bevel=0.05)
    create_box("hs_monitor", (0.55, 0.22, 0.42), (0.95, 2.0, 1.35), m_dark, col, bevel=0.05)
    create_box("hs_monitorscr", (0.44, 0.05, 0.30), (0.95, 1.88, 1.37), m_screen, col, bevel=0.02)
    create_cylinder("hs_monstand", 0.05, 1.15, (0.95, 2.0, 0.57), m_metal, col, segs=10)
    # privacy curtain rail + curtain
    create_box("hs_rail", (0.08, 3.4, 0.08), (-0.30, 3.0, 2.65), m_metal, col, bevel=0.01)
    for i in range(7):
        create_box(f"hs_curt_{i}", (0.06, 0.44, 2.05), (-0.30, 1.5 + i * 0.46, 1.55), m_curtain, col, bevel=0.02)
    # wall details
    create_box("hs_cross_h", (0.50, 0.06, 0.16), (3.75, 4.4, 2.30), m_cross, col, bevel=0.02)
    create_box("hs_cross_v", (0.16, 0.06, 0.50), (3.75, 4.4, 2.30), m_cross, col, bevel=0.02)
    _window_wall("hs", col, 0.0, 9.35, 1.85, w=3.0, h=1.8, curtain="#CFE9E4")
    # bedside cabinet, chair, bin
    create_box("hs_cab", (0.60, 0.55, 0.62), (0.10, 2.6, 0.31), m_bed, col, bevel=0.04)
    create_box("hs_cabtop", (0.66, 0.60, 0.06), (0.10, 2.6, 0.65), m_white, col, bevel=0.02)
    create_box("hs_chairseat", (0.62, 0.62, 0.10), (2.55, 3.4, 0.55), m_curtain, col, bevel=0.04)
    create_box("hs_chairback", (0.62, 0.10, 0.62), (2.55, 3.72, 0.92), m_curtain, col, bevel=0.04)
    create_cylinder("hs_bin", 0.22, 0.55, (2.55, 1.9, 0.27), m_metal, col, segs=12)
    return col


def build_police_station():
    """Front desk, badge wall, notice board, waiting chairs, filing cabinets."""
    col = make_collection("room_police")
    _shell("ps", col, 9.0, 13.0, 3.3, "#DCE4EE", "#C9D3DE")
    _ceiling_panels("ps", col, 9.0, 13.0, 3.3, count=4, hex_col="#F6FAFF")
    m_desk = make_mat("ps_desk", "#8C6A4A", roughness=0.38)
    m_desk2 = make_mat("ps_desk2", "#6E5238", roughness=0.42)
    m_chair = make_mat("ps_chair", "#2F4A6B", roughness=0.55)
    m_metal = make_mat("ps_metal", "#A8B2BC", roughness=0.22, metallic=0.7)
    m_glass = make_mat("ps_glass", "#CFE8F5", roughness=0.08, emission=1.6)
    m_board = make_mat("ps_board", "#2E7D5B", roughness=0.72)
    m_paper = make_mat("ps_paper", "#FFFFFF", roughness=0.60)
    m_badge = make_mat("ps_badge", "#E0B33A", roughness=0.25, emission=0.4)
    m_blue = make_mat("ps_blue", "#1F4E8C", roughness=0.35)
    # reception counter
    create_box("ps_counter", (3.4, 0.75, 1.05), (0.0, 4.2, 0.52), m_desk, col, bevel=0.04)
    create_box("ps_countertop", (3.6, 0.95, 0.10), (0.0, 4.2, 1.10), m_desk2, col, bevel=0.03)
    create_box("ps_counterkick", (3.3, 0.10, 0.16), (0.0, 3.86, 0.08), m_metal, col, bevel=0.01)
    create_box("ps_screen", (0.52, 0.10, 0.34), (0.9, 4.15, 1.32), m_blue, col, bevel=0.03)
    create_box("ps_paperstack", (0.34, 0.26, 0.07), (-1.0, 4.1, 1.18), m_paper, col, bevel=0.01)
    # glass partition behind the desk
    create_box("ps_glass", (3.2, 0.06, 1.5), (0.0, 5.0, 1.85), m_glass, col, bevel=0.01)
    create_box("ps_gframe", (3.3, 0.10, 0.10), (0.0, 5.0, 2.62), m_metal, col, bevel=0.01)
    # badge wall + notice board
    create_box("ps_board", (2.2, 0.08, 1.2), (-3.0, 6.9, 2.05), m_board, col, bevel=0.02)
    for i in range(6):
        create_box(f"ps_notice_{i}", (0.34, 0.04, 0.44), (-3.8 + i * 0.32, 6.82, 2.10 + (i % 2) * 0.28), m_paper, col, bevel=0.005)
    for i in range(4):
        create_box(f"ps_badge_{i}", (0.16, 0.05, 0.22), (1.6 + i * 0.30, 6.9, 2.30), m_badge, col, bevel=0.02)
    # waiting chairs
    for i in range(3):
        x = -2.2 + i * 1.1
        create_box(f"ps_wc_{i}", (0.62, 0.60, 0.10), (x, 8.4, 0.52), m_chair, col, bevel=0.04)
        create_box(f"ps_wb_{i}", (0.62, 0.10, 0.58), (x, 8.70, 0.86), m_chair, col, bevel=0.04)
        create_cylinder(f"ps_wl_{i}", 0.04, 0.48, (x, 8.4, 0.26), m_metal, col, segs=8)
    # filing cabinets + plant
    for i in range(3):
        create_box(f"ps_cab_{i}", (0.72, 0.62, 1.35), (3.5, 5.4 + i * 0.68, 0.67), m_metal, col, bevel=0.03)
        create_box(f"ps_cabh_{i}", (0.20, 0.05, 0.05), (3.5, 5.10 + i * 0.68, 0.95), m_desk2, col, bevel=0.01)
    create_cylinder("ps_pot", 0.24, 0.34, (-3.5, 8.6, 0.17), make_mat("ps_pot", "#B4643C", roughness=0.6), col, segs=12)
    create_sphere("ps_plant", 0.42, (-3.5, 8.6, 0.72), make_mat("ps_leaf", "#3E9E5A", roughness=0.7), col, scale=(1.0, 1.0, 1.25), segs=12, rings=8)
    return col


def build_shop():
    """Convenience store: shelving aisles, product blocks, glowing fridge, till."""
    col = make_collection("room_shop")
    _shell("sh", col, 8.5, 12.0, 3.1, "#F2F4F7", "#D9DEE6")
    _ceiling_panels("sh", col, 8.5, 12.0, 3.1, count=4)
    m_shelf = make_mat("sh_shelf", "#E7EAEF", roughness=0.42)
    m_shelf2 = make_mat("sh_shelf2", "#C9CFD8", roughness=0.45)
    m_fridge = make_mat("sh_fridge", "#BFE8FF", roughness=0.10, emission=2.0)
    m_till = make_mat("sh_till", "#3B4A5A", roughness=0.35)
    m_sign = make_mat("sh_sign", "#FF5C7A", roughness=0.30, emission=1.2)
    goods = ["#FF6B6B", "#FFD93D", "#6BCB77", "#4D96FF", "#FF9F45", "#C77DFF", "#00C2A8"]
    for gi, hexc in enumerate(goods):
        make_mat(f"sh_g{gi}", hexc, roughness=0.45)
    # two shelving aisles
    for aisle, ax in enumerate((-1.9, 1.9)):
        create_box(f"sh_aisle_{aisle}", (0.9, 7.0, 0.12), (ax, 5.2, 0.06), m_shelf2, col, bevel=0.01)
        for level in range(4):
            z = 0.45 + level * 0.62
            create_box(f"sh_shelf_{aisle}_{level}", (0.9, 7.0, 0.08), (ax, 5.2, z), m_shelf, col, bevel=0.01)
            for k in range(14):
                hexc = goods[(k + level + aisle) % len(goods)]
                create_box(f"sh_p_{aisle}_{level}_{k}", (0.16, 0.30, 0.34), (ax - 0.3 + (k % 3) * 0.30, 2.0 + (k // 3) * 1.4, z + 0.22),
                           bpy.data.materials[f"sh_g{(k + level + aisle) % len(goods)}"], col, bevel=0.02)
        create_box(f"sh_end_{aisle}", (0.95, 0.10, 2.55), (ax, 1.65, 1.27), m_shelf2, col, bevel=0.02)
    # fridge wall with glowing doors
    for i in range(4):
        create_box(f"sh_fridge_{i}", (1.1, 0.55, 2.2), (-2.9 + i * 1.25, 9.3, 1.10), m_fridge, col, bevel=0.04)
        create_box(f"sh_fdoor_{i}", (1.0, 0.06, 1.9), (-2.9 + i * 1.25, 9.00, 1.12), m_shelf, col, bevel=0.02)
    # checkout counter + till + sign
    create_box("sh_tillcounter", (2.6, 0.80, 1.00), (2.6, 3.2, 0.50), m_shelf2, col, bevel=0.04)
    create_box("sh_tilltop", (2.8, 1.00, 0.10), (2.6, 3.2, 1.05), m_shelf, col, bevel=0.03)
    create_box("sh_till", (0.46, 0.40, 0.26), (2.4, 3.0, 1.22), m_till, col, bevel=0.03)
    create_box("sh_sign", (1.9, 0.08, 0.42), (2.6, 3.9, 2.35), m_sign, col, bevel=0.03)
    create_box("sh_basket", (0.50, 0.36, 0.26), (3.4, 2.4, 0.14), make_mat("sh_bask", "#2F6BD8", roughness=0.5), col, bevel=0.04)
    _window_wall("sh", col, 0.0, -2.75, 1.70, w=3.6, h=1.6, curtain="#E4E8EE")
    return col


def build_park():
    """Grass, path, trees, bench, lamp posts, hedge and a distant fence."""
    col = make_collection("room_park")
    m_grass = make_mat("pk_grass", "#6FBF5A", roughness=0.85, pattern="grass")
    m_path = make_mat("pk_path", "#CFC6B4", roughness=0.70)
    m_trunk = make_mat("pk_trunk", "#8A5A34", roughness=0.72)
    m_leaf = make_mat("pk_leaf", "#3E9E4F", roughness=0.78)
    m_leaf2 = make_mat("pk_leaf2", "#54B863", roughness=0.78)
    m_bench = make_mat("pk_bench", "#9A6B3E", roughness=0.55)
    m_metal = make_mat("pk_metal", "#3B4A44", roughness=0.30, metallic=0.6)
    m_lamp = make_mat("pk_lamp", "#FFF3C4", roughness=0.20, emission=3.2)
    m_hedge = make_mat("pk_hedge", "#2F7F42", roughness=0.85)
    m_fence = make_mat("pk_fence", "#E6E9EC", roughness=0.45)
    create_box("pk_ground", (30.0, 34.0, 0.2), (0.0, 6.0, -0.1), m_grass, col, bevel=0.0)
    create_box("pk_path", (3.4, 26.0, 0.08), (0.0, 4.0, 0.02), m_path, col, bevel=0.0)
    for i, (tx, ty, s) in enumerate(((-4.2, 3.0, 1.15), (4.6, 5.2, 1.0), (-5.4, 9.0, 1.25), (5.2, 11.5, 1.1))):
        create_cylinder(f"pk_trunk_{i}", 0.24 * s, 2.6 * s, (tx, ty, 1.3 * s), m_trunk, col, segs=10)
        create_sphere(f"pk_can_{i}", 1.5 * s, (tx, ty, 3.1 * s), m_leaf if i % 2 else m_leaf2, col, scale=(1.0, 1.0, 0.85), segs=14, rings=10)
        create_sphere(f"pk_can2_{i}", 1.05 * s, (tx + 0.5, ty - 0.4, 3.7 * s), m_leaf2, col, scale=(1.0, 1.0, 0.9), segs=12, rings=8)
    # bench
    create_box("pk_bench_seat", (2.6, 0.62, 0.12), (-2.6, 7.2, 0.52), m_bench, col, bevel=0.03)
    create_box("pk_bench_back", (2.6, 0.12, 0.62), (-2.6, 7.5, 0.90), m_bench, col, bevel=0.03)
    for sx in (-3.7, -1.5):
        create_box(f"pk_bench_leg_{sx}", (0.10, 0.52, 0.50), (sx, 7.2, 0.25), m_metal, col, bevel=0.01)
    # lamp posts
    for i, (lx, ly) in enumerate(((-3.0, 11.0), (3.2, 2.0))):
        create_cylinder(f"pk_pole_{i}", 0.09, 3.6, (lx, ly, 1.8), m_metal, col, segs=10)
        create_sphere(f"pk_bulb_{i}", 0.24, (lx, ly, 3.62), m_lamp, col, segs=12, rings=8)
    # hedge line + fence
    for i in range(10):
        create_box(f"pk_hedge_{i}", (2.6, 0.9, 0.95), (-11.0 + i * 2.5, 15.0, 0.47), m_hedge, col, bevel=0.10)
    for i in range(12):
        create_box(f"pk_fence_{i}", (0.10, 0.10, 1.10), (-11.0 + i * 2.0, 18.0, 0.55), m_fence, col, bevel=0.01)
    create_box("pk_fence_rail", (24.0, 0.08, 0.10), (0.0, 18.0, 0.95), m_fence, col, bevel=0.01)
    for i in range(7):
        create_sphere(f"pk_bush_{i}", 0.55, (-8.0 + i * 2.8, 12.6, 0.35), m_leaf2, col, scale=(1.3, 1.1, 0.8), segs=10, rings=6)
    return col


def build_office():
    """Open-plan office: desks, monitors, chairs, whiteboard, plant, blinds."""
    col = make_collection("room_office")
    _shell("of", col, 9.0, 12.0, 3.1, "#EDEFF3", "#B9C0CB")
    _ceiling_panels("of", col, 9.0, 12.0, 3.1, count=4)
    m_desk = make_mat("of_desk", "#F0F2F5", roughness=0.35)
    m_leg = make_mat("of_leg", "#8A94A0", roughness=0.30, metallic=0.6)
    m_chair = make_mat("of_chair", "#2C3A4C", roughness=0.55)
    m_screen = make_mat("of_screen", "#16283C", roughness=0.10, emission=1.1)
    m_board = make_mat("of_board", "#FBFBFB", roughness=0.25)
    m_leaf = make_mat("of_leaf", "#3E9E5A", roughness=0.75)
    for i, (dx, dy) in enumerate(((-2.3, 4.0), (2.3, 4.0), (-2.3, 7.6), (2.3, 7.6))):
        create_box(f"of_desk_{i}", (2.0, 1.1, 0.09), (dx, dy, 0.74), m_desk, col, bevel=0.02)
        for lx in (-0.85, 0.85):
            create_box(f"of_dleg_{i}_{lx}", (0.09, 0.09, 0.72), (dx + lx, dy, 0.36), m_leg, col, bevel=0.01)
        create_box(f"of_mon_{i}", (0.70, 0.09, 0.44), (dx, dy - 0.28, 1.02), m_screen, col, bevel=0.02)
        create_box(f"of_monbase_{i}", (0.26, 0.16, 0.06), (dx, dy - 0.28, 0.81), m_leg, col, bevel=0.01)
        create_box(f"of_seat_{i}", (0.62, 0.62, 0.10), (dx, dy - 0.95, 0.50), m_chair, col, bevel=0.04)
        create_box(f"of_seatback_{i}", (0.62, 0.10, 0.66), (dx, dy - 1.25, 0.86), m_chair, col, bevel=0.04)
        create_cylinder(f"of_seatpole_{i}", 0.06, 0.46, (dx, dy - 0.95, 0.23), m_leg, col, segs=8)
    # whiteboard + marker tray
    create_box("of_wb", (3.0, 0.07, 1.5), (0.0, 10.4, 1.95), m_board, col, bevel=0.02)
    create_box("of_wbtray", (3.0, 0.12, 0.06), (0.0, 10.34, 1.18), m_leg, col, bevel=0.01)
    for i in range(3):
        create_box(f"of_marker_{i}", (0.14, 0.05, 0.05), (-0.8 + i * 0.34, 10.30, 1.23),
                   make_mat(f"of_mk{i}", ["#E8455A", "#2F6BD8", "#2E9E5B"][i], roughness=0.4), col, bevel=0.01)
    _window_wall("of", col, -3.6, 7.0, 1.85, w=4.0, h=1.7, curtain="#DDE3EA")
    create_cylinder("of_pot", 0.26, 0.36, (3.7, 2.4, 0.18), make_mat("of_pot", "#B4643C", roughness=0.6), col, segs=12)
    create_sphere("of_plant", 0.46, (3.7, 2.4, 0.80), m_leaf, col, scale=(1.0, 1.0, 1.3), segs=12, rings=8)
    for i in range(3):
        create_box(f"of_cab_{i}", (0.70, 0.60, 1.20), (-3.9, 3.0 + i * 0.66, 0.60), m_desk, col, bevel=0.03)
    return col


def build_house():
    """Living room: sofa, coffee table, TV unit, rug, bookshelf, warm lamp."""
    col = make_collection("room_house")
    _shell("hh", col, 8.0, 11.0, 2.9, "#F6E7D2", "#B98A5C")
    _ceiling_panels("hh", col, 8.0, 11.0, 2.9, count=3, hex_col="#FFF6E2")
    m_sofa = make_mat("hh_sofa", "#3E6E8E", roughness=0.78)
    m_sofa2 = make_mat("hh_sofa2", "#345C78", roughness=0.78)
    m_wood = make_mat("hh_wood", "#8A5A34", roughness=0.55)
    m_wood2 = make_mat("hh_wood2", "#6E4526", roughness=0.58)
    m_rug = make_mat("hh_rug", "#C4553F", roughness=0.85)
    m_tv = make_mat("hh_tv", "#141A22", roughness=0.12, emission=0.6)
    m_lamp = make_mat("hh_lamp", "#FFE9B0", roughness=0.25, emission=2.6)
    m_book = make_mat("hh_book", "#2E9E5B", roughness=0.6)
    m_curtain = make_mat("hh_cur", "#E8D8BC", roughness=0.80)
    # sofa
    create_box("hh_sofa_seat", (3.4, 1.30, 0.42), (0.0, 5.6, 0.36), m_sofa, col, bevel=0.10)
    create_box("hh_sofa_back", (3.4, 0.34, 0.90), (0.0, 6.30, 0.80), m_sofa2, col, bevel=0.10)
    for sx in (-1.68, 1.68):
        create_box(f"hh_sofa_arm_{sx}", (0.34, 1.30, 0.66), (sx, 5.6, 0.60), m_sofa2, col, bevel=0.10)
    for sx in (-0.85, 0.85):
        create_box(f"hh_cushion_{sx}", (0.62, 0.20, 0.52), (sx, 6.02, 0.72), m_sofa, col, bevel=0.08)
    # coffee table + rug
    create_box("hh_rug", (4.2, 3.0, 0.04), (0.0, 4.0, 0.03), m_rug, col, bevel=0.0)
    create_box("hh_ctable", (2.2, 1.10, 0.10), (0.0, 4.0, 0.52), m_wood, col, bevel=0.03)
    for lx, ly in ((-0.95, 3.6), (0.95, 3.6), (-0.95, 4.4), (0.95, 4.4)):
        create_box(f"hh_ctleg_{lx}_{ly}", (0.10, 0.10, 0.50), (lx, ly, 0.25), m_wood2, col, bevel=0.01)
    create_box("hh_mug", (0.16, 0.16, 0.18), (0.55, 4.1, 0.66), make_mat("hh_mug", "#FFFFFF", roughness=0.35), col, bevel=0.04)
    create_box("hh_books", (0.44, 0.30, 0.10), (-0.60, 4.0, 0.62), m_book, col, bevel=0.02)
    # TV unit + TV
    create_box("hh_unit", (2.8, 0.55, 0.55), (0.0, 2.35, 0.28), m_wood, col, bevel=0.04)
    create_box("hh_tv", (2.2, 0.10, 1.25), (0.0, 2.20, 1.30), m_tv, col, bevel=0.03)
    create_box("hh_tvstand", (0.30, 0.20, 0.16), (0.0, 2.30, 0.60), m_wood2, col, bevel=0.02)
    # bookshelf
    create_box("hh_shelf", (1.6, 0.40, 2.10), (-3.1, 5.4, 1.05), m_wood, col, bevel=0.04)
    for level in range(4):
        create_box(f"hh_shelflv_{level}", (1.5, 0.34, 0.06), (-3.1, 5.4, 0.28 + level * 0.55), m_wood2, col, bevel=0.01)
        for k in range(5):
            create_box(f"hh_bk_{level}_{k}", (0.10, 0.24, 0.34), (-3.7 + k * 0.28, 5.4, 0.50 + level * 0.55),
                       make_mat(f"hh_bkm{level}{k}", ["#C4553F", "#2E9E5B", "#2F6BD8", "#E0B33A", "#8A5AC4"][k], roughness=0.6),
                       col, bevel=0.01)
    # floor lamp
    create_cylinder("hh_lampbase", 0.22, 0.06, (2.9, 5.9, 0.03), m_wood2, col, segs=12)
    create_cylinder("hh_lamppole", 0.05, 1.70, (2.9, 5.9, 0.88), m_wood2, col, segs=8)
    create_sphere("hh_lampshade", 0.30, (2.9, 5.9, 1.78), m_lamp, col, scale=(1.0, 1.0, 0.85), segs=14, rings=8)
    _window_wall("hh", col, 0.0, 8.35, 1.60, w=3.0, h=1.6, curtain="#E8D8BC")
    return col


# ---------------------------------------------------------------- medieval ----
def _prism(name, w, d, h, loc, mat, col):
    """Triangular gable block: w wide (X), d deep (Y), h tall, base at loc."""
    bm = bmesh.new()
    pts = [bm.verts.new((x, y, z)) for y in (-d / 2, d / 2)
           for x, z in ((-w / 2, 0.0), (w / 2, 0.0), (0.0, h))]
    for face in ((0, 1, 2), (5, 4, 3), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)):
        bm.faces.new([pts[i] for i in face])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = loc
    return link_obj(obj, col)


VILLAGE_LAMPS = [(side * 3.33, y, 2.4) for y in (2.4, 9.6, 17.4, 24.5) for side in (-1, 1)]


def light_village(on: bool) -> None:
    """Windows and street lanterns glow, or go black."""
    lit = bpy.data.materials.get("md_glass")
    black = make_mat("unlit_glass", "#131A2B", roughness=0.3, pattern="solid")
    old, new = (black, lit) if on else (lit, black)
    if lit is not None and old.users:
        old.user_remap(new)


def moonlight(scene, cam, col) -> list:
    """The moon painted on the sky (town_realism.sky_texture), when nothing stands in front of it."""
    sky = next((o for o in col.objects if o.name.startswith("md_sky")), None)
    pivot = bpy.data.objects.get(f"{col.name}_sky_pivot")
    at = Vector((5.4, 51.5, 21.6))
    if sky is None:
        return []
    if pivot is not None:
        at = pivot.matrix_world @ at
    start = cam.matrix_world.translation
    ray = at - start
    hit, _p, _n, _i, obj, _m = scene.ray_cast(bpy.context.evaluated_depsgraph_get(), start, ray.normalized(), distance=ray.length)
    return [] if hit and not obj.name.startswith(("md_sky", "md_cloud")) else [(at, 8.0, 0.7, (0.60, 0.75, 1.0))]


def lamps_in_frame(scene, cam, lamps: list) -> list:
    """Lamps as the camera sees them, for nightlight.py: [x, y, reach, strength, r, g, b], sizes as a share of the width."""
    from bpy_extras.object_utils import world_to_camera_view
    bpy.context.view_layer.update()
    out = []
    for at, reach, strength, colour in lamps:
        x, y, depth = world_to_camera_view(scene, cam, Vector(at))
        size = reach * cam.data.lens / cam.data.sensor_width / max(0.1, depth)
        out.append([round(v, 4) for v in (x, 1.0 - y, size, strength if depth > 0.4 else 0.0, *colour)])
    return out


# (side, y): the doors the "door_*" slots walk into.
VILLAGE_DOORS = {"door_left": (-1, 4.0), "door_right": (1, 5.0),
                 "door_far_left": (-1, 12.0), "door_far_right": (1, 13.0),
                 "door_barn": (-1, 21.0)}


def _scatter_mesh(name, mat, count, kind, seed):
    """One shared mesh of many leaves (on a unit ball) or grass blades (in a unit disc)."""
    rng = random.Random(seed)
    verts, faces = [], []
    for _ in range(count):
        if kind == "leaf":
            d = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
            c = d * rng.uniform(0.78, 1.12)
            a = d.orthogonal().normalized()
            a.rotate(Matrix.Rotation(rng.uniform(0, 6.28), 3, d))
            a = (a + d * rng.uniform(-0.5, 0.5)).normalized()
            b = d.cross(a).normalized()
            pts = (c + a * 0.24, c + b * 0.12, c - a * 0.24, c - b * 0.12)
        else:  # blade
            base = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), 0.0))
            tip = base + Vector((rng.uniform(-0.35, 0.35), rng.uniform(-0.35, 0.35), rng.uniform(0.6, 1.3)))
            w = Vector((0.09, 0.0, 0.0))
            pts = (base - w, base + w, tip)
        n = len(verts)
        verts.extend(pts)
        faces.append(tuple(range(n, n + len(pts))))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(v) for v in verts], [], faces)
    mesh.materials.append(mat)
    return mesh


def _instance(name, mesh, col, at, scale=(1.0, 1.0, 1.0), rot=0.0):
    obj = bpy.data.objects.new(name, mesh)
    obj.location, obj.scale, obj.rotation_euler = at, scale, (0.0, 0.0, rot)
    obj.visible_shadow = False
    return link_obj(obj, col)


def _mesh_bird(name, mat):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, 0.12, 0), (0, -0.1, 0), (-0.55, 0, 0.18), (0.55, 0, 0.18)], [], [(0, 1, 2), (1, 0, 3)])
    mesh.materials.append(mat)
    return mesh


def animate_village(col, clock: float, time_of_day: str = "day"):
    """Drifting chimney smoke and a small flock of birds."""
    for obj in col.objects:
        home = obj.get("home")
        if home is None:
            continue
        x, y, z, phase = home
        if obj.name.startswith("md_flag_"):
            obj.rotation_euler = (0.35 * math.sin(clock * 4.0 + phase), 0.18 * math.sin(clock * 2.7 + phase), 0.0)
        elif obj.name.startswith("md_fly_"):
            obj.location = (x + 0.5 * math.sin(clock * 0.9 + phase), y + 0.6 * math.cos(clock * 0.7 + phase),
                            z + 0.25 * math.sin(clock * 2.1 + phase))
            obj.scale = (0.2, 0.2, 0.2 * math.sin(clock * 14.0 + phase))
            obj.hide_render = obj.hide_viewport = time_of_day in ("night", "sunset")
        elif obj.name.startswith("md_smoke_"):
            age = (clock * 0.22 + phase) % 1.0
            obj.location = (x + 0.9 * age + 0.16 * math.sin(phase * 40.0), y, z + 2.6 * age)
            obj.scale = (0.5 + 1.2 * age,) * 3 if age < 0.85 else ((1.0 - age) * 10.0,) * 3
        elif obj.name.startswith("md_bird_"):
            obj.location = ((x + 1.6 * clock + 14.0) % 28.0 - 14.0, y, z + 0.35 * math.sin(clock * 1.3 + phase))
            obj.scale = (1.0, 1.0, math.sin(clock * 9.0 + phase * 3.0))


def add_ground_shadow(rig):
    """Soft contact shadow so characters stand on the ground instead of floating."""
    mat = bpy.data.materials.get("contact_shadow")
    if mat is None:
        mat = make_mat("contact_shadow", "#15100C", roughness=1.0)
        mat.diffuse_color = (*mat.diffuse_color[:3], 0.34)
    for i, r in enumerate((0.72, 0.55, 0.38)):  # stacked discs give a soft edge
        mesh = bpy.data.meshes.new(f"{rig['name']}_contact{i}")
        pts = [(r * math.cos(a * math.tau / 24), 0.7 * r * math.sin(a * math.tau / 24), 0.075 + i * 0.004)
               for a in range(24)]
        mesh.from_pydata(pts, [], [tuple(range(24))])
        mesh.materials.append(mat)
        obj = link_obj(bpy.data.objects.new(mesh.name, mesh), rig["col"])
        obj.parent = rig["root"]


def build_medieval_town():
    col = bpy.data.collections.new("room_medieval_town")
    bpy.context.scene.collection.children.link(col)
    rng = random.Random(7)
    mat = lambda n, c, r=0.75, e=0.0: make_mat(f"md_{n}", c, roughness=r, emission=e)
    grass, dirt, stone = mat("grass", "#4E9A43"), mat("dirt", "#9A7B55"), mat("stone", "#8D8A84")
    iron, trim = mat("iron", "#2B2B2E", 0.4), mat("trim", "#F4F1EA", 0.6)
    wood, beam, straw = mat("wood", "#8A5A33"), mat("beam", "#4A3020"), mat("straw", "#D9B35B")
    glass, red = mat("glass", "#FFD98A", 0.3, 1.2), mat("barnred", "#9E3B2E")
    walls = [mat(f"plaster{i}", c) for i, c in enumerate(("#EFE3C6", "#E8D2B0", "#F4EBDD"))]
    roofs = [mat(f"roof{i}", c) for i, c in enumerate(("#A4452F", "#5B6B8A", "#7A5230"))]
    leaves = [mat(f"leafy{i}", c) for i, c in enumerate(("#3FA34D", "#2F8F46", "#6BBF59"))]
    blooms = [mat(f"bloom{i}", c, 0.5) for i, c in enumerate(("#FF6F91", "#FFD166", "#F4F1EA"))]

    def box(n, size, at, m, rot=(0.0, 0.0, 0.0), bevel=0.03):
        return create_box(f"md_{n}", size, at, m, col, bevel=bevel, rotation=rot)

    def ball(n, r, at, m, squash=1.0):
        create_sphere(f"md_{n}", r, at, m, col, scale=(1.0, 1.0, squash), segs=12, rings=8)

    clumps = [_scatter_mesh(f"md_clump{i}", leaves[i], 150, "leaf", 100 + i) for i in range(3)]
    blades = [_scatter_mesh(f"md_blades{i}", leaves[i], 28, "blade", 200 + i) for i in range(3)]

    def foliage(n, r, at, i, squash=1.0):
        ball(f"core_{n}", r * 0.68, at, leaves[i], squash)
        _instance(f"md_fol_{n}", clumps[i], col, at, (r, r, r * squash), rng.uniform(0, 6.28))

    def tree(n, x, y, k):
        create_cylinder(f"md_trunk_{n}", 0.2 * k, 2.1 * k, (x, y, 1.05 * k), beam, col, segs=8)
        m = rng.randrange(3)
        for j, (dx, dz) in enumerate(((-1, 1), (1, 1))):  # forked branches
            create_cylinder(f"md_branch_{n}_{j}", 0.08 * k, 1.1 * k, (x + dx * 0.33 * k, y, 2.25 * k), beam, col,
                            segs=6, rotation=(0.0, dx * 0.65, 0.0))
        for j, (dx, dy, dz, r) in enumerate(((0.0, 0.0, 3.0, 1.0), (-0.75, 0.1, 2.6, 0.7), (0.75, -0.1, 2.65, 0.72),
                                             (0.1, -0.5, 2.8, 0.65), (0.05, 0.1, 3.75, 0.7))):
            foliage(f"crown_{n}_{j}", r * k, (x + dx * k, y + dy * k, dz * k), m, 0.9)

    def roof(n, x, y, z, w, d, rise, m):
        _prism(f"md_roof_{n}", w + 0.7, d + 0.5, rise, (x, y, z), m, col)
        half, rows = (w + 0.7) / 2, 7
        tilt = math.atan2(rise, half)
        length = math.hypot(half, rise) / rows
        for sd in (-1, 1):  # overlapping courses of shingles
            for r in range(rows):
                f = (r + 0.5) / rows
                box(f"tile_{n}_{sd}_{r}", (length * 1.05, d + 0.62, 0.09),
                    (x + sd * half * (1 - f), y, z + rise * f + 0.07), m, rot=(0.0, sd * (tilt - 0.09), 0.0),
                    bevel=0.025)
        box(f"ridge_{n}", (0.24, d + 0.7, 0.18), (x, y, z + rise + 0.08), beam)
        for sd in (-1, 1):  # timber bargeboards framing the gable
            box(f"barge_{n}_{sd}", (math.hypot(half, rise), 0.14, 0.18),
                (x + sd * half / 2, y - d / 2 - 0.3, z + rise / 2), beam, rot=(0.0, sd * tilt, 0.0))

    def house(n, side, y, body_mat, roof_mat, barn=False):
        w, d, h = (5.0, 5.4, 3.6) if barn else (4.6, 4.4, 3.1)
        x = side * (5.6 + w / 2)
        front = side * 5.6  # the wall that faces the street
        box(f"house_{n}", (w, d, h), (x, y, h / 2), body_mat)
        box(f"base_{n}", (w + 0.15, d + 0.15, 0.4), (x, y, 0.2), stone)
        roof(n, x, y, h, w, d, 2.4 if barn else 2.0, roof_mat)
        for dy in (-d / 2, 0.0, d / 2):
            box(f"post_{n}_{dy}", (0.14, 0.18, h), (front - side * 0.03, y + dy, h / 2), beam)
        for z in (h - 0.1, h * 0.62):
            box(f"rail_{n}_{z:.1f}", (0.14, d, 0.14), (front - side * 0.03, y, z), beam)
        dw, dh = (2.0, 2.6) if barn else (1.25, 2.35)
        box(f"doorway_{n}", (0.08, dw, dh), (front - side * 0.05, y, dh / 2), beam, bevel=0.0)
        # The door hangs on a hinge so the render loop can swing it open.
        hinge = create_empty(f"md_hinge_{n}", (front - side * 0.14, y - dw / 2, 0.0), col=col)
        create_box(f"md_door_{n}", (0.1, dw - 0.06, dh - 0.05), (0.0, dw / 2, dh / 2), red if barn else wood,
                   col, bevel=0.02, parent=hinge)
        hinge["side"], hinge["door_y"] = side, y
        face = -side * 0.07  # just proud of the door, toward the street

        def on_door(tag, size, at, m, rx=0.0):
            create_box(f"md_dd_{n}_{tag}", size, at, m, col, bevel=0.01, parent=hinge, rotation=(rx, 0.0, 0.0))

        for j in range(1, 5):
            on_door(f"gap{j}", (0.03, 0.025, dh - 0.12), (face, j * (dw - 0.06) / 5, dh / 2), beam)
        for j, z in enumerate((0.35, dh - 0.4)):
            on_door(f"band{j}", (0.05, dw - 0.14, 0.14), (face, dw / 2, z), trim if barn else iron)
        on_door("knob", (0.14, 0.12, 0.12), (face * 1.6, dw * 0.82, dh * 0.48), iron)
        if barn:  # the classic crossed barn-door braces
            run, up = dw - 0.2, dh - 0.9
            for j, sg in enumerate((-1, 1)):
                on_door(f"x{j}", (0.06, math.hypot(run, up), 0.13), (face * 1.2, dw / 2, dh / 2), trim,
                        rx=sg * math.atan2(up, run))
            box(f"loft_{n}", (1.0, 0.1, 0.9), (x, y - d / 2 - 0.03, h + 0.55), beam)
            for sg in (-1, 1):
                box(f"loftx_{n}_{sg}", (1.25, 0.06, 0.1), (x, y - d / 2 - 0.1, h + 0.55), trim,
                    rot=(0.0, sg * 0.73, 0.0))
        box(f"step_{n}", (0.7, dw + 0.4, 0.14), (front - side * 0.4, y, 0.07), stone)
        for dy in (-1.5, 1.5):
            box(f"window_{n}_{dy}", (0.1, 0.8, 0.8), (front - side * 0.08, y + dy, 1.8), glass)
            for tag, size, dz, oy in (("top", (0.1, 0.96, 0.09), 0.44, 0), ("bot", (0.16, 1.0, 0.09), -0.44, 0),
                                      ("l", (0.1, 0.09, 0.9), 0, -0.44), ("r", (0.1, 0.09, 0.9), 0, 0.44),
                                      ("mv", (0.06, 0.05, 0.8), 0, 0), ("mh", (0.06, 0.8, 0.05), 0, 0)):
                box(f"frame_{n}_{dy}_{tag}", size, (front - side * 0.14, y + dy + oy, 1.8 + dz), beam, bevel=0.01)
            for sg in (-1, 1):
                box(f"shutter_{n}_{dy}_{sg}", (0.08, 0.34, 0.88), (front - side * 0.1, y + dy + sg * 0.66, 1.8), wood)
            box(f"flowerbox_{n}_{dy}", (0.3, 0.9, 0.2), (front - side * 0.18, y + dy, 1.3), wood)
            for j in range(3):
                ball(f"bloom_{n}_{dy}_{j}", 0.13, (front - side * 0.22, y + dy - 0.28 + j * 0.28, 1.48),
                     blooms[j])
        # braces and framing on the gable end the camera sees
        for sg in (-1, 1):
            box(f"gbrace_{n}_{sg}", (1.9, 0.08, 0.13), (x + sg * w * 0.26, y - d / 2 - 0.04, h * 0.72), beam,
                rot=(0.0, sg * 0.72, 0.0))
            box(f"gpost_{n}_{sg}", (0.16, 0.1, h), (x + sg * (w / 2 - 0.08), y - d / 2 - 0.04, h / 2), beam)
        box(f"grail_{n}", (w, 0.1, 0.14), (x, y - d / 2 - 0.04, h - 0.1), beam)
        for tag, size, dx, dz in (("v", (0.07, 0.08, 0.9), 0, 0), ("h", (0.9, 0.08, 0.07), 0, 0),
                                  ("s", (1.1, 0.14, 0.1), 0, -0.5)):
            box(f"gframe_{n}_{tag}", size, (x + dx, y - d / 2 - 0.08, 2.0 + dz), beam, bevel=0.01)
        # gable window facing down the street, toward the camera
        box(f"gable_{n}", (0.9, 0.1, 0.9), (x, y - d / 2 - 0.02, 2.0), glass)
        if not barn:
            box(f"chimney_{n}", (0.5, 0.5, 1.6), (x + side * 0.9, y, h + 1.5), stone)

    box("ground", (200.0, 120.0, 0.3), (0.0, 30.0, -0.17), grass, bevel=0.0)
    box("road", (6.4, 70.0, 0.06), (0.0, 20.0, 0.0), dirt, bevel=0.0)
    if not _USE_TEXTURES:
        stones = []
        for i, c in enumerate(("#8D8A84", "#7E786F", "#9B968C", "#85796A")):
            create_sphere(f"md_cobble_src{i}", 1.0, (0.0, 0.0, -2.0), mat(f"stone{i}", c), col, segs=8, rings=5)
            src = col.objects[f"md_cobble_src{i}"]
            stones.append(src.data)
            bpy.data.objects.remove(src)
        for row in range(78):
            for k in range(11):
                x = -2.9 + k * 0.56 + (row % 2) * 0.28 + rng.uniform(-0.08, 0.08)
                _instance(f"md_cob_{row}_{k}", stones[rng.randrange(4)], col,
                          (x, -6.0 + row * 0.42 + rng.uniform(-0.05, 0.05), 0.01),
                          (rng.uniform(0.27, 0.35), rng.uniform(0.21, 0.27), rng.uniform(0.05, 0.075)),
                          rng.uniform(-0.6, 0.6))
    for i, (side, y) in enumerate(((-1, 4.0), (1, 5.0), (-1, 12.0), (1, 13.0))):
        house(i, side, y, walls[i % 3], roofs[i % 3])
    house("barn_a", -1, 21.0, red, roofs[2], barn=True)
    house("barn_b", 1, 22.0, wood, roofs[0], barn=True)
    for i, (x, y, k) in enumerate(((-4.5, 26.0, 1.25), (4.5, 27.0, 1.25), (0.0, 34.0, 1.35))):  # houses closing the far end
        parts = stage_props.FRAME + stage_props.HOUSE + [(p[0], p[1], (p[2][0] - 0.65, *p[2][1:]), *p[3:]) for p in stage_props.BIG_PARTS["door.leaf"]]
        stage_props.build_parts(sys.modules[__name__], parts, col, f"md_far_{i}", at=(x, y, 0.0), scale=k,
                                swap={"@plaster0": f"@plaster{i}", "@roof0": f"@roof{i}"})

    # well, hay, crates, barrels, fences
    create_cylinder("md_well", 0.75, 0.8, (-4.4, 8.4, 0.4), stone, col, segs=14)
    create_cylinder("md_well_water", 0.6, 0.06, (-4.4, 8.4, 0.81), mat("water", "#3B6E8F", 0.15), col, segs=14)
    for i in range(14):  # ring of coping stones
        a = i * math.tau / 14
        box(f"cope_{i}", (0.34, 0.22, 0.16), (-4.4 + 0.72 * math.cos(a), 8.4 + 0.72 * math.sin(a), 0.86), stone,
            rot=(0.0, 0.0, a + math.pi / 2))
    box("well_axle", (1.4, 0.09, 0.09), (-4.4, 8.4, 1.75), wood)
    box("well_rope", (0.035, 0.035, 0.55), (-4.4, 8.4, 1.47), straw)
    create_cylinder("md_well_bucket", 0.18, 0.28, (-4.4, 8.4, 1.1), wood, col, segs=10, radius_top=0.22)
    for dx in (-0.65, 0.65):
        box(f"well_post_{dx}", (0.12, 0.12, 1.7), (-4.4 + dx, 8.4, 1.2), beam)
    roof("well", -4.4, 8.4, 2.0, 1.2, 1.1, 0.6, roofs[0])
    for i, (x, y) in enumerate(((4.4, 18.4), (4.9, 19.5), (-4.6, 16.6))):
        create_cylinder(f"md_hay_{i}", 0.6, 1.0, (x, y, 0.6), straw, col, segs=12,
                        rotation=(0.0, math.pi / 2, 0.4 * i))
    for i, (x, y) in enumerate(((4.7, 8.6), (5.0, 9.4), (-5.0, 1.0), (4.9, 1.6))):
        create_cylinder(f"md_barrel_{i}", 0.36, 0.9, (x, y, 0.45), wood, col, segs=12)
        for j, z in enumerate((0.16, 0.74)):
            create_cylinder(f"md_hoop_{i}_{j}", 0.38, 0.07, (x, y, z), iron, col, segs=12)

    # greenery: trees between and behind the houses, shrubs and tufts by the road
    n = 0
    for side in (-1, 1):
        for y in (0.0, 8.5, 16.8, 27.0):
            tree(n, side * rng.uniform(6.6, 7.6), y + side * 0.4, rng.uniform(0.85, 1.1)); n += 1
        for i in range(14):
            tree(n, side * rng.uniform(13.0, 24.0), -2.0 + i * 3.4, rng.uniform(1.1, 1.7)); n += 1
        for i in range(24):
            r = rng.uniform(0.22, 0.48)
            foliage(f"shrub_{side}_{i}", r, (side * rng.uniform(3.7, 5.0), -3.0 + i * 1.25, r * 0.6), i % 3, 0.8)
        for i in range(150):  # grass, with a flower here and there
            x, y = side * rng.uniform(3.2, 5.6), rng.uniform(-5.0, 26.0)
            _instance(f"md_tuft_{side}_{i}", blades[i % 3], col, (x, y, 0.0), (0.17, 0.17, rng.uniform(0.18, 0.32)))
            if i % 7 == 0:
                ball(f"wild_{side}_{i}", 0.06, (x, y, 0.27), blooms[i % 3])
    for i in range(30):
        tree(n, -34.0 + i * 2.35, 43.0 + rng.uniform(-1.5, 2.5), rng.uniform(1.3, 2.0)); n += 1

    # market stall, handcart and lanterns along the street
    cloth = mat("cloth", "#B8402F")
    for dy in (-1.1, 1.1):
        for dx in (-0.6, 0.6):
            box(f"stall_post_{dx}_{dy}", (0.1, 0.1, 2.3), (4.7 + dx, 11.0 + dy, 1.15), beam)
    for i in range(8):  # striped awning
        box(f"awning_{i}", (1.7, 0.32, 0.07), (4.6, 9.88 + i * 0.32, 2.35), cloth if i % 2 else trim,
            rot=(0.0, -0.22, 0.0))
    box("stall_table", (1.1, 2.3, 0.12), (4.6, 11.0, 0.95), wood)
    for i in range(36):
        ball(f"produce_{i}", 0.11, (4.25 + (i % 4) * 0.22, 10.15 + (i // 4) * 0.21, 1.1),
             (blooms[0], blooms[1], leaves[0])[(i // 12) % 3])
    box("cart_bed", (1.2, 1.9, 0.12), (-4.5, 5.9, 0.75), wood)
    for sg in (-1, 1):
        box(f"cart_side_{sg}", (0.08, 1.9, 0.4), (-4.5 + sg * 0.58, 5.9, 1.0), wood)
        wx = -4.5 + sg * 0.72
        create_cylinder(f"md_wheel_{sg}", 0.52, 0.1, (wx, 5.9, 0.52), beam, col, segs=16,
                        rotation=(0.0, math.pi / 2, 0.0))
        create_cylinder(f"md_hub_{sg}", 0.13, 0.16, (wx, 5.9, 0.52), iron, col, segs=10,
                        rotation=(0.0, math.pi / 2, 0.0))
        box(f"shaft_{sg}", (0.08, 1.2, 0.08), (-4.5 + sg * 0.4, 4.5, 0.6), beam, rot=(-0.22, 0.0, 0.0))
    for i in range(7):
        ball(f"sack_{i}", 0.27, (-4.75 + (i % 2) * 0.48, 5.3 + i * 0.2, 1.08), straw, 0.75)
    for i, y in enumerate((2.4, 9.6, 17.4, 24.5)):
        for side in (-1, 1):
            x = side * 3.75
            box(f"lamp_post_{i}_{side}", (0.13, 0.13, 2.7), (x, y, 1.35), beam)
            box(f"lamp_arm_{i}_{side}", (0.5, 0.08, 0.08), (x - side * 0.2, y, 2.65), beam)
            box(f"lantern_{i}_{side}", (0.24, 0.24, 0.32), (x - side * 0.42, y, 2.4), glass)
            box(f"lantern_cap_{i}_{side}", (0.34, 0.34, 0.08), (x - side * 0.42, y, 2.6), iron)

    # mountains beyond the castle
    rock, snow = mat("mountain", "#6F82A0", 0.95), mat("snow", "#E8EEF6", 0.9)
    for i, (x, h) in enumerate(((-30.0, 17.0), (-17.0, 12.0), (-2.0, 15.0), (19.0, 19.0), (34.0, 13.0))):
        _prism(f"md_mount_{i}", h * 1.8, 0.6, h, (x, 50.0 + i * 0.12, 0.0), rock, col)
        _prism(f"md_cap_{i}", h * 0.504, 0.6, h * 0.28, (x, 49.9 + i * 0.12, h * 0.72), snow, col)

    # chimney smoke and birds (moved every frame by animate_village)
    smoke = mat("smoke", "#C9CCD4", 1.0)
    smoke.diffuse_color = (*smoke.diffuse_color[:3], 0.22)  # see-through, so puffs blend into a plume
    for c, (side, y) in enumerate(((-1, 4.0), (1, 5.0), (-1, 12.0), (1, 13.0))):
        for j in range(14):  # many overlapping puffs read as one plume
            ball(f"smoke_{c}_{j}", 0.34, (side * 8.8, y, 5.5), smoke, 0.85)
            col.objects[f"md_smoke_{c}_{j}"]["home"] = (side * 8.8, y, 5.4, j / 14.0)
    ink = mat("bird", "#2E2A28", 0.9)
    for i in range(6):
        wing = _mesh_bird(f"md_bird_{i}", ink)
        obj = link_obj(bpy.data.objects.new(f"md_bird_{i}", wing), col)
        obj["home"] = (-7.0 + i * 1.3, 30.0 + (i % 3) * 2.0, 9.0 + (i % 2) * 0.9, i * 0.7)

    flags = [mat(f"flag{i}", c) for i, c in enumerate(("#B8402F", "#F4F1EA", "#3D6FA8", "#D9A52E"))]
    for row, y in enumerate((7.0, 15.0, 22.0)):  # bunting strung across the street
        for i in range(17):
            x = -4.0 + i * 0.5
            sag = 0.55 * (1.0 - (x / 4.0) ** 2)
            mesh = bpy.data.meshes.new(f"md_flag_{row}_{i}")
            mesh.from_pydata([(-0.16, 0, 0), (0.16, 0, 0), (0.0, 0, -0.36)], [], [(0, 1, 2)])
            mesh.materials.append(flags[(i + row) % 4])
            flag = link_obj(bpy.data.objects.new(mesh.name, mesh), col)
            flag.location = (x, y, 3.9 - sag)
            flag["home"] = (x, y, 3.9 - sag, i * 0.6 + row)
        box(f"rope_{row}", (8.0, 0.03, 0.03), (0.0, y, 3.62), beam, bevel=0.0)
    for i in range(7):
        obj = link_obj(bpy.data.objects.new(f"md_fly_{i}", _mesh_bird(f"md_fly_{i}", flags[(i * 3) % 4])), col)
        obj.scale = (0.2, 0.2, 0.2)
        obj["home"] = ((-1) ** i * (3.6 + (i % 3) * 0.4), 1.5 + i * 2.6, 0.9 + (i % 3) * 0.3, i * 1.3)

    sky = make_mat("md_sky", "#8FD3FF", roughness=0.9)
    box("sky", (500.0, 0.6, 500.0), (0.0, 52.0, 15.0), sky, bevel=0.0)
    # Huge slabs casting shadows leave diagonal bands across the frame.
    for slab in ("md_sky", "md_ground", "md_road"):
        col.objects[slab].visible_shadow = False
    cloud = mat("cloud", "#FFFFFF", 0.95)
    for i, (x, z, w) in enumerate(((-16.0, 17.0, 7.0), (-3.0, 21.0, 9.0), (12.0, 16.0, 6.0), (22.0, 23.0, 8.0))):
        for j, (dx, dz, r) in enumerate(((0.0, 0.05, 0.30), (-0.27, -0.03, 0.21), (0.27, -0.02, 0.23),
                                          (-0.46, -0.07, 0.13), (0.47, -0.08, 0.14), (0.1, 0.16, 0.2))):
            create_sphere(f"md_cloud_{i}_{j}", w * r, (x + w * dx, 50.8 - j * 0.03, z + w * dz), cloud, col,
                          scale=(1.0, 0.16, 0.72), segs=16, rings=10)
    return col


def build_cottage():
    """Timber-framed village home: where indoor scenes happen."""
    col = bpy.data.collections.new("room_cottage")
    bpy.context.scene.collection.children.link(col)
    plank = make_mat("ct_plank", "#8A5A33", roughness=0.6)
    _shell("ct", col, 9.0, 11.0, 5.4, "#E8D8B6", "#8A5A33", ceil="#B89468", m_floor=plank)
    beam, stone = make_mat("ct_beam", "#4A3020", roughness=0.7), make_mat("ct_stone", "#8D8A84", roughness=0.8)
    fire = make_mat("ct_fire", "#FF9A3C", roughness=0.4, emission=3.5)
    glass = make_mat("ct_glass", "#BFE3FF", roughness=0.2, emission=1.4)
    leaf, clay = make_mat("ct_leaf", "#3FA34D", roughness=0.6), make_mat("ct_clay", "#A9654A", roughness=0.7)

    def box(n, size, at, m):
        create_box(f"ct_{n}", size, at, m, col, bevel=0.03)

    back = 11.0 * 0.30 + 5.5 - 0.2
    quilt = make_mat("ct_quilt", "#7D3C45", roughness=0.8)
    linen = make_mat("ct_linen", "#F4F1EA", roughness=0.8)
    straw = make_mat("ct_straw", "#D9B35B", roughness=0.8)
    for x in (-4.3, -1.6, 1.6, 4.3):
        box(f"post_{x}", (0.22, 0.12, 5.3), (x, back, 2.65), beam)
    for y in (1.0, 4.0, 7.0):
        box(f"rafter_{y}", (9.0, 0.24, 0.2), (0.0, y, 5.2), beam)
    box("midrail", (9.0, 0.12, 0.18), (0.0, back - 0.02, 3.2), beam)

    # stone fireplace: separate blocks, a dark opening, logs and flames
    y = back - 0.35
    stones = [stone, make_mat("ct_stone2", "#77736C", roughness=0.8), make_mat("ct_stone3", "#9C988F", roughness=0.8)]
    for row in range(6):
        for k in range(5):
            x = -1.12 + k * 0.56 + (0.14 if row % 2 else -0.14)
            if row < 4 and abs(x) < 0.75:
                continue
            box(f"brick_{row}_{k}", (0.52, 0.5, 0.3), (x, y, 0.17 + row * 0.33), stones[(row * 2 + k) % 3])
    box("soot", (1.6, 0.08, 1.35), (0.0, back - 0.14, 0.68), make_mat("ct_soot", "#1E1612", roughness=0.9))
    box("mantel", (3.0, 0.7, 0.18), (0.0, y - 0.05, 2.08), beam)
    box("flue", (1.5, 0.4, 3.2), (0.0, back - 0.22, 3.75), stones[1])
    for i, (x, z, ang) in enumerate(((0.0, 0.14, 0.0), (-0.1, 0.3, 0.25), (0.12, 0.3, -0.25))):
        create_cylinder(f"ct_log_{i}", 0.11, 1.1, (x, y - 0.1, z), beam, col, segs=8,
                        rotation=(0.0, math.pi / 2 + ang, 0.0))
    for i, (x, h) in enumerate(((-0.28, 0.5), (0.0, 0.8), (0.27, 0.6), (-0.1, 0.45), (0.13, 0.4))):
        create_cylinder(f"ct_flame_{i}", 0.15, h, (x, y - 0.14 - 0.02 * i, 0.35 + h / 2), fire, col, segs=8,
                        radius_top=0.0)

    for x in (-2.95, 2.95):  # windows with frames and curtains
        box(f"window_{x}", (1.5, 0.08, 1.3), (x, back - 0.06, 2.3), glass)
        for tag, size, dx, dz in (("t", (1.7, 0.16, 0.12), 0, 0.7), ("b", (1.8, 0.34, 0.12), 0, -0.7),
                                  ("l", (0.12, 0.16, 1.45), -0.78, 0), ("r", (0.12, 0.16, 1.45), 0.78, 0),
                                  ("v", (0.07, 0.1, 1.3), 0, 0), ("h", (1.5, 0.1, 0.07), 0, 0)):
            box(f"wf_{x}_{tag}", size, (x + dx, back - 0.14, 2.3 + dz), beam)
        for sg in (-1, 1):
            box(f"curtain_{x}_{sg}", (0.35, 0.1, 1.55), (x + sg * 0.95, back - 0.22, 2.25), quilt)
        create_cylinder(f"ct_pot_{x}", 0.18, 0.3, (x + 0.35, back - 0.28, 1.8), clay, col, segs=10)
        create_sphere(f"ct_plant_{x}", 0.25, (x + 0.35, back - 0.28, 2.1), leaf, col, segs=10, rings=6)

    # dining table with chairs, mugs and bread (left), bed (right)
    box("table", (1.7, 1.1, 0.12), (-2.3, 6.2, 0.95), plank)
    for x in (-3.0, -1.6):
        for yy in (5.8, 6.6):
            box(f"table_leg_{x}_{yy}", (0.13, 0.13, 0.9), (x, yy, 0.45), beam)
    for i, x in enumerate((-3.5, -1.1)):
        box(f"chair_seat_{i}", (0.6, 0.6, 0.1), (x, 6.2, 0.6), plank)
        box(f"chair_back_{i}", (0.1, 0.6, 0.9), (x + (-0.27 if i == 0 else 0.27), 6.2, 1.1), plank)
        box(f"chair_legs_{i}", (0.45, 0.45, 0.55), (x, 6.2, 0.28), beam)
    for i, x in enumerate((-2.75, -1.85)):
        create_cylinder(f"ct_mug_{i}", 0.11, 0.24, (x, 6.0, 1.13), clay, col, segs=10)
    create_sphere("ct_bread", 0.24, (-2.3, 6.3, 1.1), straw, col, scale=(1.4, 0.9, 0.7), segs=10, rings=6)
    box("bed_frame", (1.8, 2.5, 0.4), (2.9, 6.3, 0.25), beam)
    box("bed", (1.65, 2.3, 0.35), (2.9, 6.2, 0.62), linen)
    box("quilt", (1.72, 1.55, 0.12), (2.9, 5.85, 0.84), quilt)
    box("pillow", (1.2, 0.5, 0.22), (2.9, 7.05, 0.9), linen)
    box("headboard", (1.85, 0.16, 1.4), (2.9, 7.6, 0.7), plank)
    box("rug", (3.4, 2.2, 0.04), (0.0, 4.2, 0.03), quilt)
    for z in (2.9, 3.7):
        box(f"shelf_{z}", (0.35, 2.2, 0.1), (-4.25, 5.5, z), beam)
        for j in range(4):
            create_cylinder(f"ct_jar_{z}_{j}", 0.14, 0.36, (-4.22, 4.7 + j * 0.52, z + 0.23), clay, col, segs=10)
    return col


def merge_static(col) -> int:
    """Join the town's 2,000 fixed pieces into a few meshes so each frame draws faster."""
    parts = [o for o in col.objects
             if o.type == "MESH" and o.parent is None and not o.hide_render
             and not o.name.startswith(("md_sky", "md_cloud_", "md_smoke_", "md_bird_", "md_flag_", "md_fly_", "md_cope_"))
             and "well" not in o.name]
    if len(parts) < 2:
        return 0
    for obj in parts:
        if obj.data.users > 1:  # shared leaf and grass meshes
            obj.data = obj.data.copy()
    with bpy.context.temp_override(active_object=parts[0], selected_objects=parts,
                                   selected_editable_objects=parts):
        bpy.ops.object.join()
    return len(parts)


def turn_sky(col, yaw_deg: float, anchor) -> None:
    """Keep the painted sky behind a turned camera: it is one flat wall, not a dome."""
    name = f"{col.name}_sky_pivot"
    pivot = bpy.data.objects.get(name)
    if pivot is None:
        if not yaw_deg:
            return
        pivot = link_obj(bpy.data.objects.new(name, None), col)
        for obj in col.objects:
            if obj.name.startswith(("md_sky", "md_cloud_", "st_sky", "st_cloud_", "st_sun_orb")):
                obj.parent = pivot
    x, y, _ = camera_clear.turn_about((0.0, 0.0, 0.0), anchor, yaw_deg)
    pivot.location = (x, y, 0.0)
    pivot.rotation_euler = (0.0, 0.0, math.radians(yaw_deg))
    if pivot.get("lit_for") != yaw_deg:  # keep the sky lit as if it still faced the street
        pivot["lit_for"] = yaw_deg
        facing = camera_clear.turn_about((0.0, -1.0, 0.0), (0.0, 0.0, 0.0), -yaw_deg)
        for obj in pivot.children:
            if obj.name.startswith(("md_sky", "st_sky")):
                if hasattr(obj.data, "use_auto_smooth"):  # Blender 4.0 and older
                    obj.data.use_auto_smooth = True
                obj.data.normals_split_custom_set([facing] * len(obj.data.loops))


def animate_doors(col, positions):
    """Swing a village door open while someone is on its doorstep."""
    for obj in col.objects:
        if obj.name.startswith("md_hinge_"):
            side, y = obj["side"], obj["door_y"]
            near = any(abs(px - side * 5.4) < 1.5 and abs(py - y) < 1.4 for px, py, _ in positions)
            obj.rotation_euler = (0.0, 0.0, side * math.radians(100.0) if near else 0.0)


ROOM_BUILDERS = {
    "medieval_town": build_medieval_town,
    "cottage": build_cottage,
    "bedroom_window": build_bedroom_window,
    "city_street": build_city_street,
    "lab_interior": build_lab_interior,
    "classroom": build_classroom,
    "classroom_wide": build_classroom,
    "hallway": build_hallway,
    "rooftop": build_rooftop,
    "alleyway": build_alleyway,
    "subway_platform": build_subway_platform,
    "hospital": build_hospital,
    "hospital_ward": build_hospital,
    "police_station": build_police_station,
    "shop": build_shop,
    "store": build_shop,
    "park": build_park,
    "office": build_office,
    "house": build_house,
    "living_room": build_house,
}

SLOT_POS = {
    "bedroom_window": {
        "center": (0.0, 0.3, 0.0),
        "left": (-1.55, 0.35, 0.0),
        "right": (1.55, 0.35, 0.0),
        "window_outside": (0.0, 7.6, -2.5),
        "window_giant": (0.2, 8.2, -3.1),
        "far_left": (-2.4, 0.8, 0.0),
        "far_right": (2.4, 0.8, 0.0),
    },
    "city_street": {
        "center": (0.0, 0.8, 0.0),
        "left": (-1.85, 0.9, 0.0),
        "right": (1.85, 0.9, 0.0),
        "back_center": (0.0, 8.5, 0.0),
        "titan_far": (0.0, 16.5, 0.0),
        "left_line": (-2.6, 4.0, 0.0),
        "right_line": (2.6, 4.0, 0.0),
    },
    "lab_interior": {
        "center": (0.0, 0.4, 0.0),
        "left": (-1.9, 0.6, 0.0),
        "right": (1.9, 0.6, 0.0),
        "pod": (0.0, 3.4, 0.34),
        "titan_far": (0.0, 4.6, 0.0),
    },
    "classroom": {
        "center": (0.0, 1.35, 0.0),
        "left": (-1.45, 0.13, 0.0),
        "right": (1.45, 0.13, 0.0),
        "left_seat": (-1.45, 0.13, 0.0),
        "right_seat": (1.45, 0.13, 0.0),
    },
    "hallway": {
        "center": (0.0, 0.8, 0.0),
        "left": (-1.35, 0.9, 0.0),
        "right": (1.35, 0.9, 0.0),
        "back_center": (0.0, 8.0, 0.0),
        "titan_far": (0.0, 10.5, 0.0),
    },
    "rooftop": {
        "center": (0.0, 0.5, 0.0),
        "left": (-1.85, 0.6, 0.0),
        "right": (1.85, 0.6, 0.0),
        "back_center": (0.0, 5.2, 0.0),
        "titan_far": (0.0, 11.5, -2.0),
    },
    "alleyway": {
        "center": (0.0, 1.4, 0.0),
        "left": (-1.45, 1.6, 0.0),
        "right": (1.45, 1.6, 0.0),
        "back_center": (0.0, 8.8, 0.0),
        "titan_far": (0.0, 15.0, 0.0),
        "left_line": (-1.9, 4.4, 0.0),
        "right_line": (1.9, 4.4, 0.0),
    },
    "subway_platform": {
        "center": (0.0, 1.2, 0.0),
        "left": (-1.85, 1.3, 0.0),
        "right": (1.85, 1.3, 0.0),
        "back_center": (0.0, 3.6, 0.0),
        "titan_far": (0.0, 8.2, -1.0),
        "left_line": (-2.6, 2.8, 0.0),
        "right_line": (2.6, 2.8, 0.0),
    },
}

DEFAULT_SLOT_MAP = {
    "left_stand": "left",
    "right_stand": "right",
    "center_stand": "center",
    "left_seat": "left",
    "right_seat": "right",
}


SLOT_POS.update({
    "medieval_town": {
        "center": (0.0, 0.8, 0.0), "left": (-1.85, 0.9, 0.0), "right": (1.85, 0.9, 0.0),
        "far_left": (-2.8, 4.0, 0.0), "far_right": (2.8, 4.0, 0.0), "back_center": (0.0, 9.0, 0.0),
        "left_line": (-2.6, 5.0, 0.0), "right_line": (2.6, 5.0, 0.0), "titan_far": (0.0, 18.0, 0.0),
        **{name: (side * 5.35, y, 0.0) for name, (side, y) in VILLAGE_DOORS.items()},
    },
    "cottage": {
        "center": (0.0, 1.4, 0.0), "left": (-1.6, 1.6, 0.0), "right": (1.6, 1.6, 0.0),
        "back_center": (0.0, 5.0, 0.0), "door": (4.0, 2.2, 0.0),
    },
    "hospital": {
        "center": (0.0, 0.6, 0.0), "left": (-1.6, 0.7, 0.0), "right": (1.6, 0.7, 0.0),
        "far_left": (-3.0, 5.2, 0.0), "far_right": (3.0, 5.2, 0.0), "bed": (-1.5, 3.0, 0.0),
    },
    "police_station": {
        "center": (0.0, 6.4, 0.0), "left": (-1.9, 6.4, 0.0), "right": (1.9, 6.4, 0.0),
        "far_left": (-2.6, 7.6, 0.0), "far_right": (2.6, 7.6, 0.0), "desk": (0.0, 3.6, 0.0),
    },
    "shop": {
        "center": (0.0, 5.0, 0.0), "left": (-1.6, 5.0, 0.0), "right": (1.6, 5.0, 0.0),
        "far_left": (-2.4, 6.4, 0.0), "far_right": (2.4, 6.4, 0.0), "counter": (2.6, 2.2, 0.0),
    },
    "park": {
        "center": (0.0, 4.0, 0.0), "left": (-1.7, 4.0, 0.0), "right": (1.7, 4.0, 0.0),
        "far_left": (-2.6, 6.0, 0.0), "far_right": (2.6, 6.0, 0.0), "bench": (-2.6, 6.4, 0.0),
    },
    "office": {
        "center": (0.0, 5.8, 0.0), "left": (-1.9, 5.8, 0.0), "right": (1.9, 5.8, 0.0),
        "far_left": (-2.3, 4.0, 0.0), "far_right": (2.3, 4.0, 0.0),
    },
    "house": {
        "center": (0.0, 4.6, 0.0), "left": (-1.6, 4.6, 0.0), "right": (1.6, 4.6, 0.0),
        "far_left": (-2.4, 3.6, 0.0), "far_right": (2.4, 3.6, 0.0), "sofa": (0.0, 5.6, 0.0),
    },
})


def resolve_room_key(raw_room) -> str:
    rk = str(raw_room or "bedroom_window").lower().strip()
    if rk == "classroom_wide":
        rk = "classroom"
    return rk if rk in ROOM_BUILDERS else "city_street"


def resolve_slot_pos(room_key: str, slot_name):
    rk = resolve_room_key(room_key)
    tbl = SLOT_POS.get(rk, SLOT_POS["city_street"])
    sn = str(slot_name or "center").lower().strip()
    if sn in tbl:
        return tbl[sn]
    mapped = DEFAULT_SLOT_MAP.get(sn, "center")
    return tbl.get(mapped, tbl.get("center", (0.0, 0.5, 0.0)))


# ---------------------------------------------------------------------------
# MOOD LIGHTING PRESETS (instant storm -> morning contrast!)
# ---------------------------------------------------------------------------
MOOD_PRESETS = {
    "storm": {
        "sky": "#1B2E5C",
        "key_color": "#7AC4FF",
        "key_energy": 3.4,
        "key_rot": (0.85, 0.0, -0.55),
        "fill_color": "#2E4A8E",
        "fill_energy": 1.3,
        "rim_color": "#55ECFF",
        "rim_energy": 2.4,
        "shadow_intensity": 0.68,
        "outline": (0.02, 0.03, 0.07),
        "exposure": 0.34, "gamma": 1.1, "studio_light": "outdoor.sl",
    },
    "night_neon": {
        "sky": "#1E2450",
        "key_color": "#64C8FF",
        "key_energy": 3.0,
        "key_rot": (0.95, 0.0, 0.5),
        "fill_color": "#7C3AED",
        "fill_energy": 1.4,
        "rim_color": "#FFB84D",
        "rim_energy": 2.2,
        "shadow_intensity": 0.65,
        "outline": (0.02, 0.02, 0.06),
        "exposure": 0.3, "gamma": 1.08, "studio_light": "outdoor.sl",
    },
    "morning": {
        "sky": "#8FD6FF",
        "key_color": "#FFF0C2",
        "key_energy": 4.2,
        "key_rot": (0.75, 0.0, -0.7),
        "fill_color": "#B8E4FF",
        "fill_energy": 1.6,
        "rim_color": "#FFE799",
        "rim_energy": 1.6,
        "shadow_intensity": 0.36,
        "outline": (0.04, 0.04, 0.06),
        "exposure": 0.24, "gamma": 1.05, "studio_light": "outdoor.sl",
    },
    "day": {
        "sky": "#9BDDFF",
        "key_color": "#FFFFFF",
        "key_energy": 4.0,
        "key_rot": (0.68, 0.0, -0.45),
        "fill_color": "#CCEBFF",
        "fill_energy": 1.6,
        "rim_color": "#FFF6D6",
        "rim_energy": 1.4,
        "shadow_intensity": 0.34,
        "outline": (0.04, 0.04, 0.06),
        "exposure": 0.26, "gamma": 1.06, "studio_light": "outdoor.sl",
    },
    "sunset": {
        "sky": "#E87A48",
        "key_color": "#FFB46A",
        "key_energy": 3.8,
        "key_rot": (1.18, 0.0, -0.85),
        "fill_color": "#6B4E8A",
        "fill_energy": 1.3,
        "rim_color": "#FFE082",
        "rim_energy": 2.4,
        "shadow_intensity": 0.56,
        "outline": (0.04, 0.02, 0.05),
        "exposure": 0.30, "gamma": 1.06, "studio_light": "outdoor.sl",
    },
    "lab_alert": {
        "sky": "#222B45",
        "key_color": "#FF5978",
        "key_energy": 3.6,
        "key_rot": (0.85, 0.0, 0.6),
        "fill_color": "#2680B8",
        "fill_energy": 1.6,
        "rim_color": "#45F0FF",
        "rim_energy": 2.2,
        "shadow_intensity": 0.66,
        "outline": (0.02, 0.02, 0.05),
        "exposure": 0.3, "gamma": 1.08, "studio_light": "outdoor.sl",
    },
    "gold_epic": {
        "sky": "#233A63",
        "key_color": "#FFD86B",
        "key_energy": 4.2,
        "key_rot": (0.88, 0.0, -0.55),
        "fill_color": "#2C7DA0",
        "fill_energy": 1.5,
        "rim_color": "#FFF0A8",
        "rim_energy": 2.8,
        "shadow_intensity": 0.58,
        "outline": (0.03, 0.02, 0.04),
        "exposure": 0.26, "gamma": 1.06, "studio_light": "outdoor.sl",
    },
}


def setup_lights_and_world(scene):
    col = make_collection("lights_rig")
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")

    def mk_light(name, ltype, loc, rot, energy):
        ld = bpy.data.lights.new(name=name, type=ltype)
        ld.energy = energy
        lo = bpy.data.objects.new(name, ld)
        lo.location = loc
        lo.rotation_euler = rot
        link_obj(lo, col)
        return lo, ld

    lo_key, key_d = mk_light("key_sun", "SUN", (4.0, -6.0, 8.0), (0.85, 0.0, -0.55), 3.5)
    _, fill_d = mk_light("fill_area", "AREA", (-5.5, -5.0, 4.5), (1.1, 0.0, -0.75), 140.0)
    if hasattr(fill_d, "size"):
        fill_d.size = 6.0
    _, rim_d = mk_light("rim_area", "AREA", (0.0, 6.5, 5.2), (1.15, 0.0, math.pi), 180.0)
    if hasattr(rim_d, "size"):
        rim_d.size = 5.0
    return {"key": key_d, "key_obj": lo_key, "fill": fill_d, "rim": rim_d}


# ---------------------------------------------------------------------------
# EXTRA MOODS + NAMED LIGHTING PRESETS
# The eight lighting presets below are the story-facing names. Each one maps
# onto a full mood (sky, key/fill/rim lights, shadow density, exposure, gamma)
# so a shot can simply say lighting: "sunset" or "horror".
# ---------------------------------------------------------------------------
MOOD_PRESETS.update({
    "classroom_day": {
        "sky": "#BFE3F5", "key_color": "#FFF8E7", "key_energy": 3.8,
        "key_rot": (0.70, 0.0, -0.62), "fill_color": "#CFE8FF", "fill_energy": 1.55,
        "rim_color": "#FFE9A8", "rim_energy": 1.25, "shadow_intensity": 0.34,
        "outline": (0.04, 0.04, 0.06),
        "exposure": 0.28, "gamma": 1.06, "studio_light": "outdoor.sl",
    },
    "sunset": {
        "sky": "#FF9E5E", "key_color": "#FFC48A", "key_energy": 3.7,
        "key_rot": (0.62, 0.0, -0.95), "fill_color": "#FF8A6B", "fill_energy": 1.5,
        "rim_color": "#FFE0A3", "rim_energy": 2.3, "shadow_intensity": 0.50,
        "outline": (0.05, 0.03, 0.03),
        "exposure": 0.22, "gamma": 1.02, "studio_light": "outdoor.sl",
    },
    "indoor_warm": {
        "sky": "#4A3524", "key_color": "#FFD9A8", "key_energy": 3.3,
        "key_rot": (0.80, 0.0, -0.40), "fill_color": "#C98A5A", "fill_energy": 1.25,
        "rim_color": "#FFB877", "rim_energy": 1.45, "shadow_intensity": 0.55,
        "outline": (0.05, 0.03, 0.02),
        "exposure": 0.30, "gamma": 1.12, "studio_light": "paint.sl",
    },
    "horror": {
        "sky": "#10131A", "key_color": "#7C8FA8", "key_energy": 2.5,
        "key_rot": (1.02, 0.0, 0.30), "fill_color": "#2A3340", "fill_energy": 0.95,
        "rim_color": "#C2333F", "rim_energy": 1.9, "shadow_intensity": 0.84,
        "outline": (0.02, 0.02, 0.03),
        "exposure": 0.18, "gamma": 1.20, "studio_light": "outdoor.sl",
    },
    "reveal": {
        "sky": "#223055", "key_color": "#9FD8FF", "key_energy": 3.6,
        "key_rot": (0.88, 0.0, -0.70), "fill_color": "#4A6BB0", "fill_energy": 1.35,
        "rim_color": "#FFE27A", "rim_energy": 2.9, "shadow_intensity": 0.60,
        "outline": (0.03, 0.03, 0.05),
        "exposure": 0.30, "gamma": 1.08, "studio_light": "outdoor.sl",
    },
})

# Story-facing lighting preset -> internal mood key.
LIGHT_PRESETS = {
    "bright_day": "morning",
    "bright_daytime": "morning",
    "day": "morning",
    "night": "night_neon",
    "nighttime": "night_neon",
    "classroom": "classroom_day",
    "classroom_lighting": "classroom_day",
    "suspense": "storm",
    "dramatic_suspense": "storm",
    "sunset": "sunset",
    "indoor_warm": "indoor_warm",
    "warm_interior": "indoor_warm",
    "horror": "horror",
    "horror_atmosphere": "horror",
    "reveal": "reveal",
    "cinematic_reveal": "reveal",
    "storm": "storm",
    "night_neon": "night_neon",
    "classroom_day": "classroom_day",
    "morning": "morning",
}


def resolve_lighting(name, fallback: str = "morning") -> str:
    """Map a lighting-preset name (or an existing mood) onto a mood key."""
    key = str(name or "").lower().strip().replace("-", "_").replace(" ", "_")
    if not key:
        return fallback
    if key in MOOD_PRESETS:
        return key
    if key in LIGHT_PRESETS:
        return LIGHT_PRESETS[key]
    return fallback


# ---------------------------------------------------------------------------
# RENDER PROFILES
# ---------------------------------------------------------------------------
RENDER_PROFILES = {
    "preview": {"scale": 50, "aa": "5", "out_res": "720p", "engine": "workbench",
                "samples": 8, "label": "fast iteration"},
    "standard": {"scale": 75, "aa": "8", "out_res": "720p", "engine": "workbench",
                 "samples": 16, "label": "episode production"},
    "cinematic": {"scale": 100, "aa": "16", "out_res": "1080p", "engine": "eevee",
                  "samples": 32, "label": "YouTube final"},
}


def resolve_profile(name) -> dict:
    return RENDER_PROFILES.get(str(name or "standard").lower().strip(), RENDER_PROFILES["standard"])


def apply_mood(scene, lights, mood_name, is_workbench: bool):
    m = MOOD_PRESETS.get(str(mood_name or "storm").lower().strip(), MOOD_PRESETS["storm"])
    sky_rgba = hex_to_rgba(m["sky"], linear=True)
    if scene.world is not None:
        try:
            scene.world.color = sky_rgba[:3]
        except Exception:
            pass
        nt = getattr(scene.world, "node_tree", None)
        if nt is not None:
            bg = next((n for n in nt.nodes if getattr(n, "type", None) == "BACKGROUND"), None)
            if bg is not None:
                try:
                    if len(bg.inputs) > 0:
                        bg.inputs[0].default_value = sky_rgba
                    if len(bg.inputs) > 1:
                        bg.inputs[1].default_value = 1.0
                except Exception:
                    pass

    # Colour management lift: Workbench STUDIO lighting renders flat and dim, so
    # every mood carries its own exposure/gamma push (stacks with the Python grade).
    try:
        vs = scene.view_settings
        vs.exposure = float(m.get("exposure", 0.0))
        vs.gamma = float(m.get("gamma", 1.0))
    except Exception as exc:
        log(f"WARN: Could not set exposure/gamma for mood {mood_name!r}: {exc}")

    try:
        lights["key"].color = hex_to_rgba(m["key_color"], linear=True)[:3]
        lights["key"].energy = m["key_energy"]
        lights["key_obj"].rotation_euler = m["key_rot"]
        lights["fill"].color = hex_to_rgba(m["fill_color"], linear=True)[:3]
        lights["fill"].energy = m["fill_energy"] * 95.0
        lights["rim"].color = hex_to_rgba(m["rim_color"], linear=True)[:3]
        lights["rim"].energy = m["rim_energy"] * 110.0
    except Exception as exc:
        log(f"WARN: Failed updating light rig for mood {mood_name!r}: {exc}")

    if is_workbench and hasattr(scene, "display") and hasattr(scene.display, "shading"):
        sh = scene.display.shading
        for attr, val in (
            ("background_type", "VIEWPORT"),
            ("background_color", sky_rgba[:3]),
            ("shadow_intensity", m["shadow_intensity"]),
            ("object_outline_color", m["outline"]),
            ("show_shadows", True),
        ):
            if hasattr(sh, attr):
                try:
                    setattr(sh, attr, val)
                except Exception:
                    pass
        # A brighter studio HDRI is the cheapest way to lift a Workbench render.
        studio = str(m.get("studio_light") or "outdoor.sl")
        if hasattr(sh, "studio_light"):
            try:
                sh.studio_light = studio
            except Exception:
                log(f"WARN: Studio light {studio!r} unavailable; keeping default.")
        if hasattr(sh, "use_world_space_lighting"):
            try:
                sh.use_world_space_lighting = True
            except Exception:
                pass


# ---------------------------------------------------------------------------
# TRUE 3D CAMERA DIRECTOR (11 cinematic presets)
# ---------------------------------------------------------------------------
def point_camera_at(cam_obj, pos, target, roll_deg: float = 0.0):
    p = Vector(pos)
    t = Vector(target)
    direction = t - p
    if direction.length < 1e-4:
        direction = Vector((0.0, 1.0, 0.0))
    cam_obj.location = p
    rot_quat = direction.to_track_quat("-Z", "Y")
    cam_obj.rotation_euler = rot_quat.to_euler()
    r = safe_float(roll_deg, 0.0)
    if abs(r) > 0.01:
        eul = cam_obj.rotation_euler.to_matrix().to_4x4()
        roll_mat = Matrix.Rotation(math.radians(r), 4, "Z")
        cam_obj.rotation_euler = (eul @ roll_mat).to_euler()


def get_camera_pose(preset, u: float, focus_pt: tuple, group_pt: tuple, room_key: str):
    """Returns (pos, target, lens_mm, roll_deg) for normalized progress u in [0, 1]."""
    e = ease_in_out_sine(u)
    fx, fy, fz = focus_pt
    gx, gy, gz = group_pt
    p = str(preset or "wide_push").lower().strip()

    if p == "low_hero":
        pos = (fx + 0.65 - 0.35 * e, fy - 4.4 + 0.85 * e, 0.72 + 0.12 * e)
        tgt = (fx, fy + 1.2, fz + 0.38)
        return pos, tgt, 24.0 + 3.0 * e, 0.0
    if p == "closeup_face":
        # True chest-up portrait: camera at head height, aimed at the chin/chest
        # line so the face fills the upper third and is never cropped.
        pos = (fx + 0.30 - 0.20 * e, fy - 2.45 + 0.26 * e, fz + 0.10)
        tgt = (fx, fy, fz - 0.14)
        return pos, tgt, 50.0 + 4.0 * e, 0.0
    if p == "over_shoulder":
        # 3/4 dialogue angle: foreground shoulder in frame, listener's face clear.
        side = -1.0 if fx >= 0 else 1.0
        pos = (fx + side * 1.28, fy - 2.10 + 0.18 * e, fz + 0.08)
        tgt = (fx - side * 0.30, fy + 0.9, fz - 0.12)
        return pos, tgt, 40.0, 0.0
    if p == "dutch_twist":
        pos = (fx + 0.9 - 0.45 * e, fy - 3.6 + 0.85 * e, fz - 0.10)
        tgt = (fx, fy + 0.2, fz - 0.16)
        return pos, tgt, 34.0 + 8.0 * e, 8.5
    if p == "orbit_left":
        ang = math.radians(-26.0 + 52.0 * e)
        rad = 4.6 if room_key != "alleyway" else 4.2
        px = gx + math.sin(ang) * rad
        if room_key == "alleyway":
            px = clamp(px, -3.2, 3.2)
        pos = (px, gy - math.cos(ang) * rad, gz + 0.35)
        return pos, (gx, gy, gz - 0.08), 32.0, 0.0
    if p == "orbit_right":
        ang = math.radians(26.0 - 52.0 * e)
        rad = 4.6 if room_key != "alleyway" else 4.2
        px = gx + math.sin(ang) * rad
        if room_key == "alleyway":
            px = clamp(px, -3.2, 3.2)
        pos = (px, gy - math.cos(ang) * rad, gz + 0.35)
        return pos, (gx, gy, gz - 0.08), 32.0, 0.0
    if p == "whip_pan":
        px = gx - 2.4 + 4.8 * e
        if room_key == "alleyway":
            px = clamp(px, -3.1, 3.1)
        pos = (px, gy - 4.8, gz + 0.25)
        tgt = (gx - 1.2 + 2.4 * e, gy + 0.5, gz)
        return pos, tgt, 30.0, 0.0
    if p == "title_wide":
        pos = (gx, gy - 6.8 + 0.9 * e, gz + 0.55)
        tgt = (gx, gy + 1.8, gz + 0.45)
        return pos, tgt, 24.0, 0.0
    if p == "montage_snap":
        pos = (fx - 0.35 + 0.35 * e, fy - 3.0 + 0.45 * e, fz + 0.04)
        tgt = (fx, fy, fz - 0.10)
        return pos, tgt, 40.0 + 7.0 * e, -4.0 + 4.0 * e
    if p == "street_reveal":
        pos = (gx + 1.4 - 1.4 * e, gy - 7.8 + 1.8 * e, 4.6 - 2.4 * e)
        tgt = (gx, gy + 2.5, gz + 0.3)
        return pos, tgt, 26.0, 0.0
    if p in ("establishing", "wide_establishing"):
        # High, wide, slowly drifting: sells the room before anyone speaks.
        pos = (gx + 1.1 - 0.9 * e, gy - 8.2 + 1.1 * e, gz + 1.75 - 0.25 * e)
        tgt = (gx, gy + 1.6, gz - 0.05)
        return pos, tgt, 22.0 + 2.0 * e, 0.0
    if p in ("medium", "medium_dialogue", "dialogue"):
        pos = (fx + 0.55 - 0.30 * e, fy - 3.15 + 0.35 * e, fz + 0.02)
        tgt = (fx, fy + 0.1, fz - 0.16)
        return pos, tgt, 36.0 + 5.0 * e, 0.0
    if p in ("tracking", "tracking_shot", "dolly"):
        # Sideways dolly past the character, keeps parallax alive on still poses.
        pos = (fx - 2.5 + 5.0 * e, fy - 3.2, fz + 0.10)
        tgt = (fx - 0.6 + 1.2 * e, fy, fz - 0.14)
        return pos, tgt, 40.0, 0.0
    if p in ("pan", "camera_pan", "slow_pan"):
        pos = (gx - 2.2 + 4.4 * e, gy - 4.6, gz + 0.30)
        tgt = (gx - 1.4 + 2.8 * e, gy + 0.6, gz - 0.02)
        return pos, tgt, 32.0, 0.0
    if p in ("reveal", "dramatic_reveal"):
        # Start low and tight, then pull up and back to expose the whole set.
        pos = (gx + 0.3, gy - 3.0 - 3.4 * e, gz - 0.55 + 1.55 * e)
        tgt = (gx, gy + 0.9, gz - 0.35 + 0.75 * e)
        return pos, tgt, 34.0 - 10.0 * e, 0.0
    if p in ("reaction", "reaction_shot"):
        # Tight, slightly off-centre, leaning in: for the beat after a line.
        pos = (fx + 0.62 - 0.16 * e, fy - 2.05 + 0.20 * e, fz + 0.06)
        tgt = (fx + 0.06, fy, fz - 0.12)
        return pos, tgt, 46.0 + 8.0 * e, -2.5
    if p in ("slow_zoom", "zoom", "push_in"):
        pos = (fx + 0.18, fy - 4.3 + 1.55 * e, fz + 0.14)
        tgt = (fx, fy + 0.2, fz - 0.10)
        return pos, tgt, 30.0 + 16.0 * e, 0.0
    dist = 5.4 if room_key != "hallway" else 5.8
    pos = (gx + 0.2 - 0.2 * e, gy - dist + 0.95 * e, gz + 0.32)
    tgt = (gx, gy + 0.6, gz - 0.08)
    return pos, tgt, 28.0 + 4.0 * e, 0.0


def scenery_between(rigs):
    """Return blocked(a, b): is any scenery (not a character) between two points?"""
    people = {o.name for rig in rigs for o in rig["col"].all_objects}

    def blocked(a, b) -> bool:
        start, end = Vector(a), Vector(b)
        ray = end - start
        left = ray.length
        if left < 1e-4:
            return False
        ray.normalize()
        graph = bpy.context.evaluated_depsgraph_get()
        for _ in range(64):  # step through the characters themselves
            hit, where, _n, _i, obj, _m = bpy.context.scene.ray_cast(graph, start, ray, distance=left)
            if not hit:
                return False
            if obj.name not in people:
                return True
            step = (where - start).length + 0.01
            start, left = start + ray * step, left - step
            if left <= 0:
                return False
        return False

    return blocked


# ---------------------------------------------------------------------------
# RENDER ENGINE CONFIG (Blender 3.6 / 4.x / 5.x safe!)
# ---------------------------------------------------------------------------
_VALID_RENDER_AA = frozenset({"OFF", "FXAA", "5", "8", "11", "16"})


def _apply_dof(cam_data, preset: str, cpos, ctgt, cinematic: bool = False):
    """Shallow focus only on tight shots, and only when the cinematic profile is on.

    Workbench ignores depth of field entirely, so this never risks the fast path.
    """
    try:
        dof = cam_data.dof
    except Exception:
        return
    tight = str(preset or "").lower().strip() in (
        "closeup_face", "over_shoulder", "reaction", "reaction_shot", "montage_snap", "dutch_twist",
        "medium", "medium_dialogue", "low_hero",
    )
    try:
        bpy.context.scene.display.shading.use_dof = tight  # soft background in the fast renderer too
        if not tight:
            dof.use_dof = False
            return
        dof.use_dof = True
        dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(cpos, ctgt)))
        dof.focus_distance = max(0.5, dist)
        dof.aperture_fstop = 0.5
        if hasattr(dof, "aperture_blades"):
            dof.aperture_blades = 6
    except Exception:
        pass


def _apply_colour_management(scene, is_workbench: bool, cinematic: bool = False):
    """Standard for Workbench (it is already stylised), AgX/Filmic for Eevee."""
    try:
        available = {i.identifier for i in scene.view_settings.bl_rna.properties["view_transform"].enum_items}
    except Exception:
        available = set()
    want = "Standard" if is_workbench else ("AgX" if "AgX" in available else ("Filmic" if "Filmic" in available else "Standard"))
    try:
        scene.view_settings.view_transform = want
    except Exception:
        pass
    if not is_workbench:
        look = None
        try:
            looks = {i.identifier for i in scene.view_settings.bl_rna.properties["look"].enum_items}
        except Exception:
            looks = set()
        for cand in ("AgX - Medium High Contrast", "AgX - Punchy", "Medium High Contrast", "None"):
            if cand in looks:
                look = cand
                break
        if look:
            try:
                scene.view_settings.look = look
            except Exception:
                pass
    try:
        scene.view_settings.exposure = 0.15 if cinematic else 0.0
    except Exception:
        pass


def _apply_eevee_quality(scene, cinematic: bool = False, fast_mode: bool = False):
    """Eevee settings that survive 3.6 / 4.x / 5.x and stay light on integrated GPUs."""
    ee = getattr(scene, "eevee", None)
    if ee is None:
        return
    samples = 32 if cinematic else (8 if fast_mode else 16)
    wanted = {
        "taa_render_samples": samples,
        "taa_samples": max(8, samples // 2),
        "use_gtao": not fast_mode,
        "gtao_distance": 0.6,
        "use_soft_shadows": True,
        "use_shadow_high_bitdepth": True,
        "use_volumetric_lights": cinematic and not fast_mode,
        "volumetric_start": 0.1,
        "volumetric_end": 22.0,
        "volumetric_tile_size": "8" if cinematic else "16",
        "use_raytracing": cinematic,
        "use_ssr": not fast_mode,
        "use_bloom": False,
    }
    for attr, val in wanted.items():
        if hasattr(ee, attr):
            try:
                setattr(ee, attr, val)
            except Exception:
                pass
    if hasattr(ee, "shadow_cube_map_size"):
        try:
            ee.shadow_cube_map_size = "2048" if cinematic else "1024"
        except Exception:
            pass


def _apply_workbench_shading(scene, scale_pct: int, fast_mode: bool = False, aa_override: str | None = None):
    if not (hasattr(scene, "display") and hasattr(scene.display, "shading")):
        return
    sh = scene.display.shading
    settings = (
        ("light", "STUDIO"),
        ("color_type", "TEXTURE" if _USE_TEXTURES else "MATERIAL"),
        ("show_object_outline", True),
        ("show_shadows", not fast_mode),
        ("show_cavity", not fast_mode),
        ("cavity_type", "BOTH"),
        ("cavity_ridge_factor", 1.55),
        ("cavity_valley_factor", 1.45),
        ("curvature_ridge_factor", 1.15),
        ("curvature_valley_factor", 1.05),
        ("show_specular_highlight", not fast_mode),
    )
    for attr, val in settings:
        if hasattr(sh, attr):
            try:
                setattr(sh, attr, val)
            except Exception:
                pass
    if hasattr(scene.display, "render_aa"):
        aa = str(aa_override or "").strip().upper()
        if not aa:
            aa = "OFF" if fast_mode else "8"
        elif aa not in _VALID_RENDER_AA:
            log(f"WARN: Ignoring invalid render_aa={aa!r}; using default.")
            aa = "OFF" if fast_mode else "FXAA"
        try:
            scene.display.render_aa = aa
        except Exception as exc:
            log(f"WARN: Could not set render_aa={aa}: {exc}")


def configure_render(
    scene,
    engine_choice: str,
    width: int,
    height: int,
    scale_pct: int,
    img_format: str = "PNG",
    fast_mode: bool = False,
    aa_override: str | None = None,
    jpeg_quality: int | None = None,
    cinematic_mode: bool = False,
):
    w = max(64, int(width))
    h = max(64, int(height))
    if w % 2 != 0:
        w += 1
    if h % 2 != 0:
        h += 1

    # UPGRADE: Force 100% resolution lock. 
    # Bypasses downscaling which causes the blocky pixelation.
    pct = 100

    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = pct
    scene.render.use_overwrite = True
    if hasattr(scene.render, "use_file_extension"):
        try:
            scene.render.use_file_extension = True
        except Exception:
            pass

    # UPGRADE: Lock export format to lossless PNG.
    # Prevents JPEG artifacting and guarantees crisp frames for the final video.
    fmt = "PNG"
    out_ext = ".png"

    img_settings = scene.render.image_settings
    if hasattr(img_settings, "media_type"):
        try:
            img_settings.media_type = "IMAGE"
        except Exception:
            pass
    try:
        img_settings.file_format = fmt
        if hasattr(img_settings, "compression"):
            img_settings.compression = 0
    except Exception as exc:
        pass

    # Colour management is chosen after the engine is known (see below), because
    # Workbench expects Standard while Eevee wants a filmic/AgX transform.

    try:
        avail_engines = set(scene.render.bl_rna.properties["engine"].enum_items.keys())
    except Exception:
        avail_engines = {"BLENDER_WORKBENCH"}

    choice = str(engine_choice or "workbench").lower().strip()
    is_workbench = True
    if choice == "eevee":
        if "BLENDER_EEVEE_NEXT" in avail_engines:
            scene.render.engine = "BLENDER_EEVEE_NEXT"
            is_workbench = False
        elif "BLENDER_EEVEE" in avail_engines:
            scene.render.engine = "BLENDER_EEVEE"
            is_workbench = False
        else:
            log("WARN: Eevee unavailable; falling back to BLENDER_WORKBENCH.")
            scene.render.engine = "BLENDER_WORKBENCH"
    else:
        scene.render.engine = "BLENDER_WORKBENCH"

    _apply_colour_management(scene, is_workbench, cinematic=bool(cinematic_mode))

    if is_workbench:
        _apply_workbench_shading(scene, pct, fast_mode=fast_mode, aa_override=aa_override)
    elif hasattr(scene, "eevee"):
        _apply_eevee_quality(scene, cinematic=bool(cinematic_mode), fast_mode=fast_mode)
        ee = scene.eevee
        for attr, val in (("taa_render_samples", 10), ("use_raytracing", False), ("use_gtao", False)):
            if hasattr(ee, attr):
                try:
                    setattr(ee, attr, val)
                except Exception:
                    pass
        if hasattr(scene.render, "use_freestyle"):
            try:
                scene.render.use_freestyle = not fast_mode
                if not fast_mode and len(scene.view_layers) > 0:
                    fs = scene.view_layers[0].freestyle_settings
                    if hasattr(fs, "linesets") and len(fs.linesets) > 0:
                        fs.linesets[0].line_thickness = 1.6
            except Exception:
                pass

    aa_logged = getattr(scene.display, "render_aa", "N/A") if (is_workbench and hasattr(scene, "display")) else "N/A"
    jq_logged = getattr(img_settings, "quality", "N/A") if fmt == "JPEG" else "N/A"
    log(
        f"Engine={scene.render.engine} | Res={w}x{h}@{pct}% | Format={fmt}(q={jq_logged}) | "
        f"AA={aa_logged} | Fast={fast_mode} | Tex={_USE_TEXTURES} | Available={sorted(avail_engines)}"
    )
    # Eevee is the only engine that reads image-based lighting, so give it the
    # CC0 sky. Workbench ignores worlds entirely and keeps its fast path.
    if not is_workbench and _USE_TEXTURES:
        if apply_cc0_world("day_clear"):
            log("CC0 HDRI world applied for image-based lighting")
        try:
            vs = scene.view_settings
            if getattr(vs, "view_transform", "") in ("AgX", "Filmic"):
                for _look in ("AgX - Punchy", "Punchy", "Medium High Contrast"):
                    try:
                        vs.look = _look
                        break
                    except Exception:
                        continue
        except Exception:
            pass
    return is_workbench, out_ext


def parse_cli_args(argv: list[str]):
    raw_args = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser(description="Headless Blender episode renderer", add_help=False)
    parser.add_argument("manifest", nargs="?", default="build/manifest.json")
    parser.add_argument("--engine", default=None)
    parser.add_argument("--profile", default=None, choices=["preview", "standard", "cinematic"],
                        help="Render profile: preview (fast) | standard (720p) | cinematic (1080p, Eevee)")
    parser.add_argument("--lighting", default=None,
                        help="Global lighting preset override: bright_day, night, classroom, suspense, sunset, indoor_warm, horror, reveal")
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--scale", type=int, default=None)
    parser.add_argument("--fps", type=int, default=None)
    parser.add_argument("--format", dest="img_format", default=None)
    parser.add_argument("--aa", default=None)
    parser.add_argument("--no-camera-float", action="store_true", help="Disable the subtle handheld camera float")
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--jpeg-quality", type=int, default=None)
    parser.add_argument("--textures-dir", default=None)
    parser.add_argument("--use-textures", action="store_true")
    parser.add_argument("--no-textures", action="store_true")
    parser.add_argument("--no-props", action="store_true",
                        help="Skip the downloaded background props (sets render as before)")
    parser.add_argument("--props-per-room", type=int, default=None,
                        help="Max background props per room (default: manifest or 5)")
    parser.add_argument("--shard", default=None, metavar="I/N",
                        help="Render only shard I of N (1-based), so N Blender processes can "
                             "share the shot list and cut wall time on a multi-core machine")
    args, unknown = parser.parse_known_args(raw_args)
    if unknown:
        log(f"WARN: Ignoring unrecognized CLI options: {unknown}")
    return args


def _resolve_frames_dir(shot: dict, manifest: dict, manifest_path: Path, shot_idx: int) -> Path:
    raw = shot.get("frames_dir")
    if raw and str(raw).strip():
        return Path(str(raw).strip())
    top_dir = manifest.get("frames_dir")
    if top_dir and str(top_dir).strip():
        return Path(str(top_dir).strip()) / f"shot_{shot_idx + 1:02d}"
    return manifest_path.parent / "frames" / f"shot_{shot_idx + 1:02d}"


def _render_frame_with_fallback(
    scene,
    lights,
    mood: str,
    is_wb: bool,
    scale_pct: int,
    out_path: Path,
    fast_mode: bool = False,
    aa_override: str | None = None,
) -> bool:
    """Renders one frame; falls back from Eevee to Workbench once if headless Eevee fails."""
    scene.render.filepath = str(out_path)
    try:
        bpy.ops.render.render(write_still=True)
        return is_wb
    except Exception as exc:
        if is_wb:
            raise
        log(f"WARN: Eevee render failed ({exc}); falling back to BLENDER_WORKBENCH for remaining frames.")
        scene.render.engine = "BLENDER_WORKBENCH"
        if hasattr(scene.render, "use_freestyle"):
            try:
                scene.render.use_freestyle = False
            except Exception:
                pass
        _apply_workbench_shading(scene, scale_pct, fast_mode=fast_mode, aa_override=aa_override)
        apply_mood(scene, lights, mood, True)
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        return True


# ---------------------------------------------------------------------------
# MAIN MANIFEST EXECUTION
# ---------------------------------------------------------------------------
def main():
    global _TEX_DIR, _USE_TEXTURES

    args = parse_cli_args(sys.argv)
    manifest_path = Path(args.manifest).resolve()
    if not manifest_path.exists():
        raise SystemExit(f"ERROR: Manifest file not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise SystemExit("ERROR: Manifest JSON root must be an object.")

    shots = manifest.get("shots")
    if not isinstance(shots, list) or not shots:
        raise SystemExit(f"ERROR: Manifest {manifest_path} contains zero shots.")

    shard_index, shard_count = 1, 1
    raw_shard = getattr(args, "shard", None)
    if raw_shard:
        try:
            i_txt, n_txt = str(raw_shard).split("/", 1)
            shard_index, shard_count = int(i_txt), int(n_txt)
        except (ValueError, TypeError):
            raise SystemExit(f"ERROR: --shard expects I/N (e.g. 2/4), got {raw_shard!r}")
        if shard_count < 1 or not (1 <= shard_index <= shard_count):
            raise SystemExit(f"ERROR: --shard out of range: {raw_shard!r}")
        if shard_count > 1:
            log(f"Shard {shard_index}/{shard_count}: rendering every {shard_count}th shot")

    fast_mode = bool(args.fast or manifest.get("fast", False))
    tex_dir_raw = args.textures_dir or manifest.get("textures_dir")
    if tex_dir_raw:
        cand = Path(str(tex_dir_raw))
        _TEX_DIR = cand if cand.exists() else None
    else:
        _TEX_DIR = None
    # ---- background props (fetch_backgrounds.py + backgrounds.py) ----
    _props_cfg = manifest.get("props") if isinstance(manifest.get("props"), dict) else {}
    props_enabled = not getattr(args, "no_props", False)
    if _props_cfg.get("enabled") is False:
        props_enabled = False
    props_per_room = getattr(args, "props_per_room", None)
    if props_per_room is None:
        try:
            props_per_room = int(_props_cfg.get("per_room", 5))
        except (TypeError, ValueError):
            props_per_room = 5
    props_per_room = max(0, min(12, int(props_per_room)))
    if props_enabled and props_per_room == 0:
        props_enabled = False

    # Built-in procedural tile textures are ON by default unless --no-textures or legacy --fast.
    if args.no_textures:
        _USE_TEXTURES = False
    elif args.use_textures:
        _USE_TEXTURES = True
    elif isinstance(manifest.get("use_textures"), bool):
        _USE_TEXTURES = manifest["use_textures"]
    else:
        _USE_TEXTURES = not fast_mode

    log("Face: fully 3D geometry (rims, brows, nose, rigged mouth)")

    # ---- global lighting override (CLI beats the manifest beats per-shot mood) ----
    _light = getattr(args, "lighting", None) or manifest.get("lighting")
    if _light:
        _mood = resolve_lighting(_light, fallback="morning")
        for _sh in manifest.get("shots", []):
            _sh["mood"] = _mood
        log(f"Lighting preset: {_light} -> mood '{_mood}' for {len(manifest.get('shots', []))} shots")

    t0 = time.time()
    clear_scene()
    scene = bpy.context.scene

    engine_choice = args.engine or manifest.get("engine", "workbench")
    width = safe_int(args.width if args.width is not None else manifest.get("width", 1280), 1280, 64, 7680)
    height = safe_int(args.height if args.height is not None else manifest.get("height", 720), 720, 64, 7680)
    # Honor pre-scaled manifests (resolution_percentage=100) so we never double-scale.
    if args.scale is not None:
        scale_pct = safe_int(args.scale, 100, 25, 100)
    elif manifest.get("resolution_percentage") is not None:
        scale_pct = safe_int(manifest.get("resolution_percentage"), 100, 25, 100)
    else:
        scale_pct = safe_int(manifest.get("scale", 100), 100, 25, 100)
    # ---- render profile: fills in engine / AA / scale only when not set explicitly ----
    _prof = resolve_profile(getattr(args, "profile", None) or manifest.get("profile"))
    if _prof:
        if not getattr(args, "engine", None) and not manifest.get("engine"):
            args.engine = _prof["engine"]
        if not getattr(args, "aa", None) and not manifest.get("aa"):
            args.aa = _prof["aa"]
        if getattr(args, "scale", None) is None and not manifest.get("scale"):
            args.scale = _prof["scale"]
        log(f"Profile: {getattr(args, 'profile', None) or manifest.get('profile') or 'standard'} "
            f"({_prof['label']}) -> engine={args.engine or manifest.get('engine')} "
            f"aa={args.aa or manifest.get('aa')} scale={args.scale or manifest.get('scale')}")
    engine_choice = args.engine or manifest.get("engine", "workbench")

    img_format = args.img_format or manifest.get("format", "PNG")
    aa_override = args.aa or manifest.get("aa")
    camera_float = not bool(getattr(args, "no_camera_float", False))
    if manifest.get("camera_float") is False:
        camera_float = False
    jpeg_quality = args.jpeg_quality if args.jpeg_quality is not None else manifest.get("jpeg_quality")
    profile_name = str(getattr(args, "profile", None) or manifest.get("profile") or "standard").lower().strip()
    cinematic_mode = profile_name == "cinematic"

    is_wb, out_ext = configure_render(
        scene,
        engine_choice,
        width,
        height,
        scale_pct,
        img_format=img_format,
        fast_mode=fast_mode,
        aa_override=aa_override,
        jpeg_quality=jpeg_quality,
        cinematic_mode=cinematic_mode,
    )

    cam_data = bpy.data.cameras.new("MainCam")
    cam_data.clip_start = 0.1
    cam_data.clip_end = 600.0
    # Portrait (9:16 shorts): keep the horizontal field of view and let the frame
    # grow vertically, so the shot is reframed instead of cropped.
    if height > width:
        try:
            cam_data.sensor_fit = "HORIZONTAL"
        except Exception:
            pass
    cam_obj = bpy.data.objects.new("MainCam", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    lights = setup_lights_and_world(scene)

    # Only build the sets this process will actually render.
    shard_shots = [
        sh for idx, sh in enumerate(shots)
        if isinstance(sh, dict) and (shard_count <= 1 or (idx % shard_count) == (shard_index - 1))
    ] or [sh for sh in shots if isinstance(sh, dict)]
    needed_rooms = {resolve_room_key(sh.get("room", "bedroom_window")) for sh in shard_shots}
    if not needed_rooms:
        needed_rooms = {"city_street"}

    room_cols = {}
    for rk in sorted(needed_rooms):
        log(f"Building 3D set: {rk}")
        room_cols[rk] = ROOM_BUILDERS[rk]()
        if _USE_TEXTURES:
            n_t = bind_cc0_textures(room_cols[rk])
            if n_t:
                log(f"CC0 textures bound in {rk}: {n_t} materials")
        if rk == "medieval_town" and _USE_TEXTURES:
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import town_realism
                log(f"Town detail: {town_realism.apply(room_cols[rk])} surfaces textured")
            except Exception as exc:  # never let set dressing stop a render
                log(f"WARN: town detail skipped: {exc}")
        if rk == "medieval_town":
            try:
                log(f"Town: merged {merge_static(room_cols[rk])} static pieces")
            except Exception as exc:
                log(f"WARN: merge skipped: {exc}")
        if props_enabled:
            import_background_props(
                rk,
                room_cols[rk],
                seed=str(manifest.get("title") or rk),
                limit=props_per_room,
                fast=fast_mode,
            )
        set_collection_visible(room_cols[rk], False)

    char_rigs = {}
    for sh in shots:
        if not isinstance(sh, dict):
            continue
        cast_list = sh.get("cast")
        if not isinstance(cast_list, list):
            continue
        for m in cast_list:
            if not isinstance(m, dict):
                continue
            cid = resolve_char_id(m.get("id", "ZANE"))
            var = str(m.get("variant") or "").lower().strip()
            key = f"{cid}_{var}" if var else cid
            if key not in char_rigs:
                log(f"Building locked 3D rig: {key}")
                char_rigs[key] = build_character_rig(key, cid, var)
                set_collection_visible(char_rigs[key]["col"], False)

    render_fps = safe_int(args.fps if args.fps is not None else manifest.get("render_fps", 12), 12, 1, 120)
    for rig in char_rigs.values():
        add_ground_shadow(rig)
    log(f"Rendering {len(shots)} shots at {render_fps} fps (textures={_USE_TEXTURES})...")

    active_room = None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import film_look as film
    except Exception as exc:  # film look is optional
        log(f"WARN: film look unavailable: {exc}")
        film = None
    total_frames = 0
    prev_acts: dict = {}

    for s_idx, sh in enumerate(shots):
        if shard_count > 1 and (s_idx % shard_count) != (shard_index - 1):
            continue
        if not isinstance(sh, dict):
            log(f"WARN: Skipping non-dict shot entry at index {s_idx}")
            continue
        st0 = time.time()
        rk = resolve_room_key(sh.get("room", "bedroom_window"))
        if rk not in room_cols:
            rk = next(iter(room_cols))

        if active_room != rk:
            # Hide every other room, not just the previous one. The newer sets are
            # fully enclosed (four walls), so a leaked collection would put the
            # camera inside a wall and render a flat, empty frame.
            for other_key, other_col in room_cols.items():
                if other_key != rk:
                    set_collection_visible(other_col, False)
            set_collection_visible(room_cols[rk], True)
            active_room = rk

        mood = str(sh.get("mood") or "storm").lower().strip()
        film_shot = film is not None and film.wanted() and rk == "medieval_town"
        if film_shot:
            film.enter(scene)
            apply_mood(scene, lights, mood, False)
            film.light(scene, lights)
        else:
            if film is not None:
                film.leave(scene)
            apply_mood(scene, lights, mood, is_wb)

        for rig in char_rigs.values():
            set_collection_visible(rig["col"], False)

        raw_cast = sh.get("cast")
        cast_entries = [m for m in raw_cast if isinstance(m, dict)] if isinstance(raw_cast, list) else []
        raw_speaker = str(sh.get("speaker") or "NARRATOR").strip()
        speaker = resolve_char_id(raw_speaker) if raw_speaker.upper() != "NARRATOR" else "NARRATOR"

        active_rigs = []
        focus_pts = []
        speaker_focus = None

        for c_idx, m in enumerate(cast_entries):
            cid = resolve_char_id(m.get("id", "ZANE"))
            var = str(m.get("variant") or "").lower().strip()
            key = f"{cid}_{var}" if var else cid
            rig = char_rigs.get(key)
            if rig is None:
                rig = build_character_rig(key, cid, var)
                char_rigs[key] = rig
            set_collection_visible(rig["col"], True)
            slot = str(m.get("slot") or "center").lower().strip()
            pos = resolve_slot_pos(rk, slot)
            if m.get("rot_z") is not None:
                rot_z = safe_float(m.get("rot_z"), 0.0)
            elif slot in ("left", "left_seat", "left_stand"):
                rot_z = 16.0
            elif slot in ("right", "right_seat", "right_stand"):
                rot_z = -16.0
            else:
                rot_z = 0.0
            act_name = str(m.get("action") or "idle").lower().strip()
            face_z = pos[2] + (2.05 if act_name != "sit" else 1.72) * rig["scale"]
            fpt = (pos[0], pos[1], face_z)
            focus_pts.append(fpt)
            if cid == speaker:
                speaker_focus = fpt
            end = resolve_slot_pos(rk, m.get("to_slot")) if m.get("to_slot") else pos
            active_rigs.append((c_idx, rig, m, pos, rot_z, end))
        # A gesture held over from the previous shot shouldn't replay.
        held = {r["name"] for _, r, m, *_ in active_rigs
                if prev_acts.get(r["name"]) == str(m.get("action") or "idle").lower().strip()}
        prev_acts = {r["name"]: str(m.get("action") or "idle").lower().strip()
                     for _, r, m, *_ in active_rigs}

        if focus_pts:
            gx = sum(p[0] for p in focus_pts) / len(focus_pts)
            gy = sum(p[1] for p in focus_pts) / len(focus_pts)
            gz = sum(p[2] for p in focus_pts) / len(focus_pts)
            group_pt = (gx, gy, gz)
            focus_pt = speaker_focus or focus_pts[0]
        else:
            group_pt = (0.0, 1.5, 2.0)
            focus_pt = group_pt

        frames_dir = _resolve_frames_dir(sh, manifest, manifest_path, s_idx)
        frames_dir.mkdir(parents=True, exist_ok=True)
        n_frames = safe_int(sh.get("num_frames", 1), 1, 1)
        raw_mouth = sh.get("mouth_flags")
        mouth_flags = raw_mouth if isinstance(raw_mouth, list) else []
        raw_energy = sh.get("energy")
        energy_vals = raw_energy if isinstance(raw_energy, list) else []
        raw_open = sh.get("mouth_open")
        open_vals = raw_open if isinstance(raw_open, list) else []
        raw_wide = sh.get("mouth_wide")
        wide_vals = raw_wide if isinstance(raw_wide, list) else []
        mouth_target = str(sh.get("mouth_target") or "").strip()
        if not mouth_target and mouth_flags:
            # Older manifests only carry the boolean track: the speaker owns it.
            mouth_target = speaker if speaker != "NARRATOR" else ""
        cam_preset = str(sh.get("camera") or "wide_push").lower().strip()

        shot_frames = 0
        memory: dict = {}
        fits: dict = {}
        for _, rig, *_ in active_rigs:
            rig["root"].scale = (rig["scale"],) * 3
        angles: dict = {}  # camera move -> (yaw, distance) that keeps the face in view
        face_turn = 0.0

        def staging(u):
            """Where everyone stands at u, plus the points the camera works from."""
            glide = u * u * (3.0 - 2.0 * u)  # ease in and out of a walk
            now = [tuple(x + (y - x) * glide for x, y in zip(pos, end))
                   for _, _, _, pos, _, end in active_rigs]
            now = separate(now, [0.82 * a[1]["scale"] for a in active_rigs], 3.4)
            faces = [(p[0], p[1], fp[2]) for p, fp in zip(now, focus_pts)]  # after separating
            spk_i = next((i for i, a in enumerate(active_rigs) if a[1]["char_id"] == speaker), None)
            # Aim the camera at the shrunken head of anyone fitted under a ceiling.
            faces = [(x, y, z - (1.0 - fits.get(i, 1.0)) * (z - now[i][2]))
                     for i, (x, y, z) in enumerate(faces)]
            focus, group, size = focus_pt, group_pt, 1.0
            if faces:
                lead = spk_i or 0
                focus = faces[lead]
                size = max(1.0, active_rigs[lead][1]["scale"] * fits.get(lead, 1.0))
                # Frame the people staying put, so a passing neighbour can't drag the camera.
                still = [f for f, a in zip(faces, active_rigs) if a[3] == a[5]] or faces
                if len(still) > 1:  # a giant must not lift the shot above everyone else
                    still = [(x, y, min(z, 4.2)) for x, y, z in still]
                group = tuple(sum(v) / len(still) for v in zip(*still))
                # A vertical frame is narrow: if the group is spread wide, stay on the lead.
                if scene.render.resolution_y > scene.render.resolution_x and (
                        max(f[0] for f in still) - min(f[0] for f in still) > 3.8):
                    group = focus
            return now, spk_i, focus, group, size

        def camera_at(preset, cam_u, focus, group, size):
            """Camera pose, stepped back for a giant, plus the point it turns around."""
            pos, tgt, lens, roll = get_camera_pose(preset, cam_u, focus, group, rk)
            solo = preset in camera_clear.FOCUS_PRESETS
            anchor = focus if solo else group
            if size > 1.5 and (solo or len(active_rigs) == 1):
                pos = camera_clear.scale_about(pos, anchor, size)
                tgt = camera_clear.scale_about(tgt, anchor, size)
                pos = (pos[0], pos[1], max(0.6, pos[2] - 0.5 * (size - 1.0)))  # look up at it
            return pos, tgt, lens, roll, anchor

        def clear_angle(preset, first, last):
            """Smallest turn that stops scenery hiding the lead during this camera move."""
            bpy.context.view_layer.update()
            views = []
            for k in (0.1, 0.5, 0.9):
                _, _, focus, group, size = staging(first + (last - first) * k)
                pos, _t, _l, _r, anchor = camera_at(preset, k, focus, group, size)
                x, y, z = focus
                views.append((pos, anchor, [(x, y, z), (x - 0.35 * size, y, z), (x + 0.35 * size, y, z),
                                            (x, y, z - 0.8 * size)]))
            return camera_clear.choose_angle(views, scenery_between([a[1] for a in active_rigs]), face_turn)

        stage = None
        if sh.get("stage") and cam_preset == "stage":
            stage = stage_props.Stage(sys.modules[__name__], scene, sh, resolve_slot_pos(rk, "center"), s_idx)
        shot_len = n_frames / float(render_fps)
        cast_rigs = {str(a[2].get("id")): a[1] for a in active_rigs}

        def act_out(t):
            """Pose everyone and everything for the action at time t; returns who is where."""
            states = {}
            for c_idx, rig, m, _pos, _rot, _end in active_rigs:
                who = str(m.get("id"))
                st = states[who] = stage.person(who, t, shot_len)
                set_collection_visible(rig["col"], not st["hidden"])
                act = st["act"] or str(m.get("action") or "idle").lower().strip()
                speaks = bool(mouth_target) and rig["char_id"].upper() == mouth_target.upper()
                f_i = min(n_frames - 1, int(t * render_fps))
                if act == "idle" and speaks:
                    act = "talk"
                eyes = str(m.get("eyes") or "open").lower().strip()
                open_now = safe_float(open_vals[f_i], 0.0, 0.0, 1.0) if speaks and f_i < len(open_vals) else 0.0
                if act == "laugh":
                    open_now = 0.35 + 0.3 * abs(math.sin(t * 10.0))
                clock = st["k"] if st["still"] else t
                pose_character(
                    rig, st["pos"], st["rot"] if st["rot"] is not None else 0.0, act, eyes,
                    "shock" if eyes == "shock" else "smile" if eyes == "happy" else "open" if open_now > 0.05 else "closed",
                    clock + s_idx * 0.3, 0.0, blink_at(t + c_idx * 0.37, rig.get("blink_seed", 0.0)) and not rig["is_glow"],
                    mouth_open=open_now, mouth_wide=0.5, shot_t=clock, variant=s_idx + c_idx)
                rig["root"].rotation_euler.x = st["tilt"] - (1.45 if act == "lie" else 0.0)
            return states

        def stage_camera():
            """A view that holds the whole action, tested by looking: stop if anything mentioned is hidden."""
            times = stage_props.staging.moments(sh, shot_len)
            points, faces, people = [], [], set(cast_rigs)
            for t in times:  # a giant indoors is measured at the size it is drawn, head below the ceiling
                act_out(t)
                for i, a in enumerate(active_rigs):
                    fits[i] = min(fits.get(i, 1.0), fit_under_ceiling(a[1], room_cols[rk], False))
            for i, a in enumerate(active_rigs):
                a[1]["root"].scale = (a[1]["scale"] * fits[i],) * 3
            sizes = {str(a[2].get("id")): a[1]["scale"] * fits[i] for i, a in enumerate(active_rigs)}
            for t in times:
                states = act_out(t)
                stage.place(t, shot_len, cast_rigs)
                for who, st in states.items():
                    if not st["hidden"]:
                        size, (x, y, z) = sizes[who], st["pos"]
                        points += [(x + dx * size, y, z + dz * size) for dx, dz in ((-0.5, 0.1), (0.5, 0.1), (0.0, 2.35))]
                        faces.append(tuple(cast_rigs[who]["head"].matrix_world.translation))
                for name in stage.spots["things"]:
                    points += [tuple(p) for p in stage.frame_points(name)]
            aspect = scene.render.resolution_x / scene.render.resolution_y
            roof = 0.64 if sh.get("badge") else 0.72  # room for the clock at the top
            views = [(yaw, *stage_props.staging.fit_camera(points, faces, aspect, yaw, roof=roof)) for yaw in (0, 12, -12, 25, -25, 40, -40, 55, -55)]
            seen = [dict() for _ in views]
            for t in times:
                states = act_out(t)
                stage.place(t, shot_len, cast_rigs)
                for v, (_yaw, cpos, _tgt, _lens) in enumerate(views):
                    for who, st in states.items():
                        if st["hidden"]:
                            continue
                        rig = cast_rigs[who]
                        mine = {o.name for o in rig["col"].all_objects}
                        head = rig["head"].matrix_world @ Vector((0.0, 0.0, 0.32))
                        seen[v].setdefault(who, []).append(stage_props.sight(scene, cpos, head, mine))
                    for name in stage.spots["things"]:
                        pts = stage.key_points(name)
                        ok = sum(stage_props.sight(scene, cpos, p, stage.owned[name]) for p in pts)
                        seen[v].setdefault(name, []).append(ok >= max(1, len(pts) // 4))
            def score(v):
                never = sum(not any(r) for r in seen[v].values())
                return never, sum(r.count(False) for r in seen[v].values()), off_road[v] + abs(views[v][0] - (lean if plain else 0))
            plain = rk == "medieval_town" and not set(stage.spots["things"]) & set(stage_props.WIDE)
            off_road = [20.0 * (abs(v[1][0]) > 3.2) for v in views]  # not from among the flowers
            lean = 20 if s_idx % 2 else -20  # turned a little, so a row of houses stands behind them
            best = min(range(len(views)), key=score)
            lost = [n for n, r in seen[best].items() if not any(r)] + [p for p in people if p not in seen[best]]
            if lost:
                raise SystemExit(f"ERROR: shot {s_idx + 1} \"{sh.get('text')}\" cannot show {', '.join(lost)}. Not rendering it.")
            log(f"  Shot {s_idx + 1}: on screen {', '.join(seen[best])}; acted out {', '.join(m['do'] for m in sh['stage']['moves']) or 'nothing'}")
            return views[best][1:]

        stage_view = stage_camera() if stage else None
        peek = window_peek.Opening(sys.modules[__name__], room_cols[rk]) if not stage and window_peek.wanted(rk, cast_entries) else None
        if rk == "medieval_town":  # the set's own well steps aside while the story's well is in shot
            for o in room_cols[rk].objects:
                if o.name.startswith("md_cope_") or "well" in o.name:
                    o.hide_render = o.hide_viewport = bool(stage) and "well" in stage.spots["things"]

        day_time, lamp_log = str(sh.get("time") or "day"), []
        out_at = None if sh.get("lights_out") is None else stage_props.staging.clock({"at": sh["lights_out"]}, shot_len)
        glow = sh.get("eye_glow") or {}
        painted = []  # eyes recoloured for this line only
        for a in active_rigs:
            if str(a[2].get("id")) == glow.get("who"):
                shade = {"red": "#FF2A1F", "green": "#3DFF6E", "blue": "#3DA5FF", "yellow": "#FFE14D", "white": "#FFFFFF",
                         "golden": "#FFC83D", "orange": "#FF8A1F", "purple": "#B44CFF"}[glow["colour"]]
                for o in a[1]["col"].all_objects:
                    if re.search(r"_(?:eye|iris|blink)_", o.name) and o.type == "MESH" and o.data.materials:
                        painted.append((o, o.data.materials[0]))
                        o.data.materials[0] = make_mat(f"eyes_{glow['colour']}", shade, roughness=0.2, emission=6.0, pattern="solid")
        for f_idx in range(n_frames):
            t = f_idx / float(render_fps)
            u = f_idx / float(max(1, n_frames - 1))
            mf = bool(mouth_flags[f_idx]) if f_idx < len(mouth_flags) else False
            en_val = safe_float(energy_vals[f_idx], 0.0, 0.0, 2.0) if f_idx < len(energy_vals) else 0.0
            open_val = safe_float(open_vals[f_idx], 0.0, 0.0, 1.0) if f_idx < len(open_vals) else (0.55 if mf else 0.0)
            wide_val = safe_float(wide_vals[f_idx], 0.5, 0.0, 1.0) if f_idx < len(wide_vals) else 0.5

            # Where everyone is on this frame (walkers move from slot to to_slot).
            now, spk_i, focus_pt, group_pt, lead_size = staging(u)
            if peek:
                spots = window_peek.layout([a[2] for a in active_rigs], [a[1]["scale"] for a in active_rigs], u)
                now = [at for at, _ in spots]
            animate_set(room_cols[rk], s_idx * 3.0 + t)
            animate_doors(room_cols[rk], now)
            village_lit = not sh.get("dark") and (out_at is None or t < out_at)
            light_village(village_lit)
            animate_village(room_cols[rk], s_idx * 3.0 + t, day_time)
            if rk == "medieval_town" and f_idx == 0 and _USE_TEXTURES:
                try:
                    import town_realism

                    town_realism.set_time(room_cols[rk], day_time)
                except Exception as exc:
                    log(f"WARN: sky change skipped: {exc}")

            # Long lines get a second angle halfway through, like an edited scene.
            shot_cam, cam_u = cam_preset, u
            punch = {"medium_dialogue": "closeup_face", "closeup_face": "medium_dialogue",
                     "low_hero": "closeup_face", "title_wide": "medium_dialogue",
                     "establishing": "medium_dialogue"}.get(cam_preset)
            if cam_preset == "wide_push" and rk == "cottage" and all(a[3] == a[5] for a in active_rigs):
                punch = "medium_dialogue"
            if punch and n_frames / render_fps > 2.5:
                shot_cam = punch if u >= 0.5 else cam_preset
                cam_u = (u * 2.0) % 1.0 if u < 1.0 else 1.0
            if active_rigs and shot_cam not in angles and not stage and not peek:
                second = bool(punch) and n_frames / render_fps > 2.5
                first, last = ((0.5, 1.0) if u >= 0.5 else (0.0, 0.5)) if second else (0.0, 1.0)
                angles[shot_cam] = clear_angle(shot_cam, first, last)
                if len(angles) == 1:
                    face_turn = angles[shot_cam][0]
                if angles[shot_cam] != (0.0, 1.0):
                    log(f"  Shot {s_idx + 1}: scenery in the way, {shot_cam} camera turned "
                        f"{angles[shot_cam][0]:+.0f} deg at {angles[shot_cam][1] * 100:.0f}% distance")
            cam_yaw, cam_dist = angles.get(shot_cam, (0.0, 1.0))

            if stage:
                act_out(t)
                for i, a in enumerate(active_rigs):
                    smooth_joints(a[1], memory, 1.0 - math.exp(-1.0 / (render_fps * 0.05)))
                    a[1]["root"].scale = (a[1]["scale"] * fits[i],) * 3
                stage.place(t, shot_len, cast_rigs)
            for i, (c_idx, rig, m, start, rot_z, end) in enumerate(() if stage else active_rigs):
                pos = now[i]
                moving = end != start and not peek
                # Hidden once inside a house; appears as they step out of one.
                to_door = str(m.get("to_slot") or "").startswith("door")
                from_door = str(m.get("slot") or "").startswith("door")
                inside = moving and ((to_door and u > 0.9) or (from_door and not to_door and u < 0.1))
                set_collection_visible(rig["col"], not inside)
                if moving:
                    rot_z = heading_deg(start, end)
                elif m.get("rot_z") is None:
                    rot_z += face_turn * 0.75  # stay turned toward a camera that had to move
                cid = rig["char_id"]
                is_spk = (cid == speaker)
                speaks = bool(mouth_target) and (cid.upper() == mouth_target.upper())
                act = str(m.get("action") or "idle").lower().strip()
                if moving:
                    act = "walk"
                elif act == "idle" and speaks:  # whole line, not per syllable
                    act = "talk"
                eyes = str(m.get("eyes") or "open").lower().strip()
                blink = blink_at(t + c_idx * 0.37, rig.get("blink_seed", 0.0)) and (not rig["is_glow"])
                en = en_val if (is_spk or speaks) else 0.0
                if speaks and open_val > 0.05:
                    ms = "shock" if eyes == "shock" else "open"
                elif eyes == "happy":
                    ms = "smile"
                elif eyes == "shock":
                    ms = "shock"
                else:
                    ms = "closed"
                pose_character(
                    rig, pos, rot_z, act, eyes, ms, t + s_idx * 0.3, en, blink,
                    mouth_open=open_val if speaks else 0.0,
                    mouth_wide=wide_val if speaks else 0.5,
                    shot_t=10.0 if rig["name"] in held and act != "talk" else t,
                    variant=s_idx + c_idx,
                )
                smooth_joints(rig, memory, 1.0 - math.exp(-1.0 / (render_fps * 0.08)))
                if i not in fits:
                    fits[i] = fit_under_ceiling(rig, room_cols[rk], act == "float")
                rig["root"].scale = (rig["scale"] * fits[i],) * 3
                if peek:
                    rig["root"].scale = (spots[i][1],) * 3
                # Listeners turn their heads toward whoever is talking.
                if spk_i is not None and i != spk_i and not moving:
                    turn = clamp(wrap_deg(heading_deg(pos, now[spk_i]) - rot_z), -35.0, 35.0)
                    rig["head"].rotation_euler.z += math.radians(turn)

            cpos, ctgt, clens, croll, anchor = camera_at(shot_cam, cam_u, focus_pt, group_pt, lead_size)
            if stage:
                cpos, ctgt, clens = stage_view
                near = 1.04 - 0.05 * ease_in_out_sine(u)  # slow push in
                cpos, croll = tuple(q + (p - q) * near for p, q in zip(cpos, ctgt)), 0.0
                anchor = ctgt
            if peek:
                cpos, ctgt, clens, croll, anchor = window_peek.CAMERA, window_peek.TARGET, window_peek.LENS, 0.0, window_peek.TARGET
                shot_cam = "window_peek"
                cpos = (cpos[0], cpos[1] + 0.5 * ease_in_out_sine(u), cpos[2])  # slow push in
                if f_idx == n_frames - 1:
                    bpy.context.view_layer.update()
                    for _i, rig, m, *_ in active_rigs:
                        head = rig["head"].matrix_world @ Vector((0.0, 0.0, 0.32))
                        if not stage_props.sight(scene, cpos, head, {o.name for o in rig["col"].all_objects}):
                            raise SystemExit(f"ERROR: shot {s_idx + 1} \"{sh.get('text')}\" cannot show {m.get('id')} at the window. Not rendering it.")
            cpos = camera_clear.turn_about(cpos, anchor, cam_yaw, cam_dist)
            ctgt = camera_clear.turn_about(ctgt, anchor, cam_yaw, cam_dist)
            turn_sky(room_cols[rk], cam_yaw, anchor)
            if camera_float:
                # Gentle handheld float: keeps the frame breathing even when the
                # preset's own move has eased to a stop at u = 0 or u = 1.
                ph = s_idx * 1.7
                cpos = (
                    cpos[0] + 0.045 * math.sin(2.0 * math.pi * 0.85 * u + ph),
                    cpos[1] + 0.020 * math.sin(2.0 * math.pi * 0.40 * u + ph + 2.1),
                    cpos[2] + 0.032 * math.sin(2.0 * math.pi * 0.62 * u + ph + 1.3),
                )
                croll = croll + 0.18 * math.sin(2.0 * math.pi * 0.55 * u + ph)
            cam_data.lens = clamp(safe_float(clens, 28.0), 10.0, 200.0)
            _apply_dof(cam_data, shot_cam, cpos, ctgt, cinematic=cinematic_mode)
            point_camera_at(cam_obj, cpos, ctgt, roll_deg=croll)

            if day_time == "night":
                lamps = stage.lamps(t, shot_len) if stage else []
                if rk == "medieval_town" and village_lit:
                    lamps += [(at, 2.6, 0.6, stage_props.WARM) for at in VILLAGE_LAMPS]
                if rk == "medieval_town":
                    bpy.context.view_layer.update()
                    lamps += moonlight(scene, cam_obj, room_cols[rk])
                if rk == "cottage":  # the fire in the hearth
                    lamps.append(((0.0, 7.9, 0.9), 9.0, 0.6, stage_props.WARM))
                for a in active_rigs:
                    if a[1]["is_glow"] and not (peek and window_peek.drop(u) > 0.03):  # no glow through the wall
                        head = a[1]["head"].matrix_world @ Vector((0.0, -0.35, 0.33))
                        tone = (1.0, 0.16, 0.12) if glow.get("colour") == "red" else (0.3, 0.9, 1.0) if a[1]["char_id"] == "TITAN" else (0.75, 0.4, 1.0)
                        lamps.append((head, 0.5 * a[1]["scale"], 0.9, tone))
                lamp_log.append(lamps_in_frame(scene, cam_obj, lamps))

            # Workbench's cast shadows streak diagonally across the open village sky.
            if is_wb and rk == "medieval_town":
                scene.display.shading.show_shadows = False
            elif is_wb and not fast_mode:
                scene.display.shading.show_shadows = True
            out_path = frames_dir / f"{f_idx + 1:04d}{out_ext}"
            if film_shot:
                film.lens(cam_data, cpos, ctgt)
                if not film.render(scene, out_path):
                    film.leave(scene)
                    apply_mood(scene, lights, mood, is_wb)
                    film_shot = False
            if not film_shot:
                is_wb = _render_frame_with_fallback(
                    scene,
                    lights,
                    mood,
                    is_wb,
                    scale_pct,
                    out_path,
                    fast_mode=fast_mode,
                    aa_override=aa_override,
                )
            if not out_path.exists() or out_path.stat().st_size == 0:
                raise RuntimeError(f"Blender finished frame {out_path} but file is missing or empty.")
            shot_frames += 1
            total_frames += 1

            if (f_idx + 1) % max(1, n_frames // 2) == 0 or f_idx == n_frames - 1:
                log(f"  Shot {s_idx + 1}/{len(shots)} [{rk}/{cam_preset}] frame {f_idx + 1}/{n_frames}")

        if lamp_log:
            (frames_dir / "lamps.json").write_text(json.dumps(lamp_log))
        for o, mat in painted:
            o.data.materials[0] = mat
        if peek:
            peek.close()
        if stage:
            stage.remove()
            for rig in cast_rigs.values():
                rig["root"].rotation_euler.x = 0.0
        log(f"  -> Shot {s_idx + 1}/{len(shots)} rendered {shot_frames} frames in {time.time() - st0:.1f}s")

    if total_frames == 0:
        raise SystemExit("ERROR: Zero frames were rendered across all shots.")

    log(f"ALL {len(shots)} SHOTS RENDERED ({total_frames} frames) in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        log("FATAL: Unhandled exception during Blender render:")
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)
