#!/usr/bin/env python3
"""
make_episode.py - Automated Headless Blender 3D "What If..." Episode Builder.
Runs in standard Python (NO bpy import) and calls blender_scene.py inside Blender.
"""
from __future__ import annotations

import argparse
import copy
import asyncio
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
import warnings
import wave
from pathlib import Path
from typing import Literal, get_args

import numpy as np
import effects
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageChops, ImageStat

# ---------- CONFIG ----------
# Composition reference size: all overlay/UI pixel values are authored for 720p
# and then scaled to the chosen output resolution.
REF_W, REF_H = 1280, 720
W, H = REF_W, REF_H          # live output resolution (set from --out-res in main)
_UI = 1.0                    # UI/effect scale factor = H / REF_H
OUT_RES_PRESETS = {
    "720p": (1280, 720),
    "vertical": (720, 1280),      # 9:16 shorts
    "vertical1080": (1080, 1920),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "4k": (3840, 2160),
    "vertical4k": (2160, 3840),
    "8k": (7680, 4320),
    "vertical8k": (4320, 7680),
}
DEFAULT_OUT_RES = "720p"
OUT_FPS = 24
SR = 44100
DEFAULT_PRESET = "balanced"
QUALITY_PRESETS = {
    "fast": {
        "desc": "Fastest 10-12 min run (960x540 upscaled+sharpened @ 8 fps)",
        "engine": "workbench",
        "render_fps": 8,
        "scale": 75,
        "img_format": "JPEG",
        "aa": "FXAA",
        "jpeg_quality": 88,
        "ffmpeg_preset": "veryfast",
        "ffmpeg_crf": 19,
    },
    "balanced": {
        "desc": "Best balance of look & speed (1024x576 upscaled+sharpened @ 10 fps)",
        "engine": "workbench",
        "render_fps": 10,
        "scale": 80,
        "img_format": "JPEG",
        "aa": "FXAA",
        "jpeg_quality": 92,
        "ffmpeg_preset": "medium",
        "ffmpeg_crf": 17,
    },
    "sharp": {
        "desc": "Sharpest edges & motion (native size, FXAA @ 12 fps)",
        "engine": "workbench",
        "render_fps": 12,
        "scale": 100,
        "img_format": "JPEG",
        "aa": "FXAA",
        "jpeg_quality": 95,
        "ffmpeg_preset": "medium",
        "ffmpeg_crf": 16,
    },
    "shorts": {
        "desc": "Vertical shorts: 1080x1920 native, every one of the 24 fps drawn (no blended ghosts)",
        "engine": "workbench",
        "render_fps": 24,
        "scale": 100,
        "img_format": "JPEG",
        "aa": "8",
        "jpeg_quality": 95,
        "ffmpeg_preset": "medium",
        "ffmpeg_crf": 15,
        "out_res": "1080p",
    },
    "shorts8k": {
        "desc": "Vertical master: 4320x7680 native H.265, 24 fps. 16x the pixels of shorts: wants 16+ cores and 128 GB",
        "engine": "workbench",
        "render_fps": 24,
        "scale": 100,
        "img_format": "JPEG",
        "aa": "FXAA",
        "jpeg_quality": 95,
        "ffmpeg_preset": "fast",
        "ffmpeg_crf": 21,
        "out_res": "8k",
    },
    "long": {
        "desc": "13-17 min episodes: 1280x720 native FXAA @ 8 fps -> 24 fps, JPEG 92",
        "engine": "workbench",
        "render_fps": 8,
        "scale": 100,
        "img_format": "JPEG",
        "aa": "FXAA",
        "jpeg_quality": 92,
        "ffmpeg_preset": "veryfast",
        "ffmpeg_crf": 18,
    },
    "youtube": {
        "desc": "Upload grade: 1080p native, PNG frames, 8x MSAA @ 12 fps -> smooth 24 fps",
        "engine": "workbench",
        "render_fps": 12,
        "scale": 100,
        "img_format": "PNG",
        "aa": "8",
        "jpeg_quality": 95,
        "ffmpeg_preset": "medium",
        "ffmpeg_crf": 15,
        "out_res": "1080p",
    },
}
_MOOD_LUT_CACHE: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}
_VIGNETTE_CACHE: dict[tuple[int, int, str], tuple[np.ndarray, np.ndarray]] = {}
EDGE_TIMEOUT_SEC = 30.0
KOKORO_REPO_ID = "hexgrad/Kokoro-82M"
RESAMPLE_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

BASE_DIR = Path(__file__).parent.resolve()
BLENDER_SCRIPT = BASE_DIR / "blender_scene.py"
import nightlight  # noqa: E402
import staging  # noqa: E402

BUILD_DIR = BASE_DIR / "build"
OUT_DIR = BASE_DIR / "output"
MUSIC_DIR = BASE_DIR / "music"
AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".m4a", ".flac")
IMAGE_EXTS = (".png", ".jpg", ".jpeg")

RoomId = Literal[
    "bedroom_window", "city_street", "lab_interior", "classroom",
    "hallway", "rooftop", "alleyway", "subway_platform",
    # new fully dressed sets (see ROOM_BUILDERS in blender_scene.py)
    "hospital", "police_station", "shop", "park", "office", "house",
    # legacy alias used by episodes/01-mystery-note.json; the normaliser folds it
    # into "classroom", and blender_scene resolves it to the same builder.
    "classroom_wide",
    # the village world (see build_medieval_town / build_cottage)
    "medieval_town", "cottage",
]
MoodId = Literal[
    "storm", "night_neon", "morning", "day", "sunset", "lab_alert", "gold_epic",
    # new cinematic lighting moods (see LIGHT_PRESETS in blender_scene.py)
    "classroom_day", "indoor_warm", "horror", "reveal",
]
CameraId = Literal[
    "wide_push", "low_hero", "over_shoulder", "closeup_face",
    "dutch_twist", "orbit_left", "orbit_right", "whip_pan",
    "title_wide", "montage_snap", "street_reveal",
    # new cinematic camera moves
    "establishing", "medium_dialogue", "tracking", "pan", "reveal",
    "reaction", "slow_zoom",
]
CastId = Literal["ZANE", "JAKE", "MAYA", "VEX", "DOC", "TITAN", "ENTITY"]
SlotId = Literal[
    "door_left", "door_right", "door_far_left", "door_far_right", "door_barn", "door",
    "center", "left", "right", "window_outside", "titan_far",
    "back_center", "pod", "left_seat", "right_seat",
]
ActionId = Literal[
    "idle", "talk", "shock", "wave", "point", "reach",
    "cheer", "walk", "sit", "loom", "float",
]
EyeId = Literal["open", "worried", "happy", "shock", "angry", "smug"]
EntityVariant = Literal["", "storm", "solar", "ocean", "crimson", "shadow"]
SpeakerId = Literal["NARRATOR", "ZANE", "JAKE", "MAYA", "VEX", "DOC"]
BeatId = Literal["normal", "dramatic", "hype", "title", "list", "fast", "twist", "punchline", "shock"]
SfxId = Literal[
    "", "whoosh", "boom", "thunder", "stone", "chime",
    "riser", "alarm", "ding", "pop", "comic_boop", "bell",
]

VALID_ROOMS = frozenset(get_args(RoomId))
VALID_MOODS = frozenset(get_args(MoodId))
VALID_CAMERAS = frozenset(get_args(CameraId))
VALID_CAST_IDS = frozenset(get_args(CastId))
VALID_SLOTS = frozenset(get_args(SlotId))
VALID_ACTIONS = frozenset(get_args(ActionId))
VALID_EYES = frozenset(get_args(EyeId))
VALID_VARIANTS = frozenset(get_args(EntityVariant))
VALID_BEATS = frozenset(get_args(BeatId))
VALID_SFX = frozenset(get_args(SfxId))

DARK_MOODS = {"storm", "night_neon", "lab_alert", "gold_epic"}
BRIGHT_MOODS = {"morning", "day"}

VOICE_PROFILES = {
    "NARRATOR": {
        "edge_voices": [
            "en-US-AndrewNeural", "en-US-BrianNeural",
            "en-US-ChristopherNeural", "en-US-GuyNeural", "en-US-EricNeural",
        ],
        "kokoro_voice": "am_michael",
        "kokoro_speed": {
            "normal": 1.08, "dramatic": 1.00, "hype": 1.14, "title": 1.05,
            "list": 1.18, "twist": 0.96, "punchline": 0.97, "fast": 1.15, "shock": 1.12,
        },
        "prosody": {
            "normal": ("+6%", "-2Hz"), "dramatic": ("+0%", "-4Hz"), "hype": ("+10%", "+1Hz"),
            "title": ("+6%", "-1Hz"), "list": ("+12%", "-1Hz"), "twist": ("-2%", "-4Hz"),
            "punchline": ("-3%", "-2Hz"), "fast": ("+11%", "+0Hz"), "shock": ("+10%", "+4Hz"),
        },
    },
    "ZANE": {
        "edge_voices": ["en-US-BrianNeural", "en-US-AndrewNeural", "en-US-GuyNeural"],
        "kokoro_voice": "am_fenrir",
        "kokoro_speed": {"normal": 1.08, "shock": 1.15, "dramatic": 1.02, "punchline": 1.05},
        "prosody": {
            "normal": ("+6%", "+4Hz"), "shock": ("+12%", "+8Hz"),
            "dramatic": ("+2%", "+2Hz"), "punchline": ("+4%", "+3Hz"),
        },
    },
    "MAYA": {
        "edge_voices": ["en-US-AriaNeural", "en-US-AvaNeural", "en-US-JennyNeural", "en-US-EmmaNeural"],
        "kokoro_voice": "af_heart",
        "kokoro_speed": {"normal": 1.10, "shock": 1.15, "punchline": 1.12, "dramatic": 1.02},
        "prosody": {
            "normal": ("+8%", "+2Hz"), "shock": ("+12%", "+6Hz"),
            "punchline": ("+10%", "+5Hz"), "dramatic": ("+2%", "+0Hz"),
        },
    },
    "JAKE": {
        "edge_voices": ["en-US-GuyNeural", "en-US-EricNeural", "en-US-RogerNeural"],
        "kokoro_voice": "am_puck",
        "kokoro_speed": {"normal": 1.10, "shock": 1.16, "punchline": 1.08},
        "prosody": {"normal": ("+8%", "+2Hz"), "shock": ("+14%", "+5Hz"), "punchline": ("+6%", "+2Hz")},
    },
    "DOC": {
        "edge_voices": ["en-US-ChristopherNeural", "en-US-RogerNeural", "en-US-EricNeural"],
        "kokoro_voice": "am_onyx",
        "kokoro_speed": {"normal": 0.98, "dramatic": 0.93, "shock": 1.06},
        "prosody": {"normal": ("-2%", "-4Hz"), "dramatic": ("-6%", "-6Hz"), "shock": ("+6%", "+0Hz")},
    },
    "VEX": {
        "edge_voices": ["en-US-EricNeural", "en-US-GuyNeural"],
        "kokoro_voice": "am_eric",
        "kokoro_speed": {"normal": 1.04, "shock": 1.12, "punchline": 1.02},
        "prosody": {"normal": ("+2%", "-3Hz"), "shock": ("+10%", "+2Hz")},
    },
}
SPEAKER_ALIASES = {
    "KAI": "ZANE", "MAIN": "ZANE", "HERO": "ZANE",
    "JAX": "JAKE", "LEO": "JAKE", "BESTFRIEND": "JAKE", "BEST_FRIEND": "JAKE", "FRIEND": "JAKE",
    "NOVA": "MAYA", "MIA": "MAYA", "CRUSH": "MAYA", "GIRL": "MAYA",
    "SCIENTIST": "DOC", "TEACHER": "DOC",
    "RIVAL": "VEX", "BULLY": "VEX",
}
SPEAKER_COLORS = {
    "ZANE": (150, 120, 255),
    "MAYA": (255, 150, 190),
    "JAKE": (255, 90, 90),
    "DOC": (122, 232, 180),
}
_KOKORO_PIPELINES: dict[str, object] = {}
_KOKORO_FAILED: dict[str, Exception] = {}
_TORCH_JIT_PATCHED = False
_FONT_CACHE: dict[tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


# ---------- UTILITIES ----------
def log(msg: str) -> None:
    print(msg, flush=True)


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def ease_out_back(u: float, overshoot: float = 1.35) -> float:
    u = clamp(u, 0.0, 1.0)
    t = u - 1.0
    return 1.0 + (overshoot + 1.0) * (t ** 3) + overshoot * (t ** 2)


def _patch_torch_jit_script() -> bool:
    """Eager-mode shim when torch.jit exists without .script."""
    global _TORCH_JIT_PATCHED
    if _TORCH_JIT_PATCHED:
        return True
    try:
        import torch
    except ImportError:
        return False
    jit = getattr(torch, "jit", None)
    if jit is not None and not hasattr(jit, "script"):
        def _eager_script(obj=None, *args, **kwargs):
            return (lambda fn: fn) if obj is None else obj

        jit.script = _eager_script  # type: ignore[attr-defined]
        log(f"INFO: Applied eager-mode shim for missing torch.jit.script (torch={getattr(torch, '__version__', 'unknown')}).")
        _TORCH_JIT_PATCHED = True
        return True
    _TORCH_JIT_PATCHED = True
    return False


def check_bins(need_blender: bool = True, need_espeak: bool = False) -> None:
    if not shutil.which("ffmpeg"):
        sys.exit("ERROR: ffmpeg not found on PATH.")
    if need_blender and not shutil.which("blender"):
        sys.exit("ERROR: blender not found on PATH. Install Blender in your workflow/machine.")
    if need_espeak and not shutil.which("espeak-ng") and not shutil.which("espeak"):
        sys.exit("ERROR: espeak-ng not found on PATH (required by Kokoro / espeak).")


def check_kokoro_installed() -> None:
    if not shutil.which("espeak-ng") and not shutil.which("espeak"):
        sys.exit("ERROR: espeak-ng not found on PATH. Install with: sudo apt-get install -y espeak-ng")
    _patch_torch_jit_script()
    try:
        import kokoro  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError as exc:
        sys.exit(
            f"ERROR: Kokoro dependencies missing ({exc}).\n"
            'Install with: pip install "kokoro>=0.9.4" soundfile'
        )


_LIBRARY_INDEX: dict[str, str] | None = None
_LIBRARY: dict[str, dict] | None = None


def character_library() -> tuple[dict[str, dict], dict[str, str]]:
    """The published characters and a case-insensitive name -> id index."""
    global _LIBRARY, _LIBRARY_INDEX
    if _LIBRARY is None:
        try:
            import cast_roles as _cr
            _LIBRARY = _cr.load_library()
            _LIBRARY_INDEX = _cr.library_index(_LIBRARY)
        except Exception as exc:
            log(f"[voice] character library unavailable ({exc}); built-in voices only")
            _LIBRARY, _LIBRARY_INDEX = {}, {}
    return _LIBRARY, (_LIBRARY_INDEX or {})


def library_character(raw: str) -> str:
    """Resolve a speaker token to a published character id, or ''."""
    token = str(raw or "").strip()
    if not token:
        return ""
    library, index = character_library()
    if not library:
        return ""
    return index.get(token.upper()) or index.get(" ".join(token.replace("_", " ").split()).upper()) or ""


def resolve_speaker(raw: str) -> str:
    sp = str(raw or "NARRATOR").upper().strip()
    sp = SPEAKER_ALIASES.get(sp, sp)
    if sp in VOICE_PROFILES:
        return sp
    cid = library_character(raw)
    return cid or "NARRATOR"


def get_voice_settings(speaker: str, beat: str, narrator_voice: str = "") -> dict:
    sp = resolve_speaker(speaker)
    b = str(beat or "normal").lower().strip()
    if sp not in VOICE_PROFILES:
        # A published character speaks with their own voice, never the narrator's.
        library, _index = character_library()
        try:
            import cast_roles as _cr
            voice = _cr.voice_for(sp, library.get(sp))
        except Exception:
            voice = {"kokoro_voice": "am_puck", "kokoro_speed": 1.05,
                     "edge_voices": ["en-US-GuyNeural"], "prosody": ("+0%", "+0Hz")}
        speed = float(voice.get("kokoro_speed") or 1.0)
        beat_speed = {
            "dramatic": speed - 0.05, "shock": speed + 0.07, "hype": speed + 0.06,
            "twist": speed - 0.04, "punchline": speed + 0.02, "list": speed + 0.05,
            "fast": speed + 0.07, "title": speed, "normal": speed,
        }
        return {
            "speaker": sp,
            "beat": b if b in VALID_BEATS else "normal",
            "kokoro_voice": str(voice.get("kokoro_voice") or "am_puck"),
            "kokoro_speed": round(beat_speed.get(b, speed), 3),
            "edge_voices": list(voice.get("edge_voices") or ["en-US-GuyNeural"]),
            "prosody": tuple(voice.get("prosody") or ("+0%", "+0Hz")),
            "character_id": sp,
        }
    profile = VOICE_PROFILES[sp]
    k_voice = profile["kokoro_voice"]
    override = str(narrator_voice or "").strip()
    if sp == "NARRATOR" and override:
        k_voice = override
    return {
        "speaker": sp,
        "beat": b if b in VALID_BEATS else "normal",
        "kokoro_voice": k_voice,
        "kokoro_speed": profile["kokoro_speed"].get(b, profile["kokoro_speed"]["normal"]),
        "edge_voices": list(profile["edge_voices"]),
        "prosody": profile["prosody"].get(b, profile["prosody"]["normal"]),
    }


def load_font(size: int, heavy: bool = True):
    key = (int(size), bool(heavy))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    env_font = os.getenv("EPISODE_FONT_PATH", "").strip()
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    ordered = ([env_font] if env_font else [])
    if heavy:
        ordered.extend(p for p in candidates if "impact" in p.lower())
    ordered.extend(p for p in candidates if p not in ordered)
    font = None
    for path in ordered:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, size)
                break
            except OSError:
                pass
    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:
            font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def auto_pause_sec(shot: dict) -> float:
    raw_pause = shot.get("pause")
    if raw_pause is not None:
        try:
            p = float(raw_pause)
            if math.isfinite(p) and p > 0.0:
                return clamp(p, 0.05, 1.2)
        except (TypeError, ValueError):
            pass
    if str(shot.get("title_card", "")).strip():
        return 0.45
    beat = str(shot.get("beat", "")).lower().strip()
    return {
        "list": 0.11, "fast": 0.16, "shock": 0.30,
        "twist": 0.42, "title": 0.42, "punchline": 0.36,
    }.get(beat, 0.15 if len(str(shot.get("text", "")).split()) <= 4 else 0.22)


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ---- FOUNDRY_BRIDGE: published characters join the cast and the voice table ----
# Reads assets/characters/registry.json written by the Character Foundry.
# No-ops when the file is absent, so the script behaves exactly as before.
try:
    _foundry_registry = BASE_DIR / "assets" / "characters" / "registry.json"
    if _foundry_registry.exists():
        _foundry_data = json.loads(_foundry_registry.read_text(encoding="utf-8"))
        _foundry_entries = (
            _foundry_data.get("characters", []) if isinstance(_foundry_data, dict) else _foundry_data
        )
        _foundry_ids = set()
        for _entry in _foundry_entries or []:
            _cid = str(_entry.get("id") or "").strip().upper()
            _render = _entry.get("render") or {}
            if not _cid or not _render:
                continue
            _foundry_ids.add(_cid)
            # Every character gets their own voice, not a MAYA/JAKE clone.
            try:
                import cast_roles as _cr_voice
                _v = _cr_voice.voice_for(_cid, _entry)
            except Exception:
                _v = {}
            _base = float(_v.get("kokoro_speed") or 1.04)
            _beat_delta = {
                "normal": 0.0, "dramatic": -0.05, "hype": 0.06, "title": 0.0,
                "list": 0.05, "twist": -0.04, "punchline": 0.02, "fast": 0.07,
                "shock": 0.07,
            }
            VOICE_PROFILES.setdefault(_cid, {
                "edge_voices": list(_v.get("edge_voices") or ["en-US-GuyNeural"]),
                "kokoro_voice": str(_v.get("kokoro_voice") or "am_puck"),
                "kokoro_speed": {b: round(_base + d, 3) for b, d in _beat_delta.items()},
                "prosody": {b: tuple(_v.get("prosody") or ("+0%", "+0Hz")) for b in _beat_delta},
                "character_id": _cid,
            })
            SPEAKER_ALIASES.setdefault(_cid, _cid)
        VALID_CAST_IDS = frozenset(VALID_CAST_IDS | _foundry_ids)
        print("[foundry] " + str(len(_foundry_ids)) + " published characters are valid cast ids")
except Exception as _foundry_exc:
    print("[foundry] character registry not loaded:", _foundry_exc)


# ---- CAST_ROLES: role titles (main character / best friend / crush ...) ----
# cast_roles.py maps a role onto a character from assets/characters/registry.json
# and keeps that actor in the role for the whole video.
try:
    import cast_roles as _cast_roles
except Exception as _cast_exc:  # pragma: no cover - casting is optional
    _cast_roles = None
    print("[cast] role casting unavailable:", _cast_exc)


def parse_cast_overrides(values: list[str] | None) -> dict:
    """--cast MAIN=zane_frost,CRUSH=queenie -> {'MAIN': 'zane_frost', ...}"""
    overrides: dict = {}
    for raw in values or []:
        for chunk in str(raw).split(","):
            if "=" not in chunk:
                continue
            role, cid = chunk.split("=", 1)
            role = role.strip()
            cid = cid.strip()
            if role and cid:
                overrides[role] = cid
    return overrides


def cast_story_roles(
    story: dict,
    cast_file: str | None = None,
    overrides: dict | None = None,
    auto: bool = False,
) -> dict:
    """Resolve every role in a story to a real character. Safe no-op without the module."""
    if _cast_roles is None or not isinstance(story, dict):
        return story
    try:
        book = _cast_roles.build_book(story, cast_file=cast_file, overrides=overrides)
        if auto:
            book.auto()
        story = _cast_roles.apply_roles_to_story(story, book)
        if book.roles:
            log(f"Cast ({len(book.library)} characters available):")
            for line in book.describe().splitlines():
                log(line)
        else:
            log("Cast: no roles assigned, using the locked built-in trio")
    except Exception as exc:
        log(f"WARN: role casting skipped: {exc}")
    return story


# Every video takes place in the medieval village; WORLD=modern turns this off.
OUTDOOR_STORY_ROOMS = {"city_street", "park", "alleyway", "rooftop", "subway_platform", "medieval_town"}


def village_room(room: str) -> str:
    if os.getenv("WORLD", "medieval").strip().lower() == "modern":
        return room
    return "medieval_town" if room in OUTDOOR_STORY_ROOMS else "cottage"


def add_neighbour(cast: list[dict], shot_index: int) -> None:
    """In every third village shot a neighbour heads into or out of a house."""
    if shot_index % 2 or len(cast) > 2 or _cast_roles is None:
        return
    roles = _cast_roles.load_cast_file().get("roles") or {}
    cid = str(roles.get("EXTRA") or "").upper()
    if cid not in VALID_CAST_IDS or any(m["id"] == cid for m in cast):
        return
    door = ("door_left", "door_right")[(shot_index // 2) % 2]
    path = ("far_" + door[5:], door)
    if (shot_index // 4) % 2:
        path = path[::-1]
    cast.append({"id": cid, "slot": path[0], "to_slot": path[1], "action": "idle", "eyes": "happy"})


def direct_cameras(shots: list[dict]) -> None:
    """Film-style coverage for the village: establish each place, then cut closer. CINEMA=off keeps story cameras."""
    if os.getenv("CINEMA", "on").strip().lower() == "off":
        return
    last_room, turn = None, 0
    for i, shot in enumerate(shots):
        room, cast = shot["room"], shot["cast"]
        if room not in ("medieval_town", "cottage"):
            continue
        if shot["camera"] == "stage":  # already framed around what the line describes
            last_room = room
            continue
        walking = any(m.get("to_slot") for m in cast if m.get("action") != "idle" or len(cast) == 1)
        if room != last_room:
            camera, turn = ("title_wide" if i == 0 else "establishing"), 0
            if room == "cottage":
                camera = "wide_push"
        elif any(m.get("action") == "shock" or m.get("eyes") == "shock" for m in cast):
            camera = "closeup_face"
        elif walking:
            camera = "wide_push"
        else:
            cycle = ("medium_dialogue", "closeup_face", "montage_snap",
                     "over_shoulder" if len(cast) > 1 else "medium_dialogue")
            camera, turn = cycle[turn % 4], turn + 1
        shot["camera"], last_room = camera, room


TIME_WORDS = {
    "night": r"\b(night|nights|tonight|midnight|moon|moonlight|bedtime|after dark)\b",
    "sunset": r"\b(evening|dusk|sunset|twilight|nightfall)\b",
    "morning": r"\b(morning|dawn|sunrise|daybreak|woke|sunlight|first light|sun (?:rose|rises|came up))\b",
    "day": r"\b(noon|midday|afternoon|lunch)\b",
}
# colour multiplied over each finished frame
TIME_TINT = {"morning": (1.05, 1.0, 0.93), "day": (1.0, 1.0, 1.0),
             "sunset": (1.08, 0.85, 0.70), "night": nightlight.LAMPLIT}
TIME_FX = {"morning": [], "day": ["leaves.light.breeze"], "sunset": ["leaves.light.breeze", "dust.light"],
           "night": ["fireflies.medium"]}


def set_time_of_day(shots: list[dict]) -> None:
    """The light follows the story: evening lines look like evening until the story moves on."""
    found = []
    for shot in shots:
        text = str(shot.get("text", "")).lower()
        hits = [(m.start(), name) for name, pat in TIME_WORDS.items() for m in re.finditer(pat, text)]
        found.append(max(hits)[1] if hits else "")
    outs = [staging.lights_out(shot) for shot in shots]
    found = [said or ("night" if out is not None else "") for said, out in zip(found, outs)]
    now, dark = "day", False
    for i, (shot, said, out) in enumerate(zip(shots, found, outs)):
        shot["dark"], shot["lights_out"] = False, None
        if shot.get("flashback"):  # long ago, in its own light
            shot["time"], shot["mood"], shot["fx"] = "day", "day", []
            continue
        if not any(found):  # nothing said about time: let the day wear on by itself
            said = "sunset" if i >= len(shots) * 0.66 else "day"
        now = said or now
        if out is not None:
            now = "night"
        relit = re.search(r"\b(?:lit|light(?:s|ed)?|relit)\b (?:\w+ ){0,2}(?:lanterns?|lamps?)\b", str(shot.get("text", "")).lower())
        if now != "night" or relit:
            dark = False
        shot["dark"], shot["lights_out"] = dark, None if dark else out  # once out, they stay out until morning
        dark = dark or out is not None
        if shot["room"] not in ("medieval_town", "cottage"):
            continue
        shot["time"], shot["mood"] = now, "day"
        shot["fx"] = TIME_FX[now] if shot["room"] == "medieval_town" and not dark else []  # no fireflies when only the sky is left


def apply_time(img: Image.Image, before: str, now: str, k: float, lamps: list | None = None, moon: float = 0.0) -> Image.Image:
    """Light a frame for its time of day, fading over from the previous one."""
    def lit(when: str) -> Image.Image:
        if when == "night":
            return nightlight.relight(img, lamps or [], moon)
        tint = TIME_TINT.get(when, (1.0, 1.0, 1.0))
        if max(abs(c - 1.0) for c in tint) < 0.01:
            return img.convert("RGB")
        return Image.fromarray(np.clip(np.asarray(img.convert("RGB"), np.float32) * np.array(tint, np.float32), 0, 255).astype(np.uint8))
    return lit(now) if k >= 1.0 or not before or before == now else Image.blend(lit(before), lit(now), k)


def cinema_on() -> bool:
    return os.getenv("LOOK_STYLE", "aura").strip().lower() != "plain"


def set_hits(shots: list[dict]) -> None:
    """Pick one or two shocked moments as impact hits; the last one is the big one."""
    if not cinema_on():
        return
    shocked = [i for i, sh in enumerate(shots) if i and not sh.get("insert") and not sh.get("stage")
               and (any(m.get("action") == "shock" or m.get("eyes") == "shock" for m in sh["cast"])
                    or "!" in str(sh.get("text", "")))]
    late = [i for i in shocked if i >= len(shots) * 0.5]
    early = [i for i in shocked if i < len(shots) * 0.4]
    big = late[0] if late else (shocked[-1] if shocked else None)
    for i in ([early[0]] if early else []) + ([big] if big is not None else []):
        shots[i]["hit"] = "big" if i == big else "small"
        shots[i]["sfx"] = "boom"


_VIGNETTE: dict = {}


def cinematic_finish(img: Image.Image) -> Image.Image:
    """Glow around bright things, deeper blacks, warm light from one side and dark corners."""
    img = img.convert("RGB")
    w, h = img.size
    cell = max(8, round(min(w, h) / 135))  # the glow keeps its size on bigger frames
    small = img.resize((w // cell, h // cell))
    bright = Image.fromarray(np.clip((np.asarray(small, np.float32) - 175.0) * 2.4, 0, 255).astype(np.uint8))
    bloom = bright.filter(ImageFilter.GaussianBlur(5)).resize((w, h), Image.BILINEAR)
    if (w, h) not in _VIGNETTE:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        r = np.sqrt(((xx / w - 0.5) * 1.5) ** 2 + ((yy / h - 0.46) * 1.15) ** 2)
        shade = 1.0 - 0.52 * np.clip((r - 0.33) / 0.62, 0, 1) ** 1.4
        side = np.clip(1.0 - xx / w * 1.3, 0, 1) * np.clip(1.0 - yy / h, 0, 1)  # low sun, upper left
        _VIGNETTE[(w, h)] = (shade[..., None], side[..., None])
    shade, side = _VIGNETTE[(w, h)]
    x = np.asarray(img, np.float32) / 255.0
    x = x * x * (3.0 - 2.0 * x) * 0.38 + x * 0.62  # contrast with soft ends
    x += side * np.array((0.13, 0.065, -0.02), np.float32)
    x = 1.0 - (1.0 - np.clip(x, 0, 1)) * (1.0 - np.asarray(bloom, np.float32) / 255.0 * 0.55)
    return Image.fromarray(np.clip(x * shade * 255.0, 0, 255).astype(np.uint8))


def float_bits(img: Image.Image, t: float, seed: int) -> Image.Image:
    """Dust and embers drifting past the lens: near ones large and soft, far ones small."""
    w, h = img.size
    cell = max(3, round(min(w, h) / 360))
    sw, sh_ = w // cell, h // cell
    layer = Image.new("RGB", (sw, sh_), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    rng = random.Random(seed)
    for i in range(34):
        near = i < 7
        r = rng.uniform(3.5, 7.5) if near else rng.uniform(0.7, 2.0)
        x = (rng.uniform(0, sw) + t * rng.uniform(6, 26) * (2.2 if near else 1.0)) % sw
        y = (rng.uniform(0, sh_) - t * rng.uniform(3, 16) + 5.0 * math.sin(t * 2.0 + i)) % sh_
        k = rng.uniform(0.16, 0.32) if near else rng.uniform(0.28, 0.62)
        d.ellipse((x - r, y - r, x + r, y + r), fill=(int(255 * k), int(214 * k), int(150 * k)))
    layer = layer.filter(ImageFilter.GaussianBlur(1.6)).resize((w, h), Image.BILINEAR)
    return ImageChops.screen(img.convert("RGB"), layer)


def impact(img: Image.Image, local_t: float, kind: str) -> Image.Image:
    """Three ink frames before the big hit, then flash, shake, rings and sparks."""
    img = img.convert("RGB")
    frame = int(local_t * OUT_FPS)
    if kind == "big" and frame < 3:
        grey = img.convert("L")
        ink = grey.point(lambda v, cut=(118, 96, 140)[frame]: 255 if v > cut else 0)
        if frame == 1:
            ink = ImageOps.invert(ink)
        return ink.convert("RGB")
    u = local_t - (3 / OUT_FPS if kind == "big" else 0.0)
    if u < 0 or u > 0.8:
        return img
    w, h = img.size
    power = math.exp(-u * 6.0) * (1.0 if kind == "big" else 0.6)
    dx, dy = int(math.sin(u * 90.0) * w * 0.035 * power), int(math.cos(u * 71.0) * h * 0.018 * power)
    zoomed = img.resize((int(w * 1.08), int(h * 1.08)), Image.BILINEAR)
    ox, oy = (zoomed.width - w) // 2 + dx, (zoomed.height - h) // 2 + dy
    img = zoomed.crop((ox, oy, ox + w, oy + h))
    layer = Image.new("RGB", (w // 2, h // 2), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = w // 4, int(h * 0.34)
    fade = max(0.0, 1.0 - u / 0.8)
    colour = (int(255 * fade), int(205 * fade), int(120 * fade))
    radius = (0.05 + u * 1.1) * w / 2
    d.ellipse((cx - radius, cy - radius * 0.6, cx + radius, cy + radius * 0.6), outline=colour,
              width=max(2, int(10 * fade)))
    rng = random.Random(5)
    for _ in range(46):
        a, speed = rng.uniform(0, math.tau), rng.uniform(0.5, 1.5) * w / 2
        far, near = speed * u, max(0.0, speed * u - speed * 0.07)
        d.line((cx + math.cos(a) * near, cy + math.sin(a) * near + 260 * u * u,
                cx + math.cos(a) * far, cy + math.sin(a) * far + 260 * u * u), fill=colour, width=2)
    img = ImageChops.screen(img, layer.resize((w, h), Image.BILINEAR))
    if u < 0.1:
        img = Image.blend(img, Image.new("RGB", (w, h), (255, 244, 214)), 0.65 * (1.0 - u / 0.1))
    return img


def validate_and_normalize_story(story: dict) -> dict:
    if not isinstance(story, dict):
        raise ValueError("Story JSON root must be an object.")
    raw_shots = story.get("shots")
    if not isinstance(raw_shots, list) or not raw_shots:
        raise ValueError("Story must contain a non-empty 'shots' list.")

    cleaned: list[dict] = []
    fallback_slots = ("center", "left", "right", "back_center")
    for idx, shot in enumerate(raw_shots, start=1):
        if not isinstance(shot, dict):
            continue
        text = " ".join(str(shot.get("text", "")).split())
        if not text:
            continue
        # ---- automatic visual selection (section 7 of the spec) ----
        # Only fills gaps: any explicit camera / mood / lighting in the JSON wins.
        _beat_raw = str(shot.get("beat", "normal")).strip().lower()
        _text_raw = str(shot.get("text", "")).lower()
        if not shot.get("camera"):
            shot["camera"] = _auto_camera(_beat_raw, _text_raw)
        if not shot.get("mood") and not shot.get("lighting"):
            shot["mood"] = _auto_lighting(
                str(shot.get("room", "city_street")).strip().lower(), _text_raw, _beat_raw
            )

        room = str(shot.get("room", "city_street")).strip().lower()
        if room == "classroom_wide":
            room = "classroom"
        room = room if room in VALID_ROOMS else "city_street"
        room = village_room(room)
        mood = str(shot.get("mood", "day")).strip().lower()
        mood = mood if mood in VALID_MOODS else "day"
        camera = str(shot.get("camera", "wide_push")).strip().lower()
        camera = camera if camera in VALID_CAMERAS else "wide_push"
        beat = str(shot.get("beat", "normal")).strip().lower()
        beat = beat if beat in VALID_BEATS else "normal"
        sfx = str(shot.get("sfx", "")).strip().lower()
        sfx = sfx if sfx in VALID_SFX else ""
        title_card = "|".join(p.strip() for p in str(shot.get("title_card", "")).split("|") if p.strip())
        if title_card:
            title_card = "|".join(title_card.split("|")[:3])

        used_slots: set[str] = set()
        cast_out: list[dict] = []
        raw_cast = shot.get("cast") if isinstance(shot.get("cast"), list) else []
        for m in raw_cast:
            if not isinstance(m, dict):
                continue
            cid = str(m.get("id", "ZANE")).strip().upper()
            cid = SPEAKER_ALIASES.get(cid, cid)
            if cid not in VALID_CAST_IDS:
                cid = "ZANE"
            slot = str(m.get("slot", "center")).strip().lower()
            if slot not in VALID_SLOTS:
                slot = "center"
            if slot in used_slots:
                alt = next((s for s in fallback_slots if s not in used_slots), None)
                if alt:
                    slot = alt
            used_slots.add(slot)
            to_slot = str(m.get("to_slot") or "").strip().lower()
            action = str(m.get("action") or m.get("pose") or "idle").strip().lower()
            if action not in VALID_ACTIONS:
                action = "idle"
            eyes = str(m.get("eyes", "open")).strip().lower()
            if eyes not in VALID_EYES:
                eyes = "open"
            member: dict = {"id": cid, "slot": slot, "action": action, "eyes": eyes}
            if to_slot in VALID_SLOTS and to_slot != slot:
                member["to_slot"] = to_slot
            # Keep the role the cast book resolved, so the manifest says who is
            # playing the main character / best friend / crush in this shot.
            if m.get("role"):
                member["role"] = str(m["role"]).strip().upper()
            if m.get("role_title"):
                member["role_title"] = str(m["role_title"]).strip()[:32]
            if cid == "ENTITY":
                var = str(m.get("variant", "")).strip().lower()
                member["variant"] = var if (var and var in VALID_VARIANTS) else "shadow"
            if m.get("rot_z") is not None:
                try:
                    rz = float(m["rot_z"])
                    if math.isfinite(rz):
                        member["rot_z"] = rz
                except (TypeError, ValueError):
                    pass
            cast_out.append(member)

        if room == "medieval_town":
            add_neighbour(cast_out, idx)

        cleaned.append({
            **shot,
            "room": room,
            "mood": mood,
            "camera": camera,
            "speaker": resolve_speaker(shot.get("speaker", "NARRATOR")),
            "beat": beat,
            "sfx": sfx,
            "badge": str(shot.get("badge", "")).strip()[:24],
            "title_card": title_card,
            "flashback": bool(shot.get("flashback", False)),
            "insert": str(shot.get("insert", "")).strip().lower(),
            "insert_text": str(shot.get("insert_text", "")).strip()[:110],
            "flash": bool(shot.get("flash", False)),
            "shake": bool(shot.get("shake", False)),
            "music_cut": bool(shot.get("music_cut", False)),
            "text": text,
            "cast": cast_out,
        })

    if not cleaned:
        raise ValueError("Story contained zero valid shots after normalization.")
    staging.stage_story(cleaned, village_room("city_street"), staging.players_of(story))
    direct_cameras(cleaned)
    set_time_of_day(cleaned)
    set_hits(cleaned)
    return {**story, "title": str(story.get("title", "Untitled")).strip() or "Untitled", "shots": cleaned}


# ---------- BUILT-IN TEST DEMO ----------
def build_demo_story(quick_test: bool = False) -> dict:
    shots = [
        {"room": "bedroom_window", "mood": "storm", "camera": "low_hero", "speaker": "NARRATOR", "beat": "dramatic", "sfx": "whoosh", "badge": "3:00 AM", "text": "The worst blackout in the city just hit your street.", "cast": [{"id": "ZANE", "slot": "center", "action": "shock", "eyes": "shock"}]},
        {"room": "bedroom_window", "mood": "storm", "camera": "closeup_face", "speaker": "NARRATOR", "beat": "fast", "text": "Your lamp blinks out. And your shadow stays standing.", "cast": [{"id": "ZANE", "slot": "center", "action": "idle", "eyes": "worried"}]},
        {"room": "bedroom_window", "mood": "storm", "camera": "over_shoulder", "speaker": "NARRATOR", "beat": "twist", "sfx": "thunder", "flash": True, "shake": True, "text": "Then something forty feet tall leans down past your window.", "cast": [{"id": "ZANE", "slot": "left", "action": "shock", "eyes": "shock", "rot_z": 160}, {"id": "TITAN", "slot": "window_outside", "action": "loom", "eyes": "angry"}]},
        {"room": "city_street", "mood": "gold_epic", "camera": "title_wide", "speaker": "NARRATOR", "beat": "title", "sfx": "boom", "title_card": "WHAT IF EVERY|SHADOW|OBEYED YOU?", "text": "What if every shadow in the world obeyed your voice?", "cast": [{"id": "ZANE", "slot": "center", "action": "reach", "eyes": "open"}, {"id": "TITAN", "slot": "titan_far", "action": "loom", "eyes": "open"}]},
        {"room": "alleyway", "mood": "night_neon", "camera": "montage_snap", "speaker": "NARRATOR", "beat": "list", "sfx": "whoosh", "text": "Storm clouds.", "cast": [{"id": "ENTITY", "variant": "storm", "slot": "center", "action": "float", "eyes": "angry"}]},
        {"room": "rooftop", "mood": "gold_epic", "camera": "montage_snap", "speaker": "NARRATOR", "beat": "list", "sfx": "whoosh", "text": "Solar flares.", "cast": [{"id": "ENTITY", "variant": "solar", "slot": "center", "action": "float", "eyes": "open"}]},
        {"room": "subway_platform", "mood": "lab_alert", "camera": "dutch_twist", "speaker": "NARRATOR", "beat": "twist", "sfx": "boom", "shake": True, "text": "Every towering silhouette kneeling in silence before sunrise.", "cast": [{"id": "ENTITY", "variant": "crimson", "slot": "left", "action": "float", "eyes": "open"}, {"id": "ENTITY", "variant": "shadow", "slot": "right", "action": "float", "eyes": "open"}]},
        {"room": "city_street", "mood": "morning", "camera": "street_reveal", "speaker": "NARRATOR", "beat": "punchline", "sfx": "ding", "music_cut": True, "text": "Until morning hits... and they forget to park.", "cast": [{"id": "ZANE", "slot": "center", "action": "wave", "eyes": "happy"}]},
        {"room": "city_street", "mood": "morning", "camera": "closeup_face", "speaker": "MAYA", "beat": "punchline", "sfx": "pop", "text": "Zane! Why is a skyscraper standing in my driveway?", "cast": [{"id": "MAYA", "slot": "left", "action": "shock", "eyes": "shock"}, {"id": "ZANE", "slot": "right", "action": "idle", "eyes": "smug"}]},
    ]
    if quick_test:
        shots = shots[:4]
    return {"title": "What If Every Shadow Obeyed You? (3D Test)", "shots": shots}


# ---------- GEMINI STORY GENERATOR ----------
class NotShown(ValueError):
    """The story says something the viewer would not see."""


def require_shown(story: dict, blank_ok: bool = False) -> None:
    """Every thing and action in the script has to be on screen, or the story is not rendered."""
    missing = staging.problems(story["shots"], blank_ok)
    if missing:
        raise NotShown("\n".join(missing))
    plans = [sh["stage"] for sh in story["shots"] if sh.get("stage")]
    log(f"Script check passed: {sum(len(p['things']) for p in plans)} things and "
        f"{sum(len(p['moves']) for p in plans)} actions will be on screen")


def _rewrite_note(err: Exception | None) -> str:
    return f"\n\nYour last draft was rejected. Rewrite these lines using only the lists above:\n{err}" if isinstance(err, NotShown) else ""


def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: CastId
        slot: SlotId
        action: ActionId = "idle"
        eyes: EyeId = "open"
        variant: EntityVariant = ""
        rot_z: float | None = None

    class Shot(BaseModel):
        room: RoomId
        mood: MoodId
        camera: CameraId
        speaker: SpeakerId
        beat: BeatId = "normal"
        sfx: SfxId = ""
        badge: str = ""
        title_card: str = ""
        flash: bool = False
        shake: bool = False
        music_cut: bool = False
        flashback: bool = False
        insert: Literal["", "note", "clock"] = ""
        insert_text: str = ""
        text: str = Field(description="Punchy spoken line, 2-22 words.")
        cast: list[CastMember]
        physical_things: list[str] = Field(default=[], description="Every physical object named in text")

    class ActScript(BaseModel):
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY first (or use --mode file / --mode demo).")
    t_min = max(0.5, float(target_min))
    t_max = max(t_min, float(target_max))
    client = genai.Client(api_key=api_key)
    model_id = (os.getenv("GEMINI_MODEL") or "").strip() or "gemini-4-hydrogen"
    words_per_act = max(60, int(((t_min + t_max) / 2.0) * 155) // 4)
    shots_lo = max(6, round(words_per_act / 13))
    shots_hi = max(shots_lo + 2, round(words_per_act / 8))

    acts = [
        ("Act 1: Cold Open Hook & Title Drop", "Open on the town and its rule, escalate in storm/night_neon, reveal TITAN/ENTITY, hit title_card with camera='title_wide' and sfx='boom', do a list montage, snap to morning with music_cut=true."),
        ("Act 2: Testing the Rules & Escalation", "ZANE (the main character) tests the town's rules in its streets, barns and cottages with his best friend JAKE and his crush MAYA. No title_card."),
        ("Act 3: Midpoint Twist & Stakes Spike", "DOC warns of real danger, TITAN or ENTITY returns under lab_alert/storm/sunset lighting. No title_card."),
        ("Act 4: Climax, Payoff & Final Joke", "ZANE, JAKE, and MAYA solve the crisis on rooftop/city_street in gold_epic, ending with a morning joke. No title_card."),
    ]
    all_shots: list[dict] = []
    recap, last_context = "", ""
    for act_idx, (act_name, act_goal) in enumerate(acts, start=1):
        prompt = (
            f"Write {act_name} ({act_idx}/4) for an original 'What If...' 3D animated YouTube story about: '{topic}'.\n"
            f"{SETTING_RULE}\n{staging.PROMPT}\nGoal: {act_goal}\nTarget: ~{words_per_act} words, {shots_lo}-{shots_hi} shots.\n"
            f"Last scene: {last_context or 'Opening scene'}\nRecap: {recap or 'None'}\n"
            "The world is a medieval village: use room=medieval_town outdoors and room=cottage indoors, with no modern things in the story. A character can walk into a house with to_slot=door_left, door_right or door_barn, or come out by starting at that slot. "
        "Use flashback=true for backstory lines. When a line is about a written message or a time, set insert=note or clock and put the words or HH:MM in insert_text. "
            "Keep sentences short, visual, kid/teen-friendly. Vary room/camera every 1-2 shots.\n"
            "LOCKED RECURRING CAST (use these exact ids in every story, never invent new main characters): "
            "ZANE is the main character, JAKE is his best friend, MAYA is his crush, VEX is his rival and the village bully. "
            "Every story features ZANE and uses JAKE, MAYA and VEX in those roles whenever another character is needed. "
            "DOC, TITAN and ENTITY are optional supporting roles. Give each of them a distinct voice and reaction."
        )
        dicts: list[dict] = []
        last_err: Exception | None = None
        for attempt in range(1, 6):
            try:
                interaction = client.interactions.create(
                    model=model_id,
                    input=prompt + _rewrite_note(last_err),
                    response_format={"type": "text", "mime_type": "application/json", "schema": ActScript.model_json_schema()},
                )
                act = ActScript.model_validate_json((interaction.output_text or "").strip())
                if not act.shots:
                    raise ValueError(f"{act_name} returned zero shots.")
                dicts = [s.model_dump(exclude_none=True) for s in act.shots]
                require_shown(validate_and_normalize_story({"title": topic, "shots": copy.deepcopy(dicts)}))
                break
            except Exception as exc:
                last_err = exc
                log(f"WARN: {act_name} attempt {attempt}/5 failed: {exc}")
                if attempt < 5:
                    time.sleep((2 ** attempt) + random.uniform(0.1, 0.7))
        if not dicts:
            raise RuntimeError(f"Failed to generate {act_name}: {last_err}")
        if act_idx > 1:
            for d in dicts:
                d["title_card"] = ""
        all_shots.extend(dicts)
        last = dicts[-1]
        last_context = f"room={last['room']}, mood={last['mood']}, camera={last['camera']}"
        recap = " | ".join(f"[{s['room']}/{s['speaker']}] {s['text']}" for s in dicts[-6:])

    story = validate_and_normalize_story({"title": topic, "shots": all_shots})
    _atomic_write_json(BUILD_DIR / "story.json", story)
    return story


SETTING_RULE = (
    "Every story is about a whole town or village and its strange rule or secret, never a school: no classrooms, "
    "teachers, lockers, homework or wifi. The very first spoken line must begin with 'In this town,' or "
    "'In this village,'. "
)


# ---------- SHORT-FORM STORY GENERATOR (60-90 s) ----------
SHORT_HOOK_PROMPT = (
    "based on Roblox style videos doing well can you generate me stories that have similar hooking points"
)


def generate_short_story_with_gemini(topic: str, target_seconds: float = 75.0) -> dict:
    """One Gemini call -> a 60-90 second short built around a proven Roblox hook."""
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: CastId
        slot: SlotId
        action: ActionId = "idle"
        eyes: EyeId = "open"
        variant: EntityVariant = ""
        rot_z: float | None = None

    class Shot(BaseModel):
        room: RoomId
        mood: MoodId
        camera: CameraId
        speaker: SpeakerId
        beat: BeatId = "normal"
        sfx: SfxId = ""
        badge: str = ""
        title_card: str = ""
        flash: bool = False
        shake: bool = False
        music_cut: bool = False
        flashback: bool = False
        insert: Literal["", "note", "clock"] = ""
        insert_text: str = ""
        text: str = Field(description="Punchy spoken line, 2-18 words.")
        cast: list[CastMember]
        physical_things: list[str] = Field(default=[], description="Every physical object named in text")

    class ShortScript(BaseModel):
        title: str = Field(description="Short, clickable title, max 8 words")
        hook: str = Field(description="The first 2 seconds: the single line that stops the scroll")
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY first (or use --mode file / --mode demo).")
    target = float(clamp(target_seconds, 45.0, 120.0))
    # ~4 s per shot once voiced, so a 75 s short lands around 18 shots.
    shots_target = int(round(target / 4.0))
    client = genai.Client(api_key=api_key)
    model_id = (os.getenv("GEMINI_MODEL") or "").strip() or "gemini-4-hydrogen"
    subject = topic.strip() or "pick a fresh Roblox-style hook that is working right now"
    prompt = (
        f"{SHORT_HOOK_PROMPT}\n\n"
        f"Subject: {subject}\n"
        f"{SETTING_RULE}\n{staging.PROMPT}\n"
        f"Format: ONE vertical short, {target:.0f} seconds, {shots_target} shots "
        f"({max(8, shots_target - 3)}-{shots_target + 3} is fine).\n"
        "Structure that keeps retention on Roblox shorts:\n"
        "1) Shot 1 is the hook: a question, a threat, or an impossible rule, said in under 8 words, "
        "with a title_card and camera='title_wide'. No intro, no 'hey guys'.\n"
        "2) Escalate every 2-3 shots: a new rule, a new consequence, a bigger silhouette.\n"
        "3) One hard twist at roughly 60-70% of the runtime.\n"
        "4) End on a payoff plus a loop line that makes the last second feel like the first.\n"
        "The world is a medieval village: use room=medieval_town outdoors and room=cottage indoors, with no modern things in the story. A character can walk into a house with to_slot=door_left, door_right or door_barn, or come out by starting at that slot. "
        "Use flashback=true for backstory lines. When a line is about a written message or a time, set insert=note or clock and put the words or HH:MM in insert_text. "
        "Keep every line short, visual and kid/teen-friendly. Vary room, camera and mood every 1-2 shots. "
        "Use storm/night_neon/lab_alert for tension and morning/day for the payoff.\n"
        "LOCKED RECURRING CAST (use these exact ids, never invent new main characters): "
        "ZANE is the main character, JAKE is his best friend, MAYA is his crush, VEX is his rival and the village bully. "
            "Every story features ZANE and uses JAKE, MAYA and VEX in those roles whenever another character is needed. "
        "DOC, TITAN and ENTITY are optional supporting roles."
    )
    last_err: Exception | None = None
    for attempt in range(1, 6):
        try:
            interaction = client.interactions.create(
                model=model_id,
                input=prompt + _rewrite_note(last_err),
                response_format={"type": "text", "mime_type": "application/json", "schema": ShortScript.model_json_schema()},
            )
            script = ShortScript.model_validate_json((interaction.output_text or "").strip())
            if len(script.shots) < 6:
                raise ValueError(f"only {len(script.shots)} shots returned")
            story = validate_and_normalize_story(
                {"title": script.title or subject, "shots": [s.model_dump(exclude_none=True) for s in script.shots]}
            )
            require_shown(story)
            log(f"Short: '{story['title']}' | {len(story['shots'])} shots | hook: {script.hook}")
            _atomic_write_json(BUILD_DIR / "story.json", story)
            return story
        except Exception as exc:
            last_err = exc
            log(f"WARN: short generation attempt {attempt}/5 failed: {exc}")
            if attempt < 5:
                time.sleep((2 ** attempt) + random.uniform(0.1, 0.7))
    raise RuntimeError(f"Short story generation failed: {last_err}")


# ---------- AUDIO & TTS ----------
def _write_wav_mono(path: Path, samples: np.ndarray, sr: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.nan_to_num(np.asarray(samples, dtype=np.float32).reshape(-1), nan=0.0, posinf=1.0, neginf=-1.0)
    if arr.size == 0:
        arr = np.zeros(int(sr * 0.1), dtype=np.float32)
    pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm.tobytes())


def _resample_linear(samples: np.ndarray, src_sr: int, dst_sr: int = SR) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0 or src_sr == dst_sr:
        return arr
    new_len = max(1, int(round(arr.size * (float(dst_sr) / float(src_sr)))))
    return np.interp(np.linspace(0.0, 1.0, new_len), np.linspace(0.0, 1.0, arr.size), arr).astype(np.float32)


def _decode_audio_to_mono(src_path: Path, sr: int = SR) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(src_path), "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(sr), "-"]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg decode failed for {src_path}: {res.stderr.decode(errors='ignore').strip()}")
    return np.frombuffer(res.stdout, dtype="<i2").astype(np.float32) / 32768.0


def _trim_silence(samples: np.ndarray, sr: int = SR, thresh_db: float = -42.0, pad_ms: float = 25.0) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    idx = np.flatnonzero(np.abs(arr) >= (10.0 ** (thresh_db / 20.0)))
    if idx.size == 0:
        return arr
    pad = int(sr * (pad_ms / 1000.0))
    return arr[max(0, int(idx[0]) - pad):min(arr.size, int(idx[-1]) + 1 + pad)]


def _normalize_peak(samples: np.ndarray, target_peak: float = 0.90) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    return arr if peak < 1e-4 else (arr * (target_peak / peak)).astype(np.float32)


def _get_kokoro_pipeline(lang_code: str = "a"):
    if lang_code in _KOKORO_FAILED:
        raise RuntimeError(f"Kokoro unavailable for lang_code={lang_code!r}: {_KOKORO_FAILED[lang_code]}")
    if lang_code not in _KOKORO_PIPELINES:
        _patch_torch_jit_script()
        try:
            import kokoro
            from kokoro import KPipeline

            log(f"Loading Kokoro pipeline (lang={lang_code!r}, kokoro={getattr(kokoro, '__version__', 'unknown')})...")
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=UserWarning)
                warnings.filterwarnings("ignore", category=FutureWarning)
                try:
                    _KOKORO_PIPELINES[lang_code] = KPipeline(lang_code=lang_code, repo_id=KOKORO_REPO_ID)
                except TypeError as exc:
                    if "repo_id" in str(exc):
                        _KOKORO_PIPELINES[lang_code] = KPipeline(lang_code=lang_code)
                    else:
                        raise
        except Exception as exc:
            _KOKORO_FAILED[lang_code] = exc
            log(f"WARN: Kokoro init failed: {exc}")
            raise
    return _KOKORO_PIPELINES[lang_code]


def _synth_kokoro(text: str, voice: str, speed: float, out_wav: Path) -> np.ndarray:
    lang = "b" if voice.startswith("b") else "a"
    pipeline = _get_kokoro_pipeline(lang)
    chunks: list[np.ndarray] = []
    try:
        for _gs, _ps, audio in pipeline(text, voice=voice, speed=float(speed)):
            if audio is None:
                continue
            if hasattr(audio, "detach"):
                audio = audio.detach().cpu().numpy()
            arr = np.asarray(audio, dtype=np.float32).reshape(-1)
            if arr.size:
                chunks.append(arr)
    except (AttributeError, ImportError, ModuleNotFoundError) as exc:
        _KOKORO_FAILED[lang] = exc
        raise
    if not chunks:
        raise RuntimeError(f"Kokoro returned empty audio for voice={voice!r}.")
    cleaned = _normalize_peak(_trim_silence(_resample_linear(np.concatenate(chunks), 24000, SR), SR), 0.90)
    _write_wav_mono(out_wav, cleaned, SR)
    return cleaned


def _synth_edge(text: str, voices: list[str], rate: str, pitch: str, out_wav: Path) -> np.ndarray:
    import edge_tts

    async def _run_one(v_name: str, mp3_path: Path) -> None:
        await edge_tts.Communicate(text=text, voice=v_name, rate=rate, pitch=pitch).save(str(mp3_path))

    tmp_mp3 = out_wav.with_suffix(".edge.mp3")
    last_err: Exception | None = None
    try:
        for v_name in voices:
            try:
                asyncio.run(asyncio.wait_for(_run_one(v_name, tmp_mp3), timeout=EDGE_TIMEOUT_SEC))
                if tmp_mp3.exists() and tmp_mp3.stat().st_size > 200:
                    cleaned = _normalize_peak(_trim_silence(_decode_audio_to_mono(tmp_mp3, SR), SR), 0.90)
                    _write_wav_mono(out_wav, cleaned, SR)
                    return cleaned
            except Exception as exc:
                last_err = exc
                log(f"WARN: Edge voice {v_name} failed: {exc}")
        raise RuntimeError(f"All Edge voices failed: {last_err}")
    finally:
        tmp_mp3.unlink(missing_ok=True)


def _synth_gtts(text: str, out_wav: Path) -> np.ndarray:
    from gtts import gTTS

    tmp_mp3 = out_wav.with_suffix(".gtts.mp3")
    try:
        gTTS(text=text, lang="en", tld="com").save(str(tmp_mp3))
        cleaned = _normalize_peak(_trim_silence(_decode_audio_to_mono(tmp_mp3, SR), SR), 0.90)
        _write_wav_mono(out_wav, cleaned, SR)
        return cleaned
    finally:
        tmp_mp3.unlink(missing_ok=True)


def _synth_espeak(text: str, speaker: str, out_wav: Path) -> np.ndarray:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        raise RuntimeError("Neither espeak-ng nor espeak is installed.")
    pitch_map = {"NARRATOR": "45", "ZANE": "58", "MAYA": "72", "JAKE": "54", "DOC": "38"}
    rate_map = {"NARRATOR": "175", "ZANE": "182", "MAYA": "185", "JAKE": "185", "DOC": "162"}
    sp = resolve_speaker(speaker)
    tmp_wav = out_wav.with_suffix(".espeak.wav")
    try:
        res = subprocess.run([exe, "-v", "en-us", "-p", pitch_map.get(sp, "48"), "-s", rate_map.get(sp, "175"), "-w", str(tmp_wav), text], capture_output=True, text=True)
        if res.returncode != 0 or not tmp_wav.exists():
            raise RuntimeError(f"espeak failed: {res.stderr.strip()}")
        cleaned = _normalize_peak(_trim_silence(_decode_audio_to_mono(tmp_wav, SR), SR), 0.90)
        _write_wav_mono(out_wav, cleaned, SR)
        return cleaned
    finally:
        tmp_wav.unlink(missing_ok=True)


def synthesize_line(text: str, speaker: str, beat: str, tts_engine: str, narrator_voice: str, out_wav: Path) -> tuple[np.ndarray, str]:
    vs = get_voice_settings(speaker, beat, narrator_voice)
    rate, pitch = vs["prosody"]
    engine = tts_engine.lower().strip()

    if engine == "silence":
        dur = max(1.0, len(text.split()) / 2.6)
        arr = np.zeros(int(SR * dur), dtype=np.float32)
        _write_wav_mono(out_wav, arr, SR)
        return arr, "silence"

    order = {
        "kokoro": ("kokoro", "edge", "gtts", "espeak"),
        "edge": ("edge", "gtts", "espeak"),
        "gtts": ("gtts", "espeak"),
        "espeak": ("espeak",),
    }.get(engine, ("edge", "gtts", "espeak"))

    last_err: Exception | None = None
    for cand in order:
        try:
            if cand == "kokoro":
                lang = "b" if vs["kokoro_voice"].startswith("b") else "a"
                if lang in _KOKORO_FAILED:
                    continue
                return _synth_kokoro(text, vs["kokoro_voice"], vs["kokoro_speed"], out_wav), f"kokoro:{vs['kokoro_voice']}"
            if cand == "edge":
                return _synth_edge(text, vs["edge_voices"], rate, pitch, out_wav), f"edge:{vs['edge_voices'][0]}"
            if cand == "gtts":
                return _synth_gtts(text, out_wav), "gtts:en-com"
            return _synth_espeak(text, vs["speaker"], out_wav), "espeak"
        except Exception as exc:
            last_err = exc
            log(f"WARN: TTS {cand} failed ({exc}); trying next fallback.")
    raise RuntimeError(f"All TTS engines failed: {last_err}")


def _h01(x: float) -> float:
    """Deterministic hash -> [0, 1). Used for organic per-character variation."""
    v = math.sin(x * 12.9898 + 78.233) * 43758.5453
    return v - math.floor(v)


def _envelope_track(samples: np.ndarray, sr: int = SR, hop_hz: float = 200.0):
    """Return (rms envelope, spectral centroid) sampled at hop_hz."""
    if samples is None or samples.size == 0:
        return np.zeros(0, dtype=np.float32), np.zeros(0, dtype=np.float32)
    hop = max(1, int(round(sr / hop_hz)))
    win = hop * 2
    env, cent = [], []
    freqs = None
    for i in range(0, samples.size, hop):
        seg = samples[i:i + win]
        if seg.size < 8:
            continue
        env.append(float(np.sqrt(np.mean(seg ** 2))))
        spec = np.abs(np.fft.rfft(seg * np.hanning(seg.size)))
        if freqs is None or freqs.size != spec.size:
            freqs = np.fft.rfftfreq(seg.size, 1.0 / sr)
        total = float(spec.sum())
        cent.append(float((spec * freqs).sum() / total) if total > 1e-9 else 0.0)
    return np.asarray(env, dtype=np.float32), np.asarray(cent, dtype=np.float32)


def _smooth_asym(x: np.ndarray, dt: float, attack: float = 0.022, release: float = 0.085) -> np.ndarray:
    """Fast attack / slower release, like a real jaw."""
    out = np.empty_like(x)
    a_att = 1.0 - math.exp(-dt / max(1e-4, attack))
    a_rel = 1.0 - math.exp(-dt / max(1e-4, release))
    cur = 0.0
    for i, v in enumerate(x):
        cur += (float(v) - cur) * (a_att if v > cur else a_rel)
        out[i] = cur
    return out


def _compute_speech_track(samples: np.ndarray, n_frames: int, sr: int = SR):
    """Drive a mouth from the actual narration audio.

    Returns (openness, wideness, energy) lists, one value per rendered frame.
    openness follows the syllable envelope so the jaw opens on loud vowels and
    closes on consonants; wideness follows the spectral centroid so 'ee' sounds
    stretch the mouth sideways while 'oh'/'oo' keep it round.
    """
    if samples is None or samples.size == 0 or n_frames <= 0:
        return [0.0] * max(0, n_frames), [0.5] * max(0, n_frames), [0.0] * max(0, n_frames)

    env, cent = _envelope_track(samples, sr)
    if env.size == 0:
        return [0.0] * n_frames, [0.5] * n_frames, [0.0] * n_frames

    dt = 1.0 / 200.0
    ref = max(float(np.percentile(env, 95)), 1e-4)
    norm = np.clip(env / ref, 0.0, 1.0)
    gate = 0.12
    norm = np.where(norm < gate, 0.0, (norm - gate) / (1.0 - gate))
    # Slight curve so mid-level syllables still read as open, not mumbling.
    openness = _smooth_asym(np.power(norm, 0.62), dt)
    openness = np.clip(openness, 0.0, 1.0)

    # Wideness: where the voice energy sits. Speech frames only.
    voiced = norm > 0.02
    if voiced.any():
        c = cent[voiced]
        lo, hi = float(np.percentile(c, 20)), float(np.percentile(c, 80))
    else:
        lo, hi = 0.0, 1.0
    span = max(hi - lo, 1e-3)
    wide = np.clip((cent - lo) / span, 0.0, 1.0)
    wide = _smooth_asym(wide, dt, attack=0.05, release=0.12)
    wide = np.where(voiced, wide, 0.5)

    edges = np.linspace(0, openness.size, num=n_frames + 1, dtype=int)
    open_out, wide_out, en_out = [], [], []
    for i in range(n_frames):
        a, b = edges[i], max(edges[i] + 1, edges[i + 1])
        seg_o = openness[a:b]
        seg_w = wide[a:b]
        seg_n = norm[a:b]
        # Peak-weighted: the jaw reaches the strongest syllable inside the frame,
        # so fast speech does not get averaged into a half-open mouth.
        o = 0.65 * float(seg_o.max()) + 0.35 * float(seg_o.mean()) if seg_o.size else 0.0
        w = float(np.median(seg_w)) if seg_w.size else 0.5
        e = float(seg_n.max()) if seg_n.size else 0.0
        open_out.append(round(clamp(o, 0.0, 1.0), 3))
        wide_out.append(round(clamp(w, 0.0, 1.0), 3))
        en_out.append(round(clamp(e, 0.0, 1.0), 3))
    return open_out, wide_out, en_out


def _compute_mouth_track(samples: np.ndarray, n_frames: int, is_narrator: bool) -> tuple[list[bool], list[float]]:
    """Legacy helper kept for callers that still want the boolean track."""
    if is_narrator:
        return [False] * max(0, n_frames), [0.0] * max(0, n_frames)
    openness, _wide, energies = _compute_speech_track(samples, n_frames)
    return [o > 0.14 for o in openness], energies


def run_voice_test(narrator_voice: str = "") -> Path:
    check_bins(need_blender=False, need_espeak=True)
    check_kokoro_installed()
    out_dir = OUT_DIR / "voice_tests"
    out_dir.mkdir(parents=True, exist_ok=True)
    auditions = [
        ("NARRATOR", "am_michael", 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        ("NARRATOR", "am_adam", 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        ("ZANE", "am_fenrir", 1.08, "Wait a second... did the shadows on the sidewalk just move when I blinked?"),
        ("MAYA", "af_heart", 1.10, "Zane! Why is a forty-foot skyscraper standing right inside my driveway?"),
        ("JAKE", "am_puck", 1.10, "Bro, no way! Tell them to do a backflip right now!"),
        ("DOC", "am_onyx", 0.98, "Whatever you do before sunrise, do not speak another word out loud."),
    ]
    override = str(narrator_voice or "").strip()
    if override and all(v != override for _r, v, _s, _t in auditions):
        auditions.insert(0, ("NARRATOR_OVERRIDE", override, 1.08, auditions[0][3]))
    gap = np.zeros(int(SR * 0.55), dtype=np.float32)
    reel_parts, meta = [], []
    for idx, (role, voice, speed, line) in enumerate(auditions, start=1):
        wav_path = out_dir / f"{idx:02d}_{role.lower()}_{voice}.wav"
        log(f"[VOICE TEST] {role} ({voice} @ {speed:.2f}x)")
        samples = _synth_kokoro(line, voice, speed, wav_path)
        reel_parts.extend([samples, gap])
        meta.append({"file": wav_path.name, "role": role, "voice": voice, "speed": speed, "duration_sec": round(samples.size / SR, 2), "text": line})
    reel_path = out_dir / "audition_reel.wav"
    _write_wav_mono(reel_path, _normalize_peak(np.concatenate(reel_parts), 0.92), SR)
    _atomic_write_json(out_dir / "audition_manifest.json", {"voices": meta, "reel": reel_path.name})
    log(f"Saved {len(auditions)} auditions + {reel_path}")
    return out_dir


# ---------- SFX, MUSIC & MIX ----------
def make_sfx(kind: str, sr: int = SR, seed: int = 42) -> np.ndarray:
    k = str(kind or "").lower().strip()
    if not k:
        return np.zeros(0, dtype=np.float32)
    rng = np.random.default_rng(seed)
    if k == "whoosh":
        d = 0.42; t = np.linspace(0, d, int(sr * d), endpoint=False)
        win = np.hanning(11).astype(np.float32); win /= win.sum()
        raw = (np.convolve(rng.standard_normal(t.size).astype(np.float32), win, mode="same") * 0.55 + np.sin(2 * np.pi * (140 + 480 * (t / d)) * t) * 0.14) * (np.sin(np.pi * t / d) ** 1.6) * 0.85
    elif k == "boom":
        d = 0.95; t = np.linspace(0, d, int(sr * d), endpoint=False)
        phase = 2 * np.pi * np.cumsum(115.0 * np.exp(-4.2 * t) + 34.0) / sr
        raw = np.tanh(np.sin(phase) * np.exp(-3.4 * t) * 2.2) * 0.72 + rng.standard_normal(t.size).astype(np.float32) * np.exp(-6.0 * t) * 0.12
    elif k == "thunder":
        d = 1.65; t = np.linspace(0, d, int(sr * d), endpoint=False)
        rumble = np.convolve(rng.standard_normal(t.size).astype(np.float32), np.ones(25, dtype=np.float32) / 25.0, mode="same")
        raw = rumble * 1.45 * (0.65 + 0.35 * np.sin(2 * np.pi * 6.5 * t)) * np.exp(-2.1 * t) * (1.0 - np.exp(-80.0 * t)) + np.sin(2 * np.pi * 48.0 * t) * np.exp(-2.5 * t) * 0.25
    elif k == "stone":
        d = 0.65; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = rng.standard_normal(t.size).astype(np.float32) * np.exp(-4.5 * t) * 0.30 + np.sin(2 * np.pi * (85 * np.exp(-5 * t) + 38) * t) * np.exp(-5.0 * t) * 0.55
    elif k == "chime":
        d = 0.85; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = np.sin(2 * np.pi * 880 * t) * np.exp(-3.8 * t) * 0.45 + np.sin(2 * np.pi * 1318.5 * t) * np.exp(-4.8 * t) * 0.28 + np.sin(2 * np.pi * 1760 * t) * np.exp(-6.0 * t) * 0.16
    elif k == "riser":
        d = 1.1; t = np.linspace(0, d, int(sr * d), endpoint=False)
        phase = 2 * np.pi * np.cumsum(110.0 * (4.2 ** (t / d))) / sr
        raw = (np.sin(phase) * 0.38 + np.sin(phase * 1.5) * 0.18 + rng.standard_normal(t.size).astype(np.float32) * 0.08 * (t / d)) * ((t / d) ** 2.0) * np.exp(-12.0 * np.maximum(0.0, t - (d - 0.06)))
    elif k == "alarm":
        d = 0.85; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = (np.sin(2 * np.pi * 760 * t) * 0.32 + np.sin(2 * np.pi * 1140 * t) * 0.14) * (np.sin(2 * np.pi * 4.0 * t) > 0).astype(np.float32) * np.exp(-0.8 * t)
    elif k == "ding":
        d = 0.55; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = (np.sin(2 * np.pi * 1046.5 * t) * 0.42 + np.sin(2 * np.pi * 2093.0 * t) * 0.15) * np.exp(-5.5 * t)
    elif k == "pop":
        d = 0.16; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = np.sin(2 * np.pi * np.cumsum(320.0 + 980.0 * np.exp(-26.0 * t)) / sr) * np.exp(-18.0 * t) * 0.65
    elif k == "bell":
        d = 2.4; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = sum(a * np.sin(2 * np.pi * 196.0 * r * t) * np.exp(-c * t) for r, a, c in
                  ((0.5, 0.35, 1.1), (1.0, 0.5, 1.5), (1.19, 0.3, 2.0), (1.5, 0.22, 2.4), (2.0, 0.35, 2.8), (2.67, 0.18, 4.5), (4.1, 0.12, 7.0)))
    elif k == "comic_boop":
        d = 0.24; t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = np.sin(2 * np.pi * np.cumsum(240.0 + 360.0 * (t / d)) / sr) * np.sin(np.pi * t / d) * 0.55
    else:
        return np.zeros(0, dtype=np.float32)
    return np.clip(np.tanh(raw * 1.15) * 0.92, -0.95, 0.95).astype(np.float32)


def _compute_duck_gain(speech: np.ndarray, sr: int = SR, floor_gain: float = 0.28) -> np.ndarray:
    env = np.abs(speech)
    block = max(1, int(sr * 0.02))
    pad = (-env.size) % block
    if pad:
        env = np.pad(env, (0, pad))
    rms = np.sqrt(np.mean(env.reshape(-1, block) ** 2, axis=1))
    target = np.where(rms > 0.018, floor_gain, 1.0).astype(np.float32)
    att, rel = math.exp(-block / (sr * 0.04)), math.exp(-block / (sr * 0.28))
    smooth = np.empty_like(target)
    cur = 1.0
    for i, val in enumerate(target):
        c = att if val < cur else rel
        cur = c * cur + (1.0 - c) * float(val)
        smooth[i] = cur
    return np.repeat(smooth, block)[:speech.size].astype(np.float32)


def _apply_music_cuts(bed: np.ndarray, shot_spans: list[dict], sr: int = SR) -> np.ndarray:
    out = bed.copy()
    ramp_n = int(sr * 0.08)
    for sp in shot_spans:
        if not sp.get("music_cut"):
            continue
        s, e = max(0, int(sp["start_sec"] * sr)), min(out.size, int(sp["end_sec"] * sr))
        if e > s:
            out[s:e] = 0.0
            if s >= ramp_n:
                out[s - ramp_n:s] *= np.linspace(1.0, 0.0, ramp_n, dtype=np.float32)
    tail = min(int(sr * 0.45), out.size // 4)
    if tail > 0:
        out[-tail:] *= np.linspace(1.0, 0.0, tail, dtype=np.float32)
    return out


def _build_music_bed(total_samples: int, shot_spans: list[dict], sr: int = SR) -> np.ndarray:
    if MUSIC_DIR.is_dir():
        for tr in sorted(p for p in MUSIC_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS):
            try:
                track = _decode_audio_to_mono(tr, sr)
                if track.size > sr:
                    bed = _normalize_peak(np.tile(track, (total_samples // track.size) + 1)[:total_samples], 0.30)
                    return _apply_music_cuts(bed, shot_spans, sr)
            except Exception:
                pass
    t = np.arange(total_samples, dtype=np.float32) / float(sr)
    lfo = 0.72 + 0.28 * np.sin(2 * np.pi * 0.14 * t)
    dark = (np.sin(2 * np.pi * 55 * t) * 0.30 + np.sin(2 * np.pi * 82.41 * t) * 0.18 + np.sin(2 * np.pi * 110 * t) * 0.12) * lfo
    bright = (np.sin(2 * np.pi * 130.81 * t) * 0.22 + np.sin(2 * np.pi * 164.81 * t) * 0.16 + np.sin(2 * np.pi * 196 * t) * 0.14) * lfo
    neutral = 0.55 * dark + 0.45 * bright
    bed = np.zeros(total_samples, dtype=np.float32)
    fade = int(sr * 0.18)
    for sp in shot_spans:
        s, e = max(0, int(sp["start_sec"] * sr)), min(total_samples, int(sp["end_sec"] * sr))
        if e <= s:
            continue
        seg = (dark if sp["mood"] in DARK_MOODS else (bright if sp["mood"] in BRIGHT_MOODS else neutral))[s:e].copy()
        if fade > 0 and seg.size > fade * 2:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            seg[:fade] *= ramp; seg[-fade:] *= ramp[::-1]
        bed[s:e] += seg * 0.24
    bed += np.convolve(np.random.default_rng(7).standard_normal(total_samples).astype(np.float32), np.ones(45, dtype=np.float32) / 45.0, mode="same") * 0.015
    return _apply_music_cuts(bed, shot_spans, sr)


def _aligned_shot_clip(shot: dict, samples: np.ndarray, duration_sec: float, sr: int = SR) -> np.ndarray:
    """The exact audio the mix places for a shot: 50 ms lead, the line, then the pause.

    The mouth track is computed from this, not from the raw line, so the jaw
    cannot drift out of sync with what is actually heard.
    """
    lead_n = int(round(0.05 * sr))
    pause_n = int(round(auto_pause_sec(shot) * sr))
    arr = np.asarray(samples, dtype=np.float32) if samples is not None else np.zeros(0, dtype=np.float32)
    clip = np.concatenate([np.zeros(lead_n, dtype=np.float32), arr, np.zeros(pause_n, dtype=np.float32)])
    target_n = max(1, int(round(float(duration_sec) * sr)))
    if clip.size < target_n:
        clip = np.pad(clip, (0, target_n - clip.size))
    else:
        clip = clip[:target_n]
    return clip


def mix_episode_audio(story: dict, shot_samples: list[np.ndarray], enable_music: bool, out_wav: Path, sr: int = SR) -> list[dict]:
    shot_spans: list[dict] = []
    speech_parts: list[np.ndarray] = []
    out_cursor = 1
    sec_cursor = 0.0

    for idx, (shot, arr) in enumerate(zip(story["shots"], shot_samples), start=1):
        pause_n = int(round(auto_pause_sec(shot) * sr))
        lead_n = int(round(0.05 * sr))
        raw_len = int(np.asarray(arr).size if arr is not None else 0)
        dur = max(0.35, (lead_n + raw_len + pause_n) / float(sr))
        longer = dur
        if shot.get("lights_out") is not None:  # long enough to see the dark settle
            longer = staging.clock({"at": shot["lights_out"]}, dur) + 2.3
        if shot.get("words") and not shot.get("insert"):  # stay until the paper has been read
            shot["words_at"], done = staging.words_time(shot, dur)
            longer = max(longer, done)
        if longer > dur:
            for mv in (shot.get("stage") or {}).get("moves", []):  # actions keep landing on their words
                mv["at"] = mv["at"] * dur / longer
            for k in ("sfx_at", "lights_out"):
                if shot.get(k) is not None:
                    shot[k] = shot[k] * dur / longer
            dur = longer
        if shot.get("insert") == "note":
            dur = max(dur, 0.8 + 0.34 * len(str(shot.get("insert_text", "")).split()))
        out_frames = max(1, int(round(dur * OUT_FPS)))
        target_n = int(round((out_frames / float(OUT_FPS)) * sr))
        clip = _aligned_shot_clip(shot, arr, target_n / float(sr), sr)
        speech_parts.append(clip)
        shot_spans.append({
            "index": idx,
            "room": shot["room"],
            "mood": shot["mood"],
            "sfx": shot.get("sfx", ""),
            "sfx_at": shot.get("sfx_at"),
            "clock": shot.get("insert") == "clock",
            "music_cut": bool(shot.get("music_cut", False)),
            "start_sec": sec_cursor,
            "end_sec": sec_cursor + target_n / float(sr),
            "duration": target_n / float(sr),
            "speech_sec": raw_len / float(sr),
            "start_frame": out_cursor,
            "end_frame": out_cursor + out_frames - 1,
            "frames": out_frames,
        })
        out_cursor += out_frames
        sec_cursor += target_n / float(sr)

    speech = np.concatenate(speech_parts) if speech_parts else np.zeros(sr, dtype=np.float32)
    mix = speech.copy()
    if enable_music:
        bed = _build_music_bed(mix.size, shot_spans, sr)
        mix += bed * _compute_duck_gain(speech, sr, floor_gain=0.28) * 0.85

    prev_room = None
    for sp in shot_spans:
        s_idx = int(round(sp["start_sec"] * sr))
        if sp["sfx"]:
            fx = make_sfx(sp["sfx"], sr=sr, seed=100 + sp["index"])
            if sp.get("sfx_at") is not None:  # on the action, not on the cut
                s_idx += int(staging.clock({"at": sp["sfx_at"]}, sp["duration"]) * sr)
            if fx.size and s_idx < mix.size:
                e_idx = min(mix.size, s_idx + fx.size)
                mix[s_idx:e_idx] += fx[:e_idx - s_idx] * 0.55
        elif prev_room is not None and sp["room"] != prev_room and enable_music:
            ch = make_sfx("chime", sr=sr, seed=200 + sp["index"])
            if ch.size and s_idx < mix.size:
                e_idx = min(mix.size, s_idx + ch.size)
                mix[s_idx:e_idx] += ch[:e_idx - s_idx] * 0.14
        prev_room = sp["room"]
        if sp.get("clock"):
            ticks = [(k * 0.25, "pop", 0.22) for k in range(int(min(sp["duration"], 4.0) / 0.25))]
            for at, kind, gain in ticks + [(CLOCK_RUN_SEC, "chime", 0.6)]:
                a = s_idx + int(at * sr)
                fx = make_sfx(kind, sr=sr, seed=7)
                if a < mix.size:
                    b = min(mix.size, a + fx.size)
                    mix[a:b] += fx[:b - a] * gain

    mix = np.tanh(_normalize_peak(mix, 0.94) * 1.05) * 0.95
    _write_wav_mono(out_wav, mix, sr)
    return shot_spans


# ---------- BLENDER MANIFEST, CLI & DIAGNOSTICS ----------
def _mouth_target_for_shot(shot: dict) -> str:
    """Which character's mouth follows this line's audio.

    The speaker always drives their own mouth. When the narrator is speaking and
    exactly one character is on screen, that character speaks the line instead of
    standing there with a frozen face.
    """
    speaker = str(shot.get("speaker") or "NARRATOR").strip()
    raw_cast = shot.get("cast")
    cast = [m for m in raw_cast if isinstance(m, dict)] if isinstance(raw_cast, list) else []
    ids = [str(m.get("id") or "").strip() for m in cast]
    if speaker.upper() == "NARRATOR":
        # Narration is the narrator's line: nobody on screen mouths it.
        return ""
    for cid in ids:
        if cid.upper() == speaker.upper():
            return cid
    return ""


def write_blender_manifest(
    story: dict,
    shot_spans: list[dict],
    shot_samples: list[np.ndarray],
    engine: str,
    render_fps: int,
    scale: int,
    img_format: str,
    frames_dir: Path,
    manifest_path: Path,
    fast: bool = False,
    aa: str = "",
    preset: str = DEFAULT_PRESET,
    jpeg_quality: int = 92,
    use_textures: bool | None = None,
    profile: str | None = None,
    lighting: str | None = None,
    props_config: dict | None = None,
) -> list[tuple[int, int]]:
    rw = max(160, (int(round(W * (scale / 100.0))) // 2) * 2)
    rh = max(90, (int(round(H * (scale / 100.0))) // 2) * 2)
    render_shots, render_ranges = [], []
    rf_cursor = 1
    for shot, sp, samples in zip(story["shots"], shot_spans, shot_samples):
        rf_count = max(1, int(round(sp["duration"] * render_fps)))
        aligned = _aligned_shot_clip(shot, samples, sp["duration"])
        openness, wideness, energies = _compute_speech_track(aligned, rf_count)
        mouth_target = _mouth_target_for_shot(shot)
        if not mouth_target:
            openness = [0.0] * rf_count
        if str(shot.get("insert", "")) in INSERT_KINDS:
            rf_count = 1
        render_shots.append({
            **shot,
            "index": sp["index"],
            "start_frame": rf_cursor,
            "end_frame": rf_cursor + rf_count - 1,
            "frames": rf_count,
            "num_frames": rf_count,
            "duration": sp["duration"],
            "mouth_flags": [o > 0.14 for o in openness],
            "mouth_open": openness,
            "mouth_wide": wideness,
            "mouth_target": mouth_target,
            "energy": energies,
            "out_start_frame": sp["start_frame"],
            "out_end_frame": sp["end_frame"],
            "out_frames": sp["frames"],
        })
        render_ranges.append((rf_cursor - 1, rf_count))
        rf_cursor += rf_count

    manifest = {
        "title": story.get("title", "Untitled"),
        "preset": str(preset),
        "engine": engine,
        "format": img_format.upper(),
        "jpeg_quality": int(clamp(jpeg_quality, 50, 100)),
        "fast": bool(fast),
        "aa": str(aa or "").strip().upper(),
        "render_fps": int(render_fps),
        "out_fps": OUT_FPS,
        "scale": int(scale),
        "base_width": W,
        "base_height": H,
        "width": rw,
        "height": rh,
        "resolution_percentage": 100,
        "frames_dir": str(frames_dir.resolve()),
        "total_render_frames": rf_cursor - 1,
        "shots": render_shots,
    }
    if use_textures is not None:
        manifest["use_textures"] = bool(use_textures)
    if profile:
        manifest["profile"] = str(profile)
    if lighting:
        manifest["lighting"] = str(lighting)
    if isinstance(props_config, dict):
        manifest["props"] = {
            "enabled": bool(props_config.get("enabled", True)),
            "per_room": int(props_config.get("per_room", 5) or 0),
        }
    if isinstance(story.get("cast_roles"), dict):
        manifest["cast_roles"] = story["cast_roles"]
    manifest["title"] = str(story.get("title") or "")
    _atomic_write_json(manifest_path, manifest)
    return render_ranges


AUTO_CAMERA_BY_BEAT = {
    "title": "establishing",
    "twist": "reveal",
    "punchline": "reaction",
    "dramatic": "slow_zoom",
    "fast": "tracking",
    "list": "medium_dialogue",
    "normal": "medium_dialogue",
}

ROOM_DEFAULT_LIGHTING = {
    "classroom": "classroom_day",
    "classroom_wide": "classroom_day",
    "hallway": "classroom_day",
    "office": "classroom_day",
    "police_station": "classroom_day",
    "shop": "classroom_day",
    "hospital": "classroom_day",
    "house": "indoor_warm",
    "bedroom_window": "indoor_warm",
    "city_street": "morning",
    "park": "morning",
    "rooftop": "sunset",
    "alleyway": "night_neon",
    "subway_platform": "night_neon",
    "lab_interior": "reveal",
}

LIGHTING_KEYWORDS = (
    (("midnight", "at night", "nightfall", "3:00 am", "dark", "blackout"), "night_neon"),
    (("sunset", "dusk", "golden hour", "sundown"), "sunset"),
    (("scream", "horror", "blood", "monster", "shadow"), "horror"),
    (("reveal", "secret", "truth", "finally"), "reveal"),
    (("storm", "thunder", "rain", "lightning"), "storm"),
)


def _auto_camera(beat: str, text: str) -> str:
    """Pick a camera move from the beat, with a couple of text hints."""
    b = str(beat or "normal").lower().strip()
    t = str(text or "").lower()
    if "?" in t and b in ("normal", "dramatic"):
        return "reaction"
    if any(w in t for w in ("suddenly", "then something", "behind you")):
        return "reveal"
    return AUTO_CAMERA_BY_BEAT.get(b, "medium_dialogue")


def _auto_lighting(room: str, text: str, beat: str) -> str:
    """Choose a lighting mood from the room first, then the dialogue keywords."""
    t = str(text or "").lower()
    for words, mood in LIGHTING_KEYWORDS:
        if any(w in t for w in words):
            return mood
    r = str(room or "").lower().strip()
    if r in ROOM_DEFAULT_LIGHTING:
        return ROOM_DEFAULT_LIGHTING[r]
    if str(beat or "").lower().strip() == "twist":
        return "reveal"
    return "morning"


def _cli_has(flag: str) -> bool:
    """True when the user actually passed this flag (argparse defaults hide that)."""
    return any(a == flag or a.startswith(flag + "=") for a in sys.argv[1:])


def build_blender_cmd(
    manifest_path: Path,
    extra_args: list[str] | None = None,
    use_textures: bool | None = None,
    profile: str | None = None,
    lighting: str | None = None,
) -> list[str]:
    extra = extra_args if extra_args is not None else os.getenv("BLENDER_EXTRA_ARGS", "").split()
    flags: list[str] = []
    if use_textures is True:
        flags.append("--use-textures")
    elif use_textures is False:
        flags.append("--no-textures")
    if profile:
        flags += ["--profile", str(profile)]
    if lighting:
        flags += ["--lighting", str(lighting)]
    return [
        "blender", "--background", "--python-exit-code", "1",
        "--python", str(BLENDER_SCRIPT), "--", str(manifest_path), *flags, *extra,
    ]


def _dump_blender_diagnostics(frames_dir: Path, manifest_path: Path, tail_lines: list[str]) -> str:
    lines = [
        "--- BLENDER DIAGNOSTICS ---",
        f"Script: {BLENDER_SCRIPT} (exists={BLENDER_SCRIPT.is_file()}, size={BLENDER_SCRIPT.stat().st_size if BLENDER_SCRIPT.is_file() else 0})",
        f"Manifest: {manifest_path} (exists={manifest_path.is_file()})",
        f"Frames dir: {frames_dir} (exists={frames_dir.is_dir()})",
        "Last Blender output lines:",
        *(tail_lines[-50:] or ["(none)"]),
    ]
    report = "\n".join(lines)
    try:
        BUILD_DIR.mkdir(parents=True, exist_ok=True)
        (BUILD_DIR / "blender_diagnostics.txt").write_text(report + "\n", encoding="utf-8")
    except OSError:
        pass
    return report


def run_blender_render(
    manifest_path: Path,
    frames_dir: Path,
    use_textures: bool | None = None,
    profile: str | None = None,
    lighting: str | None = None,
    jobs: int = 1,
) -> list[str]:
    if not BLENDER_SCRIPT.is_file() or BLENDER_SCRIPT.stat().st_size == 0:
        sys.exit(f"ERROR: Missing or empty Blender script: {BLENDER_SCRIPT}")
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.rglob("*"):
        if old.is_file() and old.suffix.lower() in IMAGE_EXTS:
            old.unlink(missing_ok=True)

    jobs = max(1, int(jobs or 1))
    base_cmd = build_blender_cmd(manifest_path, use_textures=use_textures, profile=profile, lighting=lighting)
    tail_lines: list[str] = []
    t_start = time.time()

    def _keep(line: str, prefix: str = "") -> None:
        if not line:
            return
        tail_lines.append(f"{prefix}{line}")
        if len(tail_lines) > 120:
            del tail_lines[:40]
        if line.startswith("[BLENDER]") or "ERROR" in line or "WARN" in line or "Traceback" in line:
            log(f"{prefix}{line}" if prefix else line)

    if jobs == 1:
        log(f"Running Blender: {' '.join(base_cmd)}")
        proc = subprocess.Popen(base_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            _keep(raw_line.rstrip())
        rc = proc.wait()
        if rc != 0:
            log(_dump_blender_diagnostics(frames_dir, manifest_path, tail_lines))
            sys.exit(f"ERROR: Blender render failed with exit code {rc}.")
        return tail_lines

    # Parallel shards: every process renders a slice of the shot list, and each
    # shot writes its own frame folder, so the shards never touch the same file.
    log(f"Running {jobs} Blender shards in parallel (each renders every {jobs}th shot)")
    procs: list[tuple[int, subprocess.Popen]] = []
    for i in range(1, jobs + 1):
        cmd = [*base_cmd, "--shard", f"{i}/{jobs}"]
        procs.append((i, subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)))

    import threading
    lock = threading.Lock()

    def _drain(idx: int, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            with lock:
                _keep(raw_line.rstrip(), prefix=f"[shard {idx}] ")

    threads = [threading.Thread(target=_drain, args=(i, proc), daemon=True) for i, proc in procs]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    # The drain threads end when a shard closes stdout, which can be a moment
    # before the process itself exits: wait so returncode is a real exit code.
    for _i, proc in procs:
        try:
            proc.wait(timeout=120)
        except Exception:
            pass
    failed = [(i, proc.returncode) for i, proc in procs if proc.returncode != 0]
    if failed:
        log(_dump_blender_diagnostics(frames_dir, manifest_path, tail_lines))
        detail = ", ".join(f"shard {i} exit {rc}" for i, rc in failed)
        sys.exit(f"ERROR: Blender render failed ({detail}).")
    log(f"All {jobs} shards finished in {time.time() - t_start:.1f}s")
    return tail_lines


def _natural_sort_key(val: Path | str) -> list[tuple[int, int | str]]:
    return [(0, int(tok)) if tok.isdigit() else (1, tok.lower()) for tok in re.split(r"(\d+)", str(val))]


def collect_rendered_frames(frames_dir: Path, manifest_path: Path, tail_lines: list[str]) -> list[Path]:
    files = sorted((p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS), key=lambda p: _natural_sort_key(p.name)) if frames_dir.is_dir() else []
    if not files and frames_dir.is_dir():
        files = sorted((p for p in frames_dir.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS), key=_natural_sort_key)
    if not files:
        log(_dump_blender_diagnostics(frames_dir, manifest_path, tail_lines))
        sys.exit(f"ERROR: Blender produced zero frame images in {frames_dir}.")
    return files


# ---------- COMPOSITING & ENCODE ----------
# Grade presets are tuned for a bright, saturated, readable "YouTube Roblox" look:
# lifted midtones, punchy contrast, vivid colour, and only a whisper of vignette.
# gamma  > 1.0 brightens midtones (the big fix vs the old murky test render)
# contrast is a real S-curve (the old curve was inverted and flattened the image)
_MOOD_GRADE_PARAMS = {
    "classroom_day": {
        "gains": (1.03, 1.03, 1.02), "offsets": (8.0, 8.0, 9.0),
        "contrast": 0.22, "gamma": 1.16,
        "vig_strength": 0.12, "vig_color": (28, 34, 44),
        "bloom_thresh": 205.0, "bloom_strength": 0.26, "clarity": 0.34, "sat": 1.30,
    },
    "indoor_warm": {
        "gains": (1.10, 1.02, 0.92), "offsets": (14.0, 10.0, 4.0),
        "contrast": 0.20, "gamma": 1.22,
        "vig_strength": 0.15, "vig_color": (48, 30, 18),
        "bloom_thresh": 198.0, "bloom_strength": 0.32, "clarity": 0.34, "sat": 1.26,
    },
    "horror": {
        "gains": (0.94, 0.98, 1.06), "offsets": (6.0, 6.0, 10.0),
        "contrast": 0.34, "gamma": 1.42,
        "vig_strength": 0.30, "vig_color": (10, 12, 20),
        "bloom_thresh": 190.0, "bloom_strength": 0.30, "clarity": 0.40, "sat": 1.18,
    },
    "reveal": {
        "gains": (1.04, 1.08, 1.14), "offsets": (10.0, 12.0, 18.0),
        "contrast": 0.28, "gamma": 1.28,
        "vig_strength": 0.18, "vig_color": (18, 26, 52),
        "bloom_thresh": 196.0, "bloom_strength": 0.40, "clarity": 0.40, "sat": 1.38,
    },
    "storm": {
        "gains": (1.02, 1.06, 1.14), "offsets": (10.0, 10.0, 16.0),
        "contrast": 0.26, "gamma": 1.34,
        "vig_strength": 0.16, "vig_color": (16, 28, 56),
        "bloom_thresh": 200.0, "bloom_strength": 0.34, "clarity": 0.38, "sat": 1.36,
    },
    "night_neon": {
        "gains": (1.06, 1.00, 1.16), "offsets": (10.0, 6.0, 16.0),
        "contrast": 0.26, "gamma": 1.32,
        "vig_strength": 0.16, "vig_color": (22, 14, 48),
        "bloom_thresh": 195.0, "bloom_strength": 0.40, "clarity": 0.38, "sat": 1.42,
    },
    "morning": {
        "gains": (1.06, 1.04, 0.99), "offsets": (8.0, 7.0, 4.0),
        "contrast": 0.16, "gamma": 1.10,
        "vig_strength": 0.05, "vig_color": (60, 46, 30),
        "bloom_thresh": 220.0, "bloom_strength": 0.20, "clarity": 0.34, "sat": 1.24,
    },
    "day": {
        "gains": (1.03, 1.03, 1.04), "offsets": (6.0, 6.0, 6.0),
        "contrast": 0.18, "gamma": 1.08,
        "vig_strength": 0.05, "vig_color": (30, 36, 44),
        "bloom_thresh": 222.0, "bloom_strength": 0.16, "clarity": 0.34, "sat": 1.22,
    },
    "sunset": {
        "gains": (1.14, 1.00, 0.86), "offsets": (9.0, 3.0, 0.0),
        "contrast": 0.20, "gamma": 1.14,
        "vig_strength": 0.12, "vig_color": (64, 30, 34),
        "bloom_thresh": 205.0, "bloom_strength": 0.30, "clarity": 0.36, "sat": 1.30,
    },
    "lab_alert": {
        "gains": (1.12, 0.94, 1.04), "offsets": (8.0, 2.0, 8.0),
        "contrast": 0.24, "gamma": 1.28,
        "vig_strength": 0.16, "vig_color": (58, 14, 26),
        "bloom_thresh": 198.0, "bloom_strength": 0.38, "clarity": 0.38, "sat": 1.36,
    },
    "gold_epic": {
        "gains": (1.14, 1.06, 0.92), "offsets": (8.0, 5.0, 2.0),
        "contrast": 0.22, "gamma": 1.22,
        "vig_strength": 0.14, "vig_color": (26, 30, 54),
        "bloom_thresh": 202.0, "bloom_strength": 0.34, "clarity": 0.36, "sat": 1.36,
    },
}

_GRADE_DEFAULTS = {
    "gains": (1.0, 1.0, 1.0), "offsets": (0.0, 0.0, 0.0),
    "contrast": 0.18, "sat": 1.12, "gamma": 1.08,
    "vig_strength": 0.10, "vig_color": (24, 28, 40),
    "bloom_thresh": 210.0, "bloom_strength": 0.24, "clarity": 0.34,
}


def _grade_params(mood: str) -> dict:
    key = str(mood or "day").lower().strip()
    base = dict(_GRADE_DEFAULTS)
    if key in _MOOD_GRADE_PARAMS:
        base.update(_MOOD_GRADE_PARAMS[key])
    return base


def _contrast_curve(x: np.ndarray, contrast: float) -> np.ndarray:
    """True S-curve: deepens shadows, brightens highlights, keeps 0/0.5/1 fixed."""
    d = np.clip(x * 2.0 - 1.0, -1.0, 1.0)
    k = min(0.45, max(0.0, float(contrast)) * 1.5)
    s = 0.5 + 0.5 * (d + k * d * (1.0 - d * d))
    return np.clip(s, 0.0, 1.0)


def _get_mood_luts(mood: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    key = str(mood or "day").lower().strip()
    if key in _MOOD_LUT_CACHE:
        return _MOOD_LUT_CACHE[key]
    p = _grade_params(key)
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    y = _contrast_curve(x, p["contrast"])
    # Midtone lift (gamma) is what turns a murky night render into a bright, readable one.
    y = np.power(np.clip(y, 0.0, 1.0), 1.0 / max(0.2, float(p["gamma"])))
    luts = []
    for g, off in zip(p["gains"], p["offsets"]):
        ch = np.clip(y * 255.0 * float(g) + float(off), 0.0, 255.0).astype(np.uint8)
        luts.append(ch)
    res = (luts[0], luts[1], luts[2], float(p["sat"]))
    _MOOD_LUT_CACHE[key] = res
    return res


def _get_vignette_mask(w: int, h: int, mood: str) -> tuple[np.ndarray, np.ndarray]:
    key = str(mood or "day").lower().strip()
    ck = (w, h, key)
    if ck in _VIGNETTE_CACHE:
        return _VIGNETTE_CACHE[ck]
    p = _grade_params(key)
    yy, xx = np.ogrid[:h, :w]
    nx = (xx - (w - 1) * 0.5) / max(1.0, w * 0.5)
    ny = (yy - (h - 1) * 0.5) / max(1.0, h * 0.5)
    dist2 = nx * nx + ny * ny
    # Start the falloff much further out so the frame stays bright and clean.
    alpha = np.clip((dist2 - 0.55) / 1.65, 0.0, 1.0) ** 1.9 * float(p["vig_strength"])
    alpha = alpha.astype(np.float32)[..., None]
    keep = (1.0 - alpha).astype(np.float32)
    tint = (alpha * np.array(p["vig_color"], dtype=np.float32)[None, None, :]).astype(np.float32)
    _VIGNETTE_CACHE[ck] = (keep, tint)
    return keep, tint


def _apply_upscale_sharpen(img: Image.Image, scale: int) -> Image.Image:
    if scale >= 100:
        return img
    pct = int(clamp(round((100 - scale) * 2.2), 35, 75))
    return img.filter(ImageFilter.UnsharpMask(radius=1.1, percent=pct, threshold=3))


def _apply_fake_bloom(img: Image.Image, mood: str) -> Image.Image:
    p = _grade_params(mood)
    strength = float(p["bloom_strength"])
    thresh = float(p["bloom_thresh"])
    if strength <= 0.01:
        return img
    bw, bh = max(80, img.width // max(4, round(min(img.size) / 270))), max(45, img.height // max(4, round(min(img.size) / 270)))
    small = np.asarray(img.resize((bw, bh), Image.Resampling.BILINEAR), dtype=np.float32)
    luma = small[..., 0] * 0.299 + small[..., 1] * 0.587 + small[..., 2] * 0.114
    mask = np.clip((luma - thresh) / max(1.0, 255.0 - thresh), 0.0, 1.0)[..., None]
    glow_small = Image.fromarray(np.clip(small * mask, 0.0, 255.0).astype(np.uint8), "RGB")
    glow_small = glow_small.filter(ImageFilter.GaussianBlur(radius=6))
    glow = np.asarray(glow_small.resize(img.size, Image.Resampling.BILINEAR), dtype=np.float32)
    base = np.asarray(img, dtype=np.float32)
    # Soft screen-blend keeps whites from clipping flatly.
    screened = 255.0 - (255.0 - base) * (255.0 - np.clip(glow * strength, 0.0, 255.0)) / 255.0
    return Image.fromarray(np.clip(screened, 0.0, 255.0).astype(np.uint8), "RGB")


def _apply_clarity(img: Image.Image, mood: str) -> Image.Image:
    """Local-contrast (unsharp) pass: makes blocky shapes read as solid 3D form."""
    amount = float(_grade_params(mood).get("clarity", 0.0) or 0.0)
    if amount <= 0.01:
        return img
    pct = int(clamp(round(amount * 100.0), 0, 120))
    return img.filter(ImageFilter.UnsharpMask(radius=1.6, percent=pct, threshold=3))


def apply_mood_grade(img: Image.Image, mood: str, enable_bloom: bool = True) -> Image.Image:
    lut_r, lut_g, lut_b, sat = _get_mood_luts(mood)
    arr = np.asarray(img, dtype=np.uint8)
    out = np.empty_like(arr, dtype=np.float32)
    out[..., 0] = lut_r[arr[..., 0]]
    out[..., 1] = lut_g[arr[..., 1]]
    out[..., 2] = lut_b[arr[..., 2]]
    if abs(sat - 1.0) > 1e-3:
        luma = (out[..., 0] * 0.299 + out[..., 1] * 0.587 + out[..., 2] * 0.114)[..., None]
        out = luma + (out - luma) * sat
    keep, tint = _get_vignette_mask(img.width, img.height, mood)
    out = out * keep + tint
    graded = Image.fromarray(np.clip(out, 0.0, 255.0).astype(np.uint8), "RGB")
    if enable_bloom:
        graded = _apply_fake_bloom(graded, mood)
    # Clarity goes last so the bloom pass cannot soften the edge definition away.
    if os.getenv("EPISODE_PIL_CLARITY", "").strip() in ("1", "true", "yes"):
        graded = _apply_clarity(graded, mood)
    return graded


def apply_shake(img: Image.Image, local_frame: int, local_t: float) -> Image.Image:
    amp = int(round(12.0 * _UI * math.exp(-3.5 * local_t)))
    if amp <= 0:
        return img
    dx = math.sin(local_frame * 2.9) * amp
    dy = math.cos(local_frame * 3.7) * amp * 0.6
    # Zoom-pad so shake offset never exposes black borders on any edge.
    pad = 14.0
    w, h = img.size
    zoom = max((w + 2.0 * pad) / w, (h + 2.0 * pad) / h)
    inv_z = 1.0 / zoom
    ox = (w - w * inv_z) * 0.5 - dx * inv_z
    oy = (h - h * inv_z) * 0.5 - dy * inv_z
    # Clamp offsets strictly inside source bounds.
    ox = clamp(ox, 0.0, max(0.0, w - w * inv_z))
    oy = clamp(oy, 0.0, max(0.0, h - h * inv_z))
    return img.transform(img.size, Image.Transform.AFFINE, (inv_z, 0.0, ox, 0.0, inv_z, oy), resample=Image.Resampling.BILINEAR)


def apply_flash(img: Image.Image, local_t: float, mood: str = "") -> Image.Image:
    if local_t >= 0.22:
        return img
    strength = (1.0 - local_t / 0.22) * 0.72
    if mood == "storm":
        flash_col = (212, 244, 255)
    elif mood == "lab_alert":
        flash_col = (255, 214, 224)
    else:
        flash_col = (255, 252, 244)
    tint = Image.new("RGB", img.size, flash_col)
    return Image.blend(img, tint, strength)


def _draw_badge(overlay: Image.Image, badge: str) -> None:
    d = ImageDraw.Draw(overlay)
    w, h = overlay.size
    tall = h > w  # a phone screen needs bigger letters, clear of the app's own buttons at the top
    size = int(w * 0.085) if tall else 26
    while size > 20 and d.textlength(badge, font=load_font(size, heavy=True)) > w * 0.7:
        size -= 2
    font = load_font(size, heavy=True)
    when = re.match(r"^(\d{1,2}):(\d\d)\b", badge)
    face = int(size * 1.15) if when else 0  # a time gets a little clock in front of it
    pad = int(size * 0.42)
    tw, th = int(d.textlength(badge, font=font)), int(size * 1.15)
    x = (w - (tw + face + pad * (3 if when else 2))) // 2 if tall else 36
    y = int(h * 0.075) if tall else 28
    box = (x, y, x + tw + face + pad * (3 if when else 2), y + th + pad)
    d.rounded_rectangle([v + o for v, o in zip(box, (3, 6, 3, 6))], radius=pad, fill=(0, 0, 0, 110))
    d.rounded_rectangle(box, radius=pad, fill=(10, 16, 30, 225), outline=(255, 214, 110, 255), width=max(3, size // 16))
    mid = (box[1] + box[3]) // 2
    if when:
        cx, r = x + pad + face // 2, face / 2
        d.ellipse((cx - r, mid - r, cx + r, mid + r), fill=(247, 235, 205, 255), outline=(120, 70, 35, 255), width=max(2, size // 14))
        hour, minute = int(when.group(1)) % 12, int(when.group(2))
        for turn, reach, thick in ((hour + minute / 60.0, 0.45, 9), (minute / 5.0, 0.7, 14)):
            a = math.radians(turn * 30.0)
            d.line([(cx, mid), (cx + math.sin(a) * r * reach, mid - math.cos(a) * r * reach)], fill=(45, 32, 28, 255), width=max(2, size // thick))
    d.text((box[2] - pad - tw / 2, mid), badge, font=font, fill=(255, 255, 255, 255), anchor="mm")


def _wrap_balanced(text: str, width: int = 38, max_lines: int = 3) -> list[str]:
    clean = " ".join(text.split())
    if len(clean) <= width:
        return [clean] if clean else []
    words = clean.split()
    lines = textwrap.wrap(clean, width=width)
    if len(lines) == 2 and len(words) >= 4:
        best_split = min(
            range(1, len(words)),
            key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))),
        )
        left = " ".join(words[:best_split])
        right = " ".join(words[best_split:])
        if len(left) <= width + 6 and len(right) <= width + 6:
            return [left, right]
    return lines[:max_lines]


def _new_overlay() -> Image.Image:
    """Overlays are authored at the live output size (16:9 or 9:16)."""
    return Image.new("RGBA", (W, H), (0, 0, 0, 0))


def _fit_overlay(overlay: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Scale a 720p-authored overlay to the output size once, not per frame."""
    if overlay.size == size:
        return overlay
    return overlay.resize(size, RESAMPLE_LANCZOS)


def _blit_overlay(base: Image.Image, overlay: Image.Image) -> Image.Image:
    if overlay.size != base.size:
        overlay = overlay.resize(base.size, RESAMPLE_LANCZOS)
    return Image.alpha_composite(base, overlay)


def _composite_title_card(rgba: Image.Image, title_card: str, local_t: float) -> Image.Image:
    tl = _build_title_layers(rgba.size, title_card, ease_out_back(min(1.0, local_t / 0.28), overshoot=1.18))
    if tl is None:
        return rgba
    shadow, glow, layer = tl
    out = Image.alpha_composite(Image.alpha_composite(Image.alpha_composite(rgba, _scale_up(shadow, rgba.size)), _scale_up(glow, rgba.size)), _scale_up(layer, rgba.size))
    return out


def _scale_up(layer: Image.Image, size: tuple[int, int]) -> Image.Image:
    if layer.size == size:
        return layer
    return layer.resize(size, RESAMPLE_LANCZOS)


# --- caption styling -------------------------------------------------------
CAPTION_WHITE = (255, 255, 255, 255)
CAPTION_YELLOW = (255, 216, 59, 255)
CAPTION_OUTLINE = (10, 8, 12, 255)
CAPTION_SHADOW = (0, 0, 0, 150)

# Words that never deserve the yellow pop.
_STOPWORDS = frozenset(
    """a an the and or but if so then than that this these those there here
    is are was were be been being am do does did doing have has had having
    i you he she it we they me him her us them my your his its our their
    to of in on at by for with from as into onto over under about up down out
    not no yes just very really too also only even still yet already
    what who when where why how which whose will would can could should shall may might must
    said says say tell told get got go going gone come came
    """.split()
)


def _pick_keyword(text: str) -> str:
    """Choose one word to pop in yellow: the most specific-looking word."""
    words = [w for w in re.findall(r"[A-Za-z0-9'\-]+", text or "")]
    if not words:
        return ""
    scored = []
    for i, w in enumerate(words):
        lw = w.lower().strip("'-")
        if not lw or lw in _STOPWORDS:
            continue
        score = len(lw)
        if any(ch.isdigit() for ch in lw):
            score += 4
        if w[:1].isupper() and i > 0:
            score += 3
        if lw.endswith(("ing", "ed", "ly")):
            score -= 1
        scored.append((score, i, w))
    if not scored:
        return max(words, key=len)
    return max(scored)[2]


def _px(n: int) -> int:
    """A line width drawn for 1080p, kept in proportion on bigger frames."""
    return max(n, round(n * min(W, H) / 1080))


def _draw_outlined_text(d, xy, text, font, fill, stroke=6, shadow=True):
    x, y = xy
    if shadow:
        d.text((x + 3, y + 4), text, font=font, fill=CAPTION_SHADOW,
               stroke_width=stroke + 1, stroke_fill=CAPTION_SHADOW)
    d.text((x, y), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=CAPTION_OUTLINE)


def _draw_subtitle(overlay: Image.Image, text: str, speaker: str) -> None:
    """Bold outlined caption with one yellow keyword pop. No backing box."""
    d = ImageDraw.Draw(overlay)
    wrap_chars = 34 if overlay.width >= 1000 else max(16, int(overlay.width / 22))
    lines = _wrap_balanced(text, width=wrap_chars, max_lines=3)
    if not lines:
        return

    font = load_font(40, heavy=True)
    lh = 50
    stroke = 7
    key_word = _pick_keyword(text)

    sp = (speaker or "NARRATOR").upper().strip()
    sp_col = SPEAKER_COLORS.get(sp, (255, 255, 255))

    # measure
    widths, bboxes = [], []
    for ln in lines:
        bb = d.textbbox((0, 0), ln, font=font, stroke_width=stroke)
        bboxes.append(bb)
        widths.append(bb[2] - bb[0])
    max_tw = max(widths)
    total_h = len(lines) * lh

    bottom_margin = int(overlay.height * 0.075)
    y0 = overlay.height - bottom_margin - total_h
    x0 = (overlay.width - max_tw) // 2

    # speaker tag: small coloured uppercase label, outlined, no rectangle
    if sp != "NARRATOR":
        tag_font = load_font(23, heavy=True)
        tbb = d.textbbox((0, 0), sp, font=tag_font, stroke_width=4)
        d.text(
            ((overlay.width - (tbb[2] - tbb[0])) // 2, y0 - 34),
            sp, font=tag_font, fill=(*sp_col, 255), stroke_width=4, stroke_fill=CAPTION_OUTLINE,
        )

    y = y0
    for ln, tw, bb in zip(lines, widths, bboxes):
        x = (overlay.width - tw) // 2
        _draw_outlined_text(d, (x, y - bb[1]), ln, font, CAPTION_WHITE, stroke=stroke)
        # repaint the chosen keyword in yellow over the same glyph positions
        if key_word:
            idx = ln.lower().find(key_word.lower())
            if idx >= 0:
                pre = ln[:idx]
                pw = d.textbbox((0, 0), pre, font=font)[2] if pre else 0
                _draw_outlined_text(
                    d, (x + pw, y - bb[1]), ln[idx:idx + len(key_word)], font, CAPTION_YELLOW, stroke=stroke
                )
        y += lh


def _word_chunks(text: str) -> list[str]:
    """Split a line into one-word pops; short words ride with the next word."""
    chunks, held = [], []
    for word in (text or "").split():
        held.append(word)
        if word.strip(".,!?;:'\"-"):
            chunks.append(" ".join(held))
            held = []
    if held:
        chunks.append(" ".join(held))
    return chunks


def _chunk_at(chunks: list[str], t: float, speech_sec: float, lead: float = 0.05) -> int:
    """Which chunk is on screen at time t, sharing the line by letter count."""
    weights = [len(c) + 2 for c in chunks]
    pos = max(0.0, t - lead) / max(0.01, speech_sec) * sum(weights)
    acc = 0
    for i, w in enumerate(weights):
        acc += w
        if pos < acc:
            return i
    return len(chunks) - 1


def _draw_word(overlay: Image.Image, chunk: str, keyword: str) -> None:
    """One large caption pop in the lower third."""
    d = ImageDraw.Draw(overlay)
    words = [w.lower().strip(".,!?;:'\"") for w in chunk.split()]
    loud = chunk.rstrip("'\"").endswith("!") or bool(keyword and keyword.lower() in words)
    if loud:
        chunk = chunk.upper()
    size = int(min(overlay.width, overlay.height) * (0.105 if loud else 0.083))
    while True:
        font = _serif_font(size)
        bb = d.textbbox((0, 0), chunk, font=font, stroke_width=_px(9))
        if bb[2] - bb[0] <= overlay.width * 0.9 or size <= 24:
            break
        size -= 4
    x = (overlay.width - (bb[2] - bb[0])) // 2 - bb[0]
    y = int(overlay.height * 0.71) - (bb[3] - bb[1]) // 2 - bb[1]
    _draw_outlined_text(d, (x, y), chunk, font, (255, 221, 138, 255) if loud else CAPTION_WHITE, stroke=_px(9))


def _serif_font(size: int):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"):
        if os.path.exists(path):
            return ImageFont.truetype(path, int(size))
    return load_font(size, heavy=True)


INSERT_KINDS = ("note", "clock")
CLOCK_RUN_SEC = 1.6


def _clock_layer(text: str, t: float) -> Image.Image:
    """One animated clock frame: pops in, winds, then rattles as it strikes."""
    layer = _new_overlay()
    _draw_insert(layer, "clock", text, t)
    grow = min(1.0, 0.6 + 0.4 * ease_out_back(min(1.0, t / 0.25)))
    ring = max(0.0, t - CLOCK_RUN_SEC)
    angle = 5.0 * math.sin(ring * 38.0) * math.exp(-5.0 * ring) if ring else 0.0
    centre = (layer.width // 2, int(layer.height * 0.42))
    if angle:
        layer = layer.rotate(angle, center=centre, resample=Image.BICUBIC)
    if grow < 0.999:
        small = layer.resize((int(layer.width * grow), int(layer.height * grow)), RESAMPLE_LANCZOS)
        layer = _new_overlay()
        layer.paste(small, (int(centre[0] * (1 - grow)), int(centre[1] * (1 - grow))))
    return _fit_overlay(layer, (W, H))




def _draw_insert(overlay: Image.Image, kind: str, text: str, t: float = 99.0) -> None:
    """Close-up of a story object: a handwritten-style note, or a clock face."""
    d = ImageDraw.Draw(overlay)
    w, h = overlay.size
    side = int(min(w, h) * 0.66)
    cx, cy = w // 2, int(h * 0.42)
    box = (cx - side // 2, cy - side // 2, cx + side // 2, cy + side // 2)
    ink, paper = (45, 32, 28, 255), (247, 235, 205, 255)
    if kind == "clock":
        d.ellipse(box, fill=paper, outline=(120, 70, 35, 255), width=max(6, side // 24))
        r = side / 2.0

        def point(hour: float, k: float) -> tuple[float, float]:
            a = math.radians(hour * 30.0)
            return cx + math.sin(a) * r * k, cy - math.cos(a) * r * k

        num = load_font(max(12, side // 13), heavy=True)
        for n in range(1, 13):
            d.text(point(n, 0.74), str(n), font=num, fill=ink, anchor="mm")
        try:
            hh, mm = (int(x) for x in (text or "6:00").split(":")[:2])
        except ValueError:
            hh, mm = 6, 0
        # The hands wind forward over the last hour and stop on the time.
        left = (1.0 - min(1.0, t / CLOCK_RUN_SEC)) ** 2
        now = (hh % 12) * 60 + mm - 60.0 * left
        d.line([(cx, cy), point(now / 60.0, 0.45)], fill=ink, width=max(5, side // 30))
        d.line([(cx, cy), point(now / 5.0, 0.62)], fill=ink, width=max(3, side // 55))
        sec = math.floor(min(t, 98.0) * 4.0)  # second hand ticks four times a second
        d.line([(cx, cy), point(sec / 5.0, 0.68)], fill=(190, 55, 40, 255), width=max(2, side // 110))
        k = side // 36
        d.ellipse((cx - k, cy - k, cx + k, cy + k), fill=ink)
    else:  # a parchment big enough to read on a phone with the sound off
        wide = int(min(w, h) * 0.84)
        words = (text or "...").strip().upper()
        size = int(wide * 0.15)
        while True:
            font = _serif_font(size)
            lines = textwrap.wrap(words, width=max(6, int(wide * 0.84 / (size * 0.78)))) or ["..."]
            if size <= 24 or (max(d.textlength(ln, font=font) for ln in lines) <= wide * 0.84 and len(lines) * size * 1.3 <= min(w * 0.95, h * 0.42)):
                break
            size -= 3
        cy = int(h * 0.36) if h > w else int(h * 0.42)
        half, roll = int(len(lines) * size * 0.65 + size * 0.75), max(12, wide // 26)
        left, right = cx - wide // 2, cx + wide // 2
        shade = Image.new("RGBA", overlay.size, (0, 0, 0, 0))
        ImageDraw.Draw(shade).rectangle((left + 8, cy - half, right + 8, cy + half + roll * 2), fill=(0, 0, 0, 150))
        overlay.alpha_composite(shade.filter(ImageFilter.GaussianBlur(18 * _UI)))
        d.rectangle((left + roll, cy - half, right - roll, cy + half), fill=paper, outline=(196, 164, 108, 255), width=max(3, roll // 4))
        for y in (cy - half, cy + half):  # the rolled ends
            d.rounded_rectangle((left, y - roll, right, y + roll), radius=roll, fill=(138, 90, 51, 255), outline=(74, 48, 32, 255), width=max(2, roll // 6))
            d.rounded_rectangle((left + roll * 2, y - roll, right - roll * 2, y + roll), radius=roll // 2, fill=(228, 204, 152, 255))
        for i, ln in enumerate(lines):
            d.text((cx, cy + (i - (len(lines) - 1) / 2.0) * size * 1.3), ln, font=font, fill=ink, anchor="mm")


def _sepia(img: Image.Image) -> Image.Image:
    """Warm monochrome for flashbacks and backstory."""
    return ImageOps.colorize(img.convert("L"), black=(28, 18, 10), white=(255, 238, 205), mid=(150, 118, 82))


def _draw_hook(overlay: Image.Image, text: str) -> None:
    """Bold yellow hook banner near the top of the frame."""
    if not text:
        return
    d = ImageDraw.Draw(overlay)
    font = load_font(max(30, int(overlay.width * 0.036)), heavy=True)
    lines = _wrap_balanced(text, width=30, max_lines=2)
    if not lines:
        return
    lh = int(font.size * 1.18) if hasattr(font, "size") else 48
    y = int(overlay.height * 0.055)
    for ln in lines:
        bb = d.textbbox((0, 0), ln.upper(), font=font, stroke_width=_px(8))
        x = (overlay.width - (bb[2] - bb[0])) // 2
        _draw_outlined_text(d, (x, y - bb[1]), ln.upper(), font, CAPTION_YELLOW, stroke=_px(8))
        y += lh


_EPISODE_HOOK = ""
_HOOK_FRAMES = int(3.5 * OUT_FPS)


def set_episode_hook(story: dict) -> None:
    """Hook line shown at the top for the first ~3.5 s (JSON "hook" or the title)."""
    global _EPISODE_HOOK
    hook = str(story.get("hook") or "").strip()
    if not hook:
        hook = str(story.get("title") or "").strip()
    _EPISODE_HOOK = hook


# --- CPU render budget ------------------------------------------------------
# Calibrated on ubuntu-latest + Blender 5.0 Workbench: 1280x720 at 5x MSAA
# renders ~1.15 s per frame. Everything scales with pixel count and AA cost.
SECONDS_PER_FRAME_720P = 1.15
_AA_COST = {"OFF": 0.62, "FXAA": 0.85, "5": 1.0, "8": 1.25, "11": 1.5, "16": 1.85}
RENDER_BUDGET_SEC = int(os.getenv("RENDER_BUDGET_SEC", "2400"))  # 40 min of a 60 min job


def estimate_render_seconds(total_frames: int, scale: int, aa: str) -> float:
    px = (int(scale) / 100.0) ** 2
    return float(total_frames) * SECONDS_PER_FRAME_720P * px * _AA_COST.get(str(aa).upper(), 1.0)


def fit_render_budget(cfg: dict, total_frames: int, budget: int = RENDER_BUDGET_SEC) -> dict:
    """Step the preset down until the estimated render fits the CPU budget.

    Long-form episodes must never run for hours on a GitHub CPU runner, so this
    trades frames and resolution before it trades the job timing out.
    """
    if total_frames <= 0 or budget <= 0:
        return cfg
    out_fps = max(1, int(OUT_FPS))
    steps = [
        (None, None),
        (max(6, cfg["render_fps"] - 2), None),
        (8, min(cfg["scale"], 85)),
        (8, min(cfg["scale"], 70)),
        (6, min(cfg["scale"], 60)),
    ]
    for fps, scale in steps:
        trial = dict(cfg)
        if fps is not None:
            trial["render_fps"] = fps
        if scale is not None:
            trial["scale"] = scale
        if trial["render_fps"] == cfg["render_fps"] and trial["scale"] == cfg["scale"] and fps is not None:
            continue
        render_frames = int(round(total_frames * trial["render_fps"] / float(out_fps)))
        est = estimate_render_seconds(render_frames, trial["scale"], trial["aa"])
        if est <= budget:
            if trial["render_fps"] != cfg["render_fps"] or trial["scale"] != cfg["scale"]:
                base_frames = int(round(total_frames * cfg["render_fps"] / float(out_fps)))
                base_est = estimate_render_seconds(base_frames, cfg["scale"], cfg["aa"])
                log(
                    f"Render budget: {total_frames} output frames would need ~{base_est / 60:.0f} min at "
                    f"{cfg['render_fps']} fps / {cfg['scale']}%; stepping down to {trial['render_fps']} fps / "
                    f"{trial['scale']}% (~{est / 60:.0f} min) to stay inside {budget // 60} min."
                )
            return trial
    return trial


def check_frame_shape(size: tuple) -> None:
    """A drawn frame of another shape would be stretched to fit, so stop instead."""
    if abs(size[0] * H - size[1] * W) > 0.01 * size[1] * W:
        raise RuntimeError(f"Blender drew {size[0]}x{size[1]} frames for a {W}x{H} video")


def composite_frame(raw_frame: Image.Image, shot: dict, gf: int, lf: int, scale: int = 100) -> Image.Image:
    local_t = lf / float(OUT_FPS)
    mood = shot["mood"]
    img = raw_frame if raw_frame.size == (W, H) else _apply_upscale_sharpen(raw_frame.resize((W, H), RESAMPLE_LANCZOS), scale)
    img = apply_mood_grade(img, mood)
    if shot.get("shake"):
        img = apply_shake(img, lf, local_t)
    if shot.get("flash"):
        img = apply_flash(img, local_t, mood=mood)
    rgba = img.convert("RGBA")
    overlay = _new_overlay()
    fx = effects.effects_for(shot)
    if fx:
        overlay = effects.render(overlay.size, fx, gf / float(OUT_FPS))
    if shot.get("badge"):
        _draw_badge(overlay, shot["badge"])
    if _EPISODE_HOOK and gf < _HOOK_FRAMES:
        _draw_hook(overlay, _EPISODE_HOOK)
    rgba = _blit_overlay(rgba, overlay)
    if shot.get("title_card"):
        rgba = _composite_title_card(rgba, shot["title_card"], local_t)
    sub = _new_overlay()
    _draw_subtitle(sub, shot["text"], shot["speaker"])
    return _blit_overlay(rgba, sub).convert("RGB")


def _build_title_layers(size: tuple[int, int], title_card: str, scale: float) -> tuple[Image.Image, Image.Image, Image.Image] | None:
    lines = [ln.strip().upper() for ln in title_card.split("|") if ln.strip()]
    if not lines:
        return None
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    ds = ImageDraw.Draw(shadow)
    base = max(32, int(round(68 * min(size) / 720.0)))
    probe = load_font(base, heavy=True)
    # break long lines in two before making the lettering smaller
    wrapped = []
    for ln in lines:
        fits = d.textlength(ln, font=probe) <= size[0] * 0.86
        wrapped += [ln] if fits else _wrap_balanced(ln, width=max(8, len(ln) // 2 + 2), max_lines=3)
    widest = max(d.textlength(ln, font=probe) for ln in wrapped)
    font_px = int(min(base, base * size[0] * 0.86 / max(1.0, widest)) * min(scale, 1.08))
    font = load_font(max(12, font_px), heavy=True)
    step = int(font_px * 1.22)
    # Faces sit mid-frame in a vertical short, so the title goes above them.
    y_cursor = int(size[1] * 0.11) if size[1] > size[0] else size[1] // 2 - step * len(wrapped) // 2
    palette = [(255, 255, 255, 255), (255, 214, 64, 255), (72, 225, 255, 255)]
    for i, ln in enumerate(wrapped):
        bb = d.textbbox((0, 0), ln, font=font, stroke_width=_px(6))
        x = (size[0] - (bb[2] - bb[0])) // 2
        ds.text((x + 4, y_cursor + 8), ln, font=font, fill=(0, 0, 0, 185), stroke_width=_px(8), stroke_fill=(0, 0, 0, 150))
        d.text((x, y_cursor), ln, font=font, fill=palette[i % len(palette)], stroke_width=_px(6), stroke_fill=(8, 12, 24, 248))
        y_cursor += step
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=5))
    glow = layer.filter(ImageFilter.GaussianBlur(radius=6))
    return shadow, glow, layer


def composite_and_encode(
    story: dict,
    shot_spans: list[dict],
    render_ranges: list[tuple[int, int]],
    rendered_frames: list[Path],
    mixed_wav: Path,
    out_mp4: Path,
    ffmpeg_preset: str = "medium",
    ffmpeg_crf: int = 17,
    render_scale: int = 100,
    render_fps: int = 12,
    interp: bool = True,
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    preset = os.getenv("FFMPEG_PRESET", "").strip() or ffmpeg_preset
    crf_env = os.getenv("FFMPEG_CRF", "").strip()
    crf = crf_env if crf_env.isdigit() else str(int(clamp(ffmpeg_crf, 12, 28)))
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(OUT_FPS), "-i", "-",
        "-i", str(mixed_wav),
        "-vf", "unsharp=5:5:0.85:5:5:0.0,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        *(("-c:v", "libx264", "-tune", "animation", "-profile:v", "high", "-level", "4.1") if W * H <= 2_300_000
          else ("-c:v", "libx265", "-tag:v", "hvc1", "-x265-params", "log-level=error")),  # H.264 players stop at 4K
        "-pix_fmt", "yuv420p", "-preset", preset, "-crf", crf,
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
        str(out_mp4),
    ]
    log(f"Encoding video via FFmpeg ({W}x{H}, preset={preset}, crf={crf}, tune=animation, bt709)...")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    total_out_frames = shot_spans[-1]["end_frame"]
    rf_total = len(rendered_frames)
    use_per_shot = rf_total == sum(cnt for _s, cnt in render_ranges) and len(render_ranges) == len(shot_spans)
    interpolate = bool(interp) and int(render_fps) < OUT_FPS
    frames_written = 0

    def _grade_one(idx: int, mood_key: str) -> Image.Image:
        with Image.open(rendered_frames[idx]) as im:
            check_frame_shape(im.size)
            base = im.convert("RGB")
            if base.size != (W, H):
                base = _apply_upscale_sharpen(base.resize((W, H), RESAMPLE_LANCZOS), render_scale)
        return apply_mood_grade(base, mood_key)

    # PIL and numpy release the GIL, so several frames are finished at once and
    # written in order. Only a short queue is kept, to hold memory down at 1080p.
    from collections import deque
    from concurrent.futures import Future, ThreadPoolExecutor
    workers = max(1, int(os.getenv("COMPOSITE_JOBS") or min(8, os.cpu_count() or 2)))
    if W * H > 2_300_000 and hasattr(os, "sysconf"):  # a finished 8K frame needs about 3 GB while it is worked on
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
        workers = max(1, min(workers, int(ram * 0.7 / (3.0 * W * H / 33_177_600))))
    grade_pool = ThreadPoolExecutor(max_workers=workers)
    frame_pool = ThreadPoolExecutor(max_workers=workers)
    graded: dict[tuple[int, str], Future] = {}
    queue: deque[Future] = deque()

    def _graded(idx: int, mood_key: str) -> Future:
        ck = (idx, mood_key)
        if ck not in graded:
            graded[ck] = grade_pool.submit(_grade_one, idx, mood_key)
            while len(graded) > 4:
                graded.pop(next(iter(graded)))
        return graded[ck]

    enc_t0 = time.time()
    last_log_t = enc_t0
    log_step = max(240, total_out_frames // 10)
    try:
        for s_idx, (shot, sp, (rf_start, rf_count)) in enumerate(zip(story["shots"], shot_spans, render_ranges)):
            out_n = sp["frames"]
            mood = shot["mood"]
            fx = effects.effects_for(shot)
            badge_text = shot.get("badge", "")
            has_shake = bool(shot.get("shake"))
            has_flash = bool(shot.get("flash"))
            title_card = shot.get("title_card", "")

            flashback = bool(shot.get("flashback"))
            insert_layer = None
            if shot.get("insert") in INSERT_KINDS:
                insert_layer = _new_overlay()
                _draw_insert(insert_layer, shot["insert"], str(shot.get("insert_text", "")))
                insert_layer = _fit_overlay(insert_layer, (W, H))

            words_layer, words_at = None, shot.get("words_at")
            if words_at is not None:
                words_layer = _new_overlay()
                _draw_insert(words_layer, "note", shot["words"])
            lamps = nightlight.lamps_of(rendered_frames[rf_start]) if use_per_shot and shot.get("time") == "night" else []
            out_at = None if shot.get("lights_out") is None else staging.clock({"at": shot["lights_out"]}, sp["duration"])
            badge_layer = None
            if badge_text:
                badge_layer = _new_overlay()
                _draw_badge(badge_layer, badge_text)
                badge_layer = _fit_overlay(badge_layer, (W, H))
            # CAPTION_STYLE=full brings back the whole-sentence captions.
            full_captions = os.getenv("CAPTION_STYLE", "word").strip().lower() == "full"
            chunks = [] if full_captions else _word_chunks(shot["text"])
            keyword = _pick_keyword(shot["text"])
            sub_layers: dict[int, Image.Image] = {}

            def _caption(i: int) -> Image.Image:
                if i not in sub_layers:
                    layer = _new_overlay()
                    if chunks:
                        _draw_word(layer, chunks[i], keyword)
                    else:
                        _draw_subtitle(layer, shot["text"], shot["speaker"])
                    sub_layers[i] = _fit_overlay(layer, (W, H))
                return sub_layers[i]
            title_settled = _build_title_layers((W, H), title_card, ease_out_back(1.0, overshoot=1.18)) if title_card else None

            def _finish(first, second, frac, local_t, gf, lf, fade, day_before, day_time,
                        shake_active, flash_active, title_animating, clock, caption, lamps_now, moon) -> bytes:
                img, nxt = first.result(), second.result()
                if nxt is not img and frac > 0.0:
                    if ImageStat.Stat(ImageChops.difference(
                            img.resize((36, 64)).convert("L"),
                            nxt.resize((36, 64)).convert("L"))).mean[0] > 9.0:
                        img = img if frac < 0.5 else nxt  # too different to blend
                    else:
                        img = Image.blend(img, nxt, frac)
                if day_time:
                    img = apply_time(img, day_before, day_time, fade, lamps_now, moon)
                if cinema_on():
                    img = cinematic_finish(img)
                    if insert_layer is None and not shot.get("dark"):
                        img = float_bits(img, local_t + s_idx * 2.3, seed=s_idx % 5)
                    if shot.get("hit"):
                        img = impact(img, local_t, shot["hit"])
                if flashback:
                    img = _sepia(img)
                if insert_layer is not None:
                    img = img.filter(ImageFilter.GaussianBlur(8 * _UI))
                if shake_active:
                    img = apply_shake(img, lf, local_t)
                if flash_active:
                    img = apply_flash(img, local_t, mood=mood)
                rgba = img.convert("RGBA")
                if fx:
                    rgba = _blit_overlay(rgba, effects.render(rgba.size, fx, gf / float(OUT_FPS)))
                if clock:
                    rgba = _blit_overlay(rgba, _clock_layer(str(shot.get("insert_text", "")), local_t))
                elif insert_layer is not None:
                    rgba = _blit_overlay(rgba, insert_layer)
                if words_layer is not None and local_t >= words_at:  # the paper comes up close, big enough to read
                    k = min(1.0, (local_t - words_at) / 0.3)
                    rgba = Image.blend(rgba, Image.new("RGBA", rgba.size, (8, 10, 20, 255)), 0.35 * k)
                    grow = 0.35 + 0.65 * ease_out_back(k)
                    card = words_layer
                    if k < 1.0:
                        small = words_layer.resize((max(1, int(W * grow)), max(1, int(H * grow))), RESAMPLE_LANCZOS)
                        card = _new_overlay()
                        card.paste(small, (int(W * (1 - grow) / 2), int(H * 0.36 * (1 - grow))))
                    rgba = _blit_overlay(rgba, card)
                if badge_layer is not None:
                    rgba = _blit_overlay(rgba, badge_layer)
                if title_card:
                    tl = _build_title_layers((W, H), title_card, ease_out_back(local_t / 0.28, overshoot=1.18)) if title_animating else title_settled
                    if tl is not None:
                        shadow, glow, layer = tl
                        rgba = _blit_overlay(_blit_overlay(_blit_overlay(rgba, shadow), glow), layer)
                return _blit_overlay(rgba, caption).convert("RGB").tobytes()

            last_static = None
            for lf in range(out_n):
                gf = sp["start_frame"] + lf
                local_t = lf / float(OUT_FPS)
                # Frame position in render space, kept fractional so motion can be
                # cross-blended up to OUT_FPS instead of stuttering on held frames.
                if use_per_shot:
                    pos = (lf / max(1, out_n - 1)) * max(0, rf_count - 1)
                    limit = rf_count - 1
                    base_idx = rf_start
                else:
                    pos = (gf / max(1, total_out_frames - 1)) * max(0, rf_total - 1)
                    limit = rf_total - 1
                    base_idx = 0
                i0 = max(0, min(limit, int(pos)))
                frac = pos - i0
                if not interpolate or frac < 0.02 or i0 >= limit:
                    i0 = max(0, min(limit, int(round(pos))))
                    i1, frac = i0, 0.0
                else:
                    i1 = min(limit, i0 + 1)
                gi0, gi1 = base_idx + i0, base_idx + i1

                shake_active = has_shake and int(round(12.0 * _UI * math.exp(-3.5 * local_t))) > 0
                flash_active = has_flash and local_t < 0.22
                title_animating = bool(title_card) and local_t < 0.28
                clock = shot.get("insert") == "clock"
                is_static = not (fx or shake_active or flash_active or title_animating or clock or cinema_on())
                word_i = _chunk_at(chunks, local_t, sp.get("speech_sec", sp["duration"])) if chunks else 0
                day_time = shot.get("time", "")
                day_before = story["shots"][s_idx - 1].get("time", "") if s_idx else ""
                cut = bool(s_idx and (shot.get("flashback") or story["shots"][s_idx - 1].get("flashback")))
                fade = 1.0 if cut or not day_before or day_before == day_time else min(1.0, local_t / 1.2)
                moon = 1.0 if shot.get("dark") else 0.0 if out_at is None else max(0.0, min(1.0, (local_t - out_at) / nightlight.FADE_SEC))
                lamps_now = nightlight.between(lamps[min(i0, len(lamps) - 1)], lamps[min(i1, len(lamps) - 1)], frac) if lamps else []
                static_key = (gi0, gi1, round(frac, 4), word_i, round(fade, 3), round(moon, 2), words_at is not None and min(local_t, words_at + 0.3))
                if is_static and last_static is not None and last_static[0] == static_key:
                    job = last_static[1]
                else:
                    job = frame_pool.submit(
                        _finish, _graded(gi0, mood), _graded(gi1, mood), frac, local_t, gf, lf, fade,
                        day_before, day_time, shake_active, flash_active, title_animating, clock,
                        _caption(word_i), lamps_now, moon)
                    last_static = (static_key, job) if is_static else None
                queue.append(job)
                if len(queue) > workers * 2:
                    proc.stdin.write(queue.popleft().result())

                frames_written += 1
                now = time.time()
                if frames_written == total_out_frames or frames_written % log_step == 0 or (now - last_log_t) >= 20.0:
                    elapsed = max(0.01, now - enc_t0)
                    fps_rate = frames_written / elapsed
                    eta = (total_out_frames - frames_written) / max(0.1, fps_rate)
                    log(f"  Composite/encode: {frames_written}/{total_out_frames} ({100.0 * frames_written / max(1, total_out_frames):.0f}%) | {fps_rate:.1f} fps | ETA {eta:.0f}s")
                    last_log_t = now
            # Frames use this shot's layers, so finish them before the next shot begins.
            while queue:
                proc.stdin.write(queue.popleft().result())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    finally:
        for pool in (frame_pool, grade_pool):
            pool.shutdown(wait=False, cancel_futures=True)
    err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
    if proc.wait() != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
        sys.exit(f"ERROR: ffmpeg encode failed: {err.strip()}")
    log(f"Exported {out_mp4} ({out_mp4.stat().st_size / (1024 * 1024):.2f} MB, {total_out_frames / OUT_FPS:.1f}s).")


# ---------- CLI & MAIN ----------
def apply_output_resolution(name: str) -> tuple[int, int]:
    """Set the live output resolution (and the overlay/effect scale) for this run."""
    global W, H, _UI
    w, h = OUT_RES_PRESETS.get(str(name or DEFAULT_OUT_RES).lower().strip(), (REF_W, REF_H))
    W, H = int(w), int(h)
    _UI = H / float(REF_H)
    return W, H


def resolve_render_config(args: argparse.Namespace) -> dict:
    preset_name = str(args.preset or DEFAULT_PRESET).lower().strip()
    if preset_name not in QUALITY_PRESETS:
        preset_name = DEFAULT_PRESET
    p = QUALITY_PRESETS[preset_name]
    engine = args.engine if args.engine is not None else p["engine"]
    render_fps = int(clamp(args.render_fps if args.render_fps is not None else p["render_fps"], 1, 60))
    scale = int(clamp(args.scale if args.scale is not None else p["scale"], 25, 100))
    img_format = (args.img_format if args.img_format is not None else p["img_format"]).upper()
    aa = args.aa if args.aa is not None else p["aa"]
    jpeg_quality = int(clamp(args.jpeg_quality if args.jpeg_quality is not None else p["jpeg_quality"], 50, 100))
    if args.fast and args.aa is None:
        aa = "OFF"
    if args.no_textures:
        use_textures: bool | None = False
    elif args.use_textures:
        use_textures = True
    elif args.fast:
        use_textures = False
    else:
        use_textures = True
    out_res = str(args.out_res or p.get("out_res") or DEFAULT_OUT_RES).lower().strip()
    if getattr(args, "aspect", None) == "9:16" and not args.out_res:
        out_res = {"1080p": "vertical1080", "vertical1080": "vertical1080", "4k": "vertical4k", "8k": "vertical8k"}.get(out_res, "vertical")
    if out_res not in OUT_RES_PRESETS:
        out_res = DEFAULT_OUT_RES

    # ---- render profile bundle (engine + sampling + resolution + output size) ----
    profile = getattr(args, "profile", None) or os.getenv("RENDER_PROFILE", "").strip() or None
    lighting = getattr(args, "lighting", None) or os.getenv("RENDER_LIGHTING", "").strip() or None
    # 8x MSAA costs ~3x the render time of FXAA on a software-GL runner and this
    # flat-shaded art style barely shows the difference, so standard renders at
    # native resolution with FXAA instead of 75% scale with 8x MSAA.
    _PROFILE_BUNDLES = {
        "preview": {"engine": "workbench", "scale": 50, "aa": "FXAA", "out_res": "720p"},
        "standard": {"engine": "workbench", "scale": 100, "aa": "FXAA", "out_res": "720p"},
        "cinematic": {"engine": "eevee", "scale": 100, "aa": "16", "out_res": "1080p"},
    }
    if profile in _PROFILE_BUNDLES:
        _b = _PROFILE_BUNDLES[profile]
        if not _cli_has("--engine") and not getattr(args, "engine", None):
            engine = _b["engine"]
        if not _cli_has("--scale"):
            scale = _b["scale"]
        if not _cli_has("--aa"):
            aa = _b["aa"]
        if not _cli_has("--out-res"):
            out_res = _b["out_res"]
        log(f"Profile '{profile}': engine={engine} scale={scale} aa={aa or 'auto'} out_res={out_res}")
    elif profile == "cinematic" and not getattr(args, "engine", None):
        engine = "eevee"
    return {
        "preset": preset_name,
        "out_res": out_res,
        "interp": not bool(getattr(args, "no_interp", False)),
        "engine": engine,
        "render_fps": render_fps,
        "scale": scale,
        "img_format": img_format,
        "aa": aa,
        "jpeg_quality": jpeg_quality,
        "fast": bool(args.fast),
        "use_textures": use_textures,
        "profile": profile,
        "lighting": lighting,
        "ffmpeg_preset": p["ffmpeg_preset"],
        "ffmpeg_crf": p["ffmpeg_crf"],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Automated Headless Blender 3D 'What If...' Episode Builder")
    p.add_argument("--preset", choices=tuple(QUALITY_PRESETS), default=DEFAULT_PRESET, help="Quality/speed preset (explicit flags override preset)")
    p.add_argument("--out-res", dest="out_res", choices=tuple(OUT_RES_PRESETS), default=None, help="Output resolution (default 720p; the youtube preset picks 1080p)")
    p.add_argument("--no-interp", action="store_true", help="Disable motion cross-blending (held frames instead of smooth 24 fps)")
    p.add_argument("--list-presets", action="store_true", help="Show the built-in render presets and exit")
    p.add_argument("--mode", choices=("demo", "file", "generate", "short", "voice_test"), default="demo")
    p.add_argument("--target-seconds", type=float, default=75.0, dest="target_seconds",
                   help="Target length for --mode short (default 75 = a 1:15 short)")
    p.add_argument("--aspect", choices=("16:9", "9:16"), default=None,
                   help="Frame shape; 9:16 renders vertical shorts (default follows --out-res)")
    p.add_argument("--test", action="store_true", help="Short 4-shot demo clip")
    p.add_argument("--story", default="", help="Story JSON path when --mode file")
    p.add_argument("--topic", default="", help="Episode topic when --mode generate")
    p.add_argument("--min-minutes", type=float, default=4.0)
    p.add_argument("--max-minutes", type=float, default=5.5)
    p.add_argument("--tts", choices=("kokoro", "edge", "gtts", "espeak", "silence"), default="edge")
    p.add_argument("--narrator-voice", default="")
    p.add_argument("--no-music", action="store_true")
    p.add_argument("--engine", choices=("workbench", "eevee"), default=None)
    p.add_argument("--render-fps", type=int, default=None)
    p.add_argument("--scale", type=int, default=None)
    p.add_argument("--format", dest="img_format", type=lambda s: str(s).strip().upper(), choices=("PNG", "JPEG"), default=None)
    p.add_argument("--jpeg-quality", type=int, default=None, help="JPEG quality 50-100 (overrides preset)")
    p.add_argument("--fast", action="store_true", help="Legacy draft override: disable Workbench shadows/cavity/AA/textures")
    p.add_argument("--aa", type=lambda s: str(s).strip().upper(), choices=("OFF", "FXAA", "5", "8", "11", "16"), default=None, help="Override Workbench anti-aliasing")
    p.add_argument("--profile", default=None, choices=["preview", "standard", "cinematic"],
                   help="Render profile: preview | standard | cinematic (sets engine, AA, resolution)")
    p.add_argument("--lighting", default=None,
                   help="Force one lighting preset for the whole episode: bright_day, night, classroom, "
                        "suspense, sunset, indoor_warm, horror, reveal")
    p.add_argument("--use-textures", action="store_true", help="Force procedural/external textures ON")
    p.add_argument("--no-textures", action="store_true", help="Disable procedural/external textures")
    p.add_argument("--cast-file", default=None,
                   help="Cast book JSON (default assets/characters/cast.json)")
    p.add_argument("--cast", action="append", default=[],
                   metavar="ROLE=CHARACTER",
                   help="Assign a character to a role, e.g. --cast MAIN=zane_frost "
                        "(repeatable, or comma separated)")
    p.add_argument("--auto-cast", action="store_true",
                   help="Fill every uncast role with a stable pick from the character library")
    p.add_argument("--list-characters", action="store_true",
                   help="List the character library and the current cast, then exit")
    p.add_argument("--allow-unshown", action="store_true",
                   help="Render even if the script mentions things or actions the video cannot show")
    p.add_argument("--no-props", action="store_true",
                   help="Skip the downloaded Poly Pizza / Poly Haven background props")
    p.add_argument("--props-per-room", type=int, default=None,
                   help="Max background props per room (default 5)")
    p.add_argument("--render-jobs", type=int, default=None, metavar="N",
                   help="Blender processes to run in parallel (default: RENDER_JOBS env, "
                        "else the CPU count capped at 4)")
    p.add_argument("--out", default=str(OUT_DIR / "episode.mp4"))
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    t0 = time.time()
    args = parse_args(argv)
    if args.list_presets:
        for name, cfg in QUALITY_PRESETS.items():
            ow, oh = OUT_RES_PRESETS.get(cfg.get("out_res", DEFAULT_OUT_RES), (REF_W, REF_H))
            rw = (int(round(ow * cfg["scale"] / 100.0)) // 2) * 2
            rh = (int(round(oh * cfg["scale"] / 100.0)) // 2) * 2
            print(
                f"{name:8s} | {rw}x{rh} ({cfg['scale']}%) @ {cfg['render_fps']:2d} fps | "
                f"AA={cfg['aa']:4s} | {cfg['img_format']} q={cfg['jpeg_quality']} | "
                f"x264 {cfg['ffmpeg_preset']} crf={cfg['ffmpeg_crf']} | {cfg['desc']}"
            )
        return
    if args.list_characters:
        if _cast_roles is None:
            sys.exit("ERROR: cast_roles.py is missing.")
        library = _cast_roles.load_library()
        book = _cast_roles.build_book(None, cast_file=args.cast_file,
                                      overrides=parse_cast_overrides(args.cast))
        if args.auto_cast or not book.roles:
            book.auto()
        print(f"character library: {len(library)} published characters")
        for cid in sorted(library):
            print(f"  {cid:<24} {library[cid].get('name') or ''}")
        print("\ncast:")
        print(book.describe() or "  (nothing cast)")
        return
    if args.mode == "voice_test":
        run_voice_test(narrator_voice=args.narrator_voice)
        log(f"Voice test finished in {time.time() - t0:.1f}s.")
        return

    check_bins(need_blender=True, need_espeak=args.tts in ("kokoro", "espeak"))
    if args.tts == "kokoro":
        check_kokoro_installed()

    cfg = resolve_render_config(args)
    apply_output_resolution(cfg["out_res"])
    log(
        f"Preset={cfg['preset']} | engine={cfg['engine']} | fps={cfg['render_fps']} | "
        f"out={W}x{H} | interp={cfg['interp']} | "
        f"scale={cfg['scale']}% | fmt={cfg['img_format']}(q={cfg['jpeg_quality']}) | "
        f"aa={cfg['aa']} | tex={cfg['use_textures']} | fast={cfg['fast']} | "
        f"x264={os.getenv('FFMPEG_PRESET', cfg['ffmpeg_preset'])}/crf={os.getenv('FFMPEG_CRF', str(cfg['ffmpeg_crf']))}"
    )

    if args.mode == "demo":
        raw_story = build_demo_story(quick_test=args.test)
    elif args.mode == "file":
        if not args.story:
            sys.exit("ERROR: --story is required when --mode file.")
        sp = Path(args.story)
        if not sp.is_file():
            sys.exit(f"ERROR: Story JSON not found: {sp}")
        raw_story = json.loads(sp.read_text(encoding="utf-8"))
    elif args.mode == "short":
        raw_story = generate_short_story_with_gemini(args.topic.strip(), args.target_seconds)
    else:
        if not args.topic.strip():
            sys.exit("ERROR: --topic is required when --mode generate.")
        raw_story = generate_long_story_with_gemini(args.topic.strip(), args.min_minutes, args.max_minutes)

    raw_story = cast_story_roles(
        raw_story,
        cast_file=args.cast_file,
        overrides=parse_cast_overrides(args.cast),
        auto=bool(args.auto_cast),
    )
    story = validate_and_normalize_story(raw_story)
    try:
        for n, sh in enumerate(story["shots"], 1):
            if args.mode == "file" and staging.has_paper(sh) and not sh.get("words"):
                log(f"NOTE shot {n}: nobody can read the paper, put its words in insert_text")
        require_shown(story, blank_ok=args.mode == "file")
    except NotShown as exc:
        if not args.allow_unshown:
            sys.exit(f"ERROR: not rendering, the script says things the video would not show:\n{exc}\n"
                     "Reword those lines, or pass --allow-unshown to render anyway.")
        log(f"WARN: rendering although some things are not shown:\n{exc}")
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    audio_dir = BUILD_DIR / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = BUILD_DIR / "frames"
    manifest_path = BUILD_DIR / "manifest.json"
    mixed_wav = BUILD_DIR / "mix.wav"

    log(f"Synthesizing {len(story['shots'])} lines with tts={args.tts}...")
    shot_samples: list[np.ndarray] = []
    for idx, shot in enumerate(story["shots"], start=1):
        wav_path = audio_dir / f"line_{idx:03d}.wav"
        arr, used = synthesize_line(shot["text"], shot["speaker"], shot["beat"], args.tts, args.narrator_voice, wav_path)
        shot_samples.append(arr)
        log(f"  [{idx}/{len(story['shots'])}] {shot['speaker']} ({used}) -> {arr.size / SR:.2f}s")

    set_episode_hook(story)
    shot_spans = mix_episode_audio(story, shot_samples, not args.no_music, mixed_wav, SR)

    # Long episodes must still finish inside the CPU job budget.
    total_out_frames = int(shot_spans[-1]["end_frame"]) if shot_spans else 0
    if not os.getenv("SKIP_RENDER_BUDGET"):
        cfg = fit_render_budget(cfg, total_out_frames)
    render_ranges = write_blender_manifest(
        story, shot_spans, shot_samples,
        cfg["engine"], cfg["render_fps"], cfg["scale"], cfg["img_format"],
        frames_dir, manifest_path,
        fast=cfg["fast"], aa=cfg["aa"],
        preset=cfg["preset"], jpeg_quality=cfg["jpeg_quality"], use_textures=cfg["use_textures"],
        profile=cfg.get("profile"), lighting=cfg.get("lighting"),
        props_config={
            "enabled": not bool(args.no_props),
            "per_room": int(args.props_per_room) if args.props_per_room is not None else 5,
        },
    )
    render_jobs = args.render_jobs
    if render_jobs is None:
        env_jobs = os.getenv("RENDER_JOBS", "").strip()
        render_jobs = int(env_jobs) if env_jobs.isdigit() else min(4, os.cpu_count() or 1)
    render_jobs = max(1, min(16, int(render_jobs), len(story["shots"])))
    log(f"Render jobs: {render_jobs} Blender process(es)")
    tail = run_blender_render(
        manifest_path, frames_dir,
        use_textures=cfg["use_textures"],
        profile=cfg.get("profile"), lighting=cfg.get("lighting"),
        jobs=render_jobs,
    )
    rendered_frames = collect_rendered_frames(frames_dir, manifest_path, tail)
    composite_and_encode(
        story, shot_spans, render_ranges, rendered_frames, mixed_wav, Path(args.out),
        ffmpeg_preset=cfg["ffmpeg_preset"], ffmpeg_crf=cfg["ffmpeg_crf"], render_scale=cfg["scale"],
        render_fps=cfg["render_fps"], interp=cfg["interp"],
    )
    log(f"ALL DONE in {time.time() - t0:.1f}s.")


if __name__ == "__main__":
    main()
