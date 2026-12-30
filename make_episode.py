import argparse
import asyncio
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ---------- CONFIG ----------
W, H = 1280, 720
SR = 44100
GAP_SEC = 0.35           # short natural pause after every line
EDGE_TIMEOUT_SEC = 30.0  # stop a single stalled TTS request from hanging the runner

BASE_DIR = Path(__file__).parent.resolve()
BUILD_DIR = BASE_DIR / "build"
OUT_DIR = BASE_DIR / "output"
MUSIC_DIR = BASE_DIR / "music"

# Speaker colors + default voices (edge-tts with fallbacks, and Kokoro)
CAST_STYLE = {
    "MIA": {
        "tag_color": (255, 118, 138),
        "shirt": (92, 130, 214),
        "pants": (54, 62, 82),
        "shoes": (235, 238, 244),
        "hair": (68, 44, 34),
        "accent": (255, 118, 138),
        "skin": (244, 206, 178),
        "edge_voice": "en-US-AriaNeural",
        "edge_voices": [
            "en-US-AriaNeural",
            "en-US-JennyNeural",
            "en-US-AvaNeural",
            "en-GB-SoniaNeural",
            "en-AU-NatashaNeural",
        ],
        "kokoro_voice": "af_heart",
    },
    "LEO": {
        "tag_color": (86, 198, 160),
        "shirt": (214, 118, 72),
        "pants": (48, 56, 70),
        "shoes": (46, 52, 62),
        "hair": (38, 34, 42),
        "accent": (86, 198, 160),
        "skin": (222, 178, 144),
        "edge_voice": "en-US-GuyNeural",
        "edge_voices": [
            "en-US-GuyNeural",
            "en-US-ChristopherNeural",
            "en-US-AndrewNeural",
            "en-GB-RyanNeural",
            "en-AU-WilliamNeural",
        ],
        "kokoro_voice": "am_fenrir",
    },
    "NARRATOR": {
        "tag_color": (250, 204, 92),
        "shirt": (120, 120, 130),
        "pants": (52, 56, 66),
        "shoes": (40, 44, 52),
        "hair": (60, 60, 60),
        "accent": (250, 204, 92),
        "skin": (235, 205, 180),
        "edge_voice": "en-US-AndrewNeural",
        "edge_voices": [
            "en-US-AndrewNeural",
            "en-US-ChristopherNeural",
            "en-US-EricNeural",
            "en-US-GuyNeural",
            "en-GB-RyanNeural",
        ],
        "kokoro_voice": "bm_george",
    },
}

# ---------- EMBEDDED BLENDER 4.x / 5.x HEADLESS 3D ENGINE ----------
# Coordinate convention (Blender Z-up):
#   X: left (-) to right (+)   |   Y: camera (-) to back wall (+)   |   Z: floor (0) to ceiling (+)
#   Mia sits/stands at -X, Leo at +X. Both face -Y (toward camera).
BLENDER_WORKER_PY = r'''
import json
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector


def srgb_to_lin(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rgb_lin(rgb_255):
    return (
        srgb_to_lin(rgb_255[0] / 255.0),
        srgb_to_lin(rgb_255[1] / 255.0),
        srgb_to_lin(rgb_255[2] / 255.0),
        1.0,
    )


def hex_lin(hex_val: int):
    return rgb_lin(((hex_val >> 16) & 255, (hex_val >> 8) & 255, hex_val & 255))


_MAT_CACHE = {}


def make_mat(name: str, rgba_lin, roughness: float = 0.65, metallic: float = 0.0):
    key = (name, tuple(round(v, 4) for v in rgba_lin), round(roughness, 2), round(metallic, 2))
    if key in _MAT_CACHE:
        return _MAT_CACHE[key]
    mat = bpy.data.materials.new(name=name)
    mat.diffuse_color = rgba_lin
    mat.roughness = roughness
    mat.metallic = metallic
    try:
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = rgba_lin
            bsdf.inputs["Roughness"].default_value = roughness
            bsdf.inputs["Metallic"].default_value = metallic
    except Exception:
        pass
    _MAT_CACHE[key] = mat
    return mat


def new_collection(name: str):
    col = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(col)
    return col


def _finish_mesh(bm, name: str, mat, col, loc=(0, 0, 0), rot=(0, 0, 0), smooth=True, parent=None):
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    for poly in mesh.polygons:
        poly.use_smooth = smooth
    if mat is not None:
        mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = loc
    obj.rotation_euler = rot
    col.objects.link(obj)
    if parent is not None:
        obj.parent = parent
    return obj


def add_box(name, size_xyz, mat, col, loc=(0, 0, 0), rot=(0, 0, 0), parent=None):
    bm = bmesh.new()
    ret = bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=size_xyz, verts=ret["verts"])
    return _finish_mesh(bm, name, mat, col, loc=loc, rot=rot, smooth=False, parent=parent)


def add_cyl(name, r1, r2, depth, segs, mat, col, loc=(0, 0, 0), rot=(0, 0, 0), smooth=True, parent=None):
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segs,
        radius1=r1,
        radius2=r2,
        depth=depth,
    )
    return _finish_mesh(bm, name, mat, col, loc=loc, rot=rot, smooth=smooth, parent=parent)


def add_sphere(name, radius, mat, col, loc=(0, 0, 0), scale=(1, 1, 1), rot=(0, 0, 0), u=18, v=14, parent=None):
    bm = bmesh.new()
    ret = bmesh.ops.create_uvsphere(bm, u_segments=u, v_segments=v, radius=radius)
    if scale != (1, 1, 1):
        bmesh.ops.scale(bm, vec=scale, verts=ret["verts"])
    return _finish_mesh(bm, name, mat, col, loc=loc, rot=rot, smooth=True, parent=parent)


def add_capsule(name, radius, body_len, mat, col, loc=(0, 0, 0), scale=(1, 1, 1), rot=(0, 0, 0), parent=None):
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm, cap_ends=True, cap_tris=False, segments=14,
        radius1=radius, radius2=radius, depth=body_len,
    )
    half = body_len * 0.5
    top = bmesh.ops.create_uvsphere(bm, u_segments=14, v_segments=8, radius=radius)
    bmesh.ops.translate(bm, vec=(0, 0, half), verts=top["verts"])
    bot = bmesh.ops.create_uvsphere(bm, u_segments=14, v_segments=8, radius=radius)
    bmesh.ops.translate(bm, vec=(0, 0, -half), verts=bot["verts"])
    if scale != (1, 1, 1):
        bmesh.ops.scale(bm, vec=scale, verts=bm.verts)
    return _finish_mesh(bm, name, mat, col, loc=loc, rot=rot, smooth=True, parent=parent)


def add_torus(name, major_r, minor_r, maj_segs, min_segs, mat, col, loc=(0, 0, 0), rot=(0, 0, 0), parent=None):
    bm = bmesh.new()
    rings = []
    for i in range(maj_segs):
        theta = (i / maj_segs) * math.tau
        ct, st = math.cos(theta), math.sin(theta)
        ring = []
        for j in range(min_segs):
            phi = (j / min_segs) * math.tau
            cp, sp = math.cos(phi), math.sin(phi)
            r = major_r + minor_r * cp
            ring.append(bm.verts.new((r * ct, r * st, minor_r * sp)))
        rings.append(ring)
    for i in range(maj_segs):
        r0 = rings[i]
        r1 = rings[(i + 1) % maj_segs]
        for j in range(min_segs):
            jn = (j + 1) % min_segs
            bm.faces.new((r0[j], r1[j], r1[jn], r0[jn]))
    return _finish_mesh(bm, name, mat, col, loc=loc, rot=rot, smooth=True, parent=parent)


def add_mouth_arc(name, radius, tube_r, smile_sign, mat, col, loc=(0, 0, 0), parent=None):
    bm = bmesh.new()
    arc_segs = 12
    ring_segs = 8
    rings = []
    for i in range(arc_segs + 1):
        a = (i / arc_segs) * math.pi
        cx = -math.cos(a) * radius
        cz = smile_sign * math.sin(a) * radius * 0.72
        tx = math.sin(a)
        tz = smile_sign * math.cos(a) * 0.72
        tlen = max(1e-6, math.hypot(tx, tz))
        nx, nz = -tz / tlen, tx / tlen
        ring = []
        for j in range(ring_segs):
            phi = (j / ring_segs) * math.tau
            cp, sp = math.cos(phi), math.sin(phi)
            ring.append(bm.verts.new((cx + nx * tube_r * cp, tube_r * sp, cz + nz * tube_r * cp)))
        rings.append(ring)
    for i in range(arc_segs):
        for j in range(ring_segs):
            jn = (j + 1) % ring_segs
            bm.faces.new((rings[i][j], rings[i + 1][j], rings[i + 1][jn], rings[i][jn]))
    return _finish_mesh(bm, name, mat, col, loc=loc, smooth=True, parent=parent)


def add_text_3d(name, body, size, mat, col, loc=(0, 0, 0), extrude=0.012, parent=None):
    curve = bpy.data.curves.new(name=name, type="FONT")
    curve.body = body
    curve.size = size
    curve.align_x = "CENTER"
    curve.align_y = "CENTER"
    curve.extrude = extrude
    curve.materials.append(mat)
    obj = bpy.data.objects.new(name, curve)
    obj.location = loc
    obj.rotation_euler = (math.pi / 2, 0.0, 0.0)
    col.objects.link(obj)
    if parent is not None:
        obj.parent = parent
    return obj


def add_empty(name, col, loc=(0, 0, 0), parent=None):
    obj = bpy.data.objects.new(name, None)
    obj.location = loc
    col.objects.link(obj)
    if parent is not None:
        obj.parent = parent
    return obj


def build_desk_unit(col, prefix, cx, cy, accent_hex, with_notebook=True):
    root = add_empty(f"{prefix}_root", col, loc=(cx, cy, 0.0))
    wood_top = make_mat("WoodTop", hex_lin(0xC89258), roughness=0.55)
    wood_front = make_mat("WoodFront", hex_lin(0xAA7440), roughness=0.62)
    metal = make_mat("DeskMetal", hex_lin(0x454C58), roughness=0.35, metallic=0.6)
    chair_mat = make_mat("ChairBlue", hex_lin(0x546880), roughness=0.5)

    add_box(f"{prefix}_seat", (0.78, 0.72, 0.08), chair_mat, col, loc=(0, 0.06, 0.50), parent=root)
    add_box(f"{prefix}_back", (0.76, 0.08, 0.62), chair_mat, col, loc=(0, 0.39, 0.84), parent=root)
    for lx in (-0.32, 0.32):
        for ly in (-0.24, 0.34):
            add_box(f"{prefix}_cl_{lx}_{ly}", (0.06, 0.06, 0.50), metal, col, loc=(lx, ly, 0.25), parent=root)

    add_box(f"{prefix}_dtop", (1.70, 0.72, 0.07), wood_top, col, loc=(0, -0.72, 0.86), parent=root)
    add_box(f"{prefix}_dfront", (1.58, 0.06, 0.58), wood_front, col, loc=(0, -1.02, 0.54), parent=root)
    for lx in (-0.76, 0.76):
        for ly in (-1.00, -0.44):
            add_box(f"{prefix}_dl_{lx}_{ly}", (0.07, 0.07, 0.84), metal, col, loc=(lx, ly, 0.42), parent=root)

    if with_notebook:
        nb_cov = make_mat(f"NBCov_{accent_hex:x}", hex_lin(accent_hex), roughness=0.6)
        paper = make_mat("Paper", hex_lin(0xF7F5EB), roughness=0.85)
        pencil_m = make_mat("Pencil", hex_lin(0xF2C23A), roughness=0.5)
        cup_m = make_mat("Cup", hex_lin(0xEEEEEE), roughness=0.3)

        add_box(f"{prefix}_nb1", (0.46, 0.34, 0.025), nb_cov, col, loc=(-0.32, -0.70, 0.908), rot=(0, 0, -0.14), parent=root)
        add_box(f"{prefix}_nb2", (0.41, 0.29, 0.022), paper, col, loc=(-0.32, -0.70, 0.925), rot=(0, 0, -0.14), parent=root)
        add_cyl(f"{prefix}_pen", 0.015, 0.015, 0.24, 8, pencil_m, col, loc=(0.28, -0.68, 0.910), rot=(0, math.pi / 2, -0.42), parent=root)
        add_cyl(f"{prefix}_cup", 0.056, 0.066, 0.14, 12, cup_m, col, loc=(0.56, -0.62, 0.965), parent=root)


def build_classroom(col):
    wood_a = make_mat("FloorWoodA", hex_lin(0xC8A373), roughness=0.65)
    wood_b = make_mat("FloorWoodB", hex_lin(0xBB9464), roughness=0.65)
    wall_back = make_mat("WallBack", hex_lin(0xEDE3CF), roughness=0.85)
    wall_side = make_mat("WallSide", hex_lin(0xE2D6BE), roughness=0.85)
    trim = make_mat("TrimWood", hex_lin(0xA4805A), roughness=0.65)
    ceil = make_mat("Ceiling", hex_lin(0xF4F0E6), roughness=0.9)
    light_p = make_mat("CeilLight", hex_lin(0xFFFCE8), roughness=0.2)
    win_frame = make_mat("WinFrame", hex_lin(0x8E7254), roughness=0.6)
    sky = make_mat("SkyBlue", hex_lin(0xAEDCF8), roughness=0.2)

    for i in range(-8, 8):
        add_box(f"cr_plank_{i}", (0.99, 12.0, 0.08), wood_a if i % 2 == 0 else wood_b, col, loc=(i + 0.5, -0.2, -0.04))

    add_box("cr_wall_back", (16.0, 0.25, 5.0), wall_back, col, loc=(0, 4.35, 2.5))
    add_box("cr_trim", (16.0, 0.08, 0.28), trim, col, loc=(0, 4.19, 0.14))
    add_box("cr_wall_l", (0.25, 12.0, 5.0), wall_side, col, loc=(-5.8, -0.4, 2.5))
    add_box("cr_wall_r", (0.25, 12.0, 5.0), wall_side, col, loc=(5.8, -0.4, 2.5))
    add_box("cr_ceil", (16.0, 12.0, 0.2), ceil, col, loc=(0, -0.4, 4.9))
    for lx in (-2.4, 2.4):
        add_box(f"cr_light_{lx}", (1.9, 0.55, 0.06), light_p, col, loc=(lx, 0.8, 4.78))

    for wy in (2.2, -0.35):
        add_box(f"cr_wf_{wy}", (0.14, 1.65, 2.15), win_frame, col, loc=(-5.64, wy, 2.45))
        add_box(f"cr_ws_{wy}", (0.06, 1.38, 1.88), sky, col, loc=(-5.56, wy, 2.45))
        add_box(f"cr_wv_{wy}", (0.09, 0.07, 1.92), win_frame, col, loc=(-5.54, wy, 2.45))
        add_box(f"cr_wh_{wy}", (0.09, 1.44, 0.07), win_frame, col, loc=(-5.54, wy, 2.45))
        add_box(f"cr_wsill_{wy}", (0.26, 1.80, 0.09), win_frame, col, loc=(-5.52, wy, 1.36))

    wb_frame = make_mat("WBFrame", hex_lin(0x7C8A96), roughness=0.4, metallic=0.4)
    wb_face = make_mat("WBFace", hex_lin(0xF9FAF6), roughness=0.35)
    txt_dark = make_mat("WBTxtDark", hex_lin(0x2B4257), roughness=0.5)
    txt_teal = make_mat("WBTxtTeal", hex_lin(0x3F7D6E), roughness=0.5)
    note_y = make_mat("NoteY", hex_lin(0xF0BE4D), roughness=0.75)
    note_g = make_mat("NoteG", hex_lin(0x95D3BD), roughness=0.75)
    note_p = make_mat("NoteP", hex_lin(0xF7B2BA), roughness=0.75)

    add_box("cr_wb_frame", (4.9, 0.12, 2.08), wb_frame, col, loc=(0, 4.16, 2.25))
    add_box("cr_wb_face", (4.62, 0.06, 1.84), wb_face, col, loc=(0, 4.10, 2.25))
    add_box("cr_wb_tray", (3.8, 0.18, 0.08), wb_frame, col, loc=(0, 4.06, 1.24))
    add_text_3d("cr_wb_t1", "Welcome, Room 7!", 0.42, txt_dark, col, loc=(0, 4.05, 2.55), extrude=0.015)
    add_text_3d("cr_wb_t2", "Be someone's good day.", 0.25, txt_teal, col, loc=(0, 4.05, 2.02), extrude=0.012)
    add_box("cr_wb_st1", (0.48, 0.02, 0.36), note_y, col, loc=(-1.62, 4.05, 1.62))
    add_box("cr_wb_st2", (0.50, 0.02, 0.34), note_g, col, loc=(1.58, 4.05, 1.62))

    clk_ring = make_mat("ClkRing", hex_lin(0x3C4654), roughness=0.4)
    clk_face = make_mat("ClkFace", hex_lin(0xFFFDF8), roughness=0.4)
    add_cyl("cr_clk_b", 0.40, 0.40, 0.08, 24, clk_ring, col, loc=(-3.45, 4.18, 3.25), rot=(math.pi / 2, 0, 0))
    add_cyl("cr_clk_f", 0.34, 0.34, 0.04, 24, clk_face, col, loc=(-3.45, 4.14, 3.25), rot=(math.pi / 2, 0, 0))
    add_box("cr_clk_h1", (0.03, 0.02, 0.18), clk_ring, col, loc=(-3.45, 4.10, 3.33))
    add_box("cr_clk_h2", (0.20, 0.02, 0.026), clk_ring, col, loc=(-3.36, 4.10, 3.24), rot=(0, 0.2, 0))

    cork_f = make_mat("CorkFrame", hex_lin(0x7A5436), roughness=0.65)
    cork_b = make_mat("CorkBody", hex_lin(0xC28F5C), roughness=0.9)
    add_box("cr_cork_f", (2.05, 0.10, 1.55), cork_f, col, loc=(3.85, 4.16, 2.25))
    add_box("cr_cork_b", (1.86, 0.06, 1.36), cork_b, col, loc=(3.85, 4.12, 2.25))
    add_box("cr_cork_n1", (0.55, 0.02, 0.62), note_y, col, loc=(3.45, 4.07, 2.42))
    add_box("cr_cork_n2", (0.62, 0.02, 0.50), note_g, col, loc=(4.22, 4.07, 2.30))
    add_box("cr_cork_n3", (0.68, 0.02, 0.44), note_p, col, loc=(3.86, 4.07, 1.88))

    build_desk_unit(col, "cr_bk_l", -2.6, 2.5, 0xD8B24C, with_notebook=False)
    build_desk_unit(col, "cr_bk_r", 2.6, 2.5, 0x6EA998, with_notebook=False)
    build_desk_unit(col, "cr_fr_l", -1.65, 0.0, 0x5C82D6, with_notebook=True)
    build_desk_unit(col, "cr_fr_r", 1.65, 0.0, 0xD67648, with_notebook=True)

    key = bpy.data.lights.new("cr_sun", type="SUN")
    key.energy = 3.2
    key.color = (1.0, 0.95, 0.86)
    ko = bpy.data.objects.new("cr_sun", key)
    ko.rotation_euler = (0.78, 0.25, -0.58)
    col.objects.link(ko)

    fill = bpy.data.lights.new("cr_fill", type="AREA")
    fill.energy = 140.0
    fill.size = 4.0
    fill.color = (0.78, 0.88, 1.0)
    fo = bpy.data.objects.new("cr_fill", fill)
    fo.location = (4.5, -3.5, 3.8)
    fo.rotation_euler = (0.95, 0.0, 0.72)
    col.objects.link(fo)


def build_hallway(col):
    tile_a = make_mat("TileA", hex_lin(0xBCC6D0), roughness=0.45)
    tile_b = make_mat("TileB", hex_lin(0xA6B2BE), roughness=0.45)
    upper = make_mat("HWallUp", hex_lin(0xE3E8ED), roughness=0.8)
    lower = make_mat("HWallLo", hex_lin(0x7B95B0), roughness=0.75)
    trim = make_mat("HTrim", hex_lin(0x4B5C6E), roughness=0.6)
    ceil = make_mat("HCeil", hex_lin(0xDFE4EA), roughness=0.9)
    glow = make_mat("HGlow", hex_lin(0xFEFCE8), roughness=0.2)

    for ix in range(-6, 6):
        for iy in range(-5, 4):
            mat = tile_a if (ix + iy) % 2 == 0 else tile_b
            add_box(f"hw_t_{ix}_{iy}", (1.35, 1.35, 0.08), mat, col, loc=(ix * 1.35 + 0.67, iy * 1.35 + 0.67, -0.04))

    add_box("hw_back_up", (16.0, 0.25, 5.0), upper, col, loc=(0, 3.95, 2.5))
    add_box("hw_back_lo", (16.0, 0.06, 1.35), lower, col, loc=(0, 3.82, 0.675))
    add_box("hw_trim", (16.0, 0.09, 0.10), trim, col, loc=(0, 3.81, 1.36))
    add_box("hw_wall_l", (0.25, 12.0, 5.0), upper, col, loc=(-6.2, -0.4, 2.5))
    add_box("hw_wall_r", (0.25, 12.0, 5.0), upper, col, loc=(6.2, -0.4, 2.5))
    add_box("hw_ceil", (16.0, 12.0, 0.2), ceil, col, loc=(0, -0.4, 4.75))
    for lx in (-2.8, 0.0, 2.8):
        add_box(f"hw_lg_{lx}", (1.5, 0.55, 0.08), glow, col, loc=(lx, 1.2, 4.62))

    dframe = make_mat("DoorFrame", hex_lin(0x524030), roughness=0.6)
    dwood = make_mat("DoorWood", hex_lin(0xB68A5E), roughness=0.55)
    glass = make_mat("DoorGlass", hex_lin(0xAED4E8), roughness=0.15)
    metal = make_mat("HMetal", hex_lin(0xC8CED6), roughness=0.25, metallic=0.8)
    sign_bg = make_mat("SignBG", hex_lin(0x2B425C), roughness=0.45)
    sign_gold = make_mat("SignGold", hex_lin(0xF2C864), roughness=0.35)
    white = make_mat("SignWhite", hex_lin(0xFFFFFF), roughness=0.4)

    add_box("hw_df", (2.45, 0.14, 2.95), dframe, col, loc=(0, 3.79, 1.475))
    for side in (-1, 1):
        dx = side * 0.55
        add_box(f"hw_dw_{side}", (1.06, 0.10, 2.80), dwood, col, loc=(dx, 3.74, 1.42))
        add_box(f"hw_dg_{side}", (0.62, 0.04, 0.96), glass, col, loc=(dx, 3.68, 1.98))
        add_box(f"hw_dh_{side}", (0.76, 0.08, 0.07), metal, col, loc=(dx, 3.66, 1.12))

    add_box("hw_sign_frame", (1.62, 0.07, 0.50), sign_gold, col, loc=(0, 3.74, 3.32))
    add_box("hw_sign_bg", (1.48, 0.06, 0.38), sign_bg, col, loc=(0, 3.71, 3.32))
    add_text_3d("hw_sign_txt", "ROOM 7", 0.25, white, col, loc=(0, 3.66, 3.32), extrude=0.015)

    lk_body = make_mat("LkBody", hex_lin(0x4B77A8), roughness=0.45, metallic=0.3)
    lk_door = make_mat("LkDoor", hex_lin(0x5D8BBF), roughness=0.42, metallic=0.3)
    lk_vent = make_mat("LkVent", hex_lin(0x2A4362), roughness=0.6)
    for lx in (-5.0, -4.15, -3.3, -2.45, 2.45, 3.3, 4.15, 5.0):
        add_box(f"hw_lkb_{lx}", (0.82, 0.56, 2.65), lk_body, col, loc=(lx, 3.52, 1.325))
        add_box(f"hw_lkd_{lx}", (0.74, 0.04, 2.50), lk_door, col, loc=(lx, 3.22, 1.325))
        for vz in (2.25, 2.13, 2.01):
            add_box(f"hw_lkv_{lx}_{vz}", (0.46, 0.03, 0.05), lk_vent, col, loc=(lx, 3.19, vz))
        add_box(f"hw_lkh_{lx}", (0.06, 0.06, 0.14), metal, col, loc=(lx + 0.25, 3.18, 1.32))

    key = bpy.data.lights.new("hw_key", type="SUN")
    key.energy = 2.8
    ko = bpy.data.objects.new("hw_key", key)
    ko.rotation_euler = (0.72, -0.25, 0.35)
    col.objects.link(ko)


def build_character(char_id: str, style: dict, col):
    skin = make_mat(f"{char_id}_skin", rgb_lin(style["skin"]), roughness=0.62)
    shirt = make_mat(f"{char_id}_shirt", rgb_lin(style["shirt"]), roughness=0.72)
    hair = make_mat(f"{char_id}_hair", rgb_lin(style["hair"]), roughness=0.45)
    pants = make_mat(f"{char_id}_pants", rgb_lin(style.get("pants", [54, 62, 82])), roughness=0.75)
    shoes = make_mat(f"{char_id}_shoes", rgb_lin(style.get("shoes", [232, 236, 244])), roughness=0.45)
    accent = make_mat(f"{char_id}_acc", rgb_lin(style.get("accent", style["tag_color"])), roughness=0.4)
    cord = make_mat(f"{char_id}_cord", hex_lin(0xF4F5F8), roughness=0.75)
    sclera = make_mat("EyeSclera", hex_lin(0xFFFFFF), roughness=0.2)
    pupil = make_mat("EyePupil", hex_lin(0x1E2028), roughness=0.1)
    mouth_dark = make_mat("MouthDark", hex_lin(0x382026), roughness=0.65)
    mouth_in = make_mat("MouthIn", hex_lin(0x993440), roughness=0.7)
    teeth_m = make_mat("Teeth", hex_lin(0xFDFCF8), roughness=0.25)

    root = add_empty(f"{char_id}_root", col, loc=(0, 0, 0))
    hip = add_empty(f"{char_id}_hip", col, loc=(0, 0, 0.68), parent=root)

    def make_leg(side_name, sx):
        lp = add_empty(f"{char_id}_leg_{side_name}", col, loc=(sx, 0, 0), parent=hip)
        add_capsule(f"{char_id}_thigh_{side_name}", 0.105, 0.17, pants, col, loc=(0, 0, -0.17), parent=lp)
        kp = add_empty(f"{char_id}_knee_{side_name}", col, loc=(0, 0, -0.34), parent=lp)
        add_capsule(f"{char_id}_shin_{side_name}", 0.095, 0.16, pants, col, loc=(0, 0, -0.14), parent=kp)
        add_box(f"{char_id}_shoe_{side_name}", (0.19, 0.30, 0.11), shoes, col, loc=(0, -0.055, -0.285), parent=kp)
        return lp, kp

    l_leg, l_knee = make_leg("L", -0.135)
    r_leg, r_knee = make_leg("R", 0.135)

    body = add_empty(f"{char_id}_body", col, loc=(0, 0, 0), parent=hip)
    add_capsule(f"{char_id}_torso", 0.255, 0.34, shirt, col, loc=(0, 0, 0.31), scale=(1.06, 0.84, 1.0), parent=body)
    add_box(f"{char_id}_pocket", (0.30, 0.08, 0.16), shirt, col, loc=(0, -0.19, 0.18), parent=body)
    add_torus(f"{char_id}_collar", 0.15, 0.044, 18, 8, shirt, col, loc=(0, -0.01, 0.62), parent=body)
    for sx in (-0.055, 0.055):
        add_box(f"{char_id}_cord_{sx}", (0.022, 0.022, 0.16), cord, col, loc=(sx, -0.215, 0.50), parent=body)

    def make_arm(side_name, sx):
        ap = add_empty(f"{char_id}_arm_{side_name}", col, loc=(sx, 0, 0.55), parent=body)
        add_capsule(f"{char_id}_slv_{side_name}", 0.082, 0.28, shirt, col, loc=(0, 0, -0.21), parent=ap)
        add_sphere(f"{char_id}_hand_{side_name}", 0.082, skin, col, loc=(0, 0, -0.42), u=12, v=10, parent=ap)
        return ap

    l_arm = make_arm("L", -0.335)
    r_arm = make_arm("R", 0.335)

    add_cyl(f"{char_id}_neck", 0.095, 0.085, 0.16, 12, skin, col, loc=(0, 0, 0.66), parent=body)
    head_p = add_empty(f"{char_id}_head_p", col, loc=(0, 0, 0.99), parent=body)

    add_sphere(f"{char_id}_head", 0.315, skin, col, loc=(0, 0, 0), scale=(1.0, 0.96, 1.04), u=22, v=16, parent=head_p)
    for sx in (-0.305, 0.305):
        add_sphere(f"{char_id}_ear_{sx}", 0.068, skin, col, loc=(sx, 0.01, -0.02), u=10, v=8, parent=head_p)
    add_sphere(f"{char_id}_nose", 0.042, skin, col, loc=(0, -0.302, -0.02), u=10, v=8, parent=head_p)

    add_sphere(f"{char_id}_haircap", 0.325, hair, col, loc=(0, 0.04, 0.065), scale=(1.02, 0.95, 0.92), u=20, v=14, parent=head_p)
    if char_id == "MIA":
        add_capsule(f"{char_id}_hback", 0.24, 0.28, hair, col, loc=(0, 0.14, -0.11), scale=(1.34, 0.72, 1.0), parent=head_p)
        for sx in (-0.24, 0.24):
            add_capsule(f"{char_id}_hlock_{sx}", 0.10, 0.26, hair, col, loc=(sx, -0.02, -0.10), parent=head_p)
        add_sphere(f"{char_id}_bangs", 0.19, hair, col, loc=(-0.04, -0.20, 0.22), scale=(1.45, 0.55, 0.45), rot=(0, -0.18, 0), u=14, v=10, parent=head_p)
        add_box(f"{char_id}_clip", (0.11, 0.04, 0.045), accent, col, loc=(0.19, -0.24, 0.19), rot=(0, -0.25, 0), parent=head_p)
    else:
        for idx, (tx, ty, tz, ry) in enumerate(((-0.08, -0.13, 0.30, 0.30), (0.06, -0.11, 0.32, -0.20), (0.16, -0.14, 0.27, -0.48))):
            add_cyl(f"{char_id}_tuft_{idx}", 0.095, 0.01, 0.20, 10, hair, col, loc=(tx, ty, tz), rot=(-0.45, ry, 0), parent=head_p)

    def make_eye(name_s, ex):
        eg = add_empty(f"{char_id}_eye_{name_s}", col, loc=(ex, -0.278, 0.025), parent=head_p)
        add_sphere(f"{char_id}_sc_{name_s}", 0.062, sclera, col, scale=(1.0, 0.45, 1.08), u=12, v=10, parent=eg)
        add_sphere(f"{char_id}_pu_{name_s}", 0.044, pupil, col, loc=(0, -0.015, -0.002), scale=(1.0, 0.45, 1.12), u=12, v=10, parent=eg)
        add_sphere(f"{char_id}_sh_{name_s}", 0.016, sclera, col, loc=(-0.015, -0.032, 0.018), u=8, v=6, parent=eg)
        return eg

    eye_l = make_eye("L", -0.112)
    eye_r = make_eye("R", 0.112)

    brow_l = add_box(f"{char_id}_brow_L", (0.115, 0.032, 0.030), hair, col, loc=(-0.112, -0.285, 0.135), parent=head_p)
    brow_r = add_box(f"{char_id}_brow_R", (0.115, 0.032, 0.030), hair, col, loc=(0.112, -0.285, 0.135), parent=head_p)

    mouth_p = add_empty(f"{char_id}_mouth_p", col, loc=(0, -0.282, -0.132), parent=head_p)
    m_smile = add_mouth_arc(f"{char_id}_m_smile", 0.062, 0.013, -1.0, mouth_dark, col, loc=(0, -0.006, 0.018), parent=mouth_p)
    m_frown = add_mouth_arc(f"{char_id}_m_frown", 0.056, 0.013, +1.0, mouth_dark, col, loc=(0, -0.006, -0.032), parent=mouth_p)
    m_flat = add_box(f"{char_id}_m_flat", (0.105, 0.020, 0.022), mouth_dark, col, loc=(0, -0.008, -0.004), parent=mouth_p)

    m_open = add_empty(f"{char_id}_m_open", col, loc=(0, -0.008, -0.008), parent=mouth_p)
    m_cav = add_sphere(f"{char_id}_m_cav", 0.062, mouth_in, col, scale=(1.18, 0.42, 0.92), u=12, v=10, parent=m_open)
    m_teeth = add_box(f"{char_id}_m_teeth", (0.092, 0.022, 0.024), teeth_m, col, loc=(0, -0.022, 0.026), parent=m_open)

    return {
        "col": col,
        "root": root,
        "body": body,
        "head": head_p,
        "l_arm": l_arm,
        "r_arm": r_arm,
        "l_leg": l_leg,
        "l_knee": l_knee,
        "r_leg": r_leg,
        "r_knee": r_knee,
        "eye_l": eye_l,
        "eye_r": eye_r,
        "brow_l": brow_l,
        "brow_r": brow_r,
        "m_smile": m_smile,
        "m_frown": m_frown,
        "m_flat": m_flat,
        "m_open_objs": [m_cav, m_teeth],
        "m_open": m_open,
    }


def set_vis(objs, visible: bool):
    for o in objs:
        o.hide_render = not visible
        o.hide_viewport = not visible


def set_col_vis(col, visible: bool):
    set_vis(col.objects, visible)


SLOT_COORDS = {
    "left_seat":    (-1.65, 0.00, +0.22),
    "right_seat":   ( 1.65, 0.00, -0.22),
    "left_stand":   (-1.55, -0.05, +0.24),
    "center_stand": ( 0.00, -0.15,  0.00),
    "right_stand":  ( 1.55, -0.05, -0.24),
}


def compute_camera(room_name, shot_idx, speaker_id, cast, progress):
    ease = 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, progress)))
    sp_member = next((m for m in cast if m.get("id", "").upper() == speaker_id), None)
    sp_slot = SLOT_COORDS.get(sp_member.get("slot"), SLOT_COORDS["center_stand"]) if sp_member else None

    if speaker_id == "NARRATOR" or sp_slot is None:
        direction = 1.0 if shot_idx % 2 == 0 else -1.0
        sx = -0.55 * direction
        ex = 0.55 * direction
        y = -(5.15 - ease * 0.48) if room_name == "hallway" else -(5.35 - ease * 0.45)
        z = 1.85 if room_name == "hallway" else 1.92
        return (sx + (ex - sx) * ease, y, z), (0.0, 0.35, 1.32)

    mode = shot_idx % 3
    if mode == 0 and len(cast) >= 2:
        x0 = sp_slot[0]
        cam_x = -x0 * 0.35 + (x0 * 0.18 * ease)
        return (cam_x, -(4.35 - ease * 0.32), 1.72), (x0 * 0.26, 0.0, 1.38)
    if mode == 1 or len(cast) == 1:
        head_z = 1.48 if sp_member.get("pose") == "sit" else 1.60
        cam_off = -0.42 if sp_slot[0] >= 0 else 0.42
        return (sp_slot[0] + cam_off, -(3.05 - ease * 0.30), head_z + 0.16), (sp_slot[0], sp_slot[1], head_z - 0.05)

    sign = 1.0 if sp_slot[0] >= 0 else -1.0
    return (sign * 1.15 - sign * 0.28 * ease, -4.55, 1.78), (sign * 0.12, 0.15, 1.38)


def apply_character(rig, member, is_speaker, t, mouth_level, blink_phase):
    slot = SLOT_COORDS.get(member.get("slot"), SLOT_COORDS["center_stand"])
    is_sit = member.get("pose") == "sit"
    eyes = member.get("eyes", "open")

    hop = math.sin((t / 0.20) * math.pi) * 0.07 if (is_speaker and t < 0.20) else 0.0
    breathe = math.sin(t * 2.1 + blink_phase) * 0.016

    rig["root"].location = (slot[0], slot[1], (-0.14 if is_sit else 0.0) + hop)
    rig["root"].rotation_euler = (0.0, 0.0, slot[2])

    if is_sit:
        rig["l_leg"].rotation_euler = (-math.pi / 2, 0.0, 0.0)
        rig["r_leg"].rotation_euler = (-math.pi / 2, 0.0, 0.0)
        rig["l_knee"].rotation_euler = (math.pi / 2, 0.0, 0.0)
        rig["r_knee"].rotation_euler = (math.pi / 2, 0.0, 0.0)
    else:
        rig["l_leg"].rotation_euler = (0.0, 0.0, 0.0)
        rig["r_leg"].rotation_euler = (0.0, 0.0, 0.0)
        rig["l_knee"].rotation_euler = (0.0, 0.0, 0.0)
        rig["r_knee"].rotation_euler = (0.0, 0.0, 0.0)

    rig["body"].location = (0.0, 0.0, breathe)
    rig["body"].rotation_euler = (0.03 + mouth_level * 0.04 if is_speaker else 0.0, 0.0, 0.0)
    rig["head"].rotation_euler = (
        math.sin(t * 4.5) * 0.045 * mouth_level if is_speaker else math.sin(t * 1.4 + blink_phase) * 0.02,
        0.0,
        math.sin(t * 1.7) * 0.07 if is_speaker else math.sin(t * 0.8 + blink_phase) * 0.04,
    )

    swing = (0.14 + mouth_level * 0.22) * math.sin(t * 5.2) if is_speaker else 0.0
    rig["l_arm"].rotation_euler = (-0.42 + swing * 0.5 if is_sit else swing, -0.14 - (0.06 if is_speaker else 0.0), 0.0)
    rig["r_arm"].rotation_euler = (-0.42 - swing * 0.5 if is_sit else -0.06 - swing, 0.14 + (0.06 if is_speaker else 0.0), 0.0)

    is_blink = ((t + blink_phase) % 3.8) < 0.125
    ez = 0.10 if is_blink else (0.62 if eyes == "happy" else 1.0)
    rig["eye_l"].scale = (1.0, 1.0, ez)
    rig["eye_r"].scale = (1.0, 1.0, ez)

    if eyes == "worried":
        rig["brow_l"].rotation_euler = (0.0, -0.28, 0.0)
        rig["brow_r"].rotation_euler = (0.0, 0.28, 0.0)
        rig["brow_l"].location.z = 0.142
        rig["brow_r"].location.z = 0.142
    elif eyes == "happy":
        rig["brow_l"].rotation_euler = (0.0, 0.08, 0.0)
        rig["brow_r"].rotation_euler = (0.0, -0.08, 0.0)
        rig["brow_l"].location.z = 0.156
        rig["brow_r"].location.z = 0.156
    else:
        rig["brow_l"].rotation_euler = (0.0, 0.0, 0.0)
        rig["brow_r"].rotation_euler = (0.0, 0.0, 0.0)
        rig["brow_l"].location.z = 0.135
        rig["brow_r"].location.z = 0.135

    speaking_open = is_speaker and mouth_level > 0.08
    set_vis([rig["m_smile"]], (not speaking_open) and eyes == "happy")
    set_vis([rig["m_frown"]], (not speaking_open) and eyes == "worried")
    set_vis([rig["m_flat"]], (not speaking_open) and eyes not in ("happy", "worried"))
    set_vis(rig["m_open_objs"], speaking_open)
    if speaking_open:
        rig["m_open"].scale = (0.95 + mouth_level * 0.22, 1.0, 0.35 + mouth_level * 0.95)


def configure_render_engine(scene, engine_req: str):
    available = {e.identifier for e in scene.render.bl_rna.properties["engine"].enum_items}
    req = (engine_req or "workbench").lower()
    if "cycle" in req:
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = 16
        scene.cycles.use_denoising = False
    elif "eevee" in req:
        scene.render.engine = "BLENDER_EEVEE" if "BLENDER_EEVEE" in available else "BLENDER_EEVEE_NEXT"
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = 16
    else:
        scene.render.engine = "BLENDER_WORKBENCH"
        scene.view_settings.view_transform = "Standard"
        if hasattr(scene.view_settings, "look"):
            scene.view_settings.look = "None"
        sh = scene.display.shading
        sh.light = "STUDIO"
        sh.color_type = "MATERIAL"
        sh.show_shadows = True
        if hasattr(sh, "shadow_intensity"):
            sh.shadow_intensity = 0.40
        sh.show_object_outline = True
        if hasattr(sh, "object_outline_color"):
            sh.object_outline_color = (0.14, 0.14, 0.18)
        if hasattr(sh, "show_cavity"):
            sh.show_cavity = True
        if hasattr(sh, "background_type"):
            sh.background_type = "WORLD"
        if hasattr(scene.display, "light_direction"):
            scene.display.light_direction = (0.45, -0.45, 0.78)


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    job_path = Path(argv[0])
    job = json.loads(job_path.read_text(encoding="utf-8"))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    rw, rh = int(job["width"]), int(job["height"])
    fps = int(job["fps"])

    scene.render.resolution_x = rw
    scene.render.resolution_y = rh
    scene.render.resolution_percentage = 100
    scene.render.fps = fps
    if hasattr(scene.render.image_settings, "media_type"):
        scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.quality = 92
    scene.render.use_file_extension = True

    world = bpy.data.worlds.new("World")
    scene.world = world
    try:
        world.use_nodes = False
    except Exception:
        pass
    world.color = hex_lin(0x3B4450)

    configure_render_engine(scene, job.get("engine", "workbench"))

    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 36.0
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.1
    cam_data.clip_end = 60.0
    cam_obj = bpy.data.objects.new("Cam", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    print(f"BLENDER_READY version={bpy.app.version_string} engine={scene.render.engine} res={rw}x{rh}@{fps}", flush=True)

    rooms = {
        "classroom_wide": new_collection("room_classroom"),
        "hallway": new_collection("room_hallway"),
    }
    build_classroom(rooms["classroom_wide"])
    build_hallway(rooms["hallway"])

    rigs = {}
    for cid, style in job["cast_styles"].items():
        if cid == "NARRATOR":
            continue
        rigs[cid] = build_character(cid, style, new_collection(f"char_{cid}"))

    for s_info in job["shots"]:
        idx = int(s_info["idx"])
        room_name = s_info["room"] if s_info["room"] in rooms else "classroom_wide"
        speaker = s_info["speaker"].upper()
        cast = s_info["cast"]
        mouth_levels = s_info["mouth_levels"]
        frames_dir = Path(s_info["frames_dir"])
        frames_dir.mkdir(parents=True, exist_ok=True)
        total_frames = len(mouth_levels)

        for rname, rcol in rooms.items():
            set_col_vis(rcol, rname == room_name)
        world.color = hex_lin(0x26303D if room_name == "hallway" else 0x3B4450)

        for rig in rigs.values():
            set_col_vis(rig["col"], False)

        active_cast = []
        for c_idx, member in enumerate(cast):
            cid = member.get("id", "").upper()
            if cid in rigs:
                set_col_vis(rigs[cid]["col"], True)
                active_cast.append((cid, rigs[cid], member, 1.3 + c_idx * 1.15))

        for f_idx in range(total_frames):
            t = f_idx / float(fps)
            prog = f_idx / float(max(1, total_frames - 1))
            ml = float(mouth_levels[f_idx])

            for cid, rig, member, bphase in active_cast:
                apply_character(rig, member, cid == speaker, t, ml, bphase)

            c_pos, c_tgt = compute_camera(room_name, idx, speaker, cast, prog)
            cam_obj.location = Vector(c_pos)
            direction = Vector(c_tgt) - cam_obj.location
            cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

            scene.render.filepath = str(frames_dir / f"f_{f_idx:05d}")
            bpy.ops.render.render(write_still=True)

        print(f"SHOT_DONE {idx} {total_frames}", flush=True)


if __name__ == "__main__":
    main()
'''


# ---------- UTILITIES ----------
def log(msg: str):
    """Print immediately so GitHub Actions shows live progress."""
    print(msg, flush=True)


def check_deps(need_blender: bool):
    if not shutil.which("ffmpeg"):
        sys.exit("ERROR: ffmpeg not found on PATH. Install FFmpeg and restart.")
    if need_blender and not shutil.which("blender"):
        sys.exit("ERROR: blender not found on PATH. Install Blender (e.g. apt install blender).")


def load_font(size: int):
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def normalize_shot(shot: dict) -> dict:
    """Accept varied story JSON schemas cleanly without crashing."""
    raw_room = str(shot.get("room") or "classroom_wide").strip().lower()
    room = "hallway" if any(k in raw_room for k in ("hall", "corridor", "locker")) else "classroom_wide"
    speaker = str(shot.get("speaker") or "NARRATOR").strip().upper()
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(shot.get("text") or "")).strip()

    if "cast" in shot and isinstance(shot["cast"], list):
        raw_cast = shot["cast"]
    elif speaker in ("MIA", "LEO"):
        raw_cast = [{"id": speaker}]
    else:
        raw_cast = []

    cast = []
    for member in raw_cast:
        if not isinstance(member, dict):
            continue
        cid = str(member.get("id") or "").strip().upper()
        if cid not in ("MIA", "LEO"):
            continue
        default_pose = "stand" if room == "hallway" else "sit"
        pose = str(member.get("pose") or default_pose).strip().lower()
        if pose not in ("sit", "stand"):
            pose = default_pose

        default_slot = (
            ("left_seat" if cid == "MIA" else "right_seat")
            if pose == "sit"
            else ("left_stand" if cid == "MIA" else "right_stand")
        )
        slot = str(member.get("slot") or default_slot).strip().lower()
        if slot not in ("left_seat", "right_seat", "left_stand", "center_stand", "right_stand"):
            slot = default_slot

        raw_eyes = str(member.get("eyes") or "open").strip().lower()
        if raw_eyes in ("happy", "smile", "excited", "cheerful", "laugh", "proud"):
            eyes = "happy"
        elif raw_eyes in ("worried", "sad", "nervous", "scared", "anxious", "surprised", "upset", "shocked"):
            eyes = "worried"
        else:
            eyes = "open"

        cast.append({"id": cid, "slot": slot, "pose": pose, "eyes": eyes})

    return {"room": room, "speaker": speaker, "text": text, "cast": cast}


# ---------- STORY GENERATION ----------
def build_demo_story(quick_test: bool) -> dict:
    full_shots = [
        {"room": "classroom_wide", "speaker": "NARRATOR", "text": "Room Seven was always quiet before the first bell, except for the squeak of desk chair four.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "worried"}]},
        {"room": "classroom_wide", "speaker": "MIA", "text": "Okay, breathe. First day in a new school. Just sit near the window and don't trip on your own backpack.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "worried"}]},
        {"room": "hallway", "speaker": "LEO", "text": "Wait, I definitely grabbed the wrong locker schedule. Room Seven... left door, right door?", "cast": [{"id": "LEO", "slot": "center_stand", "pose": "stand", "eyes": "worried"}]},
        {"room": "classroom_wide", "speaker": "LEO", "text": "Hey! Is anyone sitting here, or is this seat officially reserved for someone invisible?", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "open"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "MIA", "text": "Unless my backpack counts as a transfer student, it's all yours.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "happy"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "LEO", "text": "Cool! Also, did you notice the folded blue note taped under your desk tray?", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "open"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "open"}]},
        {"room": "hallway", "speaker": "MIA", "text": "Check locker twelve right after the bell. Whoever wrote this drew a tiny map of the courtyard.", "cast": [{"id": "MIA", "slot": "left_stand", "pose": "stand", "eyes": "worried"}, {"id": "LEO", "slot": "right_stand", "pose": "stand", "eyes": "open"}]},
        {"room": "hallway", "speaker": "LEO", "text": "First day here and we already unlocked a side quest. Best Monday ever.", "cast": [{"id": "MIA", "slot": "left_stand", "pose": "stand", "eyes": "happy"}, {"id": "LEO", "slot": "right_stand", "pose": "stand", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "NARRATOR", "text": "And that was how a very awkward Monday turned into the weirdest treasure hunt the school had ever seen.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "happy"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
    ]
    if quick_test:
        return {"title": "Save Me a Seat 3D (Smoke Test)", "shots": full_shots[:4]}
    return {"title": "Save Me a Seat 3D (Demo)", "shots": full_shots}


def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    """Generates a 4-act 10-12 minute episode (~1,500-1,850 spoken words) via Gemini API."""
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: str = Field(description="MIA or LEO")
        slot: str = Field(description="left_seat, right_seat, left_stand, center_stand, or right_stand")
        pose: str = Field(description="sit or stand")
        eyes: str = Field(description="open, worried, or happy")

    class Shot(BaseModel):
        room: str = Field(description="classroom_wide or hallway")
        speaker: str = Field(description="MIA, LEO, or NARRATOR")
        text: str = Field(description="Natural spoken line, 1-2 sentences (14-28 words).")
        cast: list[CastMember]

    class ActScript(BaseModel):
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY environment variable first (or use --mode file / demo).")

    client = genai.Client(api_key=api_key)
    model_id = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    target_words = int(((target_min + target_max) / 2) * 150)
    words_per_act = max(250, target_words // 4)

    acts = [
        ("Act 1: Hook & Setup", "Introduce the problem fast in the first 30 seconds and raise a clear mystery or goal."),
        ("Act 2: Rising Complications", "Mia and Leo try solving it, run into a funny setback, and uncover a surprising clue."),
        ("Act 3: Midpoint Twist", "Everything they assumed flips upside down and the stakes rise."),
        ("Act 4: Climax & Warm Ending", "Resolve the mystery cleanly with a satisfying payoff and a quick closing beat."),
    ]
    all_shots = []
    recap = ""
    for act_name, act_goal in acts:
        log(f"Writing {act_name} (~{words_per_act} words) with {model_id}...")
        prompt = (
            f"Write {act_name} of a fun, wholesome, original school-story YouTube episode titled around: '{topic}'.\n"
            f"Goal for this act: {act_goal}\n"
            f"Target spoken length for THIS ACT: roughly {words_per_act} words across 22-30 shots.\n"
            f"Previous act recap: {recap or 'None (this is the opening).'}\n"
            "Rules: Use only characters MIA and LEO (plus NARRATOR). Keep dialogue punchy and varied. "
            "Use 'classroom_wide' with seated slots (left_seat/right_seat, pose='sit') OR 'hallway' with "
            "standing slots (left_stand/center_stand/right_stand, pose='stand'). Never repeat the same room for more than 6 shots straight."
        )
        interaction = client.interactions.create(
            model=model_id,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": ActScript.model_json_schema(),
            },
        )
        act = ActScript.model_validate_json(interaction.output_text)
        act_dicts = [s.model_dump() for s in act.shots]
        all_shots.extend(act_dicts)
        recap = " ".join(s["text"] for s in act_dicts[-4:])

    story = {"title": topic, "shots": all_shots}
    out_json = BUILD_DIR / "story.json"
    out_json.write_text(json.dumps(story, indent=2), encoding="utf-8")
    log(f"Saved {len(all_shots)} shots to {out_json}.")
    return story


# ---------- TTS + AUDIO ANALYSIS ----------
_KOKORO_PIPELINE = None


def _get_kokoro_pipeline():
    global _KOKORO_PIPELINE
    if _KOKORO_PIPELINE is not None:
        return _KOKORO_PIPELINE

    import torch

    # Fallback shim if a torch build omits torch.jit.script (required by curated_transformers on import).
    if not hasattr(torch.jit, "script"):
        log(f"  [TTS] torch {torch.__version__} lacks torch.jit.script; applying no-op shim.")
        def _jit_script_noop(obj=None, *args, **kwargs):
            return (lambda fn: fn) if obj is None else obj
        torch.jit.script = _jit_script_noop

    from kokoro import KPipeline

    _KOKORO_PIPELINE = KPipeline(lang_code="a")
    return _KOKORO_PIPELINE


def _kokoro_save_wav(text: str, voice: str, out_wav: Path, pad_sec: float = GAP_SEC) -> float:
    import soundfile as sf

    pipeline = _get_kokoro_pipeline()
    chunks = []
    for _, _, audio in pipeline(text, voice=voice, speed=1.0):
        if audio is None:
            continue
        if hasattr(audio, "detach"):
            audio = audio.detach().cpu().numpy()
        elif hasattr(audio, "cpu"):
            audio = audio.cpu().numpy()
        chunks.append(np.asarray(audio, dtype=np.float32).reshape(-1))
    if not chunks:
        raise RuntimeError(f"Kokoro returned no audio for voice={voice!r}: {text}")

    raw_wav = out_wav.with_suffix(".raw.wav")
    sf.write(str(raw_wav), np.concatenate(chunks), 24000, format="WAV")
    return _normalize_audio_to_wav(raw_wav, out_wav, pad_sec=pad_sec)


def _write_silence_wav(wav_path: Path, seconds: float = 1.0) -> float:
    silence = np.zeros(max(1, int(round(SR * seconds))), dtype=np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(silence.tobytes())
    return len(silence) / float(SR)


def _normalize_audio_to_wav(raw_audio: Path, wav_path: Path, pad_sec: float = GAP_SEC) -> float:
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-i", str(raw_audio),
        "-af", f"apad=pad_dur={pad_sec}",
        "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le",
        str(wav_path),
    ]
    subprocess.run(cmd, check=True)
    raw_audio.unlink(missing_ok=True)
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def run_voice_test(narrator_voice: str = ""):
    vt_dir = OUT_DIR / "voice_tests"
    vt_dir.mkdir(parents=True, exist_ok=True)
    for old in vt_dir.iterdir():
        if old.is_file():
            old.unlink()

    candidates = [
        ("mia_af_heart", "af_heart", "Okay, breathe. First day in Room Seven. Just sit by the window and act normal."),
        ("leo_am_fenrir", "am_fenrir", "Hey! Is anyone sitting here, or is that chair reserved for someone invisible?"),
    ]
    narr_list = []
    if narrator_voice:
        narr_list.append(narrator_voice)
    for v in ("bm_george", "am_michael", "am_adam", "am_puck"):
        if v not in narr_list:
            narr_list.append(v)

    for v in narr_list:
        candidates.append((f"narrator_{v}", v, "Room Seven was quiet before the first bell, except for the note taped under desk four."))

    reel_wavs = []
    log(f"Generating {len(candidates)} Kokoro voice audition samples in {vt_dir}...")
    for label, voice, line in candidates:
        wav_p = vt_dir / f"{label}.wav"
        mp3_p = vt_dir / f"{label}.mp3"
        try:
            dur = _kokoro_save_wav(line, voice, wav_p, pad_sec=0.45)
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(wav_p), "-c:a", "libmp3lame", "-b:a", "128k", str(mp3_p)],
                check=True,
            )
            log(f"  OK {label} ({voice}): {dur:.1f}s -> {mp3_p.name}")
            reel_wavs.append(wav_p)
        except Exception as exc:
            wav_p.unlink(missing_ok=True)
            log(f"  [voice_test] Skipped {label} ({voice}): {exc}")

    if not reel_wavs:
        raise RuntimeError("No Kokoro voice audition samples could be generated.")

    list_file = vt_dir / "_reel.txt"
    list_file.write_text(
        "\n".join(f"file '{p.name}'" for p in reel_wavs),
        encoding="utf-8",
    )
    reel_mp3 = vt_dir / "audition_reel.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", list_file.name, "-c:a", "libmp3lame", "-b:a", "128k", reel_mp3.name],
        cwd=str(vt_dir),
        check=True,
    )
    list_file.unlink(missing_ok=True)
    for wp in reel_wavs:
        wp.unlink(missing_ok=True)
    log(f"DONE -> {len(reel_wavs)} samples + {reel_mp3.name} saved in {vt_dir}")


async def _edge_save_async(text: str, voice: str, out_path: Path):
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=voice)
    await asyncio.wait_for(comm.save(str(out_path)), timeout=EDGE_TIMEOUT_SEC)


def _try_gtts(text: str, raw_mp3: Path) -> bool:
    try:
        from gtts import gTTS
    except ImportError:
        return False
    try:
        gTTS(text=text, lang="en").save(str(raw_mp3))
        return raw_mp3.exists() and raw_mp3.stat().st_size > 200
    except Exception as exc:
        log(f"  [TTS] gTTS backup failed: {exc}")
        return False


def _try_espeak(text: str, raw_wav: Path) -> bool:
    for bin_name in ("espeak-ng", "espeak"):
        exe = shutil.which(bin_name)
        if exe:
            try:
                subprocess.run([exe, "-s", "160", "-w", str(raw_wav), text], check=True)
                return raw_wav.exists() and raw_wav.stat().st_size > 200
            except Exception as exc:
                log(f"  [TTS] {bin_name} backup failed: {exc}")
    return False


def synthesize_line(text: str, speaker: str, wav_path: Path, tts_engine: str, narrator_voice: str = "") -> float:
    style = CAST_STYLE.get(speaker.upper(), CAST_STYLE["NARRATOR"])
    raw_mp3 = wav_path.with_suffix(".mp3")
    raw_wav = wav_path.with_suffix(".raw.wav")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()

    if not text:
        return _write_silence_wav(wav_path, 1.5)
    if not re.search(r"[A-Za-z0-9]", text):
        return _write_silence_wav(wav_path, 0.7)

    if tts_engine == "kokoro":
        voice = narrator_voice if (narrator_voice and speaker.upper() == "NARRATOR") else style["kokoro_voice"]
        return _kokoro_save_wav(text, voice, wav_path, pad_sec=GAP_SEC)

    if tts_engine == "gtts":
        if _try_gtts(text, raw_mp3):
            return _normalize_audio_to_wav(raw_mp3, wav_path)
        raise RuntimeError("gTTS failed or is not installed (run: pip install gtts).")

    if tts_engine == "espeak":
        if _try_espeak(text, raw_wav):
            return _normalize_audio_to_wav(raw_wav, wav_path)
        raise RuntimeError("espeak-ng/espeak is not installed.")

    voices = style.get("edge_voices") or [style["edge_voice"]]
    plan = [voices[0], voices[0]] + voices[1:5]
    waits = [1.5, 3.0, 4.0, 6.0, 8.0, 0.0]
    last_err = None
    for idx, voice in enumerate(plan):
        raw_mp3.unlink(missing_ok=True)
        try:
            asyncio.run(_edge_save_async(text, voice, raw_mp3))
            if raw_mp3.exists() and raw_mp3.stat().st_size > 200:
                return _normalize_audio_to_wav(raw_mp3, wav_path)
            raise RuntimeError("Empty audio returned by edge-tts.")
        except Exception as exc:
            last_err = exc
            if idx < len(plan) - 1:
                delay = waits[idx] + random.uniform(0.2, 0.8)
                log(f"  [TTS] {voice} failed ({type(exc).__name__}). Retrying in {delay:.1f}s...")
                time.sleep(delay)

    if _try_gtts(text, raw_mp3):
        log("  [TTS] Edge blocked; using gTTS backup voice.")
        return _normalize_audio_to_wav(raw_mp3, wav_path)
    if _try_espeak(text, raw_wav):
        log("  [TTS] Edge blocked; using espeak backup voice.")
        return _normalize_audio_to_wav(raw_wav, wav_path)

    raise RuntimeError(
        f"All Edge TTS attempts failed ({last_err}). Re-run later or use --tts gtts / espeak / kokoro."
    )


def _generate_synth_bed(bed_wav: Path, duration_sec: float):
    """Creates a gentle, warm ambient drone pad WAV so episodes have a soft music bed."""
    dur = max(2.0, float(duration_sec))
    n = int(round(SR * dur))
    t = np.arange(n, dtype=np.float32) / float(SR)
    lfo = 0.72 + 0.28 * np.sin(2.0 * math.pi * 0.09 * t)
    pad = (
        0.42 * np.sin(2.0 * math.pi * 130.81 * t)
        + 0.26 * np.sin(2.0 * math.pi * 196.00 * t)
        + 0.20 * np.sin(2.0 * math.pi * 246.94 * t)
        + 0.12 * np.sin(2.0 * math.pi * 293.66 * t)
    ) * lfo * 0.032

    fade_n = min(n // 4, int(SR * 2.0))
    if fade_n > 0:
        env = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        pad[:fade_n] *= env
        pad[-fade_n:] *= env[::-1]

    pcm = np.clip(pad * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(bed_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def mix_background_music(video_in: Path, video_out: Path, total_sec: float):
    """Mixes a track from music/ (or soft synth drone fallback) underneath dialogue."""
    music_files = []
    if MUSIC_DIR.is_dir():
        for ext in ("*.mp3", "*.wav", "*.m4a", "*.ogg", "*.flac"):
            music_files.extend(MUSIC_DIR.glob(ext))
        music_files = sorted(music_files)

    temp_bed = None
    try:
        if music_files:
            bed_path = music_files[0]
            log(f"Mixing background track: {bed_path.name}")
            cmd = [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(video_in),
                "-stream_loop", "-1", "-i", str(bed_path),
                "-filter_complex", "[1:a]volume=0.09,aresample=44100,aformat=channel_layouts=stereo[bg];[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]",
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                str(video_out),
            ]
        else:
            temp_bed = BUILD_DIR / "_synth_bed.wav"
            log("No files in music/; generating soft synth ambient bed...")
            _generate_synth_bed(temp_bed, total_sec + 1.0)
            cmd = [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(video_in),
                "-i", str(temp_bed),
                "-filter_complex", "[1:a]aresample=44100,aformat=channel_layouts=stereo[bg];[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]",
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                str(video_out),
            ]
        subprocess.run(cmd, check=True)
        return True
    except Exception as exc:
        log(f"  [MUSIC] Skipping music bed due to error: {exc}")
        return False
    finally:
        if temp_bed is not None:
            temp_bed.unlink(missing_ok=True)


def compute_mouth_levels(wav_path: Path, total_frames: int, fps: int) -> list[float]:
    with wave.open(str(wav_path), "rb") as wf:
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        sr = wf.getframerate()

    rms = np.zeros(total_frames, dtype=np.float32)
    for i in range(total_frames):
        s0 = int(i * sr / fps)
        s1 = min(len(data), int((i + 1) * sr / fps))
        if s1 > s0:
            rms[i] = float(np.sqrt(np.mean(data[s0:s1] ** 2)))

    nonzero = rms[rms > 0.005]
    if len(nonzero) == 0:
        return [0.0] * total_frames

    floor = float(max(0.015, np.percentile(nonzero, 35) * 0.55))
    peak = float(max(floor + 0.04, np.percentile(nonzero, 92)))
    levels = []
    prev = 0.0
    for v in rms:
        raw = 0.0 if v <= floor else min(1.0, (float(v) - floor) / (peak - floor))
        sm = prev * 0.35 + raw * 0.65
        levels.append(round(sm, 3))
        prev = sm
    return levels


def _wrap_by_pixels(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        candidate = f"{cur} {w}"
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            cur = candidate
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def make_caption_pill(speaker: str, text: str) -> Image.Image:
    tag_color = CAST_STYLE.get(speaker.upper(), CAST_STYLE["NARRATOR"])["tag_color"]
    box_w = 1040
    pad_x = 28
    max_text_w = box_w - pad_x * 2

    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    f_tag = load_font(22)
    f_txt = load_font(28)
    lines = _wrap_by_pixels(dummy, text, f_txt, max_text_w)
    line_step = 34
    if len(lines) > 3:
        f_txt = load_font(24)
        lines = _wrap_by_pixels(dummy, text, f_txt, max_text_w)[:3]
        line_step = 30

    box_h = 40 + len(lines) * line_step + 16
    pill_h = max(140, box_h + 16)
    pill = Image.new("RGBA", (W, pill_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(pill)

    x0 = (W - box_w) // 2
    y1 = pill_h - 8
    y0 = y1 - box_h
    d.rounded_rectangle([x0, y0, x0 + box_w, y1], radius=20, fill=(18, 22, 30, 215), outline=(255, 255, 255, 45), width=2)
    d.text((x0 + pad_x, y0 + 10), speaker.upper(), fill=tag_color + (255,), font=f_tag)
    for idx, line in enumerate(lines):
        d.text((x0 + pad_x, y0 + 40 + idx * line_step), line, fill=(248, 248, 252, 255), font=f_txt)
    return pill


# ---------- COMPOSITING + ENCODING ----------
def encode_shot_from_frames(idx: int, shot: dict, frames_dir: Path, total_frames: int, wav_path: Path, out_mp4: Path, fps: int):
    speaker = shot.get("speaker", "NARRATOR").upper()
    caption_pill = make_caption_pill(speaker, shot.get("text", ""))
    pill_y = H - caption_pill.height - 8
    vf_args = ["-vf", "fps=24"] if fps == 12 else []

    enc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-s", f"{W}x{H}", "-pix_fmt", "rgb24", "-r", str(fps),
            "-i", "-",
            "-i", str(wav_path),
            *vf_args,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", str(SR), "-ac", "2",
            "-shortest",
            str(out_mp4),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        for f_idx in range(total_frames):
            jpg = frames_dir / f"f_{f_idx:05d}.jpg"
            if not jpg.exists():
                jpg = frames_dir / f"f_{f_idx:05d}.jpeg"
            if not jpg.exists():
                raise FileNotFoundError(f"Missing rendered frame: {frames_dir}/f_{f_idx:05d}.jpg")
            img = Image.open(jpg).convert("RGB")
            if img.size != (W, H):
                img = img.resize((W, H), Image.Resampling.BILINEAR)
            img.paste(caption_pill, (0, pill_y), caption_pill)
            enc.stdin.write(img.tobytes())
        enc.stdin.close()
    except BrokenPipeError:
        pass

    enc_err = enc.stderr.read().decode("utf-8", errors="replace").strip()
    enc.stderr.close()
    if enc.wait() != 0:
        raise RuntimeError(f"FFmpeg encode failed on shot {idx}: {enc_err}")


def render_with_blender(shots, wavs, durs, rw, rh, fps, engine, keep_temp) -> list[Path]:
    worker_py = BUILD_DIR / "_blender_worker.py"
    job_json = BUILD_DIR / "_blender_job.json"
    blender_log = BUILD_DIR / "blender_render.log"
    worker_py.write_text(BLENDER_WORKER_PY, encoding="utf-8")

    job_shots = []
    frame_dirs = {}
    shot_mp4s = [None] * len(shots)

    for i, (shot, wp, dur) in enumerate(zip(shots, wavs, durs)):
        total_frames = max(1, math.ceil(dur * fps))
        fdir = BUILD_DIR / f"frames_{i:03d}"
        if fdir.exists():
            shutil.rmtree(fdir)
        frame_dirs[i] = fdir
        job_shots.append({
            "idx": i,
            "room": shot["room"],
            "speaker": shot["speaker"],
            "cast": shot["cast"],
            "mouth_levels": compute_mouth_levels(wp, total_frames, fps),
            "frames_dir": str(fdir),
        })

    job_json.write_text(
        json.dumps({
            "engine": engine,
            "width": rw,
            "height": rh,
            "fps": fps,
            "cast_styles": CAST_STYLE,
            "shots": job_shots,
        }),
        encoding="utf-8",
    )

    blender_cmd = ["blender", "-b", "--factory-startup", "--python", str(worker_py), "--", str(job_json)]
    if engine in ("workbench", "eevee") and not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "--server-args=-screen 0 1280x720x24"] + blender_cmd
        log("Starting headless Blender under xvfb-run virtual display...")
    else:
        cmd = blender_cmd
        log("Starting headless Blender...")

    t0_all = time.time()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    tail_lines = []
    with blender_log.open("w", encoding="utf-8") as lf:
        for raw_line in proc.stdout:
            lf.write(raw_line)
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            tail_lines.append(line)
            if len(tail_lines) > 40:
                tail_lines.pop(0)

            if line.startswith("BLENDER_READY"):
                log(f"  {line}")
            elif line.startswith("SHOT_DONE "):
                parts = line.split()
                idx = int(parts[1])
                nframes = int(parts[2])
                mp4 = BUILD_DIR / f"shot_{idx:03d}.mp4"
                out_fps_note = f"{fps}fps -> 24fps" if fps == 12 else f"{fps}fps"
                log(f"Encoding shot {idx + 1}/{len(shots)} ({nframes} frames @ {out_fps_note})...")
                encode_shot_from_frames(idx, shots[idx], frame_dirs[idx], nframes, wavs[idx], mp4, fps)
                shot_mp4s[idx] = mp4
                if not keep_temp:
                    shutil.rmtree(frame_dirs[idx], ignore_errors=True)
                log(f"  Shot {idx + 1}/{len(shots)} done ({time.time() - t0_all:.1f}s elapsed)")
            elif any(k in line for k in ("Error", "ERROR", "Traceback", "Unable to open a display", "Exception")):
                log(f"  [blender] {line}")

    rc = proc.wait()
    if rc != 0:
        hint = ""
        joined = "\n".join(tail_lines)
        if any(k in joined for k in ("Unable to open a display", "OpenGL", "EGL", "GLEW", "GLX")):
            hint = (
                "\nHINT: Workbench/EEVEE needs OpenGL/EGL on headless Linux. "
                "Ensure `xvfb libegl1 libgl1 libgl1-mesa-dri` are installed, or pass `--engine cycles`."
            )
        raise RuntimeError(
            f"Blender exited with code {rc}.{hint}\nLast output lines:\n" + "\n".join(tail_lines[-20:])
        )

    missing = [i for i, p in enumerate(shot_mp4s) if p is None]
    if missing:
        raise RuntimeError(f"Blender finished without rendering shots: {missing}")

    if not keep_temp:
        worker_py.unlink(missing_ok=True)
        job_json.unlink(missing_ok=True)

    return shot_mp4s


def concat_shots(shot_paths: list[Path], out_mp4: Path):
    list_file = BUILD_DIR / "concat.txt"
    lines = []
    for p in shot_paths:
        safe = p.name.replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    list_file.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", str(out_mp4)],
        cwd=str(BUILD_DIR),
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description="Automated True 3D (Blender) long-form video builder.")
    parser.add_argument("--mode", choices=["voice_test", "demo", "file", "auto"], default="demo")
    parser.add_argument("--tts", choices=["edge", "kokoro", "gtts", "espeak"], default="edge")
    parser.add_argument("--narrator-voice", type=str, default="", help="Optional Kokoro narrator voice override")
    parser.add_argument("--no-music", action="store_true", help="Disable background music bed")
    parser.add_argument("--story", type=str, help="Path to story.json (for --mode file)")
    parser.add_argument("--topic", type=str, default="The Mystery Note Left in Room 7")
    parser.add_argument("--target-min", type=float, default=10.0)
    parser.add_argument("--target-max", type=float, default=12.0)
    parser.add_argument("--engine", type=str, default="workbench", help="workbench, eevee, or cycles")
    parser.add_argument("--render-fps", type=int, default=None, help="Alias for --fps (workflow compatibility)")
    parser.add_argument("--fps", type=int, default=24, help="Frames per second (12 doubled to 24, or 24)")
    parser.add_argument("--scale", type=float, default=None, help="Render scale %% (1-100) or multiplier (0.5-1.0)")
    parser.add_argument("--render-scale", type=float, default=1.0, help="3D scale vs 1280x720 (0.5-1.0)")
    parser.add_argument("--test", action="store_true", help="Quick 4-shot smoke test run")
    parser.add_argument("--out", type=str, default=str(OUT_DIR / "episode.mp4"))
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    t_start = time.time()
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    narrator_voice = args.narrator_voice.strip()

    if args.mode == "voice_test":
        check_deps(need_blender=False)
        run_voice_test(narrator_voice)
        return

    check_deps(need_blender=True)

    eng_raw = args.engine.strip().lower()
    if "cycle" in eng_raw:
        engine = "cycles"
    elif "eevee" in eng_raw:
        engine = "eevee"
    else:
        engine = "workbench"

    fps = max(8, min(60, int(args.render_fps if args.render_fps is not None else args.fps)))
    if args.scale is not None:
        scale = float(args.scale) / 100.0 if float(args.scale) > 2.0 else float(args.scale)
    else:
        scale = float(args.render_scale)
    scale = max(0.5, min(1.0, scale))
    rw = max(320, int(round(W * scale / 2)) * 2)
    rh = max(180, int(round(H * scale / 2)) * 2)

    if args.mode == "file":
        if not args.story:
            sys.exit("ERROR: Pass --story path/to/story.json with --mode file.")
        story_path = Path(args.story)
        if not story_path.exists():
            sys.exit(f"ERROR: Story file not found: {story_path}")
        story = json.loads(story_path.read_text(encoding="utf-8-sig"))
    elif args.mode == "auto":
        story = generate_long_story_with_gemini(args.topic, args.target_min, args.target_max)
    else:
        story = build_demo_story(args.test)

    shots = [normalize_shot(s) for s in story["shots"] if isinstance(s, dict) and str(s.get("text", "")).strip()]
    if not shots:
        sys.exit("ERROR: Story JSON contained no valid shots with non-empty text.")

    log(f"Synthesizing audio for {len(shots)} shots using {args.tts}...")
    wavs, durs = [], []
    for i, shot in enumerate(shots):
        wp = BUILD_DIR / f"shot_{i:03d}.wav"
        dur = synthesize_line(shot["text"], shot["speaker"], wp, args.tts, narrator_voice=narrator_voice)
        wavs.append(wp)
        durs.append(dur)
        log(f"  Audio {i + 1}/{len(shots)} ({shot['speaker']}): {dur:.1f}s")
        if args.tts == "edge" and i < len(shots) - 1:
            time.sleep(random.uniform(0.25, 0.55))

    total_sec = sum(durs)
    log(f"Total audio length: {total_sec / 60:.2f} minutes ({total_sec:.1f}s) | Blender ({engine}): {rw}x{rh} -> {W}x{H} @ {fps}fps")
    if args.mode != "demo" and not args.test and total_sec < args.target_min * 60:
        log(f"WARNING: Under {args.target_min} min! Add more shots (about ~150 words/min) to hit {args.target_min}-{args.target_max} min.")
    elif args.mode != "demo" and not args.test and total_sec > args.target_max * 60:
        log(f"WARNING: Over {args.target_max} min! Trim a few shots if you want to stay under {args.target_max} min.")

    shot_mp4s = render_with_blender(shots, wavs, durs, rw, rh, fps, engine, args.keep_temp)

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_mp4 = BUILD_DIR / "_joined_no_music.mp4"
    log("Joining all 3D shots into final MP4...")
    concat_shots(shot_mp4s, raw_mp4)

    if not args.no_music and mix_background_music(raw_mp4, out_path, total_sec):
        raw_mp4.unlink(missing_ok=True)
    else:
        shutil.move(str(raw_mp4), str(out_path))

    if not out_path.exists() or out_path.stat().st_size == 0:
        raise RuntimeError(f"Output video missing or empty: {out_path}")

    log(f"DONE -> {out_path} ({total_sec / 60:.2f} min) | elapsed {time.time() - t_start:.1f}s")

    if not args.keep_temp:
        for p in wavs + shot_mp4s + [BUILD_DIR / "concat.txt"]:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
