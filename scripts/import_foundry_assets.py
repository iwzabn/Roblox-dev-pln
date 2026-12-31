"""import_foundry_assets.py - Blender bridge for the Character & Lighting Foundry.

Drop this file in scripts/ and import it from blender_scene.py. It never
touches your existing scripts and it never writes to the repository.

    import import_foundry_assets as foundry

    foundry.register_characters()          # every Foundry character, by id
    foundry.import_character("hero_kid")   # or import the rigged GLB itself
    foundry.apply_lighting("bright_storytime")

register_characters() adds each published character to blender_scene's own
CHARACTER_DEFS dict, so an episode can cast it by id:

    { "id": "ARIA_BROOKS", "slot": "left", "action": "walk" }

Every helper is deterministic: the same registry and the same preset JSON
always produce the same scene, so every episode renders identically.
"""

import json
import math
import os
import sys

import bpy

CHARACTERS_REGISTRY = os.path.join("assets", "characters", "registry.json")
LIGHTING_PRESETS = os.path.join("assets", "lighting", "presets.json")

BONE_NAMES = [
    "Root", "Hips", "Torso", "Neck", "Head",
    "LeftUpperArm", "LeftLowerArm", "LeftHand",
    "RightUpperArm", "RightLowerArm", "RightHand",
    "LeftUpperLeg", "LeftLowerLeg", "RightUpperLeg", "RightLowerLeg",
]

ANCHOR_NAMES = ["HairAnchor", "HatAnchor", "FaceDecalPlane", "BackAnchor"]


# ---------------------------------------------------------------- paths ----

def foundry_root():
    """Repository root: $FOUNDRY_ROOT, else the parent of this file's folder."""
    override = os.environ.get("FOUNDRY_ROOT")
    if override:
        return os.path.abspath(override)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(here, os.pardir))


def _load_json(relative_path, default):
    path = os.path.join(foundry_root(), relative_path)
    if not os.path.exists(path):
        print("[foundry] missing " + path)
        return default
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


# ----------------------------------------------------------- characters ----

def load_registry():
    data = _load_json(CHARACTERS_REGISTRY, {"characters": []})
    if isinstance(data, list):
        return {"characters": data}
    data.setdefault("characters", [])
    return data


def character_ids():
    return sorted(entry.get("id") for entry in load_registry()["characters"] if entry.get("id"))


# Every key blender_scene.build_character_rig reads. A published character only
# overrides the ones it actually uses, so nothing is ever missing at build time.
DEFAULT_DEF = {
    "scale": 1.0,
    "skin": "#E7B98D",
    "hair": "#2B2118",
    "hair_style": "bob_clip",
    "torso": "#F2543D",
    "torso_accent": "#FFF6EC",
    "sleeve": "#F2543D",
    "emblem": "#FFF6EC",
    "pants": "#2E3A4B",
    "shoe": "#1B1C22",
    "shoe_trim": "#FFF6EC",
    "eye_color": "#2B2118",
    "brow_color": "#2B2118",
    "accessory": "",
    "cuff": None,
    "shades": "#0E0E12",
    "clip_color": "#FF6FA5",
    "goggle_frame": "#2A2A22",
    "goggle_lens": "#4FB7E8",
    "streaks": ["#FF2D55", "#2DE86B", "#2D8CFF", "#FFD60A"],
    "antler": "#2A2A22",
    "emissive_eyes": 0.0,
}


def character_defs():
    """Map every published character onto blender_scene's CHARACTER_DEFS shape."""
    defs = {}
    for entry in load_registry()["characters"]:
        cid = str(entry.get("id") or "").strip().upper()
        render = entry.get("render") or {}
        if not cid or not render:
            continue
        defn = dict(DEFAULT_DEF)
        for key, value in render.items():
            if value is not None:
                defn[key] = value
        defs[cid] = defn
    return defs


def register_characters(scene_module=None):
    """Teach the existing renderer every Foundry character, by id."""
    if scene_module is None:
        root = foundry_root()
        if root not in sys.path:
            sys.path.insert(0, root)
        import blender_scene as scene_module

    defs = character_defs()
    target = getattr(scene_module, "CHARACTER_DEFS", None)
    if target is None:
        raise RuntimeError("blender_scene has no CHARACTER_DEFS dictionary")
    aliases = getattr(scene_module, "CHAR_ALIASES", None)

    for cid, defn in defs.items():
        target[cid] = defn
        if aliases is not None:
            aliases[cid] = cid

    print("[foundry] registered " + str(len(defs)) + " characters: " + ", ".join(sorted(defs)))
    return sorted(defs)


def character_entry(character_id):
    for entry in load_registry()["characters"]:
        if entry.get("id") == character_id:
            return entry
    raise KeyError("Character '" + str(character_id) + "' is not in registry.json. Known: "
                   + ", ".join(character_ids()))


def verify_hierarchy(objects):
    """Warn (never fail) when an imported rig is missing locked node names."""
    names = set()
    for obj in objects:
        names.add(obj.name.split(".")[0])
        for child in obj.children_recursive:
            names.add(child.name.split(".")[0])
    missing = [name for name in BONE_NAMES if name not in names]
    if missing:
        print("[foundry] WARNING missing nodes: " + ", ".join(missing))
    return {"missing": missing, "found": sorted(names)}


def import_character(character_id, collection_name=None):
    """Import one character's GLB, verified against the shared contract."""
    entry = character_entry(character_id)
    relative = entry.get("glb") or os.path.join("assets", "characters", character_id + ".glb")
    path = os.path.join(foundry_root(), relative)
    if not os.path.exists(path):
        raise FileNotFoundError("Missing GLB for '" + str(character_id) + "': " + path)

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    imported = [obj for obj in bpy.data.objects if obj not in before]

    roots = [obj for obj in imported if obj.parent is None]
    for obj in roots:
        obj.name = "Root" if obj.name.split(".")[0] != "Root" else obj.name
        obj.location = (0.0, 0.0, 0.0)
        obj.rotation_euler = (0.0, 0.0, 0.0)
        obj.scale = (1.0, 1.0, 1.0)

    if collection_name:
        target = bpy.data.collections.get(collection_name) or bpy.data.collections.new(collection_name)
        if target.name not in bpy.context.scene.collection.children:
            bpy.context.scene.collection.children.link(target)
        for obj in roots:
            for owner in list(obj.users_collection):
                owner.objects.unlink(obj)
            target.objects.link(obj)

    report = verify_hierarchy(imported)
    print("[foundry] imported " + str(character_id) + " (" + str(len(imported))
          + " objects, " + str(len(report["missing"])) + " missing nodes)")
    return imported


# -------------------------------------------------------------- lighting ----

def load_lighting_presets():
    data = _load_json(LIGHTING_PRESETS, {"presets": []})
    if isinstance(data, list):
        return {"presets": data}
    data.setdefault("presets", [])
    return data


def _hex_to_rgb(value):
    text = (value or "#ffffff").lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    return tuple(int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _linear(rgb):
    def channel(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return tuple(channel(c) for c in rgb)


def _light_position(azimuth, elevation, radius=5.0):
    az = math.radians(float(azimuth))
    el = math.radians(float(elevation))
    return (
        radius * math.cos(el) * math.sin(az),
        radius * math.sin(el) + 0.9,
        radius * math.cos(el) * math.cos(az),
    )


def _clear_lights(scene):
    for obj in list(scene.objects):
        if obj.type == "LIGHT":
            bpy.data.objects.remove(obj, do_unlink=True)


def _add_light(scene, name, spec, light_type="AREA", size=2.4):
    data = bpy.data.lights.new(name=name, type=light_type)
    data.energy = float(spec.get("intensity", 1.0)) * 120.0
    data.color = _linear(_hex_to_rgb(spec.get("color", "#ffffff")))
    if light_type == "AREA":
        data.shape = "DISK"
        data.size = size
    obj = bpy.data.objects.new(name, data)
    obj.location = _light_position(spec.get("azimuth", 0), spec.get("elevation", 45))
    direction = -1.0 * obj.location[0], -1.0 * obj.location[1] + 0.9, -1.0 * obj.location[2]
    obj.rotation_euler = (
        math.atan2(math.hypot(direction[0], direction[2]), -direction[1]),
        0.0,
        math.atan2(direction[0], direction[2]),
    )
    scene.collection.objects.link(obj)
    return obj


def _set_world(scene, color_hex, strength):
    world = scene.world or bpy.data.worlds.new("FoundryWorld")
    scene.world = world
    world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    if background is None:
        background = world.node_tree.nodes.new("ShaderNodeBackground")
        output = world.node_tree.nodes.get("World Output")
        if output is not None:
            world.node_tree.links.new(background.outputs["Background"], output.inputs["Surface"])
    rgb = _linear(_hex_to_rgb(color_hex))
    background.inputs["Color"].default_value = (rgb[0], rgb[1], rgb[2], 1.0)
    background.inputs["Strength"].default_value = float(strength)


def _apply_color_management(scene, blender_cfg):
    cfg = blender_cfg or {}
    view = scene.view_settings
    transform = cfg.get("view_transform", "Standard")
    try:
        view.view_transform = transform
    except TypeError:
        print("[foundry] view_transform '" + str(transform) + "' unavailable; keeping default")
    look = cfg.get("look", "None")
    try:
        view.look = look
    except TypeError:
        pass
    view.exposure = float(cfg.get("exposure", 0.0))


def apply_lighting(preset_id, scene=None):
    """Rebuild the key/fill/rim rig, world and colour management from a preset."""
    scene = scene or bpy.context.scene
    presets = load_lighting_presets()["presets"]
    preset = next((item for item in presets if item.get("id") == preset_id), None)
    if preset is None:
        raise KeyError("Lighting preset '" + str(preset_id) + "' is not in presets.json. Known: "
                       + ", ".join(item.get("id", "?") for item in presets))

    _clear_lights(scene)
    _add_light(scene, "FoundryKey", preset.get("key", {}), size=3.2)
    _add_light(scene, "FoundryFill", preset.get("fill", {}), size=5.0)
    _add_light(scene, "FoundryRim", preset.get("rim", {}), size=2.0)

    ambient = preset.get("ambient", {})
    _set_world(scene, ambient.get("color", "#ffffff"), preset.get("world_strength", 1.0))
    _apply_color_management(scene, preset.get("blender"))

    # soft shadows, identically on every render
    for light in [obj for obj in scene.objects if obj.type == "LIGHT"]:
        light.data.use_shadow = True
        if hasattr(light.data, "shadow_soft_size"):
            light.data.shadow_soft_size = 0.15 + 1.6 * float(preset.get("shadow_softness", 0.5))

    print("[foundry] lighting '" + str(preset_id) + "' applied: "
          + str(preset.get("blender", {}).get("view_transform", "Standard")))
    return preset
