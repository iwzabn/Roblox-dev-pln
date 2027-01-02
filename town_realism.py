"""Surface detail for the medieval town: painted textures, cloud sky, distance
haze, timber framing and a castle on the horizon. Works in Workbench, so render
time barely changes. TOWN_STYLE=classic turns it off.
"""
from __future__ import annotations

import math
import os
import random

import numpy as np

SIZE = int(os.getenv("TOWN_TEXTURE", "1024"))  # pixels per surface: cobbles fill a 1080p frame
HAZE = np.array([186, 199, 214], np.float32)


# ---------------------------------------------------------------- textures ----
def _noise(h, w, cells, rng):
    """Smooth tiling noise in 0..1."""
    g = rng.random((cells, cells)).astype(np.float32)
    y = np.arange(h, dtype=np.float32) * cells / h
    x = np.arange(w, dtype=np.float32) * cells / w
    y0, x0 = y.astype(int), x.astype(int)
    fy, fx = (y - y0)[:, None], (x - x0)[None, :]
    fy, fx = fy * fy * (3 - 2 * fy), fx * fx * (3 - 2 * fx)
    y0, x0 = y0 % cells, x0 % cells
    y1, x1 = (y0 + 1) % cells, (x0 + 1) % cells
    a = g[y0][:, x0] * (1 - fx) + g[y0][:, x1] * fx
    b = g[y1][:, x0] * (1 - fx) + g[y1][:, x1] * fx
    return a * (1 - fy) + b * fy


def _fbm(h, w, cells, rng, octaves=4):
    out, amp, total = np.zeros((h, w), np.float32), 1.0, 0.0
    for i in range(octaves):
        out += _noise(h, w, cells * 2 ** i, rng) * amp
        total += amp
        amp *= 0.55
    return out / total


def _tint(colour, shade):
    return np.clip(np.array(colour, np.float32)[None, None, :] * shade[..., None], 0, 255)


def _blocks(rng, rows, cols, gap, colour, vary):
    """Offset courses of stones, bricks or roof tiles with shaded edges."""
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32) / SIZE
    wob = (_fbm(SIZE, SIZE, 8, rng) - 0.5) * 0.25
    gy = y * rows + wob
    row = np.floor(gy).astype(int)
    gx = x * cols + (row % 2) * 0.5 + wob
    col = np.floor(gx).astype(int)
    fy, fx = gy - row, gx - col
    tone = rng.random((rows, cols)).astype(np.float32)[row % rows, col % cols]
    edge = np.minimum(np.minimum(fx, 1 - fx) / cols, np.minimum(fy, 1 - fy) / rows) * rows
    bevel = np.clip((edge - gap) / 0.16, 0, 1)
    grain = _fbm(SIZE, SIZE, 32, rng, 5) - 0.5
    shade = (1 - vary / 2 + vary * tone + grain * 0.35) * (0.45 + 0.55 * bevel)
    return _tint(colour, shade)


def texture(kind: str, base) -> np.ndarray:
    """SIZE x SIZE x 3 uint8 image for one surface."""
    rng = np.random.default_rng(sum(map(ord, kind)))
    if kind == "cobble":
        img = _blocks(rng, 10, 10, 0.07, (142, 134, 122), 0.55)
    elif kind == "stone":
        img = _blocks(rng, 8, 5, 0.06, (150, 143, 132), 0.45)
    elif kind == "roof":
        img = _blocks(rng, 12, 9, 0.04, base, 0.45)
    elif kind in ("wood", "beam"):
        x = np.linspace(0, 1, SIZE, endpoint=False, dtype=np.float32)
        plank = np.floor(x * 6).astype(int)
        tone = rng.random(6).astype(np.float32)[plank]
        seam = np.where((x * 6) % 1 < 0.05, 0.45, 1.0)
        streak = _noise(SIZE, SIZE, 96, rng)[:1]      # varies across the grain only
        shade = (0.78 + 0.34 * tone[None, :] + (streak - 0.5) * 0.3
                 + (_fbm(SIZE, SIZE, 16, rng) - 0.5) * 0.3) * seam[None, :]
        img = _tint(base, shade.astype(np.float32))
    elif kind == "plaster":
        shade = 1 + (_fbm(SIZE, SIZE, 4, rng, 6) - 0.5) * 0.38
        shade -= np.clip(_fbm(SIZE, SIZE, 6, rng) - 0.62, 0, 1) * 0.9   # damp stains
        img = _tint(base, shade)
    else:   # grass, leaves, straw
        shade = 1 + (_fbm(SIZE, SIZE, 12, rng, 5) - 0.5) * 0.9 + (_noise(SIZE, SIZE, 128, rng) - 0.5) * 0.45
        img = _tint(base, shade)
    return img.astype(np.uint8)


SKIES = {  # top, middle, horizon
    "morning": ((108, 150, 205), (196, 208, 232), (255, 214, 190)),
    "day": ((62, 112, 186), (140, 184, 226), (244, 208, 170)),
    "sunset": ((70, 70, 140), (214, 118, 128), (255, 178, 90)),
    "night": ((34, 50, 122), (78, 106, 186), (150, 172, 226)),
}


def set_time(col, time: str) -> None:
    """Swap the town's sky for the time of day."""
    import bpy

    name = f"real_sky_mat_{time}"
    mat = bpy.data.materials.get(name) or _material(
        bpy, name, _image(bpy, f"real_sky_{time}", sky_texture(time)), extend=True)
    for obj in col.objects:
        if obj.name.startswith("md_sky"):
            obj.data.materials[0] = mat


def sky_texture(time: str = "day") -> np.ndarray:
    """Blue-to-warm gradient with layered clouds. Row 0 is the top."""
    h, w = 512, 1024
    rng = np.random.default_rng(11)
    t = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    top, mid, low = (np.array(c, np.float32) for c in SKIES.get(time, SKIES["day"]))
    a = np.clip(t / 0.6, 0, 1)[..., None]
    b = np.clip((t - 0.6) / 0.4, 0, 1)[..., None]
    sky = top * (1 - a) + mid * a
    sky = np.repeat(sky * (1 - b) + low * b, w, axis=1)
    n = _fbm(h, w, 5, rng, 6)
    cover = np.clip((n - 0.50) * 4.0, 0, 1)[..., None]
    cover = cover * np.clip((t - 0.04) / 0.22, 0, 1)[..., None]   # clear top row, so the edge cannot streak
    lit = np.clip((n - np.roll(n, -14, axis=0)) * 7 + 0.5, 0, 1)[..., None]
    cloud = np.array((150, 156, 180), np.float32) * (1 - lit) + np.array((255, 244, 228), np.float32) * lit
    if time == "sunset":
        cloud = cloud * np.array((1.05, 0.72, 0.68), np.float32)
    if time == "night":
        cover, cloud = cover * 0.35, cloud * 0.4
    out = sky * (1 - cover) + cloud * cover
    if time == "night":  # stars and a full moon
        stars = np.random.default_rng(4)
        for y, x in zip(stars.integers(4, 420, 420), stars.integers(4, w - 4, 420)):
            out[y:y + 2, x:x + 2] = 255
        yy, xx = np.mgrid[0:h, 0:w]
        # the sky is 120 m wide and 45 m tall, so a round moon is an ellipse in the texture
        d = np.sqrt(((xx - w * 0.545) / (w / 120.0)) ** 2 + ((yy - h * 0.52) / (h / 45.0)) ** 2)
        out += np.clip(1 - d / 5.0, 0, 1)[..., None] * 70
        out = np.where((d < 1.7)[..., None], np.array((255, 250, 225), np.float32), out)
    return np.clip(out, 0, 255).astype(np.uint8)


def hazed(img: np.ndarray, amount: float) -> np.ndarray:
    return (img.astype(np.float32) * (1 - amount) + HAZE * amount).astype(np.uint8)


# ----------------------------------------------------------------- blender ----
# material name prefix -> (texture kind, base colour, metres per repeat)
SURFACES = {
    "md_plaster0": ("plaster", (226, 208, 172), 3.0), "md_plaster1": ("plaster", (214, 180, 138), 3.0),
    "md_plaster2": ("plaster", (224, 218, 204), 3.0), "md_roof0": ("roof", (150, 72, 52), 2.6),
    "md_roof1": ("roof", (84, 96, 120), 2.6), "md_roof2": ("roof", (116, 82, 52), 2.6),
    "md_wood": ("wood", (128, 88, 54), 1.6), "md_beam": ("beam", (74, 50, 34), 1.4),
    "md_barnred": ("wood", (138, 58, 46), 1.6), "md_stone": ("stone", (150, 143, 132), 2.0),
    "md_dirt": ("cobble", (142, 134, 122), 3.2), "md_grass": ("grass", (82, 128, 58), 4.0),
    "md_straw": ("straw", (196, 160, 84), 1.0), "md_leafy0": ("leaf", (62, 128, 62), 1.4),
    "md_leafy1": ("leaf", (46, 108, 58), 1.4), "md_leafy2": ("leaf", (112, 152, 70), 1.4),
}


def _image(bpy, name, rgb):
    img = bpy.data.images.get(name)
    if img is None:
        h, w = rgb.shape[:2]
        img = bpy.data.images.new(name, w, h, alpha=True)
        rgba = np.ones((h, w, 4), np.float32)
        rgba[..., :3] = rgb[::-1] / 255.0          # Blender stores the bottom row first
        img.pixels.foreach_set(rgba.ravel())
        img.pack()
    return img


def _material(bpy, name, img, extend=False):
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.85
    node = nt.nodes.new("ShaderNodeTexImage")
    node.image = img
    if extend:
        node.extension = "EXTEND"
    nt.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
    nt.nodes.active = node                          # Workbench shows the active image
    mean = np.array(img.pixels[0:4])
    mat.diffuse_color = (float(mean[0]), float(mean[1]), float(mean[2]), 1.0)
    return mat


def _uv(obj, metres):
    """Box projection in real-world metres, so detail is the same size everywhere."""
    mesh = obj.data
    layer = mesh.uv_layers.active or mesh.uv_layers.new(name="UVMap")
    loc, sc = obj.location, obj.scale
    for poly in mesh.polygons:
        n = poly.normal
        for li in poly.loop_indices:
            co = mesh.vertices[mesh.loops[li].vertex_index].co
            x, y, z = (co[i] * sc[i] + loc[i] for i in range(3))
            if abs(n.z) > 0.92:
                u, v = x, y
            elif abs(n.x) >= abs(n.y):
                u, v = y, z / max(0.4, math.sqrt(1 - min(n.z * n.z, 0.84)))
            else:
                u, v = x, z
            layer.data[li].uv = (u / metres, v / metres)


def _mesh(bpy, col, name, verts, faces, mat):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    col.objects.link(obj)
    return obj


def _box(bpy, col, name, size, at, mat, tilt=0.0):
    """Box centred at `at`; tilt rotates it about X (for braces on side walls)."""
    sx, sy, sz = (s / 2 for s in size)
    ca, sa = math.cos(tilt), math.sin(tilt)
    verts = []
    for x in (-sx, sx):
        for y in (-sy, sy):
            for z in (-sz, sz):
                verts.append((at[0] + x, at[1] + y * ca - z * sa, at[2] + y * sa + z * ca))
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return _mesh(bpy, col, name, verts, faces, mat)


def _tower(bpy, col, name, x, y, radius, height, wall, roof, segs=14):
    ring = [(math.cos(i * math.tau / segs), math.sin(i * math.tau / segs)) for i in range(segs)]
    verts = [(x + c * radius, y + s * radius, z) for z in (0.0, height) for c, s in ring]
    faces = [(i, (i + 1) % segs, segs + (i + 1) % segs, segs + i) for i in range(segs)]
    _mesh(bpy, col, name, verts, faces, wall)
    cone = [(x + c * radius * 1.3, y + s * radius * 1.3, height) for c, s in ring]
    cone.append((x, y, height + radius * 2.6))
    _mesh(bpy, col, name + "_cap", cone, [(i, (i + 1) % segs, segs) for i in range(segs)], roof)


def apply(col) -> int:
    """Upgrade an already-built medieval town collection."""
    if os.getenv("TOWN_STYLE", "real").strip().lower() == "classic":
        return 0
    import bpy

    cache = {}

    def mat_for(key, level=0):
        kind, base, _ = SURFACES[key]
        if key not in cache:
            cache[key] = texture(kind, base)
        name = f"real_{key}_{level}"
        rgb = cache[key] if level == 0 else hazed(cache[key], level * 0.22)
        return _material(bpy, name, _image(bpy, name, rgb))

    # 1) extra architecture, using the original material names so step 2 skins it
    mats = {k: mat_for(k) for k in ("md_beam", "md_wood", "md_stone", "md_roof1", "md_roof0")}
    rng = random.Random(5)
    for i, (x, r, h) in enumerate(((-11.0, 2.2, 13.0), (-6.0, 1.5, 9.5), (9.0, 1.8, 11.0), (14.5, 2.6, 15.0))):
        _tower(bpy, col, f"real_tower_{i}", x, 47.0, r, h, mats["md_stone"], mats["md_roof1" if i % 2 else "md_roof0"])
    _box(bpy, col, "real_keep", (9.0, 1.5, 7.0), (11.8, 47.8, 3.5), mats["md_stone"])
    for i in range(60):                                            # loose stones and weeds at the kerb
        s = rng.uniform(0.07, 0.2)
        _box(bpy, col, f"real_pebble_{i}", (s, s * 1.3, s * 0.6),
             (rng.choice((-1, 1)) * rng.uniform(3.0, 3.5), rng.uniform(-5.0, 24.0), s * 0.3), mats["md_stone"])

    # 2) skin everything, hazier the further away it is
    done = 0
    for obj in list(col.objects):
        if obj.type != "MESH" or not obj.data.materials or obj.data.materials[0] is None:
            continue
        if obj.name.startswith(("md_cobble_", "md_cloud_")):       # replaced by textures
            bpy.data.objects.remove(obj)  # hiding is undone when the room is shown
            continue
        name = obj.data.materials[0].name
        if name.startswith("md_sky"):
            img = _image(bpy, "real_sky", sky_texture())
            sky = _material(bpy, "real_sky_mat", img, extend=True)
            obj.data.materials[0] = sky
            layer = obj.data.uv_layers.active or obj.data.uv_layers.new(name="UVMap")
            for poly in obj.data.polygons:
                for li in poly.loop_indices:
                    co = obj.data.vertices[obj.data.loops[li].vertex_index].co
                    layer.data[li].uv = ((co.x + obj.location.x + 60.0) / 120.0,
                                         (co.z + obj.location.z) / 45.0)
            continue
        key = name.replace("real_", "")
        key = next((k for k in SURFACES if key.startswith(k)), None)
        if key is None:
            continue
        ys = [v.co.y * obj.scale.y + obj.location.y for v in obj.data.vertices]
        depth = (min(ys) + max(ys)) / 2
        level = 2 if depth > 40 else 1 if depth > 27 else 0
        if obj.name in ("md_ground", "md_road") or obj.data.users > 1:
            level = 0
        obj.data.materials[0] = mat_for(key, level)
        _uv(obj, SURFACES[key][2])
        done += 1
    return done
