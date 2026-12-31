#!/usr/bin/env python3
"""backgrounds.py - plan the low-poly set dressing for each room.

`fetch_backgrounds.py` downloads the models (Poly Pizza first, Poly Haven CC0 as
a no-key fallback) and writes assets/backgrounds/manifest.json. This module is
the part the renderer uses: it turns that manifest into concrete placements.

No Blender import here on purpose - blender_scene.py imports this and does the
actual bpy work, and every function below stays testable on its own.

Manifest shape (assets/backgrounds/manifest.json):

    {
      "version": 1,
      "provider": "poly_pizza",
      "rooms": {
        "city_street": [
          {"file": "city_street/oak_tree.glb", "title": "Oak Tree",
           "source": "poly.pizza", "licence": "CC0", "attribution": null,
           "target_height": 4.6, "anchor": "back_left", "yaw": 18}
        ]
      }
    }
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROP_DIR = BASE_DIR / "assets" / "backgrounds"
MANIFEST_PATH = PROP_DIR / "manifest.json"

# Room keys the renderer accepts -> the folder/manifest key the props live under.
ROOM_ALIASES = {
    "classroom_wide": "classroom",
    "store": "shop",
    "hospital_ward": "hospital",
    "living_room": "house",
}

# Stage coordinates: characters stand near y = 0.3..1.5, the camera looks in
# from -Y towards +Y, ground is z = 0. Everything here sits behind the action.
ANCHORS: dict[str, tuple[float, float]] = {
    "back_center": (0.0, 10.5),
    "back_left": (-5.6, 9.2),
    "back_right": (5.6, 9.2),
    "far_left": (-9.0, 13.5),
    "far_right": (9.0, 13.5),
    "mid_left": (-4.4, 5.6),
    "mid_right": (4.4, 5.6),
    "near_left": (-3.6, 2.8),
    "near_right": (3.6, 2.8),
}

# Rooms are film sets, not open worlds: the stage box below is the area that is
# both inside the set and inside the camera's field of view. Anchors are derived
# from it, so a prop never lands behind a back wall or off the edge of frame.
STAGE_HALF_WIDTH = 4.8
STAGE_MIN_Y = 1.0
STAGE_MAX_Y = 9.4
STAGE_MARGIN = 1.1


def stage_bounds(room_min: tuple[float, float] | None = None,
                 room_max: tuple[float, float] | None = None) -> tuple[float, float, float]:
    """(left, right, back_y) for a room, clipped to the visible stage box."""
    left, right = -STAGE_HALF_WIDTH, STAGE_HALF_WIDTH
    back = STAGE_MAX_Y
    if room_min and room_max:
        try:
            left = max(left, float(room_min[0]) + 0.9)
            right = min(right, float(room_max[0]) - 0.9)
            back = min(back, float(room_max[1]) - STAGE_MARGIN)
        except (TypeError, ValueError, IndexError):
            pass
    if right - left < 2.0:            # tiny or unknown room: keep a sane band
        left, right = -2.2, 2.2
    back = max(back, STAGE_MIN_Y + 2.5)
    return left, right, back


def anchors_for(room_min=None, room_max=None) -> dict[str, tuple[float, float]]:
    left, right, back = stage_bounds(room_min, room_max)
    return {
        "back_center": (0.0, back),
        "back_left": (left + 1.0, back - 1.2),
        "back_right": (right - 1.0, back - 1.2),
        "far_left": (left + 0.9, back - 0.4),
        "far_right": (right - 0.9, back - 0.4),
        "mid_left": (left + 1.3, back - 3.6),
        "mid_right": (right - 1.3, back - 3.6),
        "near_left": (left + 2.1, back - 5.2),
        "near_right": (right - 2.1, back - 5.2),
    }


# Filled in this order, so the first props downloaded get the readable spots.
ANCHOR_ORDER = (
    "back_center", "back_left", "back_right",
    "mid_left", "mid_right", "far_left", "far_right",
    "near_left", "near_right",
)

DEFAULT_TARGET_HEIGHT = 1.8


def room_key(raw: object) -> str:
    """Normalise a room name to the key props are stored under."""
    key = str(raw or "").strip().lower()
    return ROOM_ALIASES.get(key, key)


def _stable_unit(seed: str, key: str, salt: str = "") -> float:
    """Deterministic 0..1 from a seed, so a render is always identical."""
    digest = hashlib.sha256(f"{seed}|{key}|{salt}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def load_manifest(path: str | Path | None = None) -> dict:
    target = Path(path) if path else MANIFEST_PATH
    if not target.exists():
        return {"version": 1, "rooms": {}}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[props] manifest unreadable ({exc}); rooms render as before")
        return {"version": 1, "rooms": {}}
    if not isinstance(data, dict):
        return {"version": 1, "rooms": {}}
    if not isinstance(data.get("rooms"), dict):
        data["rooms"] = {}
    return data


def save_manifest(manifest: dict, path: str | Path | None = None) -> Path:
    target = Path(path) if path else MANIFEST_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return target


def entries_for_room(room: object, manifest: dict | None = None) -> list[dict]:
    manifest = manifest if isinstance(manifest, dict) else load_manifest()
    rooms = manifest.get("rooms") or {}
    raw = rooms.get(room_key(room)) or []
    return [entry for entry in raw if isinstance(entry, dict)]


def _resolve_file(entry: dict, prop_dir: Path) -> Path | None:
    rel = str(entry.get("file") or "").strip()
    if not rel:
        return None
    path = Path(rel)
    if not path.is_absolute():
        path = prop_dir / rel
    if path.exists():
        return path
    # A .gltf that never landed next to its .bin is worse than no prop at all.
    return None


def plan(
    room: object,
    manifest: dict | None = None,
    limit: int | None = None,
    seed: str = "",
    prop_dir: str | Path | None = None,
    extra: list[dict] | None = None,
    room_min: tuple[float, float] | None = None,
    room_max: tuple[float, float] | None = None,
) -> list[dict]:
    """Where each downloaded prop goes for one room.

    Returns dicts of {path, title, location(x, y, z), yaw, target_height, source,
    licence, attribution}. Missing files are skipped, never raised.
    """
    base = Path(prop_dir) if prop_dir else PROP_DIR
    entries = list(entries_for_room(room, manifest)) + [e for e in (extra or []) if isinstance(e, dict)]
    placements: list[dict] = []
    used_anchors: set[str] = set()
    free_anchors = list(ANCHOR_ORDER)
    anchors = anchors_for(room_min, room_max)

    for index, entry in enumerate(entries):
        if limit is not None and len(placements) >= int(limit):
            break
        path = _resolve_file(entry, base)
        if path is None:
            continue

        anchor = str(entry.get("anchor") or "").strip().lower()
        if anchor not in anchors:
            anchor = next((a for a in free_anchors if a not in used_anchors), "")
            if not anchor:
                # Stage is full: stack the rest behind the back row.
                anchor = "back_center"
        used_anchors.add(anchor)
        ax, ay = anchors[anchor]

        # Spread props that share an anchor so they never sit inside each other.
        spread = 0.0
        if anchor in ("back_center", "mid_left", "mid_right"):
            spread = (_stable_unit(seed, path.name, "x") - 0.5) * 2.2
        jitter_y = (_stable_unit(seed, path.name, "y") - 0.5) * 1.4
        jitter_x = (_stable_unit(seed, path.name, "xj") - 0.5) * 0.6

        yaw = entry.get("yaw")
        if yaw is None:
            yaw = round((_stable_unit(seed, path.name, "yaw") - 0.5) * 70.0, 1)
        try:
            target_height = float(entry.get("target_height") or DEFAULT_TARGET_HEIGHT)
        except (TypeError, ValueError):
            target_height = DEFAULT_TARGET_HEIGHT

        placements.append({
            "path": str(path),
            "title": str(entry.get("title") or path.stem),
            "location": (round(ax + spread + jitter_x, 2), round(ay + jitter_y, 2), 0.0),
            "yaw": float(yaw),
            "target_height": max(0.25, min(18.0, target_height)),
            "source": str(entry.get("source") or ""),
            "licence": str(entry.get("licence") or ""),
            "attribution": entry.get("attribution"),
            "anchor": anchor,
            "order": index,
        })
    return placements


def attribution_lines(manifest: dict | None = None) -> list[str]:
    """Every CC-BY model that needs a credit, as ready-to-paste lines."""
    manifest = manifest if isinstance(manifest, dict) else load_manifest()
    lines: list[str] = []
    seen: set[str] = set()
    for entries in (manifest.get("rooms") or {}).values():
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            text = entry.get("attribution")
            if text and text not in seen:
                seen.add(text)
                lines.append(str(text))
    return lines


def summary(manifest: dict | None = None) -> str:
    manifest = manifest if isinstance(manifest, dict) else load_manifest()
    rooms = manifest.get("rooms") or {}
    if not rooms:
        return "no background props downloaded yet"
    total = sum(len(v or []) for v in rooms.values())
    provider = manifest.get("provider") or "unknown"
    return f"{total} props across {len(rooms)} rooms (source: {provider})"


if __name__ == "__main__":
    manifest = load_manifest()
    print(summary(manifest))
    for key in sorted((manifest.get("rooms") or {})):
        placements = plan(key, manifest, seed="preview")
        print(f"\n{key}: {len(placements)} placed")
        for item in placements:
            print(f"  {item['title']:<28} {item['anchor']:<12} "
                  f"{item['location']}  h={item['target_height']}m  yaw={item['yaw']}")
    credits = attribution_lines(manifest)
    if credits:
        print("\nattribution required:")
        for line in credits:
            print(" ", line)
