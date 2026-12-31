#!/usr/bin/env python3
"""cast_roles.py - give every character in the library a job in the video.

The renderer already knows how to draw every character published in
assets/characters/registry.json (see scripts/import_foundry_assets.py). What it
could not do was decide *which* character plays *which* part. This module adds
that layer:

    MAIN CHARACTER, BEST FRIEND, CRUSH, RIVAL, MENTOR, SIDEKICK, EXTRA, ...

An episode names roles instead of character ids:

    "cast": {
      "MAIN":       "zane_frost",
      "BESTFRIEND": "pax_brooks",
      "CRUSH":      "queenie"
    }

    {"id": "MAIN", "slot": "center", "action": "talk"}
    {"id": "CRUSH", "slot": "right",  "action": "idle"}

Every shot then resolves to the same actor for that role, for the whole video.
Role names are case-insensitive, and the old names (ZANE / JAKE / MAYA / VEX /
DOC) keep working as aliases, so nothing that rendered before changes.

Command line (no Blender needed):

    python3 cast_roles.py --list
    python3 cast_roles.py --auto --seed "The Mystery Note" --write
    python3 cast_roles.py --assign MAIN=zane_frost --assign CRUSH=queenie --write
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REGISTRY_PATH = BASE_DIR / "assets" / "characters" / "registry.json"
CAST_PATH = BASE_DIR / "assets" / "characters" / "cast.json"

# Roles in the order they are auto-cast (the leads get first pick).
# (role id, on-screen title, aliases that also mean this role)
ROLE_TABLE: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("MAIN", "Main Character", ("ZANE", "HERO", "LEAD", "MAIN_CHARACTER", "MAIN CHARACTER", "PROTAGONIST")),
    ("BESTFRIEND", "Best Friend", ("JAKE", "BEST_FRIEND", "BEST FRIEND", "BESTIE", "FRIEND", "BFF")),
    ("CRUSH", "Crush", ("MAYA", "LOVE_INTEREST", "LOVE INTEREST", "CRUSH_INTEREST", "GIRLFRIEND")),
    ("RIVAL", "Rival", ("VEX", "BULLY", "ENEMY", "ANTAGONIST", "NEMESIS")),
    ("MENTOR", "Mentor", ("DOC", "TEACHER", "COACH", "GUIDE")),
    ("SIDEKICK", "Sidekick", ("SIDE_KICK", "SIDE KICK", "BUDDY", "ROBIN")),
    ("EXTRA", "Background Extra", ("NPC", "CROWD", "STUDENT", "BYSTANDER")),
    ("TITAN", "Giant", ("GIANT", "MONSTER")),
    ("ENTITY", "Entity", ("SHADOW", "GHOST", "PHANTOM")),
)

ROLE_ORDER = tuple(role for role, _title, _aliases in ROLE_TABLE)
# Giant and Entity are special rigs, not library people: auto-cast skips them.
AUTO_ROLES = tuple(role for role in ROLE_ORDER if role not in ("TITAN", "ENTITY"))
ROLE_TITLES = {role: title for role, title, _aliases in ROLE_TABLE}

# The locked built-in cast, used whenever an episode does not cast the role.
# This is what keeps old episodes byte-for-byte identical.
DEFAULT_ACTORS: dict[str, str] = {
    "MAIN": "ZANE",
    "BESTFRIEND": "JAKE",
    "CRUSH": "MAYA",
    "RIVAL": "VEX",
    "MENTOR": "DOC",
    "SIDEKICK": "",
    "EXTRA": "",
    "TITAN": "TITAN",
    "ENTITY": "ENTITY",
}

# Character ids the renderer can build with no registry at all.
BUILTIN_IDS = frozenset({"ZANE", "JAKE", "MAYA", "VEX", "DOC", "TITAN", "ENTITY"})


def _role_index() -> dict[str, str]:
    index: dict[str, str] = {}
    for role, _title, aliases in ROLE_TABLE:
        index[role] = role
        index[role.replace("_", " ")] = role
        for alias in aliases:
            index[alias] = role
    return index


ROLE_INDEX = _role_index()


def role_for_token(token: object) -> str | None:
    """Return the canonical role a cast token names, or None."""
    key = " ".join(str(token or "").replace("-", " ").replace("_", " ").split()).upper()
    if not key:
        return None
    if key in ROLE_INDEX:
        return ROLE_INDEX[key]
    squashed = key.replace(" ", "_")
    return ROLE_INDEX.get(squashed)


def _stable_hash(seed: str, key: str) -> str:
    return hashlib.sha256((seed + "|" + key).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ library ----

def load_library(registry_path: str | os.PathLike | None = None) -> dict[str, dict]:
    """id -> registry entry, for every character the Foundry published.

    The library size is whatever registry.json says; 16 today, 288 tomorrow,
    the casting code below does not care.
    """
    path = Path(registry_path) if registry_path else REGISTRY_PATH
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    entries = data.get("characters", []) if isinstance(data, dict) else data
    library: dict[str, dict] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("id") or "").strip()
        if cid:
            library[cid] = entry
    return library


def library_index(library: dict[str, dict] | None = None) -> dict[str, str]:
    """Case/space-insensitive name -> character id."""
    library = library if library is not None else load_library()
    index: dict[str, str] = {}
    for cid, entry in library.items():
        index[cid.upper()] = cid
        index[cid.replace("_", " ").upper()] = cid
        name = str(entry.get("name") or "").strip()
        if name:
            index[name.upper()] = cid
    return index


# --------------------------------------------------------------- voices ----
# Every published character needs a voice of their own, otherwise the whole
# library collapses onto the narrator. Kokoro ships these US English voices.
KOKORO_FEMALE = (
    "af_heart", "af_bella", "af_nicole", "af_aoede", "af_kore", "af_sarah",
    "af_nova", "af_sky", "af_jessica", "af_river", "af_alloy",
)
KOKORO_MALE = (
    "am_fenrir", "am_puck", "am_michael", "am_echo", "am_eric", "am_liam",
    "am_onyx", "am_adam", "am_santa",
)
EDGE_FEMALE = (
    "en-US-AriaNeural", "en-US-AvaNeural", "en-US-JennyNeural",
    "en-US-EmmaNeural", "en-US-MichelleNeural", "en-US-AnaNeural",
)
EDGE_MALE = (
    "en-US-BrianNeural", "en-US-AndrewNeural", "en-US-GuyNeural",
    "en-US-EricNeural", "en-US-ChristopherNeural", "en-US-RogerNeural",
)


def _voice_hash(character_id: str, salt: str) -> int:
    return int(hashlib.sha256(f"{character_id}|{salt}".encode("utf-8")).hexdigest()[:8], 16)


def voice_for(character_id: str, entry: dict | None = None) -> dict:
    """A stable voice for any character, derived from their id and build.

    Two characters can share a Kokoro voice once the pool runs out, but the
    speed offset keeps them from sounding identical, and the choice never
    changes between runs.
    """
    cid = str(character_id or "").strip()
    entry = entry if isinstance(entry, dict) else {}
    build = character_build(entry).lower()
    female = build == "female"
    if not build:
        # No build on the record: split the library roughly 50/50 by hash.
        female = _voice_hash(cid, "gender") % 2 == 0
    kokoro = KOKORO_FEMALE if female else KOKORO_MALE
    edge = EDGE_FEMALE if female else EDGE_MALE
    ki = _voice_hash(cid, "kokoro") % len(kokoro)
    ei = _voice_hash(cid, "edge") % len(edge)
    # -4% .. +6% around the voice's own pace, in 2% steps.
    speed = round(0.96 + (_voice_hash(cid, "speed") % 6) * 0.02, 3)
    return {
        "kokoro_voice": kokoro[ki],
        "kokoro_speed": speed,
        "edge_voices": [edge[ei], *[v for v in edge if v != edge[ei]]],
        "prosody": ("+0%", "+0Hz"),
        "build": build or "unknown",
    }


def character_build(entry: dict) -> str:
    """'female' / 'male' / '' from a registry entry, whichever field carries it."""
    render = entry.get("render") or {}
    build = render.get("build") or entry.get("build")
    if not build:
        outfit = entry.get("outfit") or {}
        build = (outfit.get("body") or {}).get("build")
    return str(build or "").strip().lower()


def character_summary(entry: dict) -> str:
    parts = []
    style = entry.get("body_style") or (entry.get("render") or {}).get("body_style")
    if style:
        parts.append(str(style))
    build = character_build(entry)
    if build:
        parts.append(build)
    outfit = entry.get("outfit") or {}
    shirt = outfit.get("shirt") or {}
    if shirt.get("type"):
        parts.append(str(shirt["type"]))
    return ", ".join(parts)


# ---------------------------------------------------------------- cast book ----

class CastBook:
    """Which character fills which role, for one video."""

    def __init__(
        self,
        library: dict[str, dict] | None = None,
        assignments: dict | None = None,
        seed: str = "",
        titles: dict | None = None,
    ):
        self.library = library if library is not None else load_library()
        self._index = library_index(self.library)
        self.seed = str(seed or "")
        self.roles: dict[str, str] = {}
        self.titles: dict[str, str] = dict(titles or {})
        for raw_role, value in (assignments or {}).items():
            role = role_for_token(raw_role)
            if role is None:
                continue
            char_id = self._character_from_value(value)
            if char_id:
                self.roles[role] = char_id

    # -- construction -------------------------------------------------------
    def _character_from_value(self, value: object) -> str:
        """Accept 'zane_frost', {'id': ...}, {'character': ...} or a role alias."""
        if isinstance(value, dict):
            for key in ("character", "character_id", "id", "actor", "who"):
                if value.get(key):
                    return self._character_from_value(value[key])
            return ""
        token = str(value or "").strip()
        if not token:
            return ""
        found = self._index.get(token.upper()) or self._index.get(
            " ".join(token.replace("_", " ").split()).upper()
        )
        if found:
            return found
        # A raw id that is not in the library (built-ins, or a character that has
        # not been exported yet) is kept as given so the renderer can decide.
        if token.upper() in BUILTIN_IDS:
            return token
        return token

    # -- auto casting -------------------------------------------------------
    def _candidates(self, role: str) -> list[str]:
        ids = sorted(self.library)
        if not ids:
            return []
        ordered = sorted(ids, key=lambda cid: _stable_hash(self.seed, role + ":" + cid))
        if role == "CRUSH":
            female = [cid for cid in ordered if character_build(self.library[cid]) == "female"]
            if female:
                ordered = female + [cid for cid in ordered if cid not in female]
        elif role in ("MAIN", "BESTFRIEND", "RIVAL", "MENTOR", "SIDEKICK"):
            male = [cid for cid in ordered if character_build(self.library[cid]) == "male"]
            if male:
                ordered = male + [cid for cid in ordered if cid not in male]
        return ordered

    def auto(self, roles: list[str] | None = None) -> "CastBook":
        """Fill every unassigned role with a stable pick from the library."""
        used = {cid.upper() for cid in self.roles.values()}
        for role in (roles or AUTO_ROLES):
            if self.roles.get(role):
                continue
            pick = ""
            for cid in self._candidates(role):
                if cid.upper() not in used:
                    pick = cid
                    break
            if not pick:
                pick = DEFAULT_ACTORS.get(role, "")
            if pick:
                self.roles[role] = pick
                used.add(pick.upper())
        return self

    # -- lookups ------------------------------------------------------------
    def actor_for(self, role: str) -> str:
        role = role_for_token(role) or role
        assigned = self.roles.get(role)
        if assigned:
            return assigned
        fallback = DEFAULT_ACTORS.get(role, "")
        if fallback:
            return fallback
        # Nothing assigned and no locked actor: pick one now, stably.
        picks = self._candidates(role)
        if picks:
            self.roles[role] = picks[0]
            return picks[0]
        return "ZANE"

    def resolve(self, token: object) -> str:
        """Cast token -> character id the renderer can build."""
        role = role_for_token(token)
        if role is not None:
            return self.actor_for(role)
        text = str(token or "").strip()
        if not text:
            return self.actor_for("MAIN")
        found = self._index.get(text.upper()) or self._index.get(
            " ".join(text.replace("_", " ").split()).upper()
        )
        if found:
            return found
        if text.upper() in BUILTIN_IDS:
            return text
        return self.actor_for("MAIN")

    def role_of(self, token: object) -> str:
        role = role_for_token(token)
        if role:
            return role
        actor = self.resolve(token)
        for role_id in ROLE_ORDER:
            if self.roles.get(role_id) == actor:
                return role_id
        for role_id, actor_id in DEFAULT_ACTORS.items():
            if actor_id and actor_id.upper() == actor.upper():
                return role_id
        return ""

    def title_of(self, token: object) -> str:
        role = self.role_of(token)
        if not role:
            return ""
        return self.titles.get(role) or ROLE_TITLES.get(role, role.title())

    def describe(self) -> str:
        lines = []
        for role in ROLE_ORDER:
            actor = self.roles.get(role) or DEFAULT_ACTORS.get(role, "")
            if not actor:
                continue
            title = self.titles.get(role) or ROLE_TITLES.get(role, role)
            name = str((self.library.get(actor) or {}).get("name") or actor)
            lines.append(f"  {title:<18} {name}  ({actor})")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "seed": self.seed,
            "roles": {role: actor for role, actor in self.roles.items() if actor},
            "titles": {role: (self.titles.get(role) or ROLE_TITLES.get(role, role)) for role in self.roles},
            "library_size": len(self.library),
        }


def load_cast_file(path: str | os.PathLike | None = None) -> dict:
    """Read a cast book from JSON. Missing file -> {} (nothing is cast)."""
    target = Path(path) if path else CAST_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[cast] could not read {target}: {exc}")
        return {}
    if not isinstance(data, dict):
        return {}
    # Accept both {"roles": {...}} and a flat {"MAIN": "id"} book.
    roles = data.get("roles") if isinstance(data.get("roles"), dict) else data
    titles = data.get("titles") if isinstance(data.get("titles"), dict) else {}
    return {"roles": roles, "titles": titles, "seed": data.get("seed", "")}


def build_book(
    story: dict | None = None,
    cast_file: str | os.PathLike | None = None,
    overrides: dict | None = None,
    library: dict[str, dict] | None = None,
) -> CastBook:
    """Assemble the cast book for one episode.

    Precedence, lowest to highest: assets/characters/cast.json, the episode's own
    "cast" block, then explicit CLI --cast overrides.
    """
    library = library if library is not None else load_library()
    story = story if isinstance(story, dict) else {}
    file_book = load_cast_file(cast_file)
    story_cast = story.get("cast") if isinstance(story.get("cast"), dict) else {}

    merged: dict = {}
    titles: dict = {}
    seed = ""

    if isinstance(file_book.get("roles"), dict):
        merged.update(file_book["roles"])
    titles.update(file_book.get("titles") or {})
    seed = str(file_book.get("seed") or "")

    story_roles = story_cast.get("roles") if isinstance(story_cast.get("roles"), dict) else story_cast
    for key, value in (story_roles or {}).items():
        if isinstance(value, dict) and value.get("title"):
            titles[role_for_token(key) or key] = str(value["title"])
        merged[key] = value.get("character") if isinstance(value, dict) and value.get("character") else value
    if story_cast.get("seed"):
        seed = str(story_cast["seed"])

    merged.update(overrides or {})
    if not seed:
        seed = str(story.get("title") or "")

    return CastBook(library=library, assignments=merged, seed=seed, titles=titles)


def apply_roles_to_story(story: dict, book: CastBook | None = None) -> dict:
    """Rewrite every shot so it names real characters, and record the role book.

    Shot cast members may use "id" or "role"; both are resolved. Each resolved
    member gains "role" and "role_title" so the manifest, the renderer and any
    preview can say who is playing what.
    """
    if not isinstance(story, dict):
        return story
    book = book or build_book(story)
    shots = story.get("shots")
    if isinstance(shots, list):
        for shot in shots:
            if not isinstance(shot, dict):
                continue
            raw_cast = shot.get("cast")
            if isinstance(raw_cast, list):
                for member in raw_cast:
                    if not isinstance(member, dict):
                        continue
                    token = member.get("id") or member.get("role") or ""
                    actor = book.resolve(token)
                    role = book.role_of(token) or book.role_of(actor)
                    member["id"] = actor
                    if role:
                        member["role"] = role
                        title = book.title_of(role)
                        if title:
                            member["role_title"] = title
            speaker = shot.get("speaker")
            if speaker and str(speaker).strip().upper() != "NARRATOR":
                role = book.role_of(speaker)
                shot["speaker"] = book.resolve(speaker)
                if role:
                    shot["speaker_role"] = role
    story["cast_roles"] = book.to_dict()
    return story


# --------------------------------------------------------------------- CLI ----

def _print_library(library: dict[str, dict], book: CastBook | None = None) -> None:
    print(f"character library: {len(library)} published characters")
    cast_by_actor = {}
    if book:
        for role, actor in book.roles.items():
            cast_by_actor[actor.upper()] = role
    for cid in sorted(library):
        entry = library[cid]
        role = cast_by_actor.get(cid.upper())
        tag = f"  <- {ROLE_TITLES.get(role, role)}" if role else ""
        print(f"  {cid:<22} {str(entry.get('name') or ''):<24} {character_summary(entry):<28}{tag}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Role-based casting for Roblox-dev-pln episodes")
    p.add_argument("--list", action="store_true", help="list the character library and current roles")
    p.add_argument("--auto", action="store_true", help="auto-cast every empty role from the library")
    p.add_argument("--seed", default="", help="seed for auto-casting (default: cast.json seed)")
    p.add_argument("--assign", action="append", default=[], metavar="ROLE=ID",
                   help="assign a character to a role, e.g. --assign MAIN=zane_frost")
    p.add_argument("--write", action="store_true", help=f"save the book to {CAST_PATH.name}")
    p.add_argument("--cast-file", default=None, help="cast book to read (default assets/characters/cast.json)")
    args = p.parse_args(argv)

    library = load_library()
    existing = load_cast_file(args.cast_file)
    overrides: dict = {}
    for item in args.assign:
        if "=" not in item:
            print(f"[cast] ignoring --assign {item!r} (expected ROLE=id)")
            continue
        role, cid = item.split("=", 1)
        overrides[role.strip()] = cid.strip()

    book = CastBook(
        library=library,
        assignments={**(existing.get("roles") or {}), **overrides},
        seed=args.seed or str(existing.get("seed") or ""),
        titles=existing.get("titles") or {},
    )
    if args.auto or not book.roles:
        book.auto()

    if args.list:
        _print_library(library, book)
    print("\ncast:")
    print(book.describe() or "  (nothing cast)")
    if not args.write:
        return 0

    if args.write:
        CAST_PATH.parent.mkdir(parents=True, exist_ok=True)
        CAST_PATH.write_text(json.dumps(book.to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"\n[cast] wrote {CAST_PATH.relative_to(BASE_DIR)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
