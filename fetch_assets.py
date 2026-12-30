#!/usr/bin/env python3
"""Download the free CC0 Poly Haven assets this pipeline can use.

Everything here is CC0, needs no account and no API key, so the render stays $0.
Files land in assets/textures/ and assets/hdri/; blender_scene.py picks them up
automatically and falls back to flat colours when a file is missing.

Usage:  python3 fetch_assets.py [--force]
"""
from __future__ import annotations

import os
import sys
import urllib.request

UA = "Mozilla/5.0 (X11; Linux x86_64) roblox-dev-pln/1.0"
TEX_CDN = "https://dl.polyhaven.org/file/ph-assets/Textures/jpg/1k/{slug}/{slug}_diff_1k.jpg"
HDR_CDN = "https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/1k/{slug}_1k.hdr"

# key -> Poly Haven slug. The key is what blender_scene.py looks for.
TEXTURES = {
    "asphalt": ["asphalt_02", "asphalt_01"],
    "concrete": ["concrete_floor_02", "concrete_wall_008", "concrete_floor_worn_001"],
    "plaster": ["plastered_wall", "painted_plaster_wall"],
    "wood": ["wood_planks_dirt", "wood_floor_deck", "wood_planks"],
    "metal": ["metal_plate", "metal_plate_02"],
    "brick": ["brick_wall_001", "red_brick_03"],
    "grass": ["grass_medium_01", "aerial_grass_rock"],
    "tile": ["square_floor_tiles", "tiles_floor_02"],
}
HDRIS = {
    "day_clear": ["kloofendal_43d_clear_puresky", "sunflowers_puresky"],
    "sunset": ["venice_sunset", "kloofendal_48d_partly_cloudy"],
    "night": ["moonless_golf", "dikhololo_night"],
}


def _get(url: str) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except Exception:
        return None


def main() -> int:
    force = "--force" in sys.argv
    os.makedirs("assets/textures", exist_ok=True)
    os.makedirs("assets/hdri", exist_ok=True)
    got = 0
    for key, slugs in TEXTURES.items():
        dest = f"assets/textures/{key}.jpg"
        if os.path.exists(dest) and not force:
            got += 1
            continue
        for slug in slugs:
            data = _get(TEX_CDN.format(slug=slug))
            if data and len(data) > 20000:
                with open(dest, "wb") as f:
                    f.write(data)
                print(f"texture {key:9s} <- {slug} ({len(data)//1024} KB)")
                got += 1
                break
        else:
            print(f"texture {key:9s} unavailable, flat colour fallback")
    for key, slugs in HDRIS.items():
        dest = f"assets/hdri/{key}.hdr"
        if os.path.exists(dest) and not force:
            got += 1
            continue
        for slug in slugs:
            data = _get(HDR_CDN.format(slug=slug))
            if data and len(data) > 100000:
                with open(dest, "wb") as f:
                    f.write(data)
                print(f"hdri    {key:9s} <- {slug} ({len(data)//1024} KB)")
                got += 1
                break
        else:
            print(f"hdri    {key:9s} unavailable, flat colour fallback")
    print(f"assets ready: {got}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
