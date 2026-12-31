# Background props

Low-poly set dressing for the rooms, downloaded by `fetch_backgrounds.py` and
placed by `blender_scene.py`. The models themselves are **not** committed (they
are big binaries); only this file is. Fetch them once locally, or let the
"Fetch background props" step in the render workflow do it.

```bash
python3 fetch_backgrounds.py                 # every room, auto source
python3 fetch_backgrounds.py --rooms park    # one room
python3 fetch_backgrounds.py --dry-run       # show what it would download
python3 backgrounds.py                       # inspect the current placements
```

## What is committed

The Poly Pizza `.glb` set for the six main rooms (city_street, park, office,
house, classroom, shop) plus `manifest.json` are committed, about 5 MB in total,
so a clone and CI render exactly the same sets. Everything else the fetcher
downloads (Poly Haven fallback, extra models) is gitignored.

## Sources

| Source | Needs | Notes |
| --- | --- | --- |
| **Poly Pizza** (`poly.pizza`) | `POLY_PIZZA_KEY` | Single-file `.glb` downloads, 10,000+ low-poly models, CC0 or CC-BY. Free key at https://poly.pizza/settings/api. `static.poly.pizza` sits behind a Cloudflare browser challenge, so scripted downloads from a datacenter IP get a 403. Fetch from a normal connection, or download the model in a browser and drop the `.glb` into the room folder. |
| **Poly Haven** (`polyhaven.com`) | nothing | CC0 fallback. Geometry only (textures are skipped), models above 24 MB are skipped. |

Set the key as an environment variable locally, and as a repository secret
(`POLY_PIZZA_KEY`) so the GitHub Actions render can use it too.

## Manifest

`manifest.json` is generated next to this file and maps each room to its props:

```json
{
  "version": 1,
  "provider": "poly_pizza",
  "rooms": {
    "park": [
      { "file": "park/bench-xyz.glb", "title": "Park Bench",
        "source": "poly.pizza", "licence": "CC0", "attribution": null,
        "target_height": 0.95, "anchor": "back_left", "yaw": 12 }
    ]
  }
}
```

* `target_height` is in metres, measured against the ~1.8 m cast, so a bench
  reads as a bench and a tree reads as a tree.
* `anchor` picks a stage position (`back_center`, `back_left`, `back_right`,
  `mid_left`, `mid_right`, `far_left`, `far_right`, `near_left`, `near_right`).
  Everything is behind the action, because the camera looks in from -Y.
* Entries whose file is missing are skipped, so a fresh clone renders exactly
  as it did before anything was downloaded.

## Attribution

CC-BY models need a credit in the video description. `fetch_backgrounds.py`
prints the lines and `python3 backgrounds.py` lists them again at any time.
