"""Render one picture of the medieval town both ways, to compare before making videos.

  blender -b --factory-startup -P film_still.py -- OUTPUT_FOLDER
"""
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ["LOOK"] = "film"

import bpy

import blender_scene as bs
import film_look
import town_realism

out = Path(sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else "film_test").resolve()
out.mkdir(parents=True, exist_ok=True)

bs.clear_scene()
scene = bpy.context.scene
is_wb, _ = bs.configure_render(scene, "workbench", 1080, 1920, 100)
lights = bs.setup_lights_and_world(scene)
town = bs.build_medieval_town()
print("surfaces textured:", town_realism.apply(town))

cam_data = bpy.data.cameras.new("Cam")
cam_data.clip_end = 600.0
cam_data.lens = 28.0
cam = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam)
scene.camera = cam
bs.point_camera_at(cam, (0.7, -5.0, 1.7), (0.0, 12.0, 2.4))

mood = "sunset"
bs.apply_mood(scene, lights, mood, True)
start = time.time()
scene.render.filepath = str(out / "1_normal.png")
bpy.ops.render.render(write_still=True)
print(f"TIME normal: {time.time() - start:.1f} s per frame")

film_look.enter(scene)
bs.apply_mood(scene, lights, mood, False)
film_look.light(scene, lights)
start = time.time()
if not film_look.render(scene, out / "2_film.png"):
    raise SystemExit("Film render failed, see the messages above.")
print(f"TIME film: {time.time() - start:.1f} s per frame")
