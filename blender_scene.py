"""
blender_scene.py - Upgraded headless Blender 3D Roblox-inspired stylized renderer.
Compatible with Blender 3.6, 4.x, and 5.x on CPU-only runners (Workbench or Eevee).
Executed by make_episode.py:
    blender --background --python blender_scene.py -- manifest.json [options]
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path

import bpy
import bmesh
from mathutils import Matrix, Vector

# ---------------------------------------------------------------------------
# UTILITIES & VERSION-SAFE HELPERS
# ---------------------------------------------------------------------------

_TEX_DIR: Path | None = None
_USE_TEXTURES = False
_MAT_CACHE = {}
_IMG_CACHE = {}


def log(msg: str):
    print(f"[BLENDER] {msg}", flush=True)


def srgb_ch_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_to_rgba(hex_str: str, alpha: float = 1.0, linear: bool = True) -> tuple:
    h = hex_str.lstrip("#")
    r = int(h[0:2], 16) / 255.0
    g = int(h[2:4], 16) / 255.0
    b = int(h[4:6], 16) / 255.0
    if linear:
        return (srgb_ch_to_linear(r), srgb_ch_to_linear(g), srgb_ch_to_linear(b), alpha)
    return (r, g, b, alpha)


def wrap_deg(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def ease_in_out_sine(u: float) -> float:
    u = clamp(u, 0.0, 1.0)
    return 0.5 - 0.5 * math.cos(math.pi * u)


def ease_out_back(u: float, overshoot: float = 1.35) -> float:
    u = clamp(u, 0.0, 1.0)
    t = u - 1.0
    return 1.0 + (overshoot + 1.0) * (t ** 3) + overshoot * (t ** 2)


def clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for me in list(bpy.data.meshes):
        bpy.data.meshes.remove(me, do_unlink=True)
    for mat in list(bpy.data.materials):
        bpy.data.materials.remove(mat, do_unlink=True)
    for img in list(bpy.data.images):
        bpy.data.images.remove(img, do_unlink=True)
    for cam in list(bpy.data.cameras):
        bpy.data.cameras.remove(cam, do_unlink=True)
    for lt in list(bpy.data.lights):
        bpy.data.lights.remove(lt, do_unlink=True)
    for col in list(bpy.data.collections):
        bpy.data.collections.remove(col)
    _MAT_CACHE.clear()
    _IMG_CACHE.clear()


def set_bsdf_input(bsdf, names, value):
    for n in names:
        if n in bsdf.inputs:
            bsdf.inputs[n].default_value = value
            return True
    return False


def _load_or_make_image(tex_name: str | None, hex_color: str, alpha: float = 1.0):
    """Returns a bpy.types.Image for Workbench TEXTURE mode (zero white-outs)."""
    if tex_name and _TEX_DIR is not None:
        key = ("file", tex_name)
        if key in _IMG_CACHE:
            return _IMG_CACHE[key]
        fp = _TEX_DIR / tex_name
        if fp.exists():
            try:
                img = bpy.data.images.load(str(fp), check_existing=True)
                img.pack()
            except Exception:
                try:
                    img = bpy.data.images.load(str(fp), check_existing=True)
                except Exception:
                    img = None
            if img is not None:
                _IMG_CACHE[key] = img
                return img

    key = ("solid", hex_color.upper(), round(alpha, 2))
    if key in _IMG_CACHE:
        return _IMG_CACHE[key]
    r, g, b, a = hex_to_rgba(hex_color, alpha=alpha, linear=False)
    img = bpy.data.images.new(name=f"solid_{hex_color.lstrip('#')}_{int(a * 100)}", width=2, height=2, alpha=True, float_buffer=False)
    img.pixels = [r, g, b, a] * 4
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
) -> bpy.types.Material:
    key = (name, hex_color, round(roughness, 2), round(metallic, 2), round(emission, 2), round(alpha, 2), tex_name or "", _USE_TEXTURES)
    if key in _MAT_CACHE:
        return _MAT_CACHE[key]
    mat = bpy.data.materials.new(name=name)
    rgba = hex_to_rgba(hex_color, alpha=alpha, linear=True)
    mat.diffuse_color = rgba
    mat.roughness = roughness
    mat.metallic = metallic
    try:
        mat.use_nodes = True
    except Exception:
        pass

    if getattr(mat, "node_tree", None):
        nt = mat.node_tree
        bsdf = nt.nodes.get("Principled BSDF")
        if bsdf:
            set_bsdf_input(bsdf, ["Base Color"], rgba)
            set_bsdf_input(bsdf, ["Roughness"], roughness)
            set_bsdf_input(bsdf, ["Metallic"], metallic)
            set_bsdf_input(bsdf, ["Specular IOR Level", "Specular"], 0.65)
            set_bsdf_input(bsdf, ["Alpha"], alpha)
            if emission > 0.0:
                set_bsdf_input(bsdf, ["Emission Color", "Emission"], rgba)
                set_bsdf_input(bsdf, ["Emission Strength"], emission)

            if _USE_TEXTURES:
                img = _load_or_make_image(tex_name, hex_color, alpha=alpha)
                if img is not None:
                    tex_node = nt.nodes.new("ShaderNodeTexImage")
                    tex_node.image = img
                    tex_node.location = (-360, 260)
                    nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
                    if emission > 0.0 and tex_name:
                        em_sock = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
                        if em_sock is not None:
                            nt.links.new(tex_node.outputs["Color"], em_sock)
                    nt.nodes.active = tex_node

    if alpha < 0.99 and hasattr(mat, "blend_method"):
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
    col.objects.link(obj)
    return obj


def set_collection_visible(col, visible: bool):
    for obj in col.objects:
        obj.hide_render = not visible
        obj.hide_viewport = not visible


def _assign_box_uvs(bm, sx: float, sy: float, sz: float, uv_scale: float = 1.0, uv_fit_front: bool = False):
    uv_layer = bm.loops.layers.uv.verify()
    inv_s = 1.0 / max(0.05, float(uv_scale))
    for f in bm.faces:
        n = f.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in f.loops:
            co = loop.vert.co
            if uv_fit_front and ay >= ax and ay >= az:
                u = (co.x / max(1e-4, sx)) + 0.5
                v = (co.z / max(1e-4, sz)) + 0.5
            elif az >= ax and az >= ay:
                u = co.x * inv_s
                v = co.y * inv_s
            elif ax >= ay:
                u = co.y * inv_s
                v = co.z * inv_s
            else:
                u = co.x * inv_s
                v = co.z * inv_s
            loop[uv_layer].uv = (u, v)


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
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co.x = v.co.x * sx + pivot_offset[0]
        v.co.y = v.co.y * sy + pivot_offset[1]
        v.co.z = v.co.z * sz + pivot_offset[2]
    if bevel > 0.0 and min(sx, sy, sz) > bevel * 2.5:
        try:
            bmesh.ops.bevel(
                bm,
                geom=list(bm.edges),
                offset=bevel,
                segments=bevel_segs,
                profile=0.5,
                affect="EDGES",
                clamp_overlap=True,
            )
        except TypeError:
            bmesh.ops.bevel(
                bm,
                geom=list(bm.edges),
                offset=bevel,
                segments=bevel_segs,
                affect="EDGES",
            )
    bm.faces.ensure_lookup_table()
    bm.normal_update()
    _assign_box_uvs(bm, sx, sy, sz, uv_scale=uv_scale, uv_fit_front=uv_fit_front)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    use_smooth = bevel > 0.0 and bevel_segs >= 2
    for p in mesh.polygons:
        p.use_smooth = use_smooth
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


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
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segs,
        radius1=radius,
        radius2=r2,
        depth=depth,
    )
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    for p in mesh.polygons:
        p.use_smooth = True
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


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
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=radius)
    for v in bm.verts:
        v.co.x *= scale[0]
        v.co.y *= scale[1]
        v.co.z *= scale[2]
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    for p in mesh.polygons:
        p.use_smooth = True
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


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
        for j in range(minor_segs):
            nj = (j + 1) % minor_segs
            bm.faces.new((ring_verts[i][j], ring_verts[ni][j], ring_verts[ni][nj], ring_verts[i][nj]))
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    for p in mesh.polygons:
        p.use_smooth = True
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


def create_empty(name: str, location=(0.0, 0.0, 0.0), col=None, parent=None):
    obj = bpy.data.objects.new(name, None)
    obj.location = location
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)


# ---------------------------------------------------------------------------
# LOCKED RECURRING CHARACTER DEFINITIONS & HANDHELD PROPS
# ---------------------------------------------------------------------------
CHAR_ALIASES = {
    "MIA": "NOVA",
    "LEO": "JAX",
    "SCIENTIST": "DOC",
    "TEACHER": "DOC",
    "GIANT": "TITAN",
    "SHADOW": "TITAN",
    "GOD": "ENTITY",
}

CHARACTER_DEFS = {
    "KAI": {
        "scale": 1.0,
        "skin": "#F2C3A0",
        "hair": "#3B2820",
        "hair_style": "spiky_goggles",
        "goggle_lens": "#FFC928",
        "goggle_frame": "#1B2A3B",
        "torso": "#0F8EA8",
        "torso_accent": "#16263B",
        "sleeve": "#16263B",
        "emblem": "#FFD233",
        "pants": "#252B36",
        "shoe": "#EEF3F8",
        "shoe_trim": "#0FB5CE",
        "eye_color": "#2E86FF",
        "brow_color": "#2E1D16",
        "accessory": "hoodie",
    },
    "NOVA": {
        "scale": 0.96,
        "skin": "#F5CBB0",
        "hair": "#7B3A24",
        "hair_style": "bob_clip",
        "clip_color": "#FFD83D",
        "torso": "#E04F5F",
        "torso_accent": "#F4EFE6",
        "sleeve": "#F4EFE6",
        "emblem": "#FFD83D",
        "pants": "#2B3F5E",
        "shoe": "#F4EFE6",
        "shoe_trim": "#E04F5F",
        "eye_color": "#1FA89A",
        "brow_color": "#5A2918",
        "accessory": "varsity",
    },
    "JAX": {
        "scale": 1.02,
        "skin": "#D69E76",
        "hair": "#1E1A1E",
        "hair_style": "curly",
        "torso": "#E5A92A",
        "torso_accent": "#282C34",
        "sleeve": "#282C34",
        "emblem": "#FFFFFF",
        "pants": "#2E323A",
        "shoe": "#2B2F38",
        "shoe_trim": "#E84848",
        "eye_color": "#6E472B",
        "brow_color": "#1A161A",
        "accessory": "bomber",
    },
    "DOC": {
        "scale": 1.06,
        "skin": "#EAC0A2",
        "hair": "#606875",
        "hair_style": "neat_glasses",
        "torso": "#F2F5F8",
        "torso_accent": "#186E7A",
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
        "emblem": "#38E8FF",
        "pants": "#0F172A",
        "shoe": "#0B111E",
        "shoe_trim": "#38E8FF",
        "eye_color": "#52F0FF",
        "brow_color": "#38E8FF",
        "accessory": "titan",
        "emissive_eyes": 6.0,
    },
    "ENTITY": {
        "scale":
