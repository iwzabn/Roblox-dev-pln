#!/usr/bin/env python3
"""
blender_scene.py - Fresh standalone headless Blender 3D stylized renderer.
Compatible with Blender 3.6, 4.x, and 5.x on CPU-only runners (Workbench or Eevee).
Usage:
    blender --background --python-exit-code 1 --python blender_scene.py -- manifest.json [options]
"""
from __future__ import annotations

import argparse
import json
import math
import random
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
_USE_TEXTURES = False
_MAT_CACHE: dict = {}
_IMG_CACHE: dict = {}
_HEX_CHARS = frozenset("0123456789ABCDEF")


def log(msg: str) -> None:
    print(f"[BLENDER] {msg}", flush=True)


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def safe_int(val, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        if val is None or isinstance(val, bool):
            out = default
        else:
            f = float(val)
            out = default if (math.isnan(f) or math.isinf(f)) else int(round(f))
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
            out = float(val)
            if math.isnan(out) or math.isinf(out):
                out = default
    except (TypeError, ValueError):
        out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def ease_in_out_sine(u: float) -> float:
    u = clamp(u, 0.0, 1.0)
    return 0.5 - 0.5 * math.cos(math.pi * u)


def srgb_to_linear(c: float) -> float:
    c = clamp(c, 0.0, 1.0)
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _normalize_hex(hex_str: str | None, fallback: str = "888888") -> tuple[str, float | None]:
    raw = str(hex_str or fallback).strip().lstrip("#").upper()
    if len(raw) == 3 and all(ch in _HEX_CHARS for ch in raw):
        return "".join(ch * 2 for ch in raw), None
    if len(raw) == 8 and all(ch in _HEX_CHARS for ch in raw):
        return raw[:6], int(raw[6:8], 16) / 255.0
    if len(raw) == 6 and all(ch in _HEX_CHARS for ch in raw):
        return raw, None
    return fallback, None


def hex_to_rgba(hex_str: str | None, alpha: float = 1.0, linear: bool = True) -> tuple[float, float, float, float]:
    h, hex_a = _normalize_hex(hex_str)
    r, g, b = int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0
    if linear:
        r, g, b = srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b)
    eff_a = clamp(alpha if hex_a is None else alpha * hex_a, 0.0, 1.0)
    return (r, g, b, eff_a)


def clear_scene() -> None:
    _MAT_CACHE.clear()
    _IMG_CACHE.clear()
    for obj in list(bpy.data.objects):
        try:
            bpy.data.objects.remove(obj, do_unlink=True)
        except Exception:
            pass
    for pool in (
        bpy.data.meshes,
        bpy.data.materials,
        bpy.data.cameras,
        bpy.data.lights,
        bpy.data.images,
        bpy.data.collections,
    ):
        for item in list(pool):
            try:
                pool.remove(item)
            except Exception:
                pass


def set_bsdf_input(bsdf, names: list[str], value) -> None:
    for n in names:
        sock = bsdf.inputs.get(n)
        if sock is not None:
            try:
                sock.default_value = value
            except Exception:
                pass
            return


def _load_or_make_image(tex_name: str | None, hex_color: str, alpha: float = 1.0):
    key = (tex_name or "", hex_color, round(alpha, 2))
    if key in _IMG_CACHE:
        return _IMG_CACHE[key]
    img = None
    if tex_name and _TEX_DIR is not None:
        cand = _TEX_DIR / tex_name
        if cand.is_file():
            try:
                img = bpy.data.images.load(str(cand), check_existing=True)
            except Exception as exc:
                log(f"WARN: Failed loading texture {cand}: {exc}")
    if img is None:
        rgba = hex_to_rgba(hex_color, alpha=alpha, linear=False)
        img = bpy.data.images.new(name=f"solid_{hex_color.lstrip('#')}", width=2, height=2, alpha=True)
        img.pixels.foreach_set(list(rgba) * 4)
        try:
            img.pack()
        except Exception:
            pass
    _IMG_CACHE[key] = img
    return img


def make_mat(
    name: str,
    hex_color: str,
    roughness: float = 0.35,
    metallic: float = 0.0,
    emission: float = 0.0,
    alpha: float = 1.0,
    tex_name: str | None = None,
):
    norm_hex, hex_a = _normalize_hex(hex_color)
    eff_a = clamp(alpha if hex_a is None else alpha * hex_a, 0.0, 1.0)
    key = (name, norm_hex, round(roughness, 2), round(metallic, 2), round(emission, 2), round(eff_a, 2), tex_name or "", _USE_TEXTURES)
    if key in _MAT_CACHE:
        return _MAT_CACHE[key]

    mat = bpy.data.materials.new(name=name)
    rgba = hex_to_rgba(f"#{norm_hex}", alpha=eff_a, linear=True)
    for attr, val in (("diffuse_color", rgba), ("roughness", roughness), ("metallic", metallic)):
        if hasattr(mat, attr):
            try:
                setattr(mat, attr, val)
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
            set_bsdf_input(bsdf, ["Alpha"], eff_a)
            if emission > 0.0:
                set_bsdf_input(bsdf, ["Emission Color", "Emission"], rgba)
                set_bsdf_input(bsdf, ["Emission Strength"], emission)
            if _USE_TEXTURES:
                img = _load_or_make_image(tex_name, f"#{norm_hex}", alpha=eff_a)
                if img is not None:
                    try:
                        tn = nt.nodes.new("ShaderNodeTexImage")
                        tn.image = img
                        tn.location = (-360, 240)
                        if "Base Color" in bsdf.inputs:
                            nt.links.new(tn.outputs["Color"], bsdf.inputs["Base Color"])
                        if tex_name and eff_a < 0.99 and "Alpha" in bsdf.inputs:
                            nt.links.new(tn.outputs["Alpha"], bsdf.inputs["Alpha"])
                        if emission > 0.0 and tex_name:
                            em_sock = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
                            if em_sock is not None:
                                nt.links.new(tn.outputs["Color"], em_sock)
                        nt.nodes.active = tn
                    except Exception as exc:
                        log(f"WARN: Texture link skipped on {name}: {exc}")

    if eff_a < 0.99:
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


def set_collection_visible(col, visible: bool) -> None:
    if col is None:
        return
    if hasattr(col, "hide_render"):
        col.hide_render = not visible
    if hasattr(col, "hide_viewport"):
        col.hide_viewport = not visible


def set_obj_visible(obj, visible: bool) -> None:
    if obj is None:
        return
    obj.hide_render = not visible
    obj.hide_viewport = not visible


# ---------------------------------------------------------------------------
# GEOMETRY PRIMITIVES (clean UVs, beveled Roblox-style edges)
# ---------------------------------------------------------------------------
def _assign_box_uvs(bm, sx: float, sy: float, sz: float, uv_scale: float = 2.0, pivot_offset=(0.0, 0.0, 0.0)) -> None:
    uv_layer = bm.loops.layers.uv.verify()
    ox, oy, oz = pivot_offset
    hx, hy, hz = max(sx, 1e-4), max(sy, 1e-4), max(sz, 1e-4)
    for f in bm.faces:
        ax, ay, az = abs(f.normal.x), abs(f.normal.y), abs(f.normal.z)
        for loop in f.loops:
            p = loop.vert.co
            lx, ly, lz = p.x - ox, p.y - oy, p.z - oz
            if ax >= ay and ax >= az:
                u, v = (ly / hy + 0.5) * uv_scale, (lz / hz + 0.5) * uv_scale
            elif ay >= az:
                u, v = (lx / hx + 0.5) * uv_scale, (lz / hz + 0.5) * uv_scale
            else:
                u, v = (lx / hx + 0.5) * uv_scale, (ly / hy + 0.5) * uv_scale
            loop[uv_layer].uv = (u, v)


def _finalize_mesh(name: str, bm, mat, col, location, rotation, parent):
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
    size: tuple[float, float, float],
    location: tuple[float, float, float],
    mat,
    col,
    bevel: float = 0.025,
    bevel_segs: int = 2,
    pivot_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    parent=None,
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    uv_scale: float = 2.0,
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
    _assign_box_uvs(bm, sx, sy, sz, uv_scale=uv_scale, pivot_offset=pivot_offset)
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_cylinder(
    name: str,
    radius: float,
    depth: float,
    location: tuple[float, float, float],
    mat,
    col,
    segs: int = 16,
    parent=None,
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    radius_top: float | None = None,
):
    r2 = radius if radius_top is None else radius_top
    bm = bmesh.new()
    try:
        bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=radius, radius2=r2, depth=depth, calc_uvs=True)
    except TypeError:
        bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=radius, radius2=r2, depth=depth)
    bm.normal_update()
    for f in bm.faces:
        f.smooth = len(f.verts) <= 4 and abs(f.normal.z) < 0.99
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_sphere(
    name: str,
    radius: float,
    location: tuple[float, float, float],
    mat,
    col,
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0),
    segs: int = 14,
    rings: int = 10,
    parent=None,
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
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
    location: tuple[float, float, float],
    mat,
    col,
    major_segs: int = 24,
    minor_segs: int = 8,
    parent=None,
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
):
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.verify()
    rings_v = []
    for i in range(major_segs):
        th = 2.0 * math.pi * i / major_segs
        ct, st = math.cos(th), math.sin(th)
        loop = []
        for j in range(minor_segs):
            ph = 2.0 * math.pi * j / minor_segs
            cp, sp = math.cos(ph), math.sin(ph)
            loop.append(bm.verts.new(((major_r + minor_r * cp) * ct, minor_r * sp, (major_r + minor_r * cp) * st)))
        rings_v.append(loop)
    for i in range(major_segs):
        ni = (i + 1) % major_segs
        for j in range(minor_segs):
            nj = (j + 1) % minor_segs
            face = bm.faces.new((rings_v[i][j], rings_v[ni][j], rings_v[ni][nj], rings_v[i][nj]))
            face.smooth = True
            for lp, uv in zip(face.loops, ((i / major_segs, j / minor_segs), ((i + 1) / major_segs, j / minor_segs), ((i + 1) / major_segs, (j + 1) / minor_segs), (i / major_segs, (j + 1) / minor_segs))):
                lp[uv_layer].uv = uv
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_empty(name: str, location=(0.0, 0.0, 0.0), col=None, parent=None):
    obj = bpy.data.objects.new(name, None)
    obj.location = location
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


# ---------------------------------------------------------------------------
# CHARACTER DEFINITIONS & STYLIZED RIGS (facing -Y toward camera)
# ---------------------------------------------------------------------------
CHAR_ALIASES = {
    "HERO": "KAI",
    "LEO": "KAI",
    "MIA": "NOVA",
    "FRIEND": "JAX",
    "SCIENTIST": "DOC",
    "GIANT": "TITAN",
    "MONSTER": "ENTITY",
    "SHADOW": "ENTITY",
}

CHARACTER_DEFS = {
    "KAI": {"skin": "#F2C6A0", "torso": "#2563EB", "accent": "#38BDF8", "pants": "#1E293B", "shoe": "#E2E8F0", "hair": "#2B1E19", "iris": "#1D4ED8", "scale": 1.0, "style": "hoodie"},
    "NOVA": {"skin": "#F5CFAF", "torso": "#9333EA", "accent": "#F472B6", "pants": "#1E1B4B", "shoe": "#F8FAFC", "hair": "#3B1F2B", "iris": "#7E22CE", "scale": 0.96, "style": "jacket"},
    "JAX": {"skin": "#C68C63", "torso": "#EA580C", "accent": "#FACC15", "pants": "#334155", "shoe": "#1E293B", "hair": "#171717", "iris": "#166534", "scale": 1.03, "style": "vest"},
    "DOC": {"skin": "#ECC1A1", "torso": "#E2E8F0", "accent": "#0EA5E9", "pants": "#334155", "shoe": "#0F172A", "hair": "#64748B", "iris": "#0F766E", "scale": 1.05, "style": "labcoat"},
    "TITAN": {"skin": "#334155", "torso": "#1E293B", "accent": "#38BDF8", "pants": "#0F172A", "shoe": "#020617", "hair": "#0F172A", "iris": "#38BDF8", "scale": 2.6, "style": "armor"},
    "ENTITY": {"skin": "#1E1B4B", "torso": "#312E81", "accent": "#38BDF8", "pants": "#1E1B4B", "shoe": "#0F172A", "hair": "#0F172A", "iris": "#67E8F9", "scale": 1.18, "style": "entity"},
}

ENTITY_VARIANTS = {
    "": {"body": "#1E1B4B", "glow": "#38BDF8"},
    "storm": {"body": "#172554", "glow": "#38BDF8"},
    "solar": {"body": "#451A03", "glow": "#FBBF24"},
    "ocean": {"body": "#083344", "glow": "#22D3EE"},
    "crimson": {"body": "#450A0A", "glow": "#FB7185"},
    "shadow": {"body": "#09090B", "glow": "#A855F7"},
}


def resolve_char_id(raw_id) -> str:
    cid = str(raw_id or "KAI").upper().strip()
    cid = CHAR_ALIASES.get(cid, cid)
    return cid if cid in CHARACTER_DEFS else "KAI"


def build_character_rig(key: str, char_id: str, variant: str = "") -> dict:
    cfg = CHARACTER_DEFS[char_id]
    is_entity = char_id == "ENTITY"
    is_glow = is_entity or char_id == "TITAN"
    ev = ENTITY_VARIANTS.get(variant, ENTITY_VARIANTS[""]) if is_entity else None

    col = make_collection(f"char_{key}")
    root = create_empty(f"{key}_root", (0.0, 0.0, 0.0), col)
    sc = cfg["scale"]
    root.scale = (sc, sc, sc)

    m_skin = make_mat(f"{key}_skin", ev["body"] if is_entity else cfg["skin"], roughness=0.42, emission=0.8 if is_entity else 0.0)
    m_torso = make_mat(f"{key}_torso", ev["body"] if is_entity else cfg["torso"], roughness=0.45, metallic=0.25 if char_id == "TITAN" else 0.0)
    m_acc = make_mat(f"{key}_acc", ev["glow"] if is_entity else cfg["accent"], roughness=0.28, emission=2.6 if is_glow else 0.0)
    m_pants = make_mat(f"{key}_pants", ev["body"] if is_entity else cfg["pants"], roughness=0.52)
    m_shoe = make_mat(f"{key}_shoe", cfg["shoe"], roughness=0.48)
    m_hair = make_mat(f"{key}_hair", ev["glow"] if is_entity else cfg["hair"], roughness=0.55, emission=1.2 if is_entity else 0.0)
    m_sclera = make_mat(f"{key}_sclera", ev["glow"] if is_entity else "#FFFFFF", roughness=0.22, emission=3.0 if is_glow else 0.0)
    m_iris = make_mat(f"{key}_iris", ev["glow"] if is_entity else cfg["iris"], roughness=0.18, emission=2.4 if is_glow else 0.0)
    m_dark = make_mat(f"{key}_dark", "#0F172A", roughness=0.35)
    m_catch = make_mat(f"{key}_catch", "#FFFFFF", roughness=0.15, emission=1.2)

    torso = create_empty(f"{key}_torso_p", (0.0, 0.0, 0.78), col, root)
    create_box(f"{key}_body", (0.72, 0.42, 0.78), (0.0, 0.0, 0.39), m_torso, col, bevel=0.04, parent=torso)
    create_box(f"{key}_belt", (0.75, 0.45, 0.10), (0.0, 0.0, 0.05), m_dark, col, bevel=0.015, parent=torso)
    create_box(f"{key}_trim", (0.28, 0.45, 0.56), (0.0, -0.01, 0.42), m_acc, col, bevel=0.02, parent=torso)
    if char_id == "TITAN":
        for side, sx in (("l", -0.52), ("r", 0.52)):
            create_box(f"{key}_pauldron_{side}", (0.34, 0.50, 0.28), (sx, 0.0, 0.72), m_acc, col, bevel=0.03, parent=torso)
    if char_id == "DOC":
        create_box(f"{key}_coat_tail", (0.76, 0.44, 0.34), (0.0, 0.03, -0.10), m_torso, col, bevel=0.025, parent=torso)

    leg_l = create_empty(f"{key}_leg_l_p", (-0.19, 0.0, 0.78), col, root)
    leg_r = create_empty(f"{key}_leg_r_p", (0.19, 0.0, 0.78), col, root)
    for side, lp in (("l", leg_l), ("r", leg_r)):
        create_box(f"{key}_leg_{side}", (0.31, 0.34, 0.68), (0.0, 0.0, 0.0), m_pants, col, bevel=0.03, pivot_offset=(0.0, 0.0, -0.34), parent=lp)
        create_box(f"{key}_shoe_{side}", (0.33, 0.42, 0.14), (0.0, -0.04, -0.71), m_shoe, col, bevel=0.025, parent=lp)

    arm_l = create_empty(f"{key}_arm_l_p", (-0.49, 0.0, 0.70), col, torso)
    arm_r = create_empty(f"{key}_arm_r_p", (0.49, 0.0, 0.70), col, torso)
    for side, ap in (("l", arm_l), ("r", arm_r)):
        create_box(f"{key}_arm_{side}", (0.26, 0.28, 0.56), (0.0, 0.0, 0.0), m_torso, col, bevel=0.03, pivot_offset=(0.0, 0.0, -0.28), parent=ap)
        create_box(f"{key}_hand_{side}", (0.24, 0.24, 0.18), (0.0, 0.0, -0.62), m_skin, col, bevel=0.025, parent=ap)

    head = create_empty(f"{key}_head_p", (0.0, 0.0, 0.80), col, torso)
    create_cylinder(f"{key}_neck", 0.13, 0.16, (0.0, 0.0, 0.02), m_skin, col, segs=12, parent=head)
    create_box(f"{key}_head", (0.68, 0.62, 0.62), (0.0, 0.0, 0.35), m_skin, col, bevel=0.06, bevel_segs=2, parent=head)

    if is_entity:
        create_ring(f"{key}_halo", 0.46, 0.04, (0.0, 0.02, 0.76), m_acc, col, major_segs=24, minor_segs=8, parent=head, rotation=(math.pi / 2.0, 0.0, 0.0))
    else:
        create_box(f"{key}_hair_top", (0.73, 0.67, 0.22), (0.0, 0.01, 0.62), m_hair, col, bevel=0.05, parent=head)
        create_box(f"{key}_hair_back", (0.72, 0.16, 0.48 if char_id == "NOVA" else 0.34), (0.0, 0.27, 0.38 if char_id == "NOVA" else 0.44), m_hair, col, bevel=0.035, parent=head)
        create_box(f"{key}_fringe", (0.66, 0.12, 0.14), (0.0, -0.28, 0.56), m_hair, col, bevel=0.025, parent=head)
        if char_id == "DOC":
            for sx in (-0.15, 0.15):
                create_ring(f"{key}_glass_{sx}", 0.095, 0.014, (sx, -0.34, 0.36), m_dark, col, major_segs=16, minor_segs=6, parent=head)

    eye_l = create_empty(f"{key}_eye_l_p", (-0.15, -0.315, 0.36), col, head)
    eye_r = create_empty(f"{key}_eye_r_p", (0.15, -0.315, 0.36), col, head)
    for side, ep in (("l", eye_l), ("r", eye_r)):
        if is_entity:
            create_box(f"{key}_eglow_{side}", (0.16, 0.04, 0.08), (0.0, -0.01, 0.0), m_sclera, col, bevel=0.01, parent=ep)
        else:
            create_sphere(f"{key}_scl_{side}", 0.082, (0.0, -0.006, 0.0), m_sclera, col, scale=(0.95, 0.32, 1.05), segs=12, rings=8, parent=ep)
            create_sphere(f"{key}_iri_{side}", 0.052, (0.0, -0.026, -0.005), m_iris, col, scale=(0.92, 0.32, 1.02), segs=10, rings=6, parent=ep)
            create_sphere(f"{key}_pup_{side}", 0.028, (0.0, -0.036, -0.006), m_dark, col, scale=(0.95, 0.30, 1.0), segs=8, rings=6, parent=ep)
            create_sphere(f"{key}_cat_{side}", 0.014, (-0.02, -0.044, 0.02), m_catch, col, scale=(1.0, 0.4, 1.0), segs=6, rings=4, parent=ep)

    brow_l = create_box(f"{key}_brow_l", (0.16, 0.035, 0.038), (-0.15, -0.335, 0.49), m_hair, col, bevel=0.008, parent=head)
    brow_r = create_box(f"{key}_brow_r", (0.16, 0.035, 0.038), (0.15, -0.335, 0.49), m_hair, col, bevel=0.008, parent=head)

    m_closed = create_box(f"{key}_m_closed", (0.16, 0.03, 0.028), (0.0, -0.332, 0.19), m_dark, col, bevel=0.006, parent=head)
    m_open = create_box(f"{key}_m_open", (0.16, 0.035, 0.095), (0.0, -0.334, 0.19), m_dark, col, bevel=0.01, parent=head)
    m_smile = create_empty(f"{key}_m_smile_p", (0.0, -0.334, 0.19), col, head)
    create_box(f"{key}_sm_mid", (0.10, 0.03, 0.026), (0.0, 0.0, -0.015), m_dark, col, bevel=0.006, parent=m_smile)
    create_box(f"{key}_sm_l", (0.075, 0.03, 0.024), (-0.068, 0.0, 0.008), m_dark, col, bevel=0.005, rotation=(0.0, -0.45, 0.0), parent=m_smile)
    create_box(f"{key}_sm_r", (0.075, 0.03, 0.024), (0.068, 0.0, 0.008), m_dark, col, bevel=0.005, rotation=(0.0, 0.45, 0.0), parent=m_smile)
    m_shock = create_ring(f"{key}_m_shock", 0.055, 0.016, (0.0, -0.334, 0.19), m_dark, col, major_segs=14, minor_segs=6, parent=head)

    return {
        "col": col,
        "root": root,
        "torso": torso,
        "head": head,
        "arm_l": arm_l,
        "arm_r": arm_r,
        "leg_l": leg_l,
        "leg_r": leg_r,
        "eye_l": eye_l,
        "eye_r": eye_r,
        "brow_l": brow_l,
        "brow_r": brow_r,
        "m_closed": m_closed,
        "m_open": m_open,
        "m_smile": m_smile,
        "m_shock": m_shock,
        "char_id": char_id,
        "scale": sc,
        "is_glow": is_glow,
        "is_entity": is_entity,
    }


def pose_character(rig: dict, pos: tuple[float, float, float], rot_z_deg: float, action: str, eyes: str, mouth_state: str, t: float, energy: float, blink: bool) -> None:
    act = str(action or "idle").lower().strip()
    if act == "stand":
        act = "idle"
    ey = str(eyes or "open").lower().strip()
    ms = str(mouth_state or "closed").lower().strip()
    en = clamp(safe_float(energy, 0.0), 0.0, 1.5)
    is_sit = act == "sit"

    z_off = -0.34 if is_sit else 0.0
    if act == "float" or rig["is_entity"]:
        z_off += 0.20 + 0.14 * math.sin(t * 2.8)
    elif act == "cheer":
        z_off += abs(math.sin(t * 7.2)) * 0.14
    elif act == "walk":
        z_off += abs(math.sin(t * 6.8)) * 0.06
    elif act == "loom":
        z_off += 0.04 * math.sin(t * 2.2)

    rig["root"].location = (pos[0], pos[1], pos[2] + z_off * rig["scale"])
    rig["root"].rotation_euler = (0.0, 0.0, math.radians(safe_float(rot_z_deg, 0.0)))

    breath = math.sin(t * 2.4) * 0.025
    rig["torso"].rotation_euler = (-0.14 if act == "loom" else breath * 0.6, 0.0, 0.03 * math.sin(t * 1.9))
    rig["head"].rotation_euler = (breath + (0.06 * en * math.sin(t * 11.0)), 0.0, 0.05 * math.sin(t * 1.7))

    leg_l_rx = leg_r_rx = 0.0
    arm_l_rx = arm_r_rx = 0.0
    arm_l_ry = arm_r_ry = 0.0

    if is_sit:
        leg_l_rx = leg_r_rx = -math.pi / 2.0
        arm_l_rx = -0.55 - 0.18 * en * math.sin(t * 7.0)
        arm_r_rx = -0.55 + 0.18 * en * math.sin(t * 7.0)
        arm_l_ry, arm_r_ry = -0.12, 0.12
    elif act == "walk":
        sw = math.sin(t * 6.8) * 0.55
        leg_l_rx, leg_r_rx = sw, -sw
        arm_l_rx, arm_r_rx = -sw * 0.85, sw * 0.85
    elif act == "wave":
        arm_l_rx = -0.15 + breath
        arm_r_rx = -2.45
        arm_r_ry = 0.35 + 0.38 * math.sin(t * 9.0)
    elif act == "point":
        arm_l_rx = -0.15
        arm_r_rx = -1.48 + 0.06 * math.sin(t * 5.0)
    elif act == "reach":
        arm_l_rx = arm_r_rx = -1.32 + 0.10 * math.sin(t * 4.0)
        arm_l_ry, arm_r_ry = -0.12, 0.12
    elif act == "cheer":
        arm_l_rx = arm_r_rx = -2.65 + 0.22 * math.sin(t * 9.0)
        arm_l_ry, arm_r_ry = -0.22, 0.22
    elif act == "shock":
        arm_l_rx = arm_r_rx = -1.80 + 0.08 * math.sin(t * 14.0)
        arm_l_ry, arm_r_ry = -0.35, 0.35
    elif act == "loom":
        arm_l_rx = arm_r_rx = -0.95 + 0.12 * math.sin(t * 2.5)
        arm_l_ry, arm_r_ry = -0.32, 0.32
    elif act == "float":
        leg_l_rx, leg_r_rx = 0.16, -0.12
        arm_l_rx, arm_r_rx = -0.45 + 0.12 * math.sin(t * 2.8), -0.45 - 0.12 * math.sin(t * 2.8)
        arm_l_ry, arm_r_ry = -0.28, 0.28
    elif act == "talk":
        arm_l_rx = -0.35 - 0.35 * en * abs(math.sin(t * 6.5))
        arm_r_rx = -0.35 - 0.45 * en * abs(math.cos(t * 5.8))
        arm_l_ry, arm_r_ry = -0.14, 0.14
    else:
        arm_l_rx = -0.08 + breath
        arm_r_rx = -0.08 - breath
        arm_l_ry, arm_r_ry = -0.06, 0.06

    rig["leg_l"].rotation_euler = (leg_l_rx, 0.0, 0.0)
    rig["leg_r"].rotation_euler = (leg_r_rx, 0.0, 0.0)
    rig["arm_l"].rotation_euler = (arm_l_rx, arm_l_ry, 0.0)
    rig["arm_r"].rotation_euler = (arm_r_rx, arm_r_ry, 0.0)

    if blink and not rig["is_glow"]:
        eye_sz = 0.12
    elif ey == "happy":
        eye_sz = 0.65
    elif ey == "shock":
        eye_sz = 1.28
    elif ey in ("angry", "smug"):
        eye_sz = 0.78
    else:
        eye_sz = 1.0
    rig["eye_l"].scale = (1.0, 1.0, eye_sz)
    rig["eye_r"].scale = (1.0, 1.0, eye_sz)

    brow_z = 0.49
    bl_ry = br_ry = 0.0
    if ey == "worried":
        bl_ry, br_ry, brow_z = -0.28, 0.28, 0.50
    elif ey == "angry":
        bl_ry, br_ry, brow_z = 0.30, -0.30, 0.46
    elif ey == "shock":
        brow_z = 0.54
    elif ey == "happy":
        brow_z = 0.51
    elif ey == "smug":
        bl_ry, br_ry, brow_z = -0.08, 0.22, 0.50
    rig["brow_l"].location = (-0.15, -0.335, brow_z)
    rig["brow_r"].location = (0.15, -0.335, brow_z)
    rig["brow_l"].rotation_euler = (0.0, bl_ry, 0.0)
    rig["brow_r"].rotation_euler = (0.0, br_ry, 0.0)

    set_obj_visible(rig["m_closed"], ms == "closed")
    set_obj_visible(rig["m_open"], ms == "open")
    set_obj_visible(rig["m_smile"], ms == "smile")
    set_obj_visible(rig["m_shock"], ms == "shock")
    if ms == "open":
        rig["m_open"].scale = (1.0, 1.0, clamp(0.45 + 0.90 * en, 0.45, 1.55))


# ---------------------------------------------------------------------------
# 8 PROCEDURAL 3D ROOM SETS (plus classroom_wide alias)
# ---------------------------------------------------------------------------
def _add_skyline(col, prefix: str, y_min: float, y_max: float, x_span: float, count: int, seed: int = 7) -> None:
    rng = random.Random(seed)
    m_tower = make_mat(f"{prefix}_tower", "#1E293B", roughness=0.72)
    m_win = make_mat(f"{prefix}_win", "#FDE68A", roughness=0.25, emission=2.2)
    m_cyan = make_mat(f"{prefix}_cyan", "#67E8F9", roughness=0.25, emission=2.0)
    for i in range(count):
        bx = rng.uniform(-x_span, x_span)
        by = rng.uniform(y_min, y_max)
        bw = rng.uniform(2.2, 4.4)
        bd = rng.uniform(2.2, 4.2)
        bh = rng.uniform(7.5, 22.0)
        create_box(f"{prefix}_b_{i}", (bw, bd, bh), (bx, by, bh * 0.5 - 2.0), m_tower, col, bevel=0.05)
        wm = m_win if i % 2 == 0 else m_cyan
        for r in range(3):
            wz = 2.0 + r * (bh * 0.22)
            create_box(f"{prefix}_w_{i}_{r}", (bw * 0.65, 0.08, 0.42), (bx, by - bd * 0.5 - 0.02, wz), wm, col, bevel=0.0)


def build_bedroom_window():
    col = make_collection("room_bedroom_window")
    m_floor = make_mat("br_floor", "#7C5333", roughness=0.62)
    m_wall = make_mat("br_wall", "#334155", roughness=0.78)
    m_trim = make_mat("br_trim", "#E2E8F0", roughness=0.50)
    m_bed = make_mat("br_bed", "#3B82F6", roughness=0.72)
    m_pil = make_mat("br_pil", "#F8FAFC", roughness=0.70)
    m_wood = make_mat("br_wood", "#5C3D2E", roughness=0.58)
    m_lamp = make_mat("br_lamp", "#FDE047", roughness=0.20, emission=2.5)
    m_rug = make_mat("br_rug", "#475569", roughness=0.92)
    m_curt = make_mat("br_curt", "#1E3A8A", roughness=0.75)

    for i in range(-6, 6):
        create_box(f"br_fl_{i}", (0.98, 10.0, 0.12), (i + 0.5, 1.0, -0.06), m_floor, col, bevel=0.01)
    create_box("br_rug", (4.2, 3.0, 0.03), (0.0, 0.5, 0.015), m_rug, col, bevel=0.01)
    create_box("br_wall_l", (0.3, 10.0, 5.2), (-5.8, 1.0, 2.6), m_wall, col, bevel=0.02)
    create_box("br_wall_r", (0.3, 10.0, 5.2), (5.8, 1.0, 2.6), m_wall, col, bevel=0.02)
    create_box("br_back_l", (3.6, 0.3, 5.2), (-4.0, 4.4, 2.6), m_wall, col, bevel=0.02)
    create_box("br_back_r", (3.6, 0.3, 5.2), (4.0, 4.4, 2.6), m_wall, col, bevel=0.02)
    create_box("br_back_b", (4.8, 0.3, 1.2), (0.0, 4.4, 0.6), m_wall, col, bevel=0.02)
    create_box("br_back_t", (4.8, 0.3, 1.1), (0.0, 4.4, 4.65), m_wall, col, bevel=0.02)
    create_box("br_win_sill", (5.0, 0.45, 0.14), (0.0, 4.35, 1.22), m_trim, col, bevel=0.02)
    create_box("br_win_div", (0.14, 0.25, 2.95), (0.0, 4.4, 2.68), m_trim, col, bevel=0.01)
    create_box("br_curt_l", (0.65, 0.16, 3.2), (-2.35, 4.18, 2.75), m_curt, col, bevel=0.03)
    create_box("br_curt_r", (0.65, 0.16, 3.2), (2.35, 4.18, 2.75), m_curt, col, bevel=0.03)

    create_box("br_bed_frame", (2.2, 3.1, 0.42), (-3.8, 2.1, 0.21), m_wood, col, bevel=0.03)
    create_box("br_mattress", (2.05, 2.9, 0.32), (-3.8, 2.1, 0.56), m_bed, col, bevel=0.05)
    create_box("br_pillow", (1.25, 0.65, 0.20), (-3.8, 3.15, 0.78), m_pil, col, bevel=0.05)
    create_box("br_desk", (2.1, 1.0, 0.78), (3.8, 2.6, 0.39), m_wood, col, bevel=0.03)
    create_box("br_lamp_base", (0.34, 0.34, 0.10), (3.9, 2.6, 0.83), m_trim, col, bevel=0.02)
    create_cylinder("br_lamp_shade", 0.24, 0.36, (3.9, 2.6, 1.18), m_lamp, col, segs=12, radius_top=0.14)
    _add_skyline(col, "br_sky", 11.5, 28.0, 18.0, 12, seed=11)
    return col


def build_city_street():
    col = make_collection("room_city_street")
    m_road = make_mat("st_road", "#1F2937", roughness=0.72)
    m_side = make_mat("st_side", "#64748B", roughness=0.78)
    m_line = make_mat("st_line", "#FACC15", roughness=0.45)
    m_bldg = make_mat("st_bldg", "#334155", roughness=0.75)
    m_lit = make_mat("st_lit", "#93C5FD", roughness=0.22, emission=2.0)
    m_pole = make_mat("st_pole", "#0F172A", roughness=0.42, metallic=0.4)
    m_lamp = make_mat("st_lamp", "#FEF08A", roughness=0.20, emission=3.0)

    create_box("st_road", (10.0, 42.0, 0.16), (0.0, 12.0, -0.08), m_road, col, bevel=0.0)
    create_box("st_sw_l", (5.5, 42.0, 0.36), (-7.6, 12.0, 0.02), m_side, col, bevel=0.03)
    create_box("st_sw_r", (5.5, 42.0, 0.36), (7.6, 12.0, 0.02), m_side, col, bevel=0.03)
    for i in range(0, 10):
        create_box(f"st_dash_{i}", (0.24, 2.0, 0.02), (0.0, -1.0 + i * 3.8, 0.01), m_line, col, bevel=0.0)
    for i, sx in enumerate((-9.2, 9.2)):
        for j in range(4):
            by = 1.5 + j * 8.0
            bh = 8.5 + ((i + j) % 3) * 3.2
            create_box(f"st_bldg_{i}_{j}", (5.0, 7.2, bh), (sx, by, bh * 0.5), m_bldg, col, bevel=0.06)
            wx = sx + (2.52 if sx < 0 else -2.52)
            create_box(f"st_shop_{i}_{j}", (0.08, 4.6, 2.2), (wx, by, 1.5), m_lit, col, bevel=0.0)
    for j in range(3):
        py = 2.0 + j * 8.5
        for side, px in (("l", -5.2), ("r", 5.2)):
            create_cylinder(f"st_pole_{side}_{j}", 0.09, 5.2, (px, py, 2.6), m_pole, col, segs=8)
            create_box(f"st_arm_{side}_{j}", (1.3, 0.14, 0.12), (px + (0.6 if side == "l" else -0.6), py, 5.15), m_pole, col, bevel=0.01)
            create_box(f"st_glow_{side}_{j}", (0.55, 0.28, 0.12), (px + (1.0 if side == "l" else -1.0), py, 5.05), m_lamp, col, bevel=0.01)
    _add_skyline(col, "st_sky", 24.0, 44.0, 26.0, 14, seed=17)
    return col


def build_lab_interior():
    col = make_collection("room_lab_interior")
    m_floor = make_mat("lb_floor", "#1E293B", roughness=0.28, metallic=0.15)
    m_wall = make_mat("lb_wall", "#CBD5E1", roughness=0.45)
    m_dark = make_mat("lb_dark", "#0F172A", roughness=0.40, metallic=0.45)
    m_cyan = make_mat("lb_cyan", "#22D3EE", roughness=0.20, emission=3.0)
    m_glass = make_mat("lb_glass", "#67E8F9", roughness=0.10, alpha=0.35)
    m_warn = make_mat("lb_warn", "#FACC15", roughness=0.42)

    create_box("lb_floor", (14.0, 12.0, 0.14), (0.0, 2.0, -0.07), m_floor, col, bevel=0.0)
    create_box("lb_wall_b", (14.0, 0.3, 5.4), (0.0, 6.2, 2.7), m_wall, col, bevel=0.02)
    create_box("lb_wall_l", (0.3, 12.0, 5.4), (-6.8, 2.0, 2.7), m_wall, col, bevel=0.02)
    create_box("lb_wall_r", (0.3, 12.0, 5.4), (6.8, 2.0, 2.7), m_wall, col, bevel=0.02)
    create_box("lb_stripe", (14.0, 0.34, 0.16), (0.0, 6.18, 0.20), m_warn, col, bevel=0.0)
    create_cylinder("lb_dais", 1.65, 0.34, (0.0, 3.4, 0.17), m_dark, col, segs=24)
    create_ring("lb_pod_base", 1.25, 0.08, (0.0, 3.4, 0.38), m_cyan, col, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_cylinder("lb_pod_glass", 1.15, 3.4, (0.0, 3.4, 2.05), m_glass, col, segs=24)
    create_cylinder("lb_pod_cap", 1.32, 0.36, (0.0, 3.4, 3.92), m_dark, col, segs=24)
    for sx in (-4.4, 4.4):
        create_box(f"lb_rack_{sx}", (1.5, 0.9, 3.6), (sx, 5.2, 1.8), m_dark, col, bevel=0.04)
        for rz in (1.1, 1.9, 2.7):
            create_box(f"lb_led_{sx}_{rz}", (1.1, 0.08, 0.12), (sx, 4.72, rz), m_cyan, col, bevel=0.0)
    for lx in (-2.8, 0.0, 2.8):
        create_box(f"lb_light_{lx}", (1.8, 0.42, 0.08), (lx, 2.0, 5.1), m_cyan, col, bevel=0.01)
    return col


def build_classroom():
    col = make_collection("room_classroom")
    m_wood_a = make_mat("cr_wood_a", "#A67C52", roughness=0.58)
    m_wood_b = make_mat("cr_wood_b", "#966B43", roughness=0.60)
    m_wall = make_mat("cr_wall", "#E2DFD5", roughness=0.80)
    m_trim = make_mat("cr_trim", "#64748B", roughness=0.55)
    m_wb_f = make_mat("cr_wb_f", "#7C8A96", roughness=0.40, metallic=0.4)
    m_wb = make_mat("cr_wb", "#F8FAFC", roughness=0.35)
    m_sky = make_mat("cr_sky", "#AEDCF8", roughness=0.20, emission=1.1)
    m_win_f = make_mat("cr_win_f", "#8E7254", roughness=0.60)
    m_desk = make_mat("cr_desk", "#B5895A", roughness=0.50)
    m_metal = make_mat("cr_metal", "#475569", roughness=0.45, metallic=0.45)
    m_cork = make_mat("cr_cork", "#C28F5C", roughness=0.88)
    m_note = make_mat("cr_note", "#FEF08A", roughness=0.70)
    m_light = make_mat("cr_light", "#FFFFFF", roughness=0.18, emission=2.2)

    for i in range(-8, 8):
        create_box(f"cr_plank_{i}", (0.99, 12.0, 0.08), (i + 0.5, -0.2, -0.04), m_wood_a if i % 2 == 0 else m_wood_b, col, bevel=0.01)
    create_box("cr_wall_b", (16.0, 0.25, 5.0), (0.0, 4.35, 2.5), m_wall, col, bevel=0.02)
    create_box("cr_trim", (16.0, 0.08, 0.28), (0.0, 4.19, 0.14), m_trim, col, bevel=0.01)
    create_box("cr_wall_l", (0.25, 12.0, 5.0), (-5.8, -0.4, 2.5), m_wall, col, bevel=0.02)
    create_box("cr_wall_r", (0.25, 12.0, 5.0), (5.8, -0.4, 2.5), m_wall, col, bevel=0.02)
    create_box("cr_wb_f", (4.85, 0.10, 2.05), (0.0, 4.18, 2.15), m_wb_f, col, bevel=0.02)
    create_box("cr_wb", (4.65, 0.08, 1.85), (0.0, 4.13, 2.15), m_wb, col, bevel=0.01)
    create_cylinder("cr_clk_b", 0.34, 0.08, (-3.35, 4.18, 3.25), m_metal, col, segs=20, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_cylinder("cr_clk_f", 0.29, 0.04, (-3.35, 4.14, 3.25), m_wb, col, segs=20, rotation=(math.pi / 2.0, 0.0, 0.0))
    create_box("cr_cork_f", (2.05, 0.10, 1.55), (3.85, 4.16, 2.25), m_win_f, col, bevel=0.02)
    create_box("cr_cork_b", (1.88, 0.06, 1.38), (3.85, 4.12, 2.25), m_cork, col, bevel=0.01)
    create_box("cr_note_1", (0.50, 0.02, 0.42), (3.45, 4.08, 2.40), m_note, col, bevel=0.0)
    create_box("cr_note_2", (0.52, 0.02, 0.38), (4.20, 4.08, 2.10), m_note, col, bevel=0.0)
    for wy in (2.2, -0.35):
        create_box(f"cr_wf_{wy}", (0.14, 1.65, 2.15), (-5.64, wy, 2.45), m_win_f, col, bevel=0.015)
        create_box(f"cr_ws_{wy}", (0.06, 1.38, 1.88), (-5.56, wy, 2.45), m_sky, col, bevel=0.0)
    for lx in (-2.4, 2.4):
        create_box(f"cr_light_{lx}", (1.9, 0.55, 0.06), (lx, 0.8, 4.78), m_light, col, bevel=0.01)
    for side, dx in (("l", -1.45), ("r", 1.45)):
        create_box(f"cr_chair_seat_{side}", (0.68, 0.62, 0.08), (dx, 0.13, 0.40), m_desk, col, bevel=0.015)
        create_box(f"cr_chair_back_{side}", (0.68, 0.08, 0.64), (dx, 0.44, 0.72), m_desk, col, bevel=0.015)
        create_box(f"cr_desk_top_{side}", (1.65, 0.72, 0.07), (dx, -0.62, 0.78), m_desk, col, bevel=0.02)
        create_box(f"cr_desk_front_{side}", (1.55, 0.06, 0.56), (dx, -0.92, 0.48), m_wood_b, col, bevel=0.015)
        for lx in (-0.72, 0.72):
            create_cylinder(f"cr_dleg_{side}_{lx}", 0.04, 0.76, (dx + lx, -0.62, 0.38), m_metal, col, segs=8)
    return col


def build_hallway():
    col = make_collection("room_hallway")
    m_a = make_mat("hw_a", "#CBD5E1", roughness=0.45)
    m_b = make_mat("hw_b", "#94A3B8", roughness=0.45)
    m_wall = make_mat("hw_wall", "#E2E8F0", roughness=0.75)
    m_lk = make_mat("hw_lk", "#4B77A8", roughness=0.42, metallic=0.3)
    m_lkd = make_mat("hw_lkd", "#5D8BBF", roughness=0.40, metallic=0.3)
    m_vent = make_mat("hw_vent", "#2A4362", roughness=0.60)
    m_door = make_mat("hw_door", "#B68A5E", roughness=0.55)
    m_glow = make_mat("hw_glow", "#FEFCE8", roughness=0.20, emission=2.2)

    for ix in range(-5, 5):
        for iy in range(-4, 14):
            create_box(f"hw_t_{ix}_{iy}", (0.99, 0.99, 0.08), (ix + 0.5, iy + 0.5, -0.04), m_a if (ix + iy) % 2 == 0 else m_b, col, bevel=0.005)
    create_box("hw_wl", (0.25, 18.0, 4.8), (-4.2, 5.0, 2.4), m_wall, col, bevel=0.02)
    create_box("hw_wr", (0.25, 18.0, 4.8), (4.2, 5.0, 2.4), m_wall, col, bevel=0.02)
    create_box("hw_wb", (8.6, 0.25, 4.8), (0.0, 13.8, 2.4), m_wall, col, bevel=0.02)
    create_box("hw_ceil", (8.6, 18.0, 0.2), (0.0, 5.0, 4.85), m_a, col, bevel=0.0)
    for side, lx in (("l", -3.68), ("r", 3.68)):
        for j in range(10):
            ly = -0.8 + j * 1.1
            create_box(f"hw_lk_{side}_{j}", (0.78, 0.98, 2.35), (lx, ly, 1.18), m_lk, col, bevel=0.02)
            dx = lx + (0.40 if side == "l" else -0.40)
            create_box(f"hw_ld_{side}_{j}", (0.05, 0.86, 2.15), (dx, ly, 1.18), m_lkd, col, bevel=0.01)
            create_box(f"hw_lv_{side}_{j}", (0.06, 0.52, 0.22), (dx, ly, 1.88), m_vent, col, bevel=0.0)
    create_box("hw_door_l", (1.1, 0.14, 2.55), (-0.58, 13.6, 1.28), m_door, col, bevel=0.02)
    create_box("hw_door_r", (1.1, 0.14, 2.55), (0.58, 13.6, 1.28), m_door, col, bevel=0.02)
    for ly in (1.2, 5.5, 9.8):
        create_box(f"hw_lg_{ly}", (1.6, 0.55, 0.08), (0.0, ly, 4.70), m_glow, col, bevel=0.01)
    return col


def build_rooftop():
    col = make_collection("room_rooftop")
    m_slab = make_mat("rf_slab", "#475569", roughness=0.82)
    m_wall = make_mat("rf_wall", "#64748B", roughness=0.76)
    m_metal = make_mat("rf_metal", "#334155", roughness=0.45, metallic=0.45)
    m_wood = make_mat("rf_wood", "#7C5333", roughness=0.68)
    m_red = make_mat("rf_red", "#EF4444", roughness=0.22, emission=3.0)

    create_box("rf_floor", (16.0, 14.0, 0.35), (0.0, 1.0, -0.175), m_slab, col, bevel=0.02)
    create_box("rf_para_b", (16.0, 0.45, 0.85), (0.0, 7.6, 0.42), m_wall, col, bevel=0.03)
    create_box("rf_para_l", (0.45, 14.0, 0.85), (-7.8, 1.0, 0.42), m_wall, col, bevel=0.03)
    create_box("rf_para_r", (0.45, 14.0, 0.85), (7.8, 1.0, 0.42), m_wall, col, bevel=0.03)
    create_box("rf_hvac", (2.4, 1.8, 1.35), (4.6, 4.2, 0.675), m_metal, col, bevel=0.05)
    for lx in (-5.6, -4.0):
        for ly in (3.2, 4.8):
            create_cylinder(f"rf_wtl_{lx}_{ly}", 0.12, 2.6, (lx, ly, 1.3), m_metal, col, segs=8)
    create_cylinder("rf_wt", 1.35, 2.4, (-4.8, 4.0, 3.65), m_wood, col, segs=18)
    create_cylinder("rf_ant", 0.08, 5.2, (5.5, 5.8, 2.6), m_metal, col, segs=8)
    create_sphere("rf_beacon", 0.18, (5.5, 5.8, 5.3), m_red, col, segs=12, rings=8)
    _add_skyline(col, "rf_sky", 14.0, 34.0, 22.0, 14, seed=23)
    return col


def build_alleyway():
    col = make_collection("room_alleyway")
    m_asph = make_mat("al_asph", "#1E2229", roughness=0.72)
    m_pud = make_mat("al_pud", "#2D3E55", roughness=0.10, metallic=0.25)
    m_brick_a = make_mat("al_brick_a", "#5A332C", roughness=0.84)
    m_brick_b = make_mat("al_brick_b", "#4A3A3A", roughness=0.84)
    m_iron = make_mat("al_iron", "#1F2937", roughness=0.42, metallic=0.55)
    m_dump = make_mat("al_dump", "#24543B", roughness=0.58)
    m_crate = make_mat("al_crate", "#8C6239", roughness=0.72)
    m_warm = make_mat("al_warm", "#FDBA74", roughness=0.20, emission=3.0)
    m_neon_p = make_mat("al_neon_p", "#F472B6", roughness=0.18, emission=3.2)
    m_neon_c = make_mat("al_neon_c", "#22D3EE", roughness=0.18, emission=3.2)

    create_box("al_floor", (9.0, 24.0, 0.16), (0.0, 6.0, -0.08), m_asph, col, bevel=0.0)
    create_box("al_puddle_1", (2.1, 3.2, 0.015), (-0.7, 2.4, 0.008), m_pud, col, bevel=0.005)
    create_box("al_puddle_2", (1.6, 2.4, 0.015), (0.9, 6.6, 0.008), m_pud, col, bevel=0.005)
    create_box("al_wall_l", (0.5, 24.0, 9.5), (-3.85, 6.0, 4.75), m_brick_a, col, bevel=0.03)
    create_box("al_wall_r", (0.5, 24.0, 9.5), (3.85, 6.0, 4.75), m_brick_b, col, bevel=0.03)
    create_box("al_fence", (7.6, 0.16, 2.6), (0.0, 14.2, 1.3), m_iron, col, bevel=0.01)
    for px in (-3.2, -1.6, 0.0, 1.6, 3.2):
        create_cylinder(f"al_fp_{px}", 0.05, 2.8, (px, 14.2, 1.4), m_iron, col, segs=8)
    for fy in (3.0, 8.2):
        create_box(f"al_fe_l_{fy}", (1.1, 2.8, 0.12), (-3.15, fy, 3.8), m_iron, col, bevel=0.01)
        create_box(f"al_fer_l_{fy}", (0.08, 2.8, 0.85), (-2.62, fy, 4.25), m_iron, col, bevel=0.01)
    create_box("al_dump", (1.75, 2.5, 1.45), (-2.65, 5.2, 0.725), m_dump, col, bevel=0.04)
    create_box("al_dump_lid", (1.82, 2.56, 0.14), (-2.65, 5.2, 1.50), m_iron, col, bevel=0.02, rotation=(0.0, 0.18, 0.0))
    create_box("al_crate_1", (0.95, 0.95, 0.85), (2.95, 3.8, 0.425), m_crate, col, bevel=0.02)
    create_box("al_crate_2", (0.78, 0.78, 0.72), (2.85, 3.7, 1.20), m_crate, col, bevel=0.02, rotation=(0.0, 0.0, 0.25))
    create_box("al_lamp_hood", (0.45, 0.28, 0.18), (-3.50, 2.2, 3.4), m_iron, col, bevel=0.02)
    create_sphere("al_lamp_bulb", 0.16, (-3.42, 2.2, 3.24), m_warm, col, segs=10, rings=8)
    create_box("al_neon_1", (0.14, 2.2, 0.45), (3.55, 5.0, 3.65), m_neon_p, col, bevel=0.02)
    create_box("al_neon_2", (0.14, 1.8, 0.38), (-3.55, 9.6, 4.15), m_neon_c, col, bevel=0.02)
    _add_skyline(col, "al_sky", 19.0, 34.0, 14.0, 8, seed=31)
    return col


def build_subway_platform():
    col = make_collection("room_subway_platform")
    m_tile_a = make_mat("sb_ta", "#94A3B8", roughness=0.42)
    m_tile_b = make_mat("sb_tb", "#7C8B9E", roughness=0.44)
    m_yellow = make_mat("sb_yel", "#FACC15", roughness=0.48)
    m_wall = make_mat("sb_wall", "#CBD5E1", roughness=0.52)
    m_stripe = make_mat("sb_stripe", "#0284C7", roughness=0.42)
    m_dark = make_mat("sb_dark", "#0F172A", roughness=0.55)
    m_rail = make_mat("sb_rail", "#64748B", roughness=0.35, metallic=0.75)
    m_wood = make_mat("sb_wood", "#6D4C41", roughness=0.70)
    m_car = make_mat("sb_car", "#E2E8F0", roughness=0.36, metallic=0.35)
    m_cwin = make_mat("sb_cwin", "#FDE68A", roughness=0.20, emission=2.0)
    m_light = make_mat("sb_light", "#F8FAFC", roughness=0.18, emission=2.6)

    for ix in range(-9, 9):
        for iy in range(-3, 3):
            create_box(f"sb_t_{ix}_{iy}", (0.99, 0.99, 0.16), (ix + 0.5, iy + 0.5, -0.08), m_tile_a if (ix + iy) % 2 == 0 else m_tile_b, col, bevel=0.005)
    create_box("sb_edge", (18.0, 0.42, 0.04), (0.0, 2.82, 0.015), m_yellow, col, bevel=0.005)
    create_box("sb_trackbed", (22.0, 5.4, 0.16), (0.0, 5.7, -0.95), m_dark, col, bevel=0.0)
    for ry in (4.15, 5.65):
        create_box(f"sb_rail_{ry}", (22.0, 0.10, 0.14), (0.0, ry, -0.80), m_rail, col, bevel=0.01)
    for tx in range(-10, 11):
        create_box(f"sb_tie_{tx}", (0.28, 2.2, 0.08), (tx * 1.0, 4.9, -0.88), m_wood, col, bevel=0.0)
    # Parked train car along track
    create_box("sb_car_body", (13.0, 2.6, 3.0), (1.0, 5.1, 0.85), m_car, col, bevel=0.14)
    create_box("sb_car_stripe", (13.04, 2.64, 0.34), (1.0, 5.1, 0.45), m_stripe, col, bevel=0.02)
    for wx in (-3.8, -1.6, 0.6, 2.8, 5.0):
        create_box(f"sb_cwin_{wx}", (1.55, 0.08, 1.05), (wx, 3.78, 1.28), m_cwin, col, bevel=0.02)
    # Back wall across track + ceiling + pillars
    create_box("sb_back_w", (22.0, 0.35, 6.2), (0.0, 8.2, 2.2), m_wall, col, bevel=0.02)
    create_box("sb_stripe_w", (22.0, 0.38, 0.55), (0.0, 8.16, 2.45), m_stripe, col, bevel=0.0)
    create_box("sb_ceil", (22.0, 12.5, 0.30), (0.0, 2.6, 4.95), m_dark, col, bevel=0.0)
    for px in (-4.8, 4.8):
        create_box(f"sb_pil_{px}", (0.58, 0.58, 4.95), (px, 1.8, 2.475), m_stripe, col, bevel=0.04)
    create_box("sb_bench", (2.6, 0.62, 0.10), (-2.6, -0.8, 0.48), m_wood, col, bevel=0.02)
    create_box("sb_sign", (2.8, 0.18, 0.55), (0.0, 1.4, 3.85), m_dark, col, bevel=0.02)
    create_box("sb_sign_g", (2.5, 0.06, 0.34), (0.0, 1.30, 3.85), m_yellow, col, bevel=0.0)
    for lx in (-4.0, 0.0, 4.0):
        create_box(f"sb_light_{lx}", (2.4, 0.48, 0.08), (lx, 0.6, 4.74), m_light, col, bevel=0.01)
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
    "bedroom_window": {"center": (0.0, 0.3, 0.0), "left": (-1.55, 0.35, 0.0), "right": (1.55, 0.35, 0.0), "window_outside": (0.0, 7.6, -2.5), "titan_far": (0.2, 8.2, -3.1), "back_center": (0.0, 2.6, 0.0)},
    "city_street": {"center": (0.0, 0.8, 0.0), "left": (-1.85, 0.9, 0.0), "right": (1.85, 0.9, 0.0), "back_center": (0.0, 8.5, 0.0), "titan_far": (0.0, 16.5, 0.0)},
    "lab_interior": {"center": (0.0, 0.4, 0.0), "left": (-1.9, 0.6, 0.0), "right": (1.9, 0.6, 0.0), "pod": (0.0, 3.4, 0.34), "back_center": (0.0, 4.6, 0.0), "titan_far": (0.0, 4.6, 0.0)},
    "classroom": {"center": (0.0, 1.35, 0.0), "left": (-1.45, 0.13, 0.0), "right": (1.45, 0.13, 0.0), "left_seat": (-1.45, 0.13, 0.0), "right_seat": (1.45, 0.13, 0.0), "back_center": (0.0, 2.6, 0.0)},
    "hallway": {"center": (0.0, 0.8, 0.0), "left": (-1.35, 0.9, 0.0), "right": (1.35, 0.9, 0.0), "back_center": (0.0, 8.0, 0.0), "titan_far": (0.0, 10.5, 0.0)},
    "rooftop": {"center": (0.0, 0.5, 0.0), "left": (-1.85, 0.6, 0.0), "right": (1.85, 0.6, 0.0), "back_center": (0.0, 5.2, 0.0), "titan_far": (0.0, 11.5, -2.0)},
    "alleyway": {"center": (0.0, 1.2, 0.0), "left": (-1.55, 1.4, 0.0), "right": (1.55, 1.4, 0.0), "back_center": (0.0, 7.6, 0.0), "titan_far": (0.0, 11.8, 0.0)},
    "subway_platform": {"center": (0.0, 0.6, 0.0), "left": (-1.95, 0.6, 0.0), "right": (1.95, 0.6, 0.0), "back_center": (0.0, 2.0, 0.0), "titan_far": (-3.5, 5.2, -0.8)},
}

DEFAULT_SLOT_MAP = {
    "left_stand": "left",
    "right_stand": "right",
    "center_stand": "center",
    "left_seat": "left",
    "right_seat": "right",
    "window_giant": "titan_far",
    "pod": "back_center",
}


def resolve_room_key(raw_room) -> str:
    rk = str(raw_room or "bedroom_window").lower().strip()
    if rk == "classroom_wide":
        rk = "classroom"
    return rk if rk in ROOM_BUILDERS else "city_street"


def resolve_slot_pos(room_key: str, slot_name) -> tuple[float, float, float]:
    rk = resolve_room_key(room_key)
    tbl = SLOT_POS.get(rk, SLOT_POS["city_street"])
    sn = str(slot_name or "center").lower().strip()
    if sn in tbl:
        return tbl[sn]
    mapped = DEFAULT_SLOT_MAP.get(sn, "center")
    return tbl.get(mapped, tbl.get("center", (0.0, 0.5, 0.0)))


# ---------------------------------------------------------------------------
# MOOD LIGHTING & WORLD
# ---------------------------------------------------------------------------
MOOD_PRESETS = {
    "storm": {"sky": "#101E42", "key_color": "#7AC4FF", "key_energy": 3.4, "key_rot": (0.85, 0.0, -0.55), "fill_color": "#2E4A8E", "fill_energy": 1.3, "rim_color": "#55ECFF", "rim_energy": 2.4, "shadow_intensity": 0.68, "outline": (0.02, 0.03, 0.07)},
    "night_neon": {"sky": "#131736", "key_color": "#64C8FF", "key_energy": 3.0, "key_rot": (0.95, 0.0, 0.5), "fill_color": "#7C3AED", "fill_energy": 1.4, "rim_color": "#FFB84D", "rim_energy": 2.2, "shadow_intensity": 0.65, "outline": (0.02, 0.02, 0.06)},
    "morning": {"sky": "#7ACBFF", "key_color": "#FFF0C2", "key_energy": 4.2, "key_rot": (0.75, 0.0, -0.7), "fill_color": "#B8E4FF", "fill_energy": 1.6, "rim_color": "#FFE799", "rim_energy": 1.6, "shadow_intensity": 0.36, "outline": (0.04, 0.04, 0.06)},
    "day": {"sky": "#8AD4FF", "key_color": "#FFFFFF", "key_energy": 4.0, "key_rot": (0.68, 0.0, -0.45), "fill_color": "#CCEBFF", "fill_energy": 1.6, "rim_color": "#FFF6D6", "rim_energy": 1.4, "shadow_intensity": 0.34, "outline": (0.04, 0.04, 0.06)},
    "sunset": {"sky": "#E87A48", "key_color": "#FFB46A", "key_energy": 3.8, "key_rot": (1.18, 0.0, -0.85), "fill_color": "#6B4E8A", "fill_energy": 1.3, "rim_color": "#FFE082", "rim_energy": 2.4, "shadow_intensity": 0.56, "outline": (0.04, 0.02, 0.05)},
    "lab_alert": {"sky": "#14182A", "key_color": "#FF5978", "key_energy": 3.6, "key_rot": (0.85, 0.0, 0.6), "fill_color": "#2680B8", "fill_energy": 1.6, "rim_color": "#45F0FF", "rim_energy": 2.2, "shadow_intensity": 0.66, "outline": (0.02, 0.02, 0.05)},
    "gold_epic": {"sky": "#162A4A", "key_color": "#FFD86B", "key_energy": 4.2, "key_rot": (0.88, 0.0, -0.55), "fill_color": "#2C7DA0", "fill_energy": 1.5, "rim_color": "#FFF0A8", "rim_energy": 2.8, "shadow_intensity": 0.58, "outline": (0.03, 0.02, 0.04)},
}


def setup_lights_and_world(scene) -> dict:
    col = make_collection("lights_rig")
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")

    def mk_light(name: str, ltype: str, loc, rot, energy: float):
        ld = bpy.data.lights.new(name=name, type=ltype)
        ld.energy = energy
        lo = bpy.data.objects.new(name, ld)
        lo.location = loc
        lo.rotation_euler = rot
        link_obj(lo, col)
        return lo, ld

    lo_key, key_d = mk_light("key_sun", "SUN", (4.0, -6.0, 8.0), (0.85, 0.0, -0.55), 3.5)
    _, fill_d = mk_light("fill_area", "AREA", (-5.5, -5.0, 4.5), (1.1, 0.0, -0.75), 140.0)
    _, rim_d = mk_light("rim_area", "AREA", (0.0, 6.5, 5.2), (1.15, 0.0, math.pi), 180.0)
    for ld, sz in ((fill_d, 6.0), (rim_d, 5.0)):
        if hasattr(ld, "size"):
            ld.size = sz
    return {"key": key_d, "key_obj": lo_key, "fill": fill_d, "rim": rim_d}


def apply_mood(scene, lights: dict, mood_name: str, is_workbench: bool) -> None:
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
                    bg.inputs[0].default_value = sky_rgba
                    bg.inputs[1].default_value = 1.0
                except Exception:
                    pass
    try:
        lights["key"].color = hex_to_rgba(m["key_color"], linear=True)[:3]
        lights["key"].energy = m["key_energy"]
        lights["key_obj"].rotation_euler = m["key_rot"]
        lights["fill"].color = hex_to_rgba(m["fill_color"], linear=True)[:3]
        lights["fill"].energy = m["fill_energy"] * 95.0
        lights["rim"].color = hex_to_rgba(m["rim_color"], linear=True)[:3]
        lights["rim"].energy = m["rim_energy"] * 110.0
    except Exception as exc:
        log(f"WARN: Light update issue for mood {mood_name!r}: {exc}")
    if is_workbench and hasattr(scene, "display") and hasattr(scene.display, "shading"):
        sh = scene.display.shading
        for attr, val in (
            ("background_type", "VIEWPORT"),
            ("background_color", sky_rgba[:3]),
            ("shadow_intensity", m["shadow_intensity"]),
            ("object_outline_color", m["outline"]),
        ):
            if hasattr(sh, attr):
                try:
                    setattr(sh, attr, val)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# CAMERA DIRECTOR (11 presets)
# ---------------------------------------------------------------------------
def point_camera_at(cam_obj, pos, target, roll_deg: float = 0.0) -> None:
    p = Vector(pos)
    t = Vector(target)
    direction = t - p
    if direction.length < 1e-4:
        direction = Vector((0.0, 1.0, 0.0))
    cam_obj.location = p
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    r = safe_float(roll_deg, 0.0)
    if abs(r) > 0.01:
        eul = cam_obj.rotation_euler.to_matrix().to_4x4()
        cam_obj.rotation_euler = (eul @ Matrix.Rotation(math.radians(r), 4, "Z")).to_euler()


def get_camera_pose(preset: str, u: float, focus_pt, group_pt, room_key: str):
    e = ease_in_out_sine(u)
    fx, fy, fz = focus_pt
    gx, gy, gz = group_pt
    p = str(preset or "wide_push").lower().strip()
    if p == "low_hero":
        return (fx + 0.65 - 0.35 * e, fy - 4.4 + 0.85 * e, 0.72 + 0.12 * e), (fx, fy + 1.2, fz + 0.38), 24.0 + 3.0 * e, 0.0
    if p == "closeup_face":
        return (fx + 0.35 - 0.25 * e, fy - 2.35 + 0.42 * e, fz + 0.08), (fx, fy, fz + 0.02), 46.0 + 6.0 * e, 0.0
    if p == "over_shoulder":
        side = -1.0 if fx >= 0 else 1.0
        return (fx + side * 1.15, fy - 1.95 + 0.25 * e, fz + 0.22), (0.0, fy + 6.0, fz + 0.55), 28.0, 0.0
    if p == "dutch_twist":
        return (fx + 0.9 - 0.45 * e, fy - 3.9 + 0.95 * e, fz - 0.25), (fx, fy + 0.2, fz + 0.08), 30.0 + 8.0 * e, 8.5
    if p == "orbit_left":
        ang = math.radians(-26.0 + 52.0 * e)
        return (gx + math.sin(ang) * 4.6, gy - math.cos(ang) * 4.6, gz + 0.35), (gx, gy, gz - 0.08), 32.0, 0.0
    if p == "orbit_right":
        ang = math.radians(26.0 - 52.0 * e)
        return (gx + math.sin(ang) * 4.6, gy - math.cos(ang) * 4.6, gz + 0.35), (gx, gy, gz - 0.08), 32.0, 0.0
    if p == "whip_pan":
        return (gx - 2.4 + 4.8 * e, gy - 4.8, gz + 0.25), (gx - 1.2 + 2.4 * e, gy + 0.5, gz), 30.0, 0.0
    if p == "title_wide":
        return (gx, gy - 6.8 + 0.9 * e, gz + 0.55), (gx, gy + 1.8, gz + 0.45), 24.0, 0.0
    if p == "montage_snap":
        return (fx - 0.35 + 0.35 * e, fy - 3.1 + 0.55 * e, fz - 0.15), (fx, fy, fz + 0.08), 34.0 + 7.0 * e, -4.0 + 4.0 * e
    if p == "street_reveal":
        return (gx + 1.4 - 1.4 * e, gy - 7.8 + 1.8 * e, 4.6 - 2.4 * e), (gx, gy + 2.5, gz + 0.3), 26.0, 0.0
    dist = 5.4 if room_key != "hallway" else 5.8
    return (gx + 0.2 - 0.2 * e, gy - dist + 0.95 * e, gz + 0.32), (gx, gy + 0.6, gz - 0.08), 28.0 + 4.0 * e, 0.0


# ---------------------------------------------------------------------------
# RENDER ENGINE CONFIG, LIP-SYNC FALLBACK & CLI
# ---------------------------------------------------------------------------
def _apply_workbench_shading(scene) -> None:
    if hasattr(scene, "display") and hasattr(scene.display, "shading"):
        sh = scene.display.shading
        for attr, val in (
            ("light", "STUDIO"),
            ("color_type", "TEXTURE" if _USE_TEXTURES else "MATERIAL"),
            ("show_object_outline", True),
            ("show_shadows", True),
            ("show_cavity", True),
            ("cavity_type", "BOTH"),
            ("show_specular_highlight", True),
        ):
            if hasattr(sh, attr):
                try:
                    setattr(sh, attr, val)
                except Exception:
                    pass
    if hasattr(scene, "display") and hasattr(scene.display, "render_aa"):
        for aa in ("8", "FXAA"):
            try:
                scene.display.render_aa = aa
                break
            except Exception:
                continue


def configure_render(scene, engine_choice: str, width: int, height: int, manifest_scale: int, cli_scale: int | None, img_format: str) -> tuple[bool, str]:
    w = max(64, int(width))
    h = max(64, int(height))
    if w % 2 != 0:
        w += 1
    if h % 2 != 0:
        h += 1

    # Prevent double-scaling when make_episode.py has already pre-scaled width/height
    if cli_scale is not None:
        effective_pct = safe_int(cli_scale, 100, 25, 100)
    else:
        raw_pct = safe_int(manifest_scale, 100, 25, 100)
        already_prescaled = (
            raw_pct < 100
            and w <= int(round(1280 * raw_pct / 100.0)) + 8
            and h <= int(round(720 * raw_pct / 100.0)) + 8
        )
        effective_pct = 100 if already_prescaled else raw_pct

    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = effective_pct
    scene.render.use_overwrite = True

    fmt = "JPEG" if str(img_format or "PNG").upper().strip() in ("JPG", "JPEG") else "PNG"
    ext = "jpg" if fmt == "JPEG" else "png"
    img_settings = scene.render.image_settings
    if hasattr(img_settings, "media_type"):
        try:
            img_settings.media_type = "IMAGE"
        except Exception:
            pass
    img_settings.file_format = fmt
    try:
        img_settings.color_mode = "RGB"
        if fmt == "JPEG":
            img_settings.quality = 92
    except Exception:
        pass

    try:
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
    except Exception:
        pass

    try:
        avail = set(scene.render.bl_rna.properties["engine"].enum_items.keys())
    except Exception:
        avail = {"BLENDER_WORKBENCH"}

    choice = str(engine_choice or "workbench").lower().strip()
    is_wb = True
    if choice == "eevee":
        if "BLENDER_EEVEE_NEXT" in avail:
            scene.render.engine = "BLENDER_EEVEE_NEXT"
            is_wb = False
        elif "BLENDER_EEVEE" in avail:
            scene.render.engine = "BLENDER_EEVEE"
            is_wb = False
        else:
            log("WARN: Eevee unavailable; falling back to BLENDER_WORKBENCH.")
            scene.render.engine = "BLENDER_WORKBENCH"
    else:
        scene.render.engine = "BLENDER_WORKBENCH"

    if is_wb:
        _apply_workbench_shading(scene)
    elif hasattr(scene, "eevee"):
        for attr, val in (("taa_render_samples", 10), ("use_raytracing", False), ("use_gtao", False)):
            if hasattr(scene.eevee, attr):
                try:
                    setattr(scene.eevee, attr, val)
                except Exception:
                    pass

    log(f"Engine={scene.render.engine} | Res={w}x{h}@{effective_pct}% (manifest_scale={manifest_scale}) | Format={fmt}")
    return is_wb, ext


def _synth_mouth_flags(text: str, speaker: str, n_frames: int, fps: int) -> tuple[list[bool], list[float]]:
    if speaker == "NARRATOR" or not text.strip():
        return [False] * n_frames, [0.0] * n_frames
    clean = text.strip()
    words = clean.split()
    flags, energies = [], []
    for i in range(n_frames):
        t = i / float(max(1, fps))
        pos = (i / float(max(1, n_frames))) * max(1, len(words))
        word = words[min(len(words) - 1, int(pos))]
        pause = (pos - int(pos)) > 0.86 or word.endswith((",", ".", "!", "?", "—", "..."))
        pulse = 0.5 + 0.5 * math.sin(t * 17.5)
        is_open = (not pause) and pulse > 0.34
        flags.append(is_open)
        energies.append(0.35 + 0.65 * pulse if is_open else 0.0)
    return flags, energies


def _render_frame_with_fallback(scene, lights: dict, mood: str, is_wb: bool, out_path: Path) -> bool:
    scene.render.filepath = str(out_path)
    try:
        bpy.ops.render.render(write_still=True)
        return is_wb
    except Exception as exc:
        if is_wb:
            raise
        log(f"WARN: Eevee failed ({exc}); switching to BLENDER_WORKBENCH for remaining frames.")
        scene.render.engine = "BLENDER_WORKBENCH"
        if hasattr(scene.render, "use_freestyle"):
            try:
                scene.render.use_freestyle = False
            except Exception:
                pass
        _apply_workbench_shading(scene)
        apply_mood(scene, lights, mood, True)
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        return True


def parse_cli_args(argv: list[str]):
    raw = argv[argv.index("--") + 1:] if "--" in argv else []
    p = argparse.ArgumentParser(description="Headless Blender episode renderer", add_help=False)
    p.add_argument("manifest", nargs="?", default="build/manifest.json")
    p.add_argument("--engine", default=None)
    p.add_argument("--width", type=int, default=None)
    p.add_argument("--height", type=int, default=None)
    p.add_argument("--scale", type=int, default=None)
    p.add_argument("--fps", type=int, default=None)
    p.add_argument("--format", dest="img_format", default=None)
    p.add_argument("--textures-dir", default=None)
    p.add_argument("--use-textures", action="store_true")
    args, unknown = p.parse_known_args(raw)
    if unknown:
        log(f"WARN: Ignoring unrecognized CLI options: {unknown}")
    return args


def _shot_frame_count(shot: dict) -> int:
    if shot.get("num_frames") is not None:
        return safe_int(shot.get("num_frames"), 1, 1)
    if shot.get("frames") is not None:
        return safe_int(shot.get("frames"), 1, 1)
    if shot.get("start_frame") is not None and shot.get("end_frame") is not None:
        sf = safe_int(shot.get("start_frame"), 1, 1)
        ef = safe_int(shot.get("end_frame"), sf, sf)
        return max(1, ef - sf + 1)
    return 1


def main() -> None:
    global _TEX_DIR, _USE_TEXTURES

    args = parse_cli_args(sys.argv)
    manifest_path = Path(args.manifest).resolve()
    if not manifest_path.is_file():
        raise SystemExit(f"ERROR: Manifest file not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise SystemExit("ERROR: Manifest JSON root must be an object.")
    shots = manifest.get("shots")
    if not isinstance(shots, list) or not shots:
        raise SystemExit(f"ERROR: Manifest {manifest_path} contains zero shots.")

    tex_raw = args.textures_dir or manifest.get("textures_dir")
    _TEX_DIR = Path(str(tex_raw)) if (tex_raw and Path(str(tex_raw)).exists()) else None
    _USE_TEXTURES = bool(args.use_textures or manifest.get("use_textures", False)) and (_TEX_DIR is not None)

    t0 = time.time()
    clear_scene()
    scene = bpy.context.scene

    engine_choice = args.engine or manifest.get("engine", "workbench")
    width = safe_int(args.width if args.width is not None else manifest.get("width", 1280), 1280, 64, 7680)
    height = safe_int(args.height if args.height is not None else manifest.get("height", 720), 720, 64, 4320)
    manifest_scale = safe_int(manifest.get("scale", 100), 100, 25, 100)
    img_format = args.img_format or manifest.get("format", "PNG")
    is_wb, ext = configure_render(scene, engine_choice, width, height, manifest_scale, args.scale, img_format)

    base_frames_dir = Path(str(manifest.get("frames_dir") or (manifest_path.parent / "frames")))
    base_frames_dir.mkdir(parents=True, exist_ok=True)

    cam_data = bpy.data.cameras.new("MainCam")
    cam_data.clip_start = 0.1
    cam_data.clip_end = 160.0
    cam_obj = bpy.data.objects.new("MainCam", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    lights = setup_lights_and_world(scene)

    needed_rooms = {resolve_room_key(sh.get("room")) for sh in shots if isinstance(sh, dict)} or {"city_street"}
    room_cols = {}
    for rk in sorted(needed_rooms):
        log(f"Building 3D set: {rk}")
        room_cols[rk] = ROOM_BUILDERS[rk]()
        set_collection_visible(room_cols[rk], False)

    char_rigs = {}
    for sh in shots:
        if not isinstance(sh, dict) or not isinstance(sh.get("cast"), list):
            continue
        for m in sh["cast"]:
            if not isinstance(m, dict):
                continue
            cid = resolve_char_id(m.get("id"))
            var = str(m.get("variant") or "").lower().strip()
            key = f"{cid}_{var}" if var else cid
            if key not in char_rigs:
                log(f"Building locked 3D rig: {key}")
                char_rigs[key] = build_character_rig(key, cid, var)
                set_collection_visible(char_rigs[key]["col"], False)

    render_fps = safe_int(args.fps if args.fps is not None else manifest.get("render_fps", 12), 12, 1, 120)
    log(f"Rendering {len(shots)} shots at {render_fps} fps -> {base_frames_dir}")

    active_room = None
    total_frames = 0
    next_flat_idx = 1

    for s_idx, sh in enumerate(shots):
        if not isinstance(sh, dict):
            continue
        st0 = time.time()
        rk = resolve_room_key(sh.get("room"))
        if active_room != rk:
            if active_room is not None:
                set_collection_visible(room_cols[active_room], False)
            set_collection_visible(room_cols[rk], True)
            active_room = rk

        mood = str(sh.get("mood") or "storm").lower().strip()
        apply_mood(scene, lights, mood, is_wb)

        for rig in char_rigs.values():
            set_collection_visible(rig["col"], False)

        cast_entries = [m for m in (sh.get("cast") or []) if isinstance(m, dict)]
        raw_spk = str(sh.get("speaker") or "NARRATOR").strip()
        speaker = resolve_char_id(raw_spk) if raw_spk.upper() != "NARRATOR" else "NARRATOR"

        active_rigs, focus_pts = [], []
        speaker_focus = None
        for c_idx, m in enumerate(cast_entries):
            cid = resolve_char_id(m.get("id"))
            var = str(m.get("variant") or "").lower().strip()
            key = f"{cid}_{var}" if var else cid
            if key not in char_rigs:
                char_rigs[key] = build_character_rig(key, cid, var)
            rig = char_rigs[key]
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

            act = str(m.get("action") or m.get("pose") or "idle").lower().strip()
            face_z = pos[2] + (1.72 if act == "sit" else 1.98) * rig["scale"]
            if cid == "TITAN":
                face_z = clamp(pos[2] + 1.98 * rig["scale"], 2.2, 4.4)
            fpt = (pos[0], pos[1], face_z)
            focus_pts.append(fpt)
            if cid == speaker:
                speaker_focus = fpt
            active_rigs.append((c_idx, rig, m, pos, rot_z, act))

        if focus_pts:
            group_pt = (
                sum(p[0] for p in focus_pts) / len(focus_pts),
                sum(p[1] for p in focus_pts) / len(focus_pts),
                sum(p[2] for p in focus_pts) / len(focus_pts),
            )
            focus_pt = speaker_focus or focus_pts[0]
        else:
            group_pt = focus_pt = (0.0, 1.5, 2.0)

        n_frames = _shot_frame_count(sh)
        raw_mf = sh.get("mouth_flags")
        raw_en = sh.get("energy")
        if isinstance(raw_mf, list) and raw_mf:
            mouth_flags = raw_mf
            energy_vals = raw_en if isinstance(raw_en, list) else []
        else:
            mouth_flags, energy_vals = _synth_mouth_flags(str(sh.get("text") or ""), speaker, n_frames, render_fps)

        per_shot_dir = Path(str(sh["frames_dir"])) if sh.get("frames_dir") else None
        if per_shot_dir is not None:
            per_shot_dir.mkdir(parents=True, exist_ok=True)
        frame_cursor = safe_int(sh.get("start_frame"), next_flat_idx, 1)
        cam_preset = str(sh.get("camera") or "wide_push").lower().strip()

        for f_idx in range(n_frames):
            t = f_idx / float(render_fps)
            u = f_idx / float(max(1, n_frames - 1))
            mf = bool(mouth_flags[f_idx]) if f_idx < len(mouth_flags) else False
            ev = safe_float(energy_vals[f_idx], 0.0, 0.0, 2.0) if f_idx < len(energy_vals) else (0.7 if mf else 0.0)

            for c_idx, rig, m, pos, rot_z, act_base in active_rigs:
                is_spk = rig["char_id"] == speaker
                act = "talk" if (act_base == "idle" and is_spk and mf) else act_base
                eyes = str(m.get("eyes") or "open").lower().strip()
                blink = (((t + 1.1 + c_idx * 0.95) % 3.5) < 0.14) and (not rig["is_glow"])
                if is_spk and mf:
                    ms = "shock" if eyes == "shock" else "open"
                elif eyes == "happy":
                    ms = "smile"
                elif eyes == "shock":
                    ms = "shock"
                else:
                    ms = "closed"
                pose_character(rig, pos, rot_z, act, eyes, ms, t + s_idx * 0.3, ev if is_spk else 0.0, blink)

            cpos, ctgt, clens, croll = get_camera_pose(cam_preset, u, focus_pt, group_pt, rk)
            cam_data.lens = clamp(safe_float(clens, 28.0), 10.0, 200.0)
            point_camera_at(cam_obj, cpos, ctgt, roll_deg=croll)

            out_path = (per_shot_dir / f"{f_idx + 1:04d}.{ext}") if per_shot_dir else (base_frames_dir / f"{frame_cursor:06d}.{ext}")
            is_wb = _render_frame_with_fallback(scene, lights, mood, is_wb, out_path)
            if not out_path.is_file() or out_path.stat().st_size == 0:
                raise RuntimeError(f"Rendered frame is missing or empty: {out_path}")
            frame_cursor += 1
            total_frames += 1

        if per_shot_dir is None:
            next_flat_idx = max(next_flat_idx, frame_cursor)
        log(f"  Shot {s_idx + 1}/{len(shots)} [{rk}/{cam_preset}] -> {n_frames} frames in {time.time() - st0:.1f}s")

    if total_frames == 0:
        raise SystemExit("ERROR: Zero frames rendered across all shots.")
    log(f"DONE: {len(shots)} shots ({total_frames} frames) in {time.time() - t0:.1f}s")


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
