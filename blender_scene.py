"""
blender_scene.py - Hardened headless Blender 3D Roblox-inspired stylized renderer.
Compatible with Blender 3.6, 4.x, and 5.x on CPU-only runners (Workbench or Eevee).
Executed by make_episode.py:
    blender --background --python blender_scene.py -- manifest.json [options]
"""
from __future__ import annotations

import argparse
import json
import math
from array import array
import sys
import time
import traceback
from pathlib import Path

import bpy
import bmesh
from mathutils import Matrix, Vector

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


# ---------------------------------------------------------------------------
# CARTOON FACE DECALS (2D PNG layers on the blocky head)
# ---------------------------------------------------------------------------
_FACES_DIR: Path | None = None
_FACE_DECALS = True
_FACE_IMG_CACHE: dict[tuple[str, str], "bpy.types.Image | None"] = {}

FACE_EYE_MAP = {
    "neutral": "eyes_neutral", "open": "eyes_neutral", "happy": "eyes_happy",
    "worried": "eyes_worried", "sad": "eyes_worried", "shock": "eyes_shocked",
    "shocked": "eyes_shocked", "angry": "eyes_angry", "smug": "eyes_smug",
    "blink": "eyes_blink", "closed": "eyes_blink",
}


def _resolve_faces_dir() -> Path | None:
    cands = []
    if _FACES_DIR is not None:
        cands.append(_FACES_DIR)
    here = Path(__file__).resolve().parent
    cands += [here / "assets" / "faces", Path.cwd() / "assets" / "faces"]
    for c in cands:
        try:
            if c.is_dir() and any(c.glob("*.png")):
                return c
        except OSError:
            continue
    return None


def _face_image(stem: str, skin_hex: str):
    """Load a decal PNG and composite it over the character's skin colour.

    Workbench's TEXTURE colour mode ignores image alpha, so a transparent PNG
    would render as a dark plate. Flattening each layer onto the exact skin
    colour makes the plate blend into the head with no visible seam.

    Uses only the standard library (Blender ships without numpy) and returns
    None on any problem so the caller falls back to the 3D face.
    """
    if not _FACE_DECALS:
        return None
    key = (stem, skin_hex)
    if key in _FACE_IMG_CACHE:
        return _FACE_IMG_CACHE[key]

    img = None
    d = _resolve_faces_dir()
    fp = (d / f"{stem}.png") if d is not None else None
    if fp is not None and fp.is_file():
        src = None
        try:
            src = bpy.data.images.load(str(fp), check_existing=False)
            try:
                src.alpha_mode = "STRAIGHT"
            except Exception:
                pass
            w, h = int(src.size[0]), int(src.size[1])
            if w < 2 or h < 2:
                raise ValueError(f"bad decal size {w}x{h}")

            norm, _ = _normalize_hex(skin_hex)
            skin = (
                int(norm[0:2], 16) / 255.0,
                int(norm[2:4], 16) / 255.0,
                int(norm[4:6], 16) / 255.0,
            )
            buf = array.array("f", bytes(4 * w * h * 4))
            src.pixels.foreach_get(buf)
            for i in range(0, len(buf), 4):
                a = buf[i + 3]
                if a < 0.999:
                    ia = 1.0 - a
                    buf[i] = buf[i] * a + skin[0] * ia
                    buf[i + 1] = buf[i + 1] * a + skin[1] * ia
                    buf[i + 2] = buf[i + 2] * a + skin[2] * ia
                    buf[i + 3] = 1.0
            img = bpy.data.images.new(f"face_{stem}_{norm}", width=w, height=h, alpha=False)
            img.pixels.foreach_set(buf)
            try:
                img.pack()
            except Exception:
                pass
        except Exception as exc:
            log(f"WARN: Could not build face decal {stem} ({exc}); using the 3D face")
            img = None
        finally:
            if src is not None:
                try:
                    bpy.data.images.remove(src)
                except Exception:
                    pass
    _FACE_IMG_CACHE[key] = img
    return img


def make_decal_mat(name: str, stem: str, skin_hex: str):
    """Material for one decal layer: image texture, no alpha needed."""
    img = _face_image(stem, skin_hex)
    if img is None:
        return None
    mat = bpy.data.materials.new(name=name)
    try:
        mat.diffuse_color = hex_to_rgba(f"#{_normalize_hex(skin_hex)[0]}", linear=True)
    except Exception:
        pass
    try:
        mat.roughness = 0.9
        mat.metallic = 0.0
    except Exception:
        pass
    if hasattr(mat, "use_nodes"):
        try:
            mat.use_nodes = True
        except Exception:
            pass
    nt = getattr(mat, "node_tree", None)
    if nt is not None:
        nodes, links = nt.nodes, nt.links
        bsdf = next((n for n in nodes if getattr(n, "type", None) == "BSDF_PRINCIPLED"), None)
        if bsdf is None:
            bsdf = nodes.new("ShaderNodeBsdfPrincipled")
            out = next((n for n in nodes if getattr(n, "type", None) == "OUTPUT_MATERIAL"), None)
            if out is not None:
                links.new(bsdf.outputs[0], out.inputs[0])
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.location = (-380, 260)
        tex.extension = "EXTEND"
        if "Base Color" in bsdf.inputs:
            links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        set_bsdf_input(bsdf, ["Roughness"], 0.9)
        set_bsdf_input(bsdf, ["Specular IOR Level", "Specular"], 0.05)
        nodes.active = tex
    return mat


def set_decal_stem(mat, stem: str, skin_hex: str) -> bool:
    """Swap the image on an existing decal material."""
    if mat is None:
        return False
    img = _face_image(stem, skin_hex)
    if img is None:
        return False
    nt = getattr(mat, "node_tree", None)
    if nt is None:
        return False
    tex = next((n for n in nt.nodes if getattr(n, "type", None) == "TEX_IMAGE"), None)
    if tex is None:
        return False
    if tex.image is not img:
        tex.image = img
    return True


def create_decal_quad(name, w, h, loc, mat, col, parent=None):
    """Flat quad facing -Y with clean UVs (used for the face decal layers)."""
    mesh = bpy.data.meshes.new(f"{name}_mesh")
    hw, hh = w / 2.0, h / 2.0
    mesh.from_pydata(
        [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)],
        [], [(0, 1, 2, 3)],
    )
    mesh.update()
    try:
        uvl = mesh.uv_layers.new(name="UVMap")
        for i, uv in enumerate([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]):
            uvl.data[i].uv = uv
    except Exception as exc:
        log(f"WARN: UV create failed for {name}: {exc}")
    obj = bpy.data.objects.new(name, mesh)
    obj.location = loc
    obj.rotation_euler = (math.pi / 2.0, 0.0, 0.0)
    if mat is not None:
        try:
            obj.data.materials.append(mat)
        except Exception:
            pass
    try:
        obj.visible_shadow = False
    except Exception:
        pass
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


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
    for obj in objs:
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


def resolve_char_id(raw_id) -> str:
    cid = str(raw_id or "ZANE").upper().strip()
    cid = CHAR_ALIASES.get(cid, cid)
    return cid if cid in CHARACTER_DEFS else "ZANE"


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
    m_mouth = make_mat(f"{name}_mouth", "#301218", roughness=0.45)
    m_tongue = make_mat(f"{name}_tongue", "#E85B6B", roughness=0.45)
    m_blush = make_mat(f"{name}_blush", "#F28B95", roughness=0.55)

    # Body container (lets us bob/breathe/tilt torso cleanly)
    body = create_empty(f"{name}_body", (0.0, 0.0, 0.92), col=col, parent=root)

    # Pelvis & Torso
    create_box(f"{name}_pelvis", (0.64, 0.35, 0.16), (0.0, 0.0, -0.02), m_pants, col, bevel=0.025, parent=body)
    create_box(f"{name}_torso", (0.68, 0.38, 0.74), (0.0, 0.0, 0.41), m_torso, col, bevel=0.04, parent=body)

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
    arms = {}
    for side, sx in (("L", -0.49), ("R", 0.49)):
        arm_p = create_empty(f"{name}_arm_{side}", (sx, 0.0, 0.68), col=col, parent=body)
        create_box(f"{name}_armbox_{side}", (0.25, 0.26, 0.62), (0.0, 0.0, 0.0), m_sleeve, col, bevel=0.04, pivot_offset=(0.0, 0.0, -0.25), parent=arm_p)
        create_box(f"{name}_hand_{side}", (0.21, 0.21, 0.18), (0.0, 0.0, -0.63), m_skin, col, bevel=0.04, parent=arm_p)
        if base_def.get("cuff"):
            # Zane's forearms are bare skin below a short black sleeve, like the reference
            create_box(f"{name}_forearm_{side}", (0.25, 0.26, 0.30), (0.0, 0.0, -0.40), m_skin, col, bevel=0.04, parent=arm_p)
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
        create_box(f"{name}_sole_{side}", (0.30, 0.42, 0.06), (0.0, -0.07, -0.48), m_trim, col, bevel=0.015, parent=knee_p)
        legs[side] = hip_p
        knees[side] = knee_p

    # Neck & Head pivot (on body)
    create_cylinder(f"{name}_neck", 0.14, 0.14, (0.0, 0.0, 0.82), m_skin, col, segs=12, parent=body)
    head_p = create_empty(f"{name}_head_pivot", (0.0, 0.0, 0.86), col=col, parent=body)
    create_box(f"{name}_head", (0.64, 0.58, 0.58), (0.0, 0.0, 0.32), m_skin, col, bevel=0.14, bevel_segs=3, parent=head_p)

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

    # Expressive 3D glossy face (works crisply in BOTH Workbench and Eevee)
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
        else:
            sc = create_sphere(f"{name}_sclera_{side}", 0.092, (ex, -0.296, 0.32), m_white, col, scale=(1.0, 0.35, 1.05), segs=14, rings=8, parent=head_p)
            ir = create_sphere(f"{name}_iris_{side}", 0.065, (ex, -0.312, 0.32), m_eye, col, scale=(1.0, 0.35, 1.05), segs=14, rings=8, parent=head_p)
            pu = create_sphere(f"{name}_pupil_{side}", 0.036, (ex, -0.324, 0.32), m_black, col, scale=(1.0, 0.35, 1.0), segs=12, rings=8, parent=head_p)
            gl = create_sphere(f"{name}_glint_{side}", 0.018, (ex + 0.024, -0.334, 0.348), m_white, col, scale=(1.0, 0.35, 1.0), segs=10, rings=6, parent=head_p)
            eye_parts.extend([sc, ir, pu, gl])
            bl = create_box(f"{name}_blink_{side}", (0.18, 0.03, 0.028), (ex, -0.318, 0.315), m_brow, col, bevel=0.008, parent=head_p)
            bl.hide_render = True
            bl.hide_viewport = True
            blink_bars.append(bl)
            create_sphere(f"{name}_blush_{side}", 0.055, (ex * 1.48, -0.295, 0.23), m_blush, col, scale=(1.1, 0.28, 0.65), segs=10, rings=6, parent=head_p)

        br = create_box(f"{name}_brow_{side}", (0.17, 0.035, 0.036), (ex, -0.305, 0.44), m_brow, col, bevel=0.008, parent=head_p)
        brows[side] = br

    mouths = {}
    mouth_rest_z = 0.0
    if not is_glow_char:
        mouths["closed"] = create_box(f"{name}_m_closed", (0.13, 0.03, 0.028), (0.0, -0.302, 0.165), m_mouth, col, bevel=0.01, parent=head_p)
        m_open = create_sphere(f"{name}_m_open", 0.075, (0.0, -0.298, 0.162), m_mouth, col, scale=(1.15, 0.35, 0.92), segs=14, rings=8, parent=head_p)
        create_sphere(f"{name}_m_tongue", 0.044, (0.0, -0.312, 0.135), m_tongue, col, scale=(1.0, 0.35, 0.55), segs=10, rings=6, parent=m_open)
        mouths["open"] = m_open
        mouth_rest_z = 0.162
        mouths["shock"] = create_sphere(f"{name}_m_shock", 0.072, (0.0, -0.298, 0.160), m_mouth, col, scale=(0.82, 0.35, 1.25), segs=14, rings=8, parent=head_p)
        mouths["smile"] = create_box(f"{name}_m_smile", (0.19, 0.03, 0.042), (0.0, -0.302, 0.165), m_mouth, col, bevel=0.018, parent=head_p)
        for k, mobj in mouths.items():
            vis = (k == "closed")
            mobj.hide_render = not vis
            mobj.hide_viewport = not vis

    # ---- Cartoon 2D face decals (eyes layer + mouth layer) ----
    # When the PNGs are present the 3D eye/brow/mouth primitives are hidden and
    # the blocky head carries a bold outlined cartoon face instead, which is the
    # look the channel needs. Missing PNGs fall back to the 3D face silently.
    decal_eyes = decal_mouth = None
    if not is_glow_char:
        skin_hex = str(base_def.get("skin") or "#F2C3A0")
        m_eye_decal = make_decal_mat(f"{name}_face_eyes", "eyes_neutral", skin_hex)
        m_mouth_decal = make_decal_mat(f"{name}_face_mouth", "mouth_closed", skin_hex)
        if m_eye_decal is not None:
            decal_eyes = create_decal_quad(
                f"{name}_decal_eyes", 0.62, 0.32, (0.0, -0.3025, 0.365), m_eye_decal, col, parent=head_p
            )
            for obj in list(eye_parts) + list(brows.values()) + list(blink_bars):
                try:
                    obj.hide_render = True
                    obj.hide_viewport = True
                except Exception:
                    pass
            for obj in list(bpy.data.objects):
                if obj.name.startswith(f"{name}_blush_"):
                    try:
                        obj.hide_render = True
                        obj.hide_viewport = True
                    except Exception:
                        pass
        if m_mouth_decal is not None:
            decal_mouth = create_decal_quad(
                f"{name}_decal_mouth", 0.30, 0.20, (0.0, -0.3045, 0.170), m_mouth_decal, col, parent=head_p
            )
            for mobj in mouths.values():
                try:
                    mobj.hide_render = True
                    mobj.hide_viewport = True
                except Exception:
                    pass

    return {
        "name": name,
        "char_id": char_id,
        "col": col,
        "root": root,
        "body": body,
        "head": head_p,
        "arms": arms,
        "legs": legs,
        "knees": knees,
        "eye_parts": eye_parts,
        "blink_bars": blink_bars,
        "brows": brows,
        "mouths": mouths,
        "mouth_rest_z": mouth_rest_z,
        "blink_seed": float(sum((i + 1) * ord(c) for i, c in enumerate(str(char_id))) % 997) / 97.0,
        "scale": s,
        "is_glow": is_glow_char,
        "decal_eyes": decal_eyes,
        "decal_mouth": decal_mouth,
        "face_eyes_stem": "eyes_neutral" if decal_eyes is not None else "",
        "face_mouth_stem": "mouth_closed" if decal_mouth is not None else "",
        "skin_hex": str(base_def.get("skin") or "#F2C3A0"),
    }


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


def pose_character(rig, slot_pos, rot_z_deg, action, eyes, mouth_state, t, energy, blink,
                   mouth_open: float = 0.0, mouth_wide: float = 0.5):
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
    body_z = 0.92 + math.sin(t * 2.1) * 0.014
    weight = math.sin(t * 0.85 + rig.get("blink_seed", 0.0))
    body_rx, body_ry = 0.0, 0.0
    head_rx, head_ry, head_rz = math.sin(t * 1.4) * 0.03, 0.0, math.sin(t * 0.9) * 0.05
    armL_e = (0.08 + math.sin(t * 2.0) * 0.04, 0.0, -0.08)
    armR_e = (0.08 - math.sin(t * 2.0) * 0.04, 0.0, 0.08)
    hipL_e, hipR_e = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    kneeL_e, kneeR_e = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    root_dz = 0.0

    act = str(action or "idle").lower().strip()
    if act == "sit":
        root_dz = -0.34
        hipL_e = (-1.45, 0.0, 0.0)
        hipR_e = (-1.45, 0.0, 0.0)
        kneeL_e = (1.42, 0.0, 0.0)
        kneeR_e = (1.42, 0.0, 0.0)
        armL_e = (-0.65, 0.0, -0.08)
        armR_e = (-0.65, 0.0, 0.08)
    elif act == "talk":
        # Head and hands follow the syllable envelope instead of a fixed sine.
        mo = clamp(safe_float(mouth_open, 0.0), 0.0, 1.0)
        body_z += energy * 0.025 + mo * 0.012
        head_rx = -0.05 * energy - 0.09 * mo + math.sin(t * 5.0) * 0.02
        head_rz = math.sin(t * 2.6) * 0.08 + 0.05 * math.sin(t * 7.3) * mo
        armR_e = (-0.55 - 0.35 * math.sin(t * 6.5) * (0.4 + energy) - 0.30 * mo, 0.0, 0.20)
        armL_e = (-0.25 + 0.18 * math.cos(t * 5.2) + 0.12 * mo, 0.0, -0.14)
    elif act == "shock":
        body_rx = 0.16
        head_rx = -0.18
        armL_e = (-1.85, 0.0, -0.45)
        armR_e = (-1.85, 0.0, 0.45)
        root_dz = math.sin(min(t * 9.0, math.pi)) * 0.12 if t < 0.35 else 0.0
    elif act == "wave":
        armR_e = (-2.45, 0.0, 0.35 + math.sin(t * 10.0) * 0.28)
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
    elif act == "cheer":
        hop = abs(math.sin(t * 6.5)) * 0.16
        root_dz = hop
        armL_e = (-2.70, 0.0, -0.25)
        armR_e = (-2.70, 0.0, 0.25)
        head_rx = -0.12
    elif act == "walk":
        sw = math.sin(t * 7.2) * 0.55
        hipL_e = (sw, 0.0, 0.0)
        hipR_e = (-sw, 0.0, 0.0)
        kneeL_e = (max(0.0, -sw) * 0.65, 0.0, 0.0)
        kneeR_e = (max(0.0, sw) * 0.65, 0.0, 0.0)
        armL_e = (-sw * 0.85, 0.0, -0.08)
        armR_e = (sw * 0.85, 0.0, 0.08)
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
    else:
        bL.location.z, bR.location.z = 0.44, 0.44
        bL.rotation_euler = (0.0, 0.0, 0.0)

    if rig["mouths"]:
        openness = clamp(safe_float(mouth_open, 0.0), 0.0, 1.0)
        wideness = clamp(safe_float(mouth_wide, 0.5), 0.0, 1.0)
        if openness < 0.05:
            ms = mouth_state if mouth_state in ("closed", "smile") else "closed"
        else:
            ms = "open"
        for k, mobj in rig["mouths"].items():
            vis = (k == ms)
            mobj.hide_render = not vis
            mobj.hide_viewport = not vis
            if k == "open" and vis:
                # Jaw drops with the syllable envelope, mouth widens on 'ee'
                # sounds and stays round on 'oh'/'oo'.
                h = 0.28 + 1.20 * openness
                w = 0.88 + 0.42 * wideness
                mobj.scale = (1.05 * w, 1.0, 0.92 * h)
                mobj.location.z = rig.get("mouth_rest_z", 0.162) - 0.028 * (h - 0.6)

    # ---- drive the 2D cartoon decal layers from the same expression state ----
    if rig.get("decal_eyes") is not None:
        want = "eyes_blink" if blink else FACE_EYE_MAP.get(ey, "eyes_neutral")
        if want != rig.get("face_eyes_stem"):
            mats = rig["decal_eyes"].data.materials
            if set_decal_stem(mats[0] if mats else None, want, rig.get("skin_hex", "#F2C3A0")):
                rig["face_eyes_stem"] = want
    if rig.get("decal_mouth") is not None:
        openness_d = clamp(safe_float(mouth_open, 0.0), 0.0, 1.0)
        ms_d = str(mouth_state or "").lower().strip()
        if ms_d == "shock":
            want_m = "mouth_shock"
        elif openness_d < 0.12:
            want_m = "mouth_smile" if ms_d == "smile" else "mouth_closed"
        elif openness_d < 0.55:
            want_m = "mouth_half"
        else:
            want_m = "mouth_open"
        if want_m != rig.get("face_mouth_stem"):
            mats = rig["decal_mouth"].data.materials
            if set_decal_stem(mats[0] if mats else None, want_m, rig.get("skin_hex", "#F2C3A0")):
                rig["face_mouth_stem"] = want_m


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
    _add_skyline(col, "st_left", 6.0, 38.0, 3.5, 7, seed=3)
    for obj in list(col.objects):
        if obj.name.startswith("st_left"):
            obj.location.x -= 11.2
    _add_skyline(col, "st_right", 6.0, 38.0, 3.5, 7, seed=19)
    for obj in list(col.objects):
        if obj.name.startswith("st_right"):
            obj.location.x += 11.2
    # Lightweight dressing: blocky stylized trees, fire hydrant, street sign, glowing awning trims
    m_bark = make_mat("st_bark", "#5C402C", roughness=0.72, pattern="planks")
    m_leaf = make_mat("st_leaf", "#2D7D57", roughness=0.58, pattern="fabric")
    m_hyd = make_mat("st_hyd", "#D93848", roughness=0.30, metallic=0.3, pattern="metal")
    m_sign = make_mat("st_sign_c", "#3CE8FF", roughness=0.18, emission=2.8, pattern="scanlines")
    for sx in (-6.2, 6.2):
        for ty in (6.0, 15.5, 25.0):
            create_cylinder(f"st_trk_{sx}_{ty}", 0.22, 1.85, (sx, ty, 1.05), m_bark, col, segs=8)
            create_box(f"st_lf1_{sx}_{ty}", (1.55, 1.55, 1.15), (sx, ty, 2.35), m_leaf, col, bevel=0.12)
            create_box(f"st_lf2_{sx}_{ty}", (1.05, 1.05, 0.85), (sx, ty, 3.10), m_leaf, col, bevel=0.10)
    create_cylinder("st_hyd", 0.16, 0.72, (4.85, 4.4, 0.56), m_hyd, col, segs=10)
    create_cylinder("st_hyd_cap", 0.19, 0.14, (4.85, 4.4, 0.94), m_hyd, col, segs=10)
    create_cylinder("st_sg_pole", 0.05, 2.5, (-4.9, 4.6, 1.45), m_pole, col, segs=8)
    create_box("st_sg_box", (0.95, 0.10, 0.42), (-4.9, 4.6, 2.75), m_sign, col, bevel=0.02)
    _add_skyline(col, "st_far", 38.0, 48.0, 20.0, 10, seed=29)
    create_sphere("st_sun_orb", 3.6, (7.0, 46.0, 15.0), m_orb, col, segs=20, rings=12)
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


ROOM_BUILDERS = {
    "bedroom_window": build_bedroom_window,
    "city_street": build_city_street,
    "lab_interior": build_lab_interior,
    "classroom": build_classroom,
    "classroom_wide": build_classroom,
    "hallway": build_hallway,
    "rooftop": build_rooftop,
    "alleyway": build_alleyway,
    "subway_platform": build_subway_platform,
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
    dist = 5.4 if room_key != "hallway" else 5.8
    pos = (gx + 0.2 - 0.2 * e, gy - dist + 0.95 * e, gz + 0.32)
    tgt = (gx, gy + 0.6, gz - 0.08)
    return pos, tgt, 28.0 + 4.0 * e, 0.0


# ---------------------------------------------------------------------------
# RENDER ENGINE CONFIG (Blender 3.6 / 4.x / 5.x safe!)
# ---------------------------------------------------------------------------
_VALID_RENDER_AA = frozenset({"OFF", "FXAA", "5", "8", "11", "16"})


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
        ("cavity_ridge_factor", 1.15),
        ("cavity_valley_factor", 1.05),
        ("curvature_ridge_factor", 0.90),
        ("curvature_valley_factor", 0.80),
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
):
    w = max(64, int(width))
    h = max(64, int(height))
    if w % 2 != 0:
        w += 1
    if h % 2 != 0:
        h += 1
    pct = max(25, min(100, int(scale_pct)))

    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = pct
    scene.render.use_overwrite = True
    if hasattr(scene.render, "use_file_extension"):
        try:
            scene.render.use_file_extension = True
        except Exception:
            pass

    fmt = str(img_format or "PNG").upper().strip()
    if fmt == "JPG":
        fmt = "JPEG"
    if fmt not in ("PNG", "JPEG"):
        fmt = "PNG"
    out_ext = ".jpg" if fmt == "JPEG" else ".png"

    img_settings = scene.render.image_settings
    if hasattr(img_settings, "media_type"):
        try:
            img_settings.media_type = "IMAGE"
        except Exception:
            pass
    try:
        img_settings.file_format = fmt
    except Exception as exc:
        log(f"WARN: Could not set file_format={fmt}: {exc}; falling back to PNG.")
        img_settings.file_format = "PNG"
        fmt, out_ext = "PNG", ".png"
    try:
        img_settings.color_mode = "RGB"
    except Exception:
        pass
    try:
        if fmt == "JPEG" and hasattr(img_settings, "quality"):
            eff_q = safe_int(jpeg_quality, 85 if fast_mode else 92, 50, 100) if jpeg_quality is not None else (85 if fast_mode else 92)
            img_settings.quality = eff_q
        elif fmt == "PNG" and hasattr(img_settings, "compression"):
            img_settings.compression = 0
    except Exception:
        pass

    try:
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
    except Exception:
        pass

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

    if is_workbench:
        _apply_workbench_shading(scene, pct, fast_mode=fast_mode, aa_override=aa_override)
    elif hasattr(scene, "eevee"):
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
    return is_workbench, out_ext


def parse_cli_args(argv: list[str]):
    raw_args = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser(description="Headless Blender episode renderer", add_help=False)
    parser.add_argument("manifest", nargs="?", default="build/manifest.json")
    parser.add_argument("--engine", default=None)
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
    parser.add_argument("--faces-dir", default=None, help="Folder with the cartoon face decal PNGs")
    parser.add_argument("--no-face-decals", action="store_true", help="Disable 2D face decals (use the 3D face)")
    parser.add_argument("--use-textures", action="store_true")
    parser.add_argument("--no-textures", action="store_true")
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
    global _TEX_DIR, _USE_TEXTURES, _FACES_DIR, _FACE_DECALS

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

    fast_mode = bool(args.fast or manifest.get("fast", False))
    tex_dir_raw = args.textures_dir or manifest.get("textures_dir")
    if tex_dir_raw:
        cand = Path(str(tex_dir_raw))
        _TEX_DIR = cand if cand.exists() else None
    else:
        _TEX_DIR = None
    # Built-in procedural tile textures are ON by default unless --no-textures or legacy --fast.
    if args.no_textures:
        _USE_TEXTURES = False
    elif args.use_textures:
        _USE_TEXTURES = True
    elif isinstance(manifest.get("use_textures"), bool):
        _USE_TEXTURES = manifest["use_textures"]
    else:
        _USE_TEXTURES = not fast_mode

    # cartoon face decals: CLI wins, then the manifest, then auto-detect
    if getattr(args, "no_face_decals", False):
        _FACE_DECALS = False
    else:
        _FACE_DECALS = True
    fd = getattr(args, "faces_dir", None) or manifest.get("faces_dir")
    if fd:
        cand = Path(str(fd))
        if not cand.is_absolute():
            cand = (manifest_path.parent / cand)
        if cand.is_dir():
            _FACES_DIR = cand
        else:
            log(f"WARN: faces_dir not found: {fd}")
    log(f"Face decals: {_FACE_DECALS} | dir={_FACES_DIR or _resolve_faces_dir()}")

    t0 = time.time()
    clear_scene()
    scene = bpy.context.scene

    engine_choice = args.engine or manifest.get("engine", "workbench")
    width = safe_int(args.width if args.width is not None else manifest.get("width", 1280), 1280, 64, 7680)
    height = safe_int(args.height if args.height is not None else manifest.get("height", 720), 720, 64, 4320)
    # Honor pre-scaled manifests (resolution_percentage=100) so we never double-scale.
    if args.scale is not None:
        scale_pct = safe_int(args.scale, 100, 25, 100)
    elif manifest.get("resolution_percentage") is not None:
        scale_pct = safe_int(manifest.get("resolution_percentage"), 100, 25, 100)
    else:
        scale_pct = safe_int(manifest.get("scale", 100), 100, 25, 100)
    img_format = args.img_format or manifest.get("format", "PNG")
    aa_override = args.aa or manifest.get("aa")
    camera_float = not bool(getattr(args, "no_camera_float", False))
    if manifest.get("camera_float") is False:
        camera_float = False
    jpeg_quality = args.jpeg_quality if args.jpeg_quality is not None else manifest.get("jpeg_quality")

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
    )

    cam_data = bpy.data.cameras.new("MainCam")
    cam_data.clip_start = 0.1
    cam_data.clip_end = 150.0
    cam_obj = bpy.data.objects.new("MainCam", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    lights = setup_lights_and_world(scene)

    needed_rooms = {resolve_room_key(sh.get("room", "bedroom_window")) for sh in shots if isinstance(sh, dict)}
    if not needed_rooms:
        needed_rooms = {"city_street"}

    room_cols = {}
    for rk in sorted(needed_rooms):
        log(f"Building 3D set: {rk}")
        room_cols[rk] = ROOM_BUILDERS[rk]()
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
    log(f"Rendering {len(shots)} shots at {render_fps} fps (textures={_USE_TEXTURES})...")

    active_room = None
    total_frames = 0

    for s_idx, sh in enumerate(shots):
        if not isinstance(sh, dict):
            log(f"WARN: Skipping non-dict shot entry at index {s_idx}")
            continue
        st0 = time.time()
        rk = resolve_room_key(sh.get("room", "bedroom_window"))
        if rk not in room_cols:
            rk = next(iter(room_cols))

        if active_room != rk:
            if active_room is not None:
                set_collection_visible(room_cols[active_room], False)
            set_collection_visible(room_cols[rk], True)
            active_room = rk

        mood = str(sh.get("mood") or "storm").lower().strip()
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
            if cid == "TITAN":
                face_z = max(2.2, min(4.2, pos[2] + 2.05 * rig["scale"]))
            fpt = (pos[0], pos[1], face_z)
            focus_pts.append(fpt)
            if cid == speaker:
                speaker_focus = fpt
            active_rigs.append((c_idx, rig, m, pos, rot_z))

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
        for f_idx in range(n_frames):
            t = f_idx / float(render_fps)
            u = f_idx / float(max(1, n_frames - 1))
            mf = bool(mouth_flags[f_idx]) if f_idx < len(mouth_flags) else False
            en_val = safe_float(energy_vals[f_idx], 0.0, 0.0, 2.0) if f_idx < len(energy_vals) else 0.0
            open_val = safe_float(open_vals[f_idx], 0.0, 0.0, 1.0) if f_idx < len(open_vals) else (0.55 if mf else 0.0)
            wide_val = safe_float(wide_vals[f_idx], 0.5, 0.0, 1.0) if f_idx < len(wide_vals) else 0.5

            for c_idx, rig, m, pos, rot_z in active_rigs:
                cid = rig["char_id"]
                is_spk = (cid == speaker)
                speaks = bool(mouth_target) and (cid.upper() == mouth_target.upper())
                act = str(m.get("action") or "idle").lower().strip()
                if act == "idle" and speaks and open_val > 0.12:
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
                )

            cpos, ctgt, clens, croll = get_camera_pose(cam_preset, u, focus_pt, group_pt, rk)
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
            point_camera_at(cam_obj, cpos, ctgt, roll_deg=croll)

            out_path = frames_dir / f"{f_idx + 1:04d}{out_ext}"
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
