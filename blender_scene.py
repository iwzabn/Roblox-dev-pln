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

_TEX_DIR: Path | None = None
_USE_TEXTURES = False
_MAT_CACHE = {}
_IMG_CACHE = {}


def log(msg: str):
    print(f"[BLENDER] {msg}", flush=True)


def srgb_ch_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _normalize_hex(hex_str: str) -> tuple[str, float | None]:
    h = str(hex_str).strip().lstrip("#").upper()
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) == 6:
        return h, None
    if len(h) == 8:
        return h[:6], int(h[6:8], 16) / 255.0
    raise ValueError(f"Invalid hex color: {hex_str!r}")


def hex_to_rgba(hex_str: str, alpha: float = 1.0, linear: bool = True) -> tuple:
    h, hex_alpha = _normalize_hex(hex_str)
    a = alpha if hex_alpha is None else alpha * hex_alpha
    r = int(h[0:2], 16) / 255.0
    g = int(h[2:4], 16) / 255.0
    b = int(h[4:6], 16) / 255.0
    if linear:
        return (srgb_ch_to_linear(r), srgb_ch_to_linear(g), srgb_ch_to_linear(b), a)
    return (r, g, b, a)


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
    for attr in (
        "objects", "meshes", "materials", "images", "cameras",
        "lights", "armatures", "actions", "worlds", "node_groups", "collections",
    ):
        block = getattr(bpy.data, attr, None)
        if block is None:
            continue
        for item in list(block):
            if attr == "objects":
                block.remove(item, do_unlink=True)
            else:
                block.remove(item)
    _MAT_CACHE.clear()
    _IMG_CACHE.clear()


def set_bsdf_input(bsdf, names, value):
    for n in names:
        if n in bsdf.inputs:
            bsdf.inputs[n].default_value = value
            return True
    return False


def _resolve_tex_path(tex_name: str) -> Path | None:
    if not tex_name or _TEX_DIR is None:
        return None
    root = _TEX_DIR.resolve()
    fp = (root / tex_name).resolve()
    try:
        fp.relative_to(root)
    except ValueError:
        log(f"WARN: Ignoring texture path outside tex_dir: {tex_name!r}")
        return None
    return fp if fp.is_file() else None


def _load_or_make_image(tex_name: str | None, hex_color: str, alpha: float = 1.0):
    """Returns (bpy.types.Image, is_file_texture)."""
    fp = _resolve_tex_path(tex_name) if tex_name else None
    if fp is not None:
        key = ("file", str(fp))
        if key in _IMG_CACHE:
            return _IMG_CACHE[key], True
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
            return img, True

    norm_hex, hex_alpha = _normalize_hex(hex_color)
    eff_alpha = clamp(alpha if hex_alpha is None else alpha * hex_alpha, 0.0, 1.0)
    key = ("solid", norm_hex, round(eff_alpha, 2))
    if key in _IMG_CACHE:
        return _IMG_CACHE[key], False
    r, g, b, a = hex_to_rgba(f"#{norm_hex}", alpha=eff_alpha, linear=False)
    img = bpy.data.images.new(
        name=f"solid_{norm_hex}_{int(round(a * 100))}",
        width=2,
        height=2,
        alpha=True,
        float_buffer=False,
    )
    try:
        img.colorspace_settings.name = "sRGB"
    except Exception:
        pass
    img.pixels.foreach_set([r, g, b, a] * 4)
    try:
        img.pack()
    except Exception:
        pass
    _IMG_CACHE[key] = img
    return img, False


def make_mat(
    name: str,
    hex_color: str,
    roughness: float = 0.35,
    metallic: float = 0.0,
    emission: float = 0.0,
    alpha: float = 1.0,
    tex_name: str | None = None,
    specular: float = 0.65,
) -> bpy.types.Material:
    norm_hex, hex_alpha = _normalize_hex(hex_color)
    eff_alpha = clamp(alpha if hex_alpha is None else alpha * hex_alpha, 0.0, 1.0)
    roughness = clamp(float(roughness), 0.0, 1.0)
    metallic = clamp(float(metallic), 0.0, 1.0)
    specular = clamp(float(specular), 0.0, 1.0)
    key = (
        name,
        norm_hex,
        round(roughness, 2),
        round(metallic, 2),
        round(emission, 2),
        round(eff_alpha, 2),
        round(specular, 2),
        tex_name or "",
        _USE_TEXTURES,
        str(_TEX_DIR.resolve()) if (_USE_TEXTURES and tex_name and _TEX_DIR) else "",
    )
    if key in _MAT_CACHE:
        return _MAT_CACHE[key]

    mat = bpy.data.materials.new(name=name)
    rgba = hex_to_rgba(f"#{norm_hex}", alpha=eff_alpha, linear=True)
    mat.diffuse_color = rgba
    mat.roughness = roughness
    mat.metallic = metallic

    if bpy.app.version < (5, 0, 0) and hasattr(mat, "use_nodes") and not mat.use_nodes:
        try:
            mat.use_nodes = True
        except Exception:
            pass

    nt = getattr(mat, "node_tree", None)
    if nt is not None:
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is not None:
            set_bsdf_input(bsdf, ["Base Color"], rgba)
            set_bsdf_input(bsdf, ["Roughness"], roughness)
            set_bsdf_input(bsdf, ["Metallic"], metallic)
            set_bsdf_input(bsdf, ["Specular IOR Level", "Specular"], specular)
            set_bsdf_input(bsdf, ["Alpha"], eff_alpha)
            if emission > 0.0:
                set_bsdf_input(bsdf, ["Emission Color", "Emission"], rgba)
                set_bsdf_input(bsdf, ["Emission Strength"], emission)

            if _USE_TEXTURES:
                img, is_file_tex = _load_or_make_image(tex_name, f"#{norm_hex}", alpha=eff_alpha)
                if img is not None:
                    tex_node = nt.nodes.new("ShaderNodeTexImage")
                    tex_node.image = img
                    tex_node.location = (-420, 260)
                    nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
                    if is_file_tex and "Alpha" in bsdf.inputs:
                        if eff_alpha < 0.99:
                            mult = nt.nodes.new("ShaderNodeMath")
                            mult.operation = "MULTIPLY"
                            mult.location = (-180, 120)
                            mult.inputs[1].default_value = eff_alpha
                            nt.links.new(tex_node.outputs["Alpha"], mult.inputs[0])
                            nt.links.new(mult.outputs["Value"], bsdf.inputs["Alpha"])
                        else:
                            nt.links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])
                    if emission > 0.0 and is_file_tex:
                        em_sock = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
                        if em_sock is not None:
                            nt.links.new(tex_node.outputs["Color"], em_sock)
                    nt.nodes.active = tex_node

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
            if hasattr(mat, "shadow_method"):
                try:
                    mat.shadow_method = "NONE"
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
    col.hide_render = not visible
    col.hide_viewport = not visible
    for obj in col.all_objects:
        obj.hide_render = not visible
        obj.hide_viewport = not visible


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
    sx, sy, sz = (float(c) for c in size)
    if sx <= 0.0 or sy <= 0.0 or sz <= 0.0:
        raise ValueError(f"create_box({name!r}): dimensions must be positive, got {size!r}")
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
            for f in res.get("faces", ()):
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
    half_d = abs(depth) * 0.5
    eps = max(1e-5, half_d * 1e-4)
    for f in bm.faces:
        on_top = all(abs(v.co.z - half_d) < eps for v in f.verts)
        on_bot = all(abs(v.co.z + half_d) < eps for v in f.verts)
        f.smooth = not (on_top or on_bot)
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
            face = bm.faces.new(
                (ring_verts[i][j], ring_verts[i][nj], ring_verts[ni][nj], ring_verts[ni][j])
            )
            face.smooth = True
            for loop, uv in zip(face.loops, ((u0, v0), (u0, v1), (u1, v1), (u1, v0))):
                loop[uv_layer].uv = uv
    return _finalize_mesh(name, bm, mat, col, location, rotation, parent)


def create_empty(
    name: str,
    location=(0.0, 0.0, 0.0),
    col=None,
    parent=None,
    display_size: float = 0.25,
):
    obj = bpy.data.objects.new(name, None)
    obj.location = location
    obj.empty_display_size = display_size
    if parent is not None:
        obj.parent = parent
    return link_obj(obj, col)
