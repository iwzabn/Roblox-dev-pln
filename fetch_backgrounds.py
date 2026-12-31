#!/usr/bin/env python3
"""fetch_backgrounds.py - download low-poly set dressing for the episode rooms.

Two sources, in this order:

1. **Poly Pizza** (poly.pizza) - what this pipeline is built for. 10,000+ free
   low-poly models, single-file .glb downloads, CC0 or CC-BY. Needs a free API
   key from https://poly.pizza/settings/api in the POLY_PIZZA_KEY env var
   (add it as a repo secret so the Actions render can use it too).
2. **Poly Haven** (polyhaven.com) - CC0, no account and no key, used
   automatically when POLY_PIZZA_KEY is missing so the render is never blocked.
   Models are .gltf + .bin + textures, imported by Blender just the same.

Everything lands in assets/backgrounds/<room>/ and is recorded in
assets/backgrounds/manifest.json with its licence and attribution, which
blender_scene.py then uses to dress each set.

Usage:
    python3 fetch_backgrounds.py                       # auto provider, every room
    python3 fetch_backgrounds.py --rooms park,shop     # just these rooms
    python3 fetch_backgrounds.py --provider polyhaven  # force the no-key source
    python3 fetch_backgrounds.py --dry-run             # show the plan, download nothing
    python3 fetch_backgrounds.py --force               # re-download what is there
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

import backgrounds as bg  # noqa: E402  (same folder, no package)

UA = "Mozilla/5.0 (X11; Linux x86_64) roblox-dev-pln/1.0"
POLY_PIZZA_BASE = "https://api.poly.pizza/v1.1"
POLY_PIZZA_BASE_FALLBACK = "https://api.poly.pizza/v1"
POLYHAVEN_ASSETS = "https://api.polyhaven.com/assets?t=models"
POLYHAVEN_FILES = "https://api.polyhaven.com/files/{slug}"

# room -> [(search query, height in metres, poly haven keyword)]
# Heights are real-world: the locked cast is ~1.8 m tall, so a 4.5 m tree reads
# as a tree and a 0.9 m bench reads as a bench next to them.
ROOM_QUERIES: dict[str, list[tuple[str, float, str]]] = {
    "city_street": [
        ("street lamp", 4.4, "streetlamp"),
        ("traffic light", 3.2, "traffic"),
        ("car", 1.55, "car"),
        ("tree", 4.6, "tree"),
        ("bench", 0.95, "bench"),
        ("trash can", 1.05, "trash"),
    ],
    "park": [
        ("tree", 4.8, "tree"),
        ("bench", 0.95, "bench"),
        ("fountain", 2.2, "fountain"),
        ("picnic table", 0.95, "table"),
        ("trash can", 1.05, "trash"),
        ("bush", 1.2, "plant"),
    ],
    "classroom": [
        ("school desk", 0.82, "desk"),
        ("chair", 0.95, "chair"),
        ("bookshelf", 1.95, "shelf"),
        ("blackboard", 1.25, "board"),
    ],
    "hallway": [
        ("locker", 1.95, "locker"),
        ("potted plant", 1.3, "plant"),
        ("water fountain", 1.15, "fountain"),
    ],
    "lab_interior": [
        ("server rack", 2.0, "server"),
        ("lab machine", 1.5, "machine"),
        ("computer", 0.5, "computer"),
    ],
    "rooftop": [
        ("air conditioner", 1.2, "conditioner"),
        ("antenna", 2.6, "antenna"),
        ("water tank", 2.3, "tank"),
    ],
    "alleyway": [
        ("dumpster", 1.35, "dumpster"),
        ("wooden crate", 0.85, "crate"),
        ("trash can", 1.05, "trash"),
    ],
    "subway_platform": [
        ("bench", 0.95, "bench"),
        ("sign", 2.2, "sign"),
        ("trash can", 1.05, "trash"),
    ],
    "hospital": [
        ("hospital bed", 0.95, "bed"),
        ("wheelchair", 1.05, "chair"),
        ("cabinet", 1.5, "cabinet"),
    ],
    "police_station": [
        ("desk", 0.8, "desk"),
        ("filing cabinet", 1.45, "cabinet"),
        ("office chair", 1.1, "chair"),
    ],
    "shop": [
        ("store shelf", 1.95, "shelf"),
        ("cash register", 0.55, "register"),
        ("refrigerator", 2.0, "fridge"),
    ],
    "office": [
        ("desk", 0.8, "desk"),
        ("office chair", 1.1, "chair"),
        ("potted plant", 1.35, "plant"),
        ("printer", 0.9, "printer"),
    ],
    "house": [
        ("sofa", 0.9, "sofa"),
        ("floor lamp", 1.6, "lamp"),
        ("television", 0.95, "tv"),
        ("coffee table", 0.75, "table"),
    ],
    "bedroom_window": [
        ("bed", 0.75, "bed"),
        ("nightstand", 0.6, "table"),
        ("lamp", 1.5, "lamp"),
    ],
}

MAX_TRIANGLES = 60000  # keeps Workbench renders fast
# Poly Haven ships photogrammetry-grade geometry; anything above this is far too
# heavy for a fast Workbench render, so it is skipped rather than slowing a shot.
MAX_BIN_BYTES = 24 * 1024 * 1024


def log(msg: str) -> None:
    print(f"[props] {msg}")


def slugify(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return (slug or "model")[:limit]


def _get(url: str, headers: dict | None = None, timeout: int = 60, retries: int = 2) -> bytes | None:
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < retries:
                time.sleep(2.0 + attempt * 2.0)
                continue
            if exc.code in (401, 403):
                raise
            return None
        except Exception:
            if attempt < retries:
                time.sleep(1.0 + attempt)
                continue
            return None
    return None


def _get_json(url: str, headers: dict | None = None) -> dict | list | None:
    raw = _get(url, headers=headers)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


# ------------------------------------------------------------- poly pizza ----

def poly_pizza_key() -> str:
    return (os.environ.get("POLY_PIZZA_KEY") or os.environ.get("POLYPIZZA_API_KEY") or "").strip()


def poly_pizza_search(query: str, key: str, limit: int = 10) -> list[dict]:
    """Search Poly Pizza, tolerating either API version prefix."""
    headers = {"X-Auth-Token": key, "Accept": "application/json"}
    encoded = urllib.parse.quote(query)
    for base in (POLY_PIZZA_BASE, POLY_PIZZA_BASE_FALLBACK):
        url = f"{base}/search/{encoded}?limit={int(limit)}&format=glb"
        try:
            data = _get_json(url, headers=headers)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                log("Poly Pizza rejected the API key (401/403). Check POLY_PIZZA_KEY.")
                return []
            continue
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            return [item for item in data["results"] if isinstance(item, dict)]
    return []


def _best_poly_pizza_model(results: list[dict]) -> dict | None:
    """Prefer CC0, then the lowest triangle count that still looks like a model."""
    usable = []
    for item in results:
        if not item.get("Download"):
            continue
        try:
            tris = int(item.get("TriangleCount") or item.get("Tri Count") or 0)
        except (TypeError, ValueError):
            tris = 0
        if tris and tris > MAX_TRIANGLES:
            continue
        licence = str(item.get("Licence") or "")
        usable.append((0 if "CC0" in licence.upper() else 1, tris, item))
    if not usable:
        return None
    usable.sort(key=lambda row: (row[0], row[1]))
    return usable[0][2]


def fetch_poly_pizza_room(room: str, key: str, per_room: int, force: bool, dry: bool) -> list[dict]:
    queries = ROOM_QUERIES.get(room, [])
    entries: list[dict] = []
    room_dir = bg.PROP_DIR / room
    for query, height, _keyword in queries:
        if len(entries) >= per_room:
            break
        if dry:
            log(f"{room}: would search poly.pizza for '{query}' (~{height} m)")
            continue
        results = poly_pizza_search(query, key)
        if not results:
            log(f"{room}: no poly.pizza result for '{query}'")
            continue
        model = _best_poly_pizza_model(results)
        if not model:
            log(f"{room}: every '{query}' result was too heavy")
            continue

        model_id = str(model.get("ID") or slugify(query))
        title = str(model.get("Title") or query)
        filename = f"{slugify(title)}-{slugify(model_id, 12)}.glb"
        dest = room_dir / filename
        if dest.exists() and not force:
            log(f"{room}: {filename} already downloaded")
        else:
            room_dir.mkdir(parents=True, exist_ok=True)
            try:
                data = _get(str(model["Download"]))
            except Exception as exc:
                # static.poly.pizza sits behind a Cloudflare challenge that
                # rejects non-browser clients; do not let one prop kill the run.
                log(f"{room}: download blocked for '{title}' ({exc})")
                data = None
            if not data or len(data) < 512:
                log(f"{room}: download failed for '{title}'")
                continue
            dest.write_bytes(data)
            tris = model.get("Tri Count") or model.get("TriangleCount") or "?"
            log(f"{room}: {title} ({model.get('Licence')}, {tris} tris) -> {filename}")

        creator = model.get("Creator") or {}
        licence = str(model.get("Licence") or "")
        attribution = None
        if "CC-BY" in licence.upper() or "CC BY" in licence.upper():
            attribution = (f'"{title}" by {creator.get("Username") or "unknown"} '
                           f'({creator.get("PURL") or "https://poly.pizza"}) {licence}')

        entries.append({
            "file": f"{room}/{filename}",
            "title": title,
            "source": "poly.pizza",
            "id": model_id,
            "licence": licence,
            "attribution": attribution,
            "target_height": height,
            "yaw": None,
        })
        time.sleep(0.4)
    return entries


# ------------------------------------------------------------- poly haven ----

_PH_ASSETS: dict | None = None


def polyhaven_assets() -> dict:
    global _PH_ASSETS
    if _PH_ASSETS is None:
        data = _get_json(POLYHAVEN_ASSETS)
        _PH_ASSETS = data if isinstance(data, dict) else {}
        log(f"polyhaven: {len(_PH_ASSETS)} CC0 models available")
    return _PH_ASSETS


# Hand-picked Poly Haven slugs where the catalogue has a good fit. Anything not
# listed here falls back to word matching, and rooms with no match simply render
# exactly as they do today (the planner skips missing props).
POLYHAVEN_CURATED: dict[str, str | None] = {
    "tree": "fir_tree_01",
    "bench": "painted_wooden_bench",
    "streetlamp": "street_lamp_01",
    "lamp": "industrial_pipe_lamp",
    "trash": "metal_trash_can",
    "table": "coffee_table_round_01",
    "desk": "metal_office_desk",
    "chair": "dining_chair_02",
    "shelf": "Shelf_01",
    "plant": "potted_plant_01",
    "sofa": "Sofa_01",
    "bed": "old_bed_frame",
    "cabinet": "drawer_cabinet",
    "crate": "wooden_crate_01",
    # Poly Haven has nothing convincing for these: better none than a wrong prop.
    "car": None, "dumpster": None, "locker": None, "fountain": None,
    "printer": None, "register": None, "fridge": None, "tv": None,
    "server": None, "antenna": None, "conditioner": None, "machine": None,
    "computer": None, "sign": None, "board": None, "traffic": None, "tank": None,
}


def _name_score(slug: str, word: str) -> int:
    """3 = whole word, 2 = word prefix, 1 = inside a word, 0 = no relation."""
    words = [w for w in re.split(r"[_\-]+", slug.lower()) if w]
    if word in words:
        return 3
    if any(w.startswith(word) for w in words):
        return 2
    if any(word in w for w in words):
        return 1
    return 0


def _polyhaven_pick(keyword: str, fallback_words: tuple[str, ...] = ()) -> str | None:
    """Best name match in the Poly Haven catalogue (it has no search endpoint)."""
    if keyword in POLYHAVEN_CURATED:
        curated = POLYHAVEN_CURATED[keyword]
        if curated is None:
            return None
        if curated in polyhaven_assets():
            return curated
    assets = polyhaven_assets()
    if not assets:
        return None
    words = [keyword.lower()] + [w.lower() for w in fallback_words if len(w) > 3]
    best: tuple[int, int, str] | None = None
    for word in words:
        for slug in assets:
            score = _name_score(slug, word)
            if not score:
                continue
            # Higher score wins; among equals the shortest name is the plainest
            # model (Bench_01 beats Bench_Vice_01).
            row = (-score, len(slug), slug)
            if best is None or row < best:
                best = row
        if best is not None and best[0] == -3:
            break
    return best[2] if best else None


def _download_polyhaven_model(slug: str, room_dir: Path) -> Path | None:
    """Pull the 1k glTF geometry (no textures) into one folder.

    Textures are deliberately skipped: this pipeline renders flat, bright,
    stylised shapes, the images are the bulk of the download, and Poly Haven's
    glTF texture paths are not stable enough to rely on. Geometry plus the
    glTF's own base colours is exactly the look these rooms already have.
    """
    files = _get_json(POLYHAVEN_FILES.format(slug=urllib.parse.quote(slug)))
    if not isinstance(files, dict):
        return None
    gltf_formats = files.get("gltf") or {}
    gltf_block = gltf_formats.get("1k") or gltf_formats.get("2k") or {}
    gltf_info = gltf_block.get("gltf") if isinstance(gltf_block, dict) else None
    if not isinstance(gltf_info, dict) or not gltf_info.get("url"):
        return None

    gltf_url = str(gltf_info["url"])
    raw = _get(gltf_url)
    if not raw:
        return None
    try:
        gltf = json.loads(raw)
    except Exception:
        return None

    total_bytes = 0
    for ref in gltf.get("buffers") or []:
        try:
            total_bytes += int(ref.get("byteLength") or 0)
        except (TypeError, ValueError):
            pass
    if total_bytes > MAX_BIN_BYTES:
        log(f"skipping {slug}: {total_bytes // (1024 * 1024)} MB of geometry is too heavy")
        return None

    model_dir = room_dir / slugify(slug)
    model_dir.mkdir(parents=True, exist_ok=True)

    base_url = gltf_url.rsplit("/", 1)[0] + "/"
    for ref in gltf.get("buffers") or []:
        uri = str(ref.get("uri") or "")
        if not uri or uri.startswith("data:"):
            continue
        target = (model_dir / uri).resolve()
        try:
            target.relative_to(model_dir.resolve())
        except ValueError:
            continue  # refuse anything trying to escape the model folder
        if target.exists():
            continue
        data = _get(base_url + urllib.parse.quote(uri))
        if not data:
            log(f"{slug}: buffer {uri} failed to download")
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    # Drop image references so the importer does not chase files we never fetched.
    gltf["images"] = []
    for material in gltf.get("materials") or []:
        pbr = material.get("pbrMetallicRoughness") or {}
        for key in ("baseColorTexture", "metallicRoughnessTexture"):
            pbr.pop(key, None)
        material.pop("normalTexture", None)
        material.pop("occlusionTexture", None)
        material.pop("emissiveTexture", None)
        material["pbrMetallicRoughness"] = pbr
    for texture_key in ("textures", "samplers"):
        gltf.pop(texture_key, None)

    model_path = model_dir / "model.gltf"
    model_path.write_text(json.dumps(gltf), encoding="utf-8")
    return model_path


def fetch_polyhaven_room(room: str, per_room: int, force: bool, dry: bool) -> list[dict]:
    entries: list[dict] = []
    room_dir = bg.PROP_DIR / room
    for query, height, keyword in ROOM_QUERIES.get(room, []):
        if len(entries) >= per_room:
            break
        slug = _polyhaven_pick(keyword, fallback_words=tuple(query.split()))
        if not slug:
            log(f"{room}: polyhaven has no match for '{query}'")
            continue
        rel = f"{room}/{slugify(slug)}/model.gltf"
        if (bg.PROP_DIR / rel).exists() and not force:
            log(f"{room}: {slug} already downloaded")
        elif dry:
            log(f"{room}: would download polyhaven '{slug}' (~{height} m)")
            continue
        else:
            room_dir.mkdir(parents=True, exist_ok=True)
            if _download_polyhaven_model(slug, room_dir) is None:
                log(f"{room}: polyhaven download failed for '{slug}'")
                continue
            log(f"{room}: {slug} (CC0) -> {rel}")

        assets = polyhaven_assets()
        title = str((assets.get(slug) or {}).get("name") or slug)
        entries.append({
            "file": rel,
            "title": title,
            "source": "polyhaven.com",
            "id": slug,
            "licence": "CC0",
            "attribution": None,
            "target_height": height,
            "yaw": None,
        })
        time.sleep(0.2)
    return entries


# ------------------------------------------------------------------- main ----

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download low-poly background props")
    parser.add_argument("--provider", choices=("auto", "poly_pizza", "polyhaven"), default="auto")
    parser.add_argument("--rooms", default="", help="comma separated rooms (default: all)")
    parser.add_argument("--per-room", type=int, default=5, help="props per room (default 5)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true", help="re-download models already on disk")
    parser.add_argument("--prune", action="store_true", help="drop manifest entries whose file is gone")
    args = parser.parse_args(argv)

    rooms = [bg.room_key(r) for r in args.rooms.split(",") if r.strip()] or list(ROOM_QUERIES)

    key = poly_pizza_key()
    provider = args.provider
    if provider == "auto":
        provider = "poly_pizza" if key else "polyhaven"
        if not key:
            log("no POLY_PIZZA_KEY set, using Poly Haven CC0 models (no key needed)")
            log("for poly.pizza: get a free key at https://poly.pizza/settings/api "
                "and set POLY_PIZZA_KEY")

    manifest = bg.load_manifest()
    manifest.setdefault("rooms", {})
    manifest["version"] = 1
    manifest["provider"] = provider

    total = 0
    for room in rooms:
        if room not in ROOM_QUERIES:
            log(f"unknown room '{room}', skipping")
            continue
        if provider == "poly_pizza":
            if not key:
                log("POLY_PIZZA_KEY is missing, cannot use poly.pizza")
                return 2
            entries = fetch_poly_pizza_room(room, key, args.per_room, args.force, args.dry_run)
        else:
            entries = fetch_polyhaven_room(room, args.per_room, args.force, args.dry_run)

        existing = [e for e in (manifest["rooms"].get(room) or []) if isinstance(e, dict)]
        # Keep previously fetched props for this room, but let a fresh fetch
        # replace the ones it just handled (matched by source id or file).
        fresh_ids = {str(e.get("id") or "") for e in entries}
        fresh_files = {str(e.get("file") or "") for e in entries}
        kept = [e for e in existing
                if str(e.get("id") or "") not in fresh_ids and str(e.get("file") or "") not in fresh_files]
        merged = entries + kept
        if args.prune:
            merged = [e for e in merged if (bg.PROP_DIR / str(e.get("file") or "")).exists()]
        if merged or room in manifest["rooms"]:
            manifest["rooms"][room] = merged
        total += len(entries)
        log(f"{room}: {len(merged)} props in the manifest")

    if args.dry_run:
        log(f"dry run: {total} props would be fetched")
        return 0

    path = bg.save_manifest(manifest)
    log(f"wrote {path.relative_to(BASE_DIR)} ({bg.summary(manifest)})")

    credits = bg.attribution_lines(manifest)
    if credits:
        log("CC-BY attribution required (put this in the video description):")
        for line in credits:
            print("   " + line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
