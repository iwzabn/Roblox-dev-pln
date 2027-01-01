"""Ray-traced "film" look (Blender Cycles on CPU) for the medieval town shots.

Turn it on with LOOK=film. It is far slower than the normal renderer. If
anything here fails, the shot is rendered the normal way instead.

  FILM_SAMPLES  rays per pixel (default 16; higher is cleaner and slower)
  FILM_SCALE    render size in percent (default 60, upscaled afterwards)
"""
from __future__ import annotations

import os
import subprocess

import bpy

_state = {"on": False, "broken": False, "denoise": True}

# Bloom, contrast, colour and vignette added to each finished frame.
GRADE = (
    "format=gbrp,split[a][b];"
    "[b]curves=all='0/0 0.62/0 1/0.85',gblur=sigma={sigma}[g];"
    "[a][g]blend=all_mode=screen:all_opacity=0.55,format=rgb24,"
    "eq=contrast=1.04:saturation=1.12,vignette=angle=PI/12,format=rgb24"
)


def wanted() -> bool:
    return os.getenv("LOOK", "").strip().lower() == "film" and not _state["broken"]


def _try(target, attr, value):
    try:
        setattr(target, attr, value)
    except Exception:
        pass


def _surfaces():
    """Relief on the town textures, wet-looking cobbles and a self-lit sky."""
    for mat in bpy.data.materials:
        if not mat.name.startswith("real_") or mat.get("film_ready") or not mat.use_nodes:
            continue
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        tex = next((n for n in nt.nodes if n.type == "TEX_IMAGE"), None)
        if bsdf is None or tex is None:
            continue
        if mat.name == "real_sky_mat":
            colour = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
            strength = bsdf.inputs.get("Emission Strength")
            if colour is not None and strength is not None:
                nt.links.new(tex.outputs["Color"], colour)
                strength.default_value = 0.85
                for link in list(bsdf.inputs["Base Color"].links):
                    nt.links.remove(link)
                bsdf.inputs["Base Color"].default_value = (0.0, 0.0, 0.0, 1.0)
        else:
            bump = nt.nodes.new("ShaderNodeBump")
            bump.inputs["Strength"].default_value = 0.9
            bump.inputs["Distance"].default_value = 0.06
            nt.links.new(tex.outputs["Color"], bump.inputs["Height"])
            nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
            if "md_dirt" in mat.name:
                bsdf.inputs["Roughness"].default_value = 0.42
        nt.nodes.active = tex
        mat["film_ready"] = True


def enter(scene):
    """Switch the scene to Cycles."""
    scene.render.engine = "CYCLES"
    cy = scene.cycles
    _try(cy, "device", "CPU")
    _try(cy, "samples", int(os.getenv("FILM_SAMPLES", "16")))
    _try(cy, "use_adaptive_sampling", True)
    _try(cy, "adaptive_threshold", 0.03)
    _try(cy, "use_denoising", _state["denoise"])
    _try(cy, "max_bounces", 4)
    _try(cy, "sample_clamp_indirect", 4.0)
    _try(scene.render, "use_persistent_data", True)
    _try(scene.render, "use_freestyle", False)
    scene.render.resolution_percentage = max(25, min(100, int(os.getenv("FILM_SCALE", "60"))))
    _try(scene.view_settings, "view_transform", "AgX")
    if scene.view_settings.view_transform != "AgX":
        _try(scene.view_settings, "view_transform", "Filmic")
    for look in ("AgX - Medium High Contrast", "Medium High Contrast"):
        try:
            scene.view_settings.look = look
            break
        except Exception:
            continue
    _state["on"] = True


def leave(scene):
    """Back to the normal renderer. Call before applying the next shot's mood."""
    if not _state["on"]:
        return
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_percentage = 100
    _try(scene.view_settings, "look", "None")
    _try(scene.view_settings, "view_transform", "Standard")
    _state["on"] = False


def light(scene, lights):
    """Golden-hour sun and sky light. Call after apply_mood."""
    _surfaces()
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    mood_sky = tuple(scene.world.color)
    dark = 0.2126 * mood_sky[0] + 0.7152 * mood_sky[1] + 0.0722 * mood_sky[2] < 0.12
    scene.world.use_nodes = True
    bg = next((n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bg is not None:
        for link in list(bg.inputs[0].links):
            scene.world.node_tree.links.remove(link)
        sky = mood_sky if dark else (0.32, 0.46, 0.78)
        bg.inputs[0].default_value = (sky[0], sky[1], sky[2], 1.0)
        bg.inputs[1].default_value = 1.4 if dark else 0.9
    _try(lights["key"], "angle", 0.03)          # soft shadow edges
    if not dark:
        lights["key"].color = (1.0, 0.70, 0.44)
        lights["key"].energy = 5.0
        lights["key_obj"].rotation_euler = (1.08, 0.0, -0.55)
        scene.view_settings.exposure = 0.1
        scene.view_settings.gamma = 1.0


def lens(cam_data, cpos, ctgt):
    """Gentle background blur on close shots."""
    dist = sum((a - b) ** 2 for a, b in zip(cpos, ctgt)) ** 0.5
    cam_data.dof.use_dof = 0.5 < dist < 4.5
    if cam_data.dof.use_dof:
        cam_data.dof.focus_distance = dist
        cam_data.dof.aperture_fstop = 2.4


def _grade(path):
    tmp = path + ".graded.png"
    sigma = 14
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-filter_complex",
                        GRADE.format(sigma=sigma), "-frames:v", "1", tmp], check=True, timeout=120)
        os.replace(tmp, path)
    except Exception as exc:
        print(f"[film] grade skipped: {exc}", flush=True)
        if os.path.exists(tmp):
            os.remove(tmp)


def render(scene, out_path) -> bool:
    """Render one film frame. False means film mode is off for the rest of the run."""
    scene.render.filepath = str(out_path)
    for _ in range(2):
        try:
            bpy.ops.render.render(write_still=True)
            _grade(str(out_path))
            return True
        except Exception as exc:
            print(f"[film] WARN: render failed: {exc}", flush=True)
            if not _state["denoise"]:
                break
            _state["denoise"] = False      # some Blender builds have no denoiser
            _try(scene.cycles, "use_denoising", False)
    _state["broken"] = True
    return False
