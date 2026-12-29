#!/usr/bin/env python3
"""
make_episode.py - Automated Headless Blender 3D "What If..." Episode Builder.
Generates expressive TTS voices (Kokoro, Edge, gTTS, or espeak), procedural SFX
& music bed (royalty-free music/ tracks or mood-aware synth drone with speech
ducking + room ambience), includes Kokoro audition mode (--mode voice_test),
runs Blender once per episode, composites clean outlined subtitles / glowing
title cards / rain / flashes / mood grading / micro-shake, and exports a
24fps H.264 MP4.
"""
from __future__ import annotations

import argparse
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
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

# ---------- CONFIG ----------
W, H = 1280, 720
OUT_FPS = 24
SR = 44100
EDGE_TIMEOUT_SEC = 30.0
KOKORO_REPO_ID = "hexgrad/Kokoro-82M"

BASE_DIR = Path(__file__).parent.resolve()
BLENDER_SCRIPT = BASE_DIR / "blender_scene.py"
BUILD_DIR = BASE_DIR / "build"
OUT_DIR = BASE_DIR / "output"
MUSIC_DIR = BASE_DIR / "music"
AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".m4a", ".flac")
IMAGE_EXTS = (".png", ".jpg", ".jpeg")

RoomId = Literal[
    "bedroom_window", "city_street", "lab_interior", "classroom",
    "hallway", "rooftop", "alleyway", "subway_platform",
]
MoodId = Literal["storm", "night_neon", "morning", "day", "sunset", "lab_alert", "gold_epic"]
CameraId = Literal[
    "wide_push", "low_hero", "over_shoulder", "closeup_face",
    "dutch_twist", "orbit_left", "orbit_right", "whip_pan",
    "title_wide", "montage_snap", "street_reveal",
]
CastId = Literal["KAI", "NOVA", "JAX", "DOC", "TITAN", "ENTITY"]
SlotId = Literal[
    "center", "left", "right", "window_outside", "titan_far",
    "back_center", "pod", "left_seat", "right_seat",
]
ActionId = Literal[
    "idle", "talk", "shock", "wave", "point", "reach",
    "cheer", "walk", "sit", "loom", "float",
]
EyeId = Literal["open", "worried", "happy", "shock", "angry", "smug"]
EntityVariant = Literal["", "storm", "solar", "ocean", "crimson", "shadow"]
SpeakerId = Literal["NARRATOR", "KAI", "NOVA", "JAX", "DOC"]
BeatId = Literal["normal", "dramatic", "hype", "title", "list", "fast", "twist", "punchline", "shock"]
SfxId = Literal[
    "", "whoosh", "boom", "thunder", "stone", "chime",
    "riser", "alarm", "ding", "pop", "comic_boop",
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
NEUTRAL_MOODS = {"sunset"}

# Locked voice profiles matching fast, crisp American "What If..." Roblox story channels
VOICE_PROFILES = {
    "NARRATOR": {
        "edge_voices": [
            "en-US-AndrewNeural",
            "en-US-BrianNeural",
            "en-US-ChristopherNeural",
            "en-US-GuyNeural",
            "en-US-EricNeural",
        ],
        "kokoro_voice": "am_michael",
        "kokoro_speed": {
            "normal": 1.08,
            "dramatic": 1.00,
            "hype": 1.14,
            "title": 1.05,
            "list": 1.18,
            "twist": 0.96,
            "punchline": 0.97,
            "fast": 1.15,
            "shock": 1.12,
        },
        "prosody": {
            "normal": ("+6%", "-2Hz"),
            "dramatic": ("+0%", "-4Hz"),
            "hype": ("+10%", "+1Hz"),
            "title": ("+6%", "-1Hz"),
            "list": ("+12%", "-1Hz"),
            "twist": ("-2%", "-4Hz"),
            "punchline": ("-3%", "-2Hz"),
            "fast": ("+11%", "+0Hz"),
            "shock": ("+10%", "+4Hz"),
        },
    },
    "KAI": {
        "edge_voices": ["en-US-BrianNeural", "en-US-AndrewNeural", "en-US-GuyNeural"],
        "kokoro_voice": "am_fenrir",
        "kokoro_speed": {"normal": 1.08, "shock": 1.15, "dramatic": 1.02, "punchline": 1.05},
        "prosody": {
            "normal": ("+6%", "+4Hz"),
            "shock": ("+12%", "+8Hz"),
            "dramatic": ("+2%", "+2Hz"),
            "punchline": ("+4%", "+3Hz"),
        },
    },
    "NOVA": {
        "edge_voices": ["en-US-AriaNeural", "en-US-AvaNeural", "en-US-JennyNeural", "en-US-EmmaNeural"],
        "kokoro_voice": "af_heart",
        "kokoro_speed": {"normal": 1.10, "shock": 1.15, "punchline": 1.12, "dramatic": 1.02},
        "prosody": {
            "normal": ("+8%", "+2Hz"),
            "shock": ("+12%", "+6Hz"),
            "punchline": ("+10%", "+5Hz"),
            "dramatic": ("+2%", "+0Hz"),
        },
    },
    "JAX": {
        "edge_voices": ["en-US-GuyNeural", "en-US-EricNeural", "en-US-RogerNeural"],
        "kokoro_voice": "am_puck",
        "kokoro_speed": {"normal": 1.10, "shock": 1.16, "punchline": 1.08},
        "prosody": {
            "normal": ("+8%", "+2Hz"),
            "shock": ("+14%", "+5Hz"),
            "punchline": ("+6%", "+2Hz"),
        },
    },
    "DOC": {
        "edge_voices": ["en-US-ChristopherNeural", "en-US-RogerNeural", "en-US-EricNeural"],
        "kokoro_voice": "am_onyx",
        "kokoro_speed": {"normal": 0.98, "dramatic": 0.93, "shock": 1.06},
        "prosody": {
            "normal": ("-2%", "-4Hz"),
            "dramatic": ("-6%", "-6Hz"),
            "shock": ("+6%", "+0Hz"),
        },
    },
}
SPEAKER_ALIASES = {"MIA": "NOVA", "LEO": "JAX", "SCIENTIST": "DOC", "TEACHER": "DOC"}
SPEAKER_COLORS = {
    "KAI": (56, 214, 255),
    "NOVA": (255, 110, 128),
    "JAX": (255, 210, 51),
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
    """Eager-mode shim when torch.jit exists without .script (seen in CI Kokoro logs)."""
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
            if obj is None:
                return lambda fn: fn
            return obj

        jit.script = _eager_script  # type: ignore[attr-defined]
        torch_ver = getattr(torch, "__version__", "unknown")
        log(f"INFO: Applied eager-mode shim for missing torch.jit.script (torch={torch_ver}).")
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
        sys.exit(
            "ERROR: espeak-ng not found on PATH (required by Kokoro).\n"
            "Install it with: sudo apt-get install -y espeak-ng"
        )
    _patch_torch_jit_script()
    try:
        import kokoro  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError as exc:
        sys.exit(
            f"ERROR: Kokoro dependencies missing ({exc}).\n"
            "Install them first:\n"
            "  sudo apt-get install -y espeak-ng ffmpeg\n"
            '  pip install "kokoro>=0.9.4" soundfile'
        )


def resolve_speaker(raw: str) -> str:
    sp = str(raw or "NARRATOR").upper().strip()
    sp = SPEAKER_ALIASES.get(sp, sp)
    return sp if sp in VOICE_PROFILES else "NARRATOR"


def get_voice_settings(speaker: str, beat: str, narrator_voice: str = "") -> dict:
    sp = resolve_speaker(speaker)
    profile = VOICE_PROFILES[sp]
    b = str(beat or "normal").lower().strip()
    kokoro_voice = profile["kokoro_voice"]
    override = str(narrator_voice or "").strip()
    if sp == "NARRATOR" and override:
        kokoro_voice = override
    return {
        "speaker": sp,
        "beat": b if b in VALID_BEATS else "normal",
        "kokoro_voice": kokoro_voice,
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
    ordered: list[str] = []
    if env_font:
        ordered.append(env_font)
    if heavy:
        ordered.extend(p for p in candidates if "impact" in p.lower())
    ordered.extend(p for p in candidates if p not in ordered)

    font = None
    for path in ordered:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, size)
                break
            except OSError as exc:
                log(f"WARN: Skipping unreadable font {path}: {exc}")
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
                return max(0.05, min(1.2, p))
        except (TypeError, ValueError):
            pass
    if str(shot.get("title_card", "")).strip():
        return 0.45
    beat = str(shot.get("beat", "")).lower().strip()
    if beat == "list":
        return 0.11
    if beat == "fast":
        return 0.16
    if beat == "shock":
        return 0.30
    if beat in ("twist", "title"):
        return 0.42
    if beat == "punchline":
        return 0.36
    words = len(str(shot.get("text", "")).split())
    if words <= 4:
        return 0.15
    return 0.22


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


def validate_and_normalize_story(story: dict) -> dict:
    if not isinstance(story, dict):
        raise ValueError("Story JSON root must be an object.")
    raw_shots = story.get("shots")
    if not isinstance(raw_shots, list) or not raw_shots:
        raise ValueError("Story must contain a non-empty 'shots' list.")

    cleaned: list[dict] = []
    title_cards_seen = 0
    fallback_slots = ("center", "left", "right", "back_center")

    for idx, shot in enumerate(raw_shots, start=1):
        if not isinstance(shot, dict):
            log(f"WARN: Skipping non-object shot #{idx}.")
            continue
        text = " ".join(str(shot.get("text", "")).split())
        if not text:
            log(f"WARN: Skipping empty-text shot #{idx}.")
            continue

        room = str(shot.get("room", "city_street")).strip().lower()
        mood = str(shot.get("mood", "day")).strip().lower()
        camera = str(shot.get("camera", "wide_push")).strip().lower()
        beat = str(shot.get("beat", "normal")).strip().lower()
        sfx = str(shot.get("sfx", "")).strip().lower()

        if room not in VALID_ROOMS:
            log(f"WARN: Shot #{idx} unknown room {room!r} -> 'city_street'.")
            room = "city_street"
        if mood not in VALID_MOODS:
            log(f"WARN: Shot #{idx} unknown mood {mood!r} -> 'day'.")
            mood = "day"
        if camera not in VALID_CAMERAS:
            log(f"WARN: Shot #{idx} unknown camera {camera!r} -> 'wide_push'.")
            camera = "wide_push"
        if beat not in VALID_BEATS:
            beat = "normal"
        if sfx not in VALID_SFX:
            sfx = ""

        title_card = "|".join(
            part.strip() for part in str(shot.get("title_card", "")).split("|") if part.strip()
        )
        if title_card:
            lines = title_card.split("|")
            if len(lines) > 3:
                title_card = "|".join(lines[:3])
            title_cards_seen += 1
            if title_cards_seen > 1:
                log(f"WARN: Shot #{idx} defines an extra title_card ({title_card!r}).")

        used_slots: set[str] = set()
        cast_out: list[dict] = []
        raw_cast = shot.get("cast")
        if not isinstance(raw_cast, list):
            raw_cast = []
        for m in raw_cast:
            if not isinstance(m, dict):
                continue
            cid = str(m.get("id", "KAI")).strip().upper()
            if cid not in VALID_CAST_IDS:
                log(f"WARN: Shot #{idx} unknown cast id {cid!r} -> 'KAI'.")
                cid = "KAI"
            slot = str(m.get("slot", "center")).strip().lower()
            if slot not in VALID_SLOTS:
                slot = "center"
            if slot in used_slots:
                alt = next((s for s in fallback_slots if s not in used_slots), None)
                if alt:
                    log(f"WARN: Shot #{idx} duplicate slot {slot!r} for {cid} -> {alt!r}.")
                    slot = alt
            used_slots.add(slot)
            action = str(m.get("action", "idle")).strip().lower()
            if action not in VALID_ACTIONS:
                action = "idle"
            eyes = str(m.get("eyes", "open")).strip().lower()
            if eyes not in VALID_EYES:
                eyes = "open"
            member: dict = {"id": cid, "slot": slot, "action": action, "eyes": eyes}
            if cid == "ENTITY":
                variant = str(m.get("variant", "")).strip().lower()
                member["variant"] = variant if (variant and variant in VALID_VARIANTS) else "shadow"
            if m.get("rot_z") is not None:
                try:
                    rz = float(m["rot_z"])
                    if math.isfinite(rz):
                        member["rot_z"] = rz
                except (TypeError, ValueError):
                    pass
            cast_out.append(member)

        if not cast_out:
            log(f"WARN: Shot #{idx} has empty cast; leaving shot without characters.")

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
            "flash": bool(shot.get("flash", False)),
            "shake": bool(shot.get("shake", False)),
            "music_cut": bool(shot.get("music_cut", False)),
            "text": text,
            "cast": cast_out,
        })

    if not cleaned:
        raise ValueError("Story contained zero valid shots after normalization.")

    run = 1
    for i in range(1, len(cleaned)):
        prev_pair = (cleaned[i - 1]["room"], cleaned[i - 1]["camera"])
        curr_pair = (cleaned[i]["room"], cleaned[i]["camera"])
        run = run + 1 if curr_pair == prev_pair else 1
        if run == 3:
            log(f"WARN: Shots {i - 1}-{i + 1} repeat room/camera {curr_pair}.")

    return {**story, "title": str(story.get("title", "Untitled")).strip() or "Untitled", "shots": cleaned}


# ---------- BUILT-IN TEST DEMO (~30s original "What If..." clip) ----------
def build_demo_story(quick_test: bool = False) -> dict:
    shots = [
        {
            "room": "bedroom_window",
            "mood": "storm",
            "camera": "low_hero",
            "speaker": "NARRATOR",
            "beat": "dramatic",
            "sfx": "whoosh",
            "badge": "3:00 AM",
            "text": "The worst blackout in the city just hit your street.",
            "cast": [{"id": "KAI", "slot": "center", "action": "shock", "eyes": "shock"}],
        },
        {
            "room": "bedroom_window",
            "mood": "storm",
            "camera": "closeup_face",
            "speaker": "NARRATOR",
            "beat": "fast",
            "text": "Your lamp blinks out. And your shadow stays standing.",
            "cast": [{"id": "KAI", "slot": "center", "action": "idle", "eyes": "worried"}],
        },
        {
            "room": "bedroom_window",
            "mood": "storm",
            "camera": "over_shoulder",
            "speaker": "NARRATOR",
            "beat": "twist",
            "sfx": "thunder",
            "flash": True,
            "shake": True,
            "text": "Then something forty feet tall leans down past your window.",
            "cast": [
                {"id": "KAI", "slot": "left", "action": "shock", "eyes": "shock", "rot_z": 160},
                {"id": "TITAN", "slot": "window_outside", "action": "loom", "eyes": "angry"},
            ],
        },
        {
            "room": "city_street",
            "mood": "gold_epic",
            "camera": "title_wide",
            "speaker": "NARRATOR",
            "beat": "title",
            "sfx": "boom",
            "title_card": "WHAT IF EVERY|SHADOW|OBEYED YOU?",
            "text": "What if every shadow in the world obeyed your voice?",
            "cast": [
                {"id": "KAI", "slot": "center", "action": "reach", "eyes": "open"},
                {"id": "TITAN", "slot": "titan_far", "action": "loom", "eyes": "open"},
            ],
        },
        {
            "room": "city_street",
            "mood": "night_neon",
            "camera": "montage_snap",
            "speaker": "NARRATOR",
            "beat": "list",
            "sfx": "whoosh",
            "text": "Storm clouds.",
            "cast": [{"id": "ENTITY", "variant": "storm", "slot": "center", "action": "float", "eyes": "angry"}],
        },
        {
            "room": "rooftop",
            "mood": "gold_epic",
            "camera": "montage_snap",
            "speaker": "NARRATOR",
            "beat": "list",
            "sfx": "whoosh",
            "text": "Solar flares.",
            "cast": [{"id": "ENTITY", "variant": "solar", "slot": "center", "action": "float", "eyes": "open"}],
        },
        {
            "room": "lab_interior",
            "mood": "lab_alert",
            "camera": "dutch_twist",
            "speaker": "NARRATOR",
            "beat": "twist",
            "sfx": "boom",
            "shake": True,
            "text": "Every towering silhouette kneeling in silence before sunrise.",
            "cast": [
                {"id": "ENTITY", "variant": "crimson", "slot": "left", "action": "float", "eyes": "open"},
                {"id": "ENTITY", "variant": "shadow", "slot": "right", "action": "float", "eyes": "open"},
            ],
        },
        {
            "room": "city_street",
            "mood": "morning",
            "camera": "street_reveal",
            "speaker": "NARRATOR",
            "beat": "punchline",
            "sfx": "ding",
            "music_cut": True,
            "text": "Until morning hits... and they forget to park.",
            "cast": [{"id": "KAI", "slot": "center", "action": "wave", "eyes": "happy"}],
        },
        {
            "room": "city_street",
            "mood": "morning",
            "camera": "closeup_face",
            "speaker": "NOVA",
            "beat": "punchline",
            "sfx": "pop",
            "text": "Kai! Why is a skyscraper standing in my driveway?",
            "cast": [
                {"id": "NOVA", "slot": "left", "action": "shock", "eyes": "shock"},
                {"id": "KAI", "slot": "right", "action": "idle", "eyes": "smug"},
            ],
        },
    ]
    if quick_test:
        shots = shots[:4]
    return {"title": "What If Every Shadow Obeyed You? (3D Test)", "shots": shots}


# ---------- ORIGINAL "WHAT IF..." STORY GENERATOR ----------
def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: CastId
        slot: SlotId
        action: ActionId = "idle"
        eyes: EyeId = "open"
        variant: EntityVariant = Field(default="", description="Only for ENTITY.")
        rot_z: float | None = Field(default=None, description="Optional facing override in degrees.")

    class Shot(BaseModel):
        room: RoomId
        mood: MoodId
        camera: CameraId
        speaker: SpeakerId
        beat: BeatId = "normal"
        sfx: SfxId = ""
        badge: str = Field(default="", description="Optional tiny corner label e.g. '3:00 AM' or 'DAY 1'")
        title_card: str = Field(default="", description="Only on title reveal shot: 2-3 lines separated by '|'")
        flash: bool = False
        shake: bool = False
        music_cut: bool = False
        text: str = Field(description="Punchy spoken line, 2-22 words. Vary rhythm!")
        cast: list[CastMember]

    class ActScript(BaseModel):
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY first (or use --mode file / --mode demo).")

    t_min = max(0.5, float(target_min))
    t_max = max(t_min, float(target_max))
    client = genai.Client(api_key=api_key)
    model_id = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    target_words = int(((t_min + t_max) / 2.0) * 155)
    words_per_act = max(60, target_words // 4)
    shots_lo = max(6, round(words_per_act / 13))
    shots_hi = max(shots_lo + 2, round(words_per_act / 8))

    acts = [
        (
            "Act 1: Cold Open Hook & Title Drop",
            "Drop straight into second-person present tense ('You...') at the craziest moment in line 1! "
            "Escalate over 4-5 snappy shots in storm/night_neon, flash a dramatic reveal with TITAN/ENTITY, "
            "hit the stacked title_card ('WHAT IF...|...|...?') with camera='title_wide' and sfx='boom', "
            "follow with a rapid 3-4 shot beat='list' montage, then snap mood to 'morning' with music_cut=true and a funny NOVA reaction undercut!",
        ),
        (
            "Act 2: Testing the Rules & Escalation",
            "KAI tests the weird rules in classroom, lab_interior, alleyway, subway_platform, and city_street with NOVA and JAX reacting. "
            "Mix funny everyday consequences with rising mystery clues. Do NOT include a title_card.",
        ),
        (
            "Act 3: Midpoint Twist & Stakes Spike",
            "A sharp twist flips everything upside down (DOC warns of the real danger, TITAN or ENTITY returns). "
            "Switch lighting to lab_alert/storm/sunset and use dutch_twist & low_hero cameras. Do NOT include a title_card.",
        ),
        (
            "Act 4: Climax, Payoff & Final Joke",
            "KAI, NOVA, and JAX solve the crisis on rooftop/city_street in a big gold_epic visual climax, "
            "followed by a bright morning snap and one last short comedic reaction beat. Do NOT include a title_card.",
        ),
    ]

    all_shots: list[dict] = []
    recap = ""
    last_context = ""
    for act_idx, (act_name, act_goal) in enumerate(acts, start=1):
        log(f"Writing {act_name} (~{words_per_act} words, {shots_lo}-{shots_hi} shots) with {model_id}...")
        prompt = (
            f"Write {act_name} ({act_idx}/4) for a 100% ORIGINAL high-concept 'What If...' 3D animated YouTube story video about: '{topic}'.\n"
            f"Goal: {act_goal}\n"
            f"Target spoken length for THIS ACT: ~{words_per_act} words across {shots_lo}-{shots_hi} fast, punchy shots.\n"
            f"Last scene state: {last_context or 'Opening scene'}\n"
            f"Previous act recap: {recap or 'None (start immediately with the hook!).'}\n"
            "Cast consistency: KAI is ALWAYS the recurring hero protagonist ('you' in narration). "
            "NOVA is his sharp sarcastic friend. JAX is his hype friend. DOC is scientist/teacher. "
            "Use TITAN for towering silhouettes and ENTITY (with variant) for cosmic/mythic moments. "
            "Never keep the same room + camera for more than 2 shots in a row. "
            "Keep sentences short, visual, original, and kid/teen-friendly."
        )

        dicts: list[dict] = []
        last_err: Exception | None = None
        for attempt in range(1, 4):
            try:
                interaction = client.interactions.create(
                    model=model_id,
                    input=prompt,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": ActScript.model_json_schema(),
                    },
                )
                raw_text = (interaction.output_text or "").strip()
                if not raw_text:
                    raise ValueError(f"{act_name} returned empty output_text.")
                act = ActScript.model_validate_json(raw_text)
                if not act.shots:
                    raise ValueError(f"{act_name} returned zero shots.")
                dicts = [s.model_dump(exclude_none=True) for s in act.shots]
                break
            except Exception as exc:
                last_err = exc
                log(f"WARN: {act_name} attempt {attempt}/3 failed: {exc}")
                if attempt < 3:
                    time.sleep((2 ** attempt) + random.uniform(0.1, 0.7))

        if not dicts:
            raise RuntimeError(f"Failed to generate {act_name} after 3 attempts: {last_err}")

        if act_idx > 1:
            for d in dicts:
                d["title_card"] = ""

        all_shots.extend(dicts)
        last = dicts[-1]
        last_context = f"room={last['room']}, mood={last['mood']}, camera={last['camera']}"
        recap = " | ".join(f"[{s['room']}/{s['speaker']}] {s['text']}" for s in dicts[-6:])

    story = validate_and_normalize_story({"title": topic, "shots": all_shots})
    out_json = BUILD_DIR / "story.json"
    _atomic_write_json(out_json, story)
    log(f"Saved {len(story['shots'])} normalized shots to {out_json}.")
    return story


# ---------- TTS + KOKORO AUDITION + AUDIO HELPERS ----------
def _write_wav_mono(path: Path, samples: np.ndarray, sr: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        arr = np.zeros(int(sr * 0.1), dtype=np.float32)
    arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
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
    x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=True)
    x_new = np.linspace(0.0, 1.0, num=new_len, endpoint=True)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def _decode_audio_to_mono(src_path: Path, sr: int = SR) -> np.ndarray:
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(src_path),
        "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(sr), "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg decode failed for {src_path}: {res.stderr.decode(errors='ignore').strip()}")
    return np.frombuffer(res.stdout, dtype="<i2").astype(np.float32) / 32768.0


def _trim_silence(samples: np.ndarray, sr: int = SR, thresh_db: float = -42.0, pad_ms: float = 25.0) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    thresh = 10.0 ** (thresh_db / 20.0)
    idx = np.flatnonzero(np.abs(arr) >= thresh)
    if idx.size == 0:
        return arr
    pad = int(sr * (pad_ms / 1000.0))
    start = max(0, int(idx[0]) - pad)
    end = min(arr.size, int(idx[-1]) + 1 + pad)
    return arr[start:end]


def _normalize_peak(samples: np.ndarray, target_peak: float = 0.90) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak < 1e-4:
        return arr
    return (arr * (target_peak / peak)).astype(np.float32)


def _get_kokoro_pipeline(lang_code: str = "a"):
    if lang_code in _KOKORO_FAILED:
        raise RuntimeError(f"Kokoro unavailable for lang_code={lang_code!r}: {_KOKORO_FAILED[lang_code]}")

    if lang_code not in _KOKORO_PIPELINES:
        _patch_torch_jit_script()
        try:
            import kokoro
            from kokoro import KPipeline

            kokoro_ver = getattr(kokoro, "__version__", "unknown")
            log(f"Loading Kokoro pipeline (lang_code={lang_code!r}, repo_id={KOKORO_REPO_ID!r}, kokoro={kokoro_ver})...")
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message=r".*dropout option adds dropout.*", category=UserWarning)
                warnings.filterwarnings("ignore", message=r".*torch\.nn\.utils\.weight_norm.*deprecated.*", category=FutureWarning)
                try:
                    _KOKORO_PIPELINES[lang_code] = KPipeline(lang_code=lang_code, repo_id=KOKORO_REPO_ID)
                except TypeError as exc:
                    if "repo_id" in str(exc):
                        _KOKORO_PIPELINES[lang_code] = KPipeline(lang_code=lang_code)
                    else:
                        raise
        except Exception as exc:
            _KOKORO_FAILED[lang_code] = exc
            log(f"WARN: Kokoro init failed for lang_code={lang_code!r}: {exc}")
            log(traceback.format_exc().rstrip())
            raise
    return _KOKORO_PIPELINES[lang_code]


def _synth_kokoro(text: str, voice: str, speed: float, out_wav: Path) -> None:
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
    raw = np.concatenate(chunks)
    resampled = _resample_linear(raw, 24000, SR)
    cleaned = _normalize_peak(_trim_silence(resampled, SR), 0.90)
    _write_wav_mono(out_wav, cleaned, SR)


def _synth_edge(text: str, voices: list[str], rate: str, pitch: str, out_wav: Path) -> None:
    import edge_tts

    async def _run_one(voice_name: str, mp3_path: Path) -> None:
        comm = edge_tts.Communicate(text=text, voice=voice_name, rate=rate, pitch=pitch)
        await comm.save(str(mp3_path))

    tmp_mp3 = out_wav.with_suffix(".edge.mp3")
    last_err: Exception | None = None
    try:
        for voice_name in voices:
            try:
                asyncio.run(asyncio.wait_for(_run_one(voice_name, tmp_mp3), timeout=EDGE_TIMEOUT_SEC))
                if tmp_mp3.exists() and tmp_mp3.stat().st_size > 200:
                    samples = _decode_audio_to_mono(tmp_mp3, SR)
                    _write_wav_mono(out_wav, _normalize_peak(_trim_silence(samples, SR), 0.90), SR)
                    return
            except Exception as exc:
                last_err = exc
                log(f"WARN: Edge voice {voice_name} failed: {exc}")
        raise RuntimeError(f"All Edge voices failed: {last_err}")
    finally:
        if tmp_mp3.exists():
            try:
                tmp_mp3.unlink()
            except OSError:
                pass


def _synth_gtts(text: str, out_wav: Path) -> None:
    from gtts import gTTS

    tmp_mp3 = out_wav.with_suffix(".gtts.mp3")
    try:
        gTTS(text=text, lang="en", tld="com").save(str(tmp_mp3))
        samples = _decode_audio_to_mono(tmp_mp3, SR)
        _write_wav_mono(out_wav, _normalize_peak(_trim_silence(samples, SR), 0.90), SR)
    finally:
        if tmp_mp3.exists():
            try:
                tmp_mp3.unlink()
            except OSError:
                pass


def _synth_espeak(text: str, speaker: str, out_wav: Path) -> None:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        raise RuntimeError("Neither espeak-ng nor espeak is installed.")
    pitch_map = {"NARRATOR": "45", "KAI": "58", "NOVA": "72", "JAX": "54", "DOC": "38"}
    rate_map = {"NARRATOR": "175", "KAI": "182", "NOVA": "185", "JAX": "185", "DOC": "162"}
    sp = resolve_speaker(speaker)
    tmp_wav = out_wav.with_suffix(".espeak.wav")
    try:
        cmd = [exe, "-v", "en-us", "-p", pitch_map.get(sp, "48"), "-s", rate_map.get(sp, "175"), "-w", str(tmp_wav), text]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not tmp_wav.exists():
            raise RuntimeError(f"espeak failed: {res.stderr.strip()}")
        samples = _decode_audio_to_mono(tmp_wav, SR)
        _write_wav_mono(out_wav, _normalize_peak(_trim_silence(samples, SR), 0.90), SR)
    finally:
        if tmp_wav.exists():
            try:
                tmp_wav.unlink()
            except OSError:
                pass


def synthesize_line(
    text: str,
    speaker: str,
    beat: str,
    tts_engine: str,
    narrator_voice: str,
    out_wav: Path,
) -> str:
    vs = get_voice_settings(speaker, beat, narrator_voice)
    rate, pitch = vs["prosody"]
    engine = tts_engine.lower().strip()

    if engine == "kokoro":
        lang = "b" if vs["kokoro_voice"].startswith("b") else "a"
        if lang in _KOKORO_FAILED:
            _synth_espeak(text, vs["speaker"], out_wav)
            return "espeak:fallback"
        try:
            _synth_kokoro(text, vs["kokoro_voice"], vs["kokoro_speed"], out_wav)
            return f"kokoro:{vs['kokoro_voice']}"
        except Exception as exc:
            log(f"WARN: Kokoro failed on line ({exc}); falling back to espeak.")
            _synth_espeak(text, vs["speaker"], out_wav)
            return "espeak:fallback"

    if engine == "edge":
        try:
            _synth_edge(text, vs["edge_voices"], rate, pitch, out_wav)
            return f"edge:{vs['edge_voices'][0]}"
        except Exception as exc:
            log(f"WARN: Edge TTS failed ({exc}); falling back to espeak.")
            _synth_espeak(text, vs["speaker"], out_wav)
            return "espeak:fallback"

    if engine == "gtts":
        try:
            _synth_gtts(text, out_wav)
            return "gtts:en-com"
        except Exception as exc:
            log(f"WARN: gTTS failed ({exc}); falling back to espeak.")
            _synth_espeak(text, vs["speaker"], out_wav)
            return "espeak:fallback"

    _synth_espeak(text, vs["speaker"], out_wav)
    return "espeak"


def run_voice_test(narrator_voice: str = "") -> Path:
    check_bins(need_blender=False, need_espeak=True)
    check_kokoro_installed()

    out_dir = OUT_DIR / "voice_tests"
    out_dir.mkdir(parents=True, exist_ok=True)

    auditions: list[tuple[str, str, float, str]] = [
        ("NARRATOR", "am_michael", 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        ("NARRATOR", "am_adam", 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        ("KAI", "am_fenrir", 1.08, "Wait a second... did the shadows on the sidewalk just move when I blinked?"),
        ("NOVA", "af_heart", 1.10, "Kai! Why is a forty-foot skyscraper standing right inside my driveway?"),
        ("JAX", "am_puck", 1.10, "Bro, no way! Tell them to do a backflip right now!"),
        ("DOC", "am_onyx", 0.98, "Whatever you do before sunrise, do not speak another word out loud."),
    ]
    override = str(narrator_voice or "").strip()
    if override and all(v != override for _role, v, _spd, _txt in auditions):
        auditions.insert(
            0,
            ("NARRATOR_OVERRIDE", override, 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        )

    reel_parts: list[np.ndarray] = []
    gap = np.zeros(int(SR * 0.55), dtype=np.float32)
    meta: list[dict] = []

    for idx, (role, voice, speed, line) in enumerate(auditions, start=1):
        wav_path = out_dir / f"{idx:02d}_{role.lower()}_{voice}.wav"
        log(f"[VOICE TEST] {role} ({voice} @ {speed:.2f}x) -> {wav_path.name}")
        _synth_kokoro(line, voice, speed, wav_path)
        samples = _decode_audio_to_mono(wav_path, SR)
        reel_parts.append(samples)
        reel_parts.append(gap)
        meta.append({
            "file": wav_path.name,
            "role": role,
            "voice": voice,
            "speed": speed,
            "duration_sec": round(samples.size / SR, 2),
            "text": line,
        })

    reel_path = out_dir / "audition_reel.wav"
    _write_wav_mono(reel_path, _normalize_peak(np.concatenate(reel_parts), 0.92), SR)
    _atomic_write_json(out_dir / "audition_manifest.json", {"voices": meta, "reel": reel_path.name})
    log(f"Saved {len(auditions)} auditions + {reel_path} ({reel_path.stat().st_size // 1024} KB).")
    return out_dir


# ---------- PROCEDURAL SFX & MUSIC BED ----------
def make_sfx(kind: str, sr: int = SR, seed: int = 42) -> np.ndarray:
    k = str(kind or "").lower().strip()
    if not k:
        return np.zeros(0, dtype=np.float32)
    rng = np.random.default_rng(seed)

    if k == "whoosh":
        d = 0.42
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        noise = rng.standard_normal(t.size).astype(np.float32)
        env = np.sin(np.pi * t / d) ** 1.6
        win = np.hanning(11).astype(np.float32)
        win /= win.sum()
        filtered = np.convolve(noise, win, mode="same")
        sweep = np.sin(2 * np.pi * (140 + 480 * (t / d)) * t) * 0.14
        raw = (filtered * 0.55 + sweep) * env * 0.85
    elif k == "boom":
        d = 0.95
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        freq = 115.0 * np.exp(-4.2 * t) + 34.0
        phase = 2 * np.pi * np.cumsum(freq) / sr
        body = np.sin(phase) * np.exp(-3.4 * t)
        punch = np.tanh(body * 2.2) * 0.72
        rumble = rng.standard_normal(t.size).astype(np.float32) * np.exp(-6.0 * t) * 0.12
        raw = punch + rumble
    elif k == "thunder":
        d = 1.65
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        crack = rng.standard_normal(t.size).astype(np.float32)
        win = np.ones(25, dtype=np.float32) / 25.0
        rumble = np.convolve(crack, win, mode="same")
        env = np.exp(-2.1 * t) * (1.0 - np.exp(-80.0 * t))
        mod = 0.65 + 0.35 * np.sin(2 * np.pi * 6.5 * t)
        sub = np.sin(2 * np.pi * 48.0 * t) * np.exp(-2.5 * t) * 0.25
        raw = rumble * 1.45 * mod * env + sub
    elif k == "stone":
        d = 0.65
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        grit = rng.standard_normal(t.size).astype(np.float32) * np.exp(-4.5 * t) * 0.30
        thud = np.sin(2 * np.pi * (85 * np.exp(-5 * t) + 38) * t) * np.exp(-5.0 * t) * 0.55
        raw = grit + thud
    elif k == "chime":
        d = 0.85
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = (
            np.sin(2 * np.pi * 880 * t) * np.exp(-3.8 * t) * 0.45
            + np.sin(2 * np.pi * 1318.5 * t) * np.exp(-4.8 * t) * 0.28
            + np.sin(2 * np.pi * 1760 * t) * np.exp(-6.0 * t) * 0.16
        )
    elif k == "riser":
        d = 1.1
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        freq = 110.0 * (4.2 ** (t / d))
        phase = 2 * np.pi * np.cumsum(freq) / sr
        env = (t / d) ** 2.0 * np.exp(-12.0 * np.maximum(0.0, t - (d - 0.06)))
        shimmer = rng.standard_normal(t.size).astype(np.float32) * 0.08 * (t / d)
        raw = (np.sin(phase) * 0.38 + np.sin(phase * 1.5) * 0.18 + shimmer) * env
    elif k == "alarm":
        d = 0.85
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        pulse = (np.sin(2 * np.pi * 4.0 * t) > 0).astype(np.float32)
        tone = np.sin(2 * np.pi * 760.0 * t) * 0.32 + np.sin(2 * np.pi * 1140.0 * t) * 0.14
        raw = tone * pulse * np.exp(-0.8 * t)
    elif k == "ding":
        d = 0.55
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        raw = (np.sin(2 * np.pi * 1046.5 * t) * 0.42 + np.sin(2 * np.pi * 2093.0 * t) * 0.15) * np.exp(-5.5 * t)
    elif k == "pop":
        d = 0.16
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        freq = 320.0 + 980.0 * np.exp(-26.0 * t)
        phase = 2 * np.pi * np.cumsum(freq) / sr
        raw = np.sin(phase) * np.exp(-18.0 * t) * 0.65
    elif k == "comic_boop":
        d = 0.24
        t = np.linspace(0, d, int(sr * d), endpoint=False)
        freq = 240.0 + 360.0 * (t / d)
        phase = 2 * np.pi * np.cumsum(freq) / sr
        raw = np.sin(phase) * np.sin(np.pi * t / d) * 0.55
    else:
        return np.zeros(0, dtype=np.float32)

    return np.clip(np.tanh(raw * 1.15) * 0.92, -0.95, 0.95).astype(np.float32)


def _compute_duck_gain(speech: np.ndarray, sr: int = SR, floor_gain: float = 0.28) -> np.ndarray:
    """Returns smooth multiplier array that lowers music under active speech."""
    env = np.abs(speech)
    block = max(1, int(sr * 0.02))
    pad = (-env.size) % block
    if pad:
        env = np.pad(env, (0, pad))
    rms = np.sqrt(np.mean(env.reshape(-1, block) ** 2, axis=1))
    speaking = (rms > 0.018).astype(np.float32)
    target = np.where(speaking > 0.5, floor_gain, 1.0).astype(np.float32)

    att = math.exp(-block / (sr * 0.04))
    rel = math.exp(-block / (sr * 0.28))
    smooth = np.empty_like(target)
    cur = 1.0
    for i, val in enumerate(target):
        coeff = att if val < cur else rel
        cur = coeff * cur + (1.0 - coeff) * float(val)
        smooth[i] = cur

    return np.repeat(smooth, block)[: speech.size].astype(np.float32)


def _apply_music_cuts(bed: np.ndarray, shot_spans: list[dict], sr: int = SR) -> np.ndarray:
    out = bed.copy()
    ramp_n = int(sr * 0.08)
    for sp in shot_spans:
        if not sp.get("music_cut"):
            continue
        s = max(0, int(sp["start_sec"] * sr))
        e = min(out.size, int(sp["end_sec"] * sr))
        if e <= s:
            continue
        out[s:e] = 0.0
        if s >= ramp_n:
            out[s - ramp_n:s] *= np.linspace(1.0, 0.0, ramp_n, dtype=np.float32)
    tail = min(int(sr * 0.45), out.size // 4)
    if tail > 0:
        out[-tail:] *= np.linspace(1.0, 0.0, tail, dtype=np.float32)
    return out


def _build_music_bed(total_samples: int, shot_spans: list[dict], sr: int = SR) -> np.ndarray:
    if MUSIC_DIR.is_dir():
        tracks = sorted(p for p in MUSIC_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
        for tr in tracks:
            try:
                track = _decode_audio_to_mono(tr, sr)
                if track.size > sr:
                    reps = (total_samples // track.size) + 1
                    bed = np.tile(track, reps)[:total_samples]
                    bed = _normalize_peak(bed, 0.30)
                    log(f"Using background music track: {tr.name}")
                    return _apply_music_cuts(bed, shot_spans, sr)
            except Exception as exc:
                log(f"WARN: Could not load music track {tr.name}: {exc}")

    t = np.arange(total_samples, dtype=np.float32) / float(sr)
    bed = np.zeros(total_samples, dtype=np.float32)
    lfo = 0.72 + 0.28 * np.sin(2 * np.pi * 0.14 * t)

    dark_chord = (
        np.sin(2 * np.pi * 55.0 * t) * 0.30
        + np.sin(2 * np.pi * 82.41 * t) * 0.18
        + np.sin(2 * np.pi * 110.0 * t) * 0.12
        + np.sin(2 * np.pi * 130.81 * t) * 0.08
    ) * lfo
    bright_chord = (
        np.sin(2 * np.pi * 130.81 * t) * 0.22
        + np.sin(2 * np.pi * 164.81 * t) * 0.16
        + np.sin(2 * np.pi * 196.0 * t) * 0.14
        + np.sin(2 * np.pi * 261.63 * t) * 0.08
    ) * lfo
    neutral_chord = 0.55 * dark_chord + 0.45 * bright_chord

    fade = int(sr * 0.18)
    for sp in shot_spans:
        s = max(0, int(sp["start_sec"] * sr))
        e = min(total_samples, int(sp["end_sec"] * sr))
        if e <= s:
            continue
        mood = sp["mood"]
        src = dark_chord if mood in DARK_MOODS else (bright_chord if mood in BRIGHT_MOODS else neutral_chord)
        seg = src[s:e].copy()
        if fade > 0 and seg.size > fade * 2:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            seg[:fade] *= ramp
            seg[-fade:] *= ramp[::-1]
        bed[s:e] += seg * 0.24

    rng = np.random.default_rng(7)
    amb = rng.standard_normal(total_samples).astype(np.float32)
    amb_win = np.ones(45, dtype=np.float32) / 45.0
    bed += np.convolve(amb, amb_win, mode="same") * 0.015
    return _apply_music_cuts(bed, shot_spans, sr)


def mix_episode_audio(
    story: dict,
    shot_wavs: list[Path],
    enable_music: bool,
    out_wav: Path,
    sr: int = SR,
) -> tuple[list[dict], float]:
    shot_spans: list[dict] = []
    speech_chunks: list[np.ndarray] = []
    lead_in_sec = 0.08
    cur_frame = 0

    for idx, (shot, wav_path) in enumerate(zip(story["shots"], shot_wavs)):
        samples = _decode_audio_to_mono(wav_path, sr)
        pause = auto_pause_sec(shot)
        raw_dur = lead_in_sec + (samples.size / float(sr)) + pause
        frames = max(6, int(math.ceil(raw_dur * OUT_FPS)))
        dur = frames / float(OUT_FPS)
        start_sec = cur_frame / float(OUT_FPS)
        end_sec = (cur_frame + frames) / float(OUT_FPS)

        target_len = int(round(dur * sr))
        slot = np.zeros(target_len, dtype=np.float32)
        ins = int(round(lead_in_sec * sr))
        copy_n = min(samples.size, max(0, target_len - ins))
        if copy_n > 0:
            slot[ins:ins + copy_n] = samples[:copy_n]
        speech_chunks.append(slot)

        shot_spans.append({
            "index": idx,
            "start_frame": cur_frame,
            "end_frame": cur_frame + frames,
            "frames": frames,
            "start_sec": round(start_sec, 4),
            "end_sec": round(end_sec, 4),
            "duration": round(dur, 4),
            "mood": shot["mood"],
            "sfx": shot.get("sfx", ""),
            "music_cut": bool(shot.get("music_cut", False)),
            "flash": bool(shot.get("flash", False)),
            "shake": bool(shot.get("shake", False)),
        })
        cur_frame += frames

    speech_mix = np.concatenate(speech_chunks)
    total_samples = speech_mix.size

    sfx_mix = np.zeros(total_samples, dtype=np.float32)
    for sp in shot_spans:
        sfx_name = sp["sfx"]
        if not sfx_name:
            continue
        sfx_wave = make_sfx(sfx_name, sr=sr, seed=100 + sp["index"])
        if sfx_wave.size == 0:
            continue
        pos = int(sp["start_sec"] * sr)
        n = min(sfx_wave.size, max(0, total_samples - pos))
        if n > 0:
            sfx_mix[pos:pos + n] += sfx_wave[:n] * 0.55

    if enable_music:
        bed = _build_music_bed(total_samples, shot_spans, sr=sr)
        duck = _compute_duck_gain(speech_mix, sr=sr, floor_gain=0.28)
        mixed = speech_mix + sfx_mix + bed * duck
    else:
        mixed = speech_mix + sfx_mix

    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > 0.96:
        mixed = np.tanh(mixed * 1.1) * 0.95
    else:
        mixed = np.clip(mixed, -0.96, 0.96)

    _write_wav_mono(out_wav, mixed, sr)
    return shot_spans, cur_frame / float(OUT_FPS)


# ---------- BLENDER MANIFEST, CLI & DIAGNOSTICS ----------
def write_blender_manifest(
    story: dict,
    shot_spans: list[dict],
    engine: str,
    render_fps: int,
    scale: int,
    frames_dir: Path,
    manifest_path: Path,
) -> list[tuple[int, int]]:
    rw = max(160, (int(round(W * (scale / 100.0))) // 2) * 2)
    rh = max(90, (int(round(H * (scale / 100.0))) // 2) * 2)

    render_shots = []
    render_ranges: list[tuple[int, int]] = []
    rf_cursor = 1
    for shot, sp in zip(story["shots"], shot_spans):
        rf_count = max(1, int(round(sp["duration"] * render_fps)))
        render_shots.append({
            **shot,
            "index": sp["index"],
            "start_frame": rf_cursor,
            "end_frame": rf_cursor + rf_count - 1,
            "frames": rf_count,
            "duration": sp["duration"],
            "out_start_frame": sp["start_frame"],
            "out_end_frame": sp["end_frame"],
            "out_frames": sp["frames"],
        })
        render_ranges.append((rf_cursor - 1, rf_count))
        rf_cursor += rf_count

    manifest = {
        "title": story.get("title", "Untitled"),
        "engine": engine,
        "render_fps": int(render_fps),
        "out_fps": OUT_FPS,
        "scale": int(scale),
        "width": rw,
        "height": rh,
        "frames_dir": str(frames_dir.resolve()),
        "total_render_frames": rf_cursor - 1,
        "shots": render_shots,
    }
    _atomic_write_json(manifest_path, manifest)
    return render_ranges


def build_blender_cmd(manifest_path: Path, extra_args: list[str] | None = None) -> list[str]:
    """Build Blender CLI with --python-exit-code BEFORE --python so errors fail the exit code."""
    extra = extra_args if extra_args is not None else os.getenv("BLENDER_EXTRA_ARGS", "").split()
    return [
        "blender",
        "--background",
        "--python-exit-code", "1",
        "--python", str(BLENDER_SCRIPT),
        "--",
        str(manifest_path),
        *extra,
    ]


def _dump_blender_diagnostics(frames_dir: Path, manifest_path: Path, tail_lines: list[str]) -> str:
    lines: list[str] = ["--- BLENDER DIAGNOSTICS ---"]
    lines.append(f"Script: {BLENDER_SCRIPT} (exists={BLENDER_SCRIPT.is_file()})")
    if BLENDER_SCRIPT.is_file():
        src = BLENDER_SCRIPT.read_text(encoding="utf-8", errors="replace")
        src_lines = src.splitlines()
        lines.append(f"Script size: {len(src)} bytes, {len(src_lines)} lines")
        hint_pat = re.compile(
            r"(sys\.argv|argparse|add_argument|manifest|frames_dir|output_dir|out_dir|"
            r"render\.filepath|bpy\.ops\.render|if\s+__name__|def\s+main|except\b)"
        )
        hints = [f"  L{i}: {ln.strip()[:140]}" for i, ln in enumerate(src_lines, start=1) if hint_pat.search(ln)]
        if hints:
            lines.append("CLI/manifest/render lines found in blender_scene.py:")
            lines.extend(hints[:30])
        else:
            lines.append("WARNING: No CLI/manifest/render lines found in blender_scene.py!")
    lines.append(f"Manifest: {manifest_path} (exists={manifest_path.is_file()})")
    if BUILD_DIR.is_dir():
        found = sorted(
            str(p.relative_to(BUILD_DIR))
            for p in BUILD_DIR.rglob("*")
            if p.is_file() and p.parent.name != "tts"
        )
        lines.append(f"Files under build/ (excluding tts/): {found[:40]}")
    if tail_lines:
        lines.append("Last Blender output lines:")
        lines.extend(f"  {ln}" for ln in tail_lines[-20:])

    report = "\n".join(lines)
    try:
        BUILD_DIR.mkdir(parents=True, exist_ok=True)
        (BUILD_DIR / "blender_diagnostics.txt").write_text(report + "\n", encoding="utf-8")
    except OSError:
        pass
    return report


def run_blender_render(manifest_path: Path, frames_dir: Path) -> list[str]:
    if not BLENDER_SCRIPT.is_file():
        sys.exit(f"ERROR: Missing Blender script: {BLENDER_SCRIPT}")
    if BLENDER_SCRIPT.stat().st_size == 0:
        sys.exit(f"ERROR: Blender script is empty: {BLENDER_SCRIPT}")

    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.rglob("*"):
        if old.is_file() and old.suffix.lower() in IMAGE_EXTS:
            old.unlink()

    cmd = build_blender_cmd(manifest_path)
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    log(f"Running Blender: {' '.join(cmd)}")

    tail_lines: list[str] = []
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\n")
        print(line, flush=True)
        tail_lines.append(line)
        if len(tail_lines) > 80:
            tail_lines.pop(0)
    rc = proc.wait()
    if rc != 0:
        log(_dump_blender_diagnostics(frames_dir, manifest_path, tail_lines))
        sys.exit(f"ERROR: Blender render failed with exit code {rc}.")
    return tail_lines


def collect_rendered_frames(
    frames_dir: Path,
    manifest_path: Path | None = None,
    tail_lines: list[str] | None = None,
) -> list[Path]:
    files = sorted(
        (p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS),
        key=lambda p: p.name,
    ) if frames_dir.is_dir() else []

    if not files and frames_dir.is_dir():
        nested = sorted(
            (p for p in frames_dir.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS),
            key=lambda p: str(p),
        )
        if nested:
            log(f"WARN: Found {len(nested)} rendered frames in subfolder(s) under {frames_dir}; using them.")
            files = nested

    if not files:
        diag = _dump_blender_diagnostics(
            frames_dir,
            manifest_path or (BUILD_DIR / "manifest.json"),
            tail_lines or [],
        )
        log(diag)
        sys.exit(f"ERROR: Blender produced zero frame images in {frames_dir}.")
    return files


# ---------- COMPOSITING & FFMPEG EXPORT ----------
def apply_mood_grade(img: Image.Image, mood: str) -> Image.Image:
    if mood == "storm":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] *= 0.84
        arr[..., 1] *= 0.92
        arr[..., 2] = np.clip(arr[..., 2] * 1.12, 0, 255)
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
        return ImageEnhance.Contrast(img).enhance(1.12)
    if mood == "night_neon":
        img = ImageEnhance.Color(img).enhance(1.22)
        return ImageEnhance.Contrast(img).enhance(1.15)
    if mood == "lab_alert":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] = np.clip(arr[..., 0] * 1.14, 0, 255)
        arr[..., 1] *= 0.90
        arr[..., 2] *= 0.94
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
    if mood == "gold_epic":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] = np.clip(arr[..., 0] * 1.10, 0, 255)
        arr[..., 1] = np.clip(arr[..., 1] * 1.04, 0, 255)
        arr[..., 2] *= 0.86
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
        return ImageEnhance.Contrast(img).enhance(1.10)
    if mood == "morning":
        img = ImageEnhance.Brightness(img).enhance(1.06)
        return ImageEnhance.Color(img).enhance(1.08)
    if mood == "sunset":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] = np.clip(arr[..., 0] * 1.12, 0, 255)
        arr[..., 2] *= 0.85
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
    return img


def apply_shake(img: Image.Image, local_frame: int, local_t: float) -> Image.Image:
    if local_t >= 0.45:
        return img
    mag = int(round(12.0 * (1.0 - local_t / 0.45)))
    if mag <= 0:
        return img
    rng = random.Random(5000 + local_frame * 17)
    dx = rng.randint(-mag, mag)
    dy = rng.randint(-mag, mag)
    w, h = img.size
    pad = 16
    zoomed = img.resize((w + pad * 2, h + pad * 2), Image.Resampling.BILINEAR)
    left = int(clamp(pad + dx, 0, pad * 2))
    top = int(clamp(pad + dy, 0, pad * 2))
    return zoomed.crop((left, top, left + w, top + h))


def apply_flash(img: Image.Image, local_t: float) -> Image.Image:
    if local_t >= 0.24:
        return img
    strength = (1.0 - local_t / 0.24) ** 2.2 * 0.82
    white = Image.new("RGB", img.size, (245, 250, 255))
    return Image.blend(img, white, strength)


def _draw_rain_on(overlay: Image.Image, frame_idx: int) -> None:
    draw = ImageDraw.Draw(overlay)
    rng = random.Random(1000 + frame_idx * 31)
    w, h = overlay.size
    for _ in range(95):
        x = rng.randint(-40, w + 40)
        y = rng.randint(-60, h)
        ln = rng.randint(24, 52)
        alpha = rng.randint(55, 115)
        draw.line((x, y, x - 12, y + ln), fill=(205, 225, 255, alpha), width=2)


def _draw_badge_on(overlay: Image.Image, badge: str) -> None:
    text = badge.strip().upper()
    if not text:
        return
    draw = ImageDraw.Draw(overlay)
    font = load_font(26, heavy=True)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x0, y0 = 28, 24
    pad_x, pad_y = 16, 10
    draw.rounded_rectangle(
        (x0, y0, x0 + tw + pad_x * 2, y0 + th + pad_y * 2),
        radius=12,
        fill=(14, 22, 34, 200),
        outline=(255, 210, 51, 230),
        width=2,
    )
    draw.text((x0 + pad_x - bbox[0], y0 + pad_y - bbox[1]), text, font=font, fill=(255, 255, 255, 255))


def _composite_title_card(rgba: Image.Image, title_card: str, local_t: float) -> Image.Image:
    lines = [ln.strip().upper() for ln in title_card.split("|") if ln.strip()]
    if not lines:
        return rgba
    w, h = rgba.size
    rgba = Image.alpha_composite(rgba, Image.new("RGBA", (w, h), (8, 12, 24, 110)))

    scale = 0.85 + 0.15 * ease_out_back(min(1.0, local_t / 0.35), overshoot=1.35)
    font_size = max(36, int(round(78 * scale)))
    font = load_font(font_size, heavy=True)

    glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    text_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow_layer)
    tdraw = ImageDraw.Draw(text_layer)

    line_gap = int(font_size * 1.12)
    y_start = int(h * 0.44 - (line_gap * len(lines)) / 2)

    for i, line in enumerate(lines):
        is_punch = i == len(lines) - 1
        color = (255, 210, 51, 255) if is_punch else (255, 255, 255, 255)
        glow_col = (255, 165, 20, 175) if is_punch else (56, 214, 255, 145)
        bbox = tdraw.textbbox((0, 0), line, font=font, stroke_width=6)
        tw = bbox[2] - bbox[0]
        tx = int((w - tw) / 2 - bbox[0])
        ty = y_start + i * line_gap
        gdraw.text((tx, ty), line, font=font, fill=glow_col, stroke_width=8, stroke_fill=glow_col)
        tdraw.text((tx, ty), line, font=font, fill=color, stroke_width=6, stroke_fill=(12, 16, 24, 255))

    rgba = Image.alpha_composite(rgba, glow_layer.filter(ImageFilter.GaussianBlur(radius=9)))
    return Image.alpha_composite(rgba, text_layer)


def _draw_subtitle_on(overlay: Image.Image, text: str, speaker: str) -> None:
    clean = " ".join(str(text or "").split())
    if not clean:
        return
    w, h = overlay.size
    draw = ImageDraw.Draw(overlay)
    font = load_font(38, heavy=True)
    wrapped = textwrap.wrap(clean, width=38)[:3]
    line_h = 46
    y_base = h - 42 - line_h * len(wrapped)

    sp = resolve_speaker(speaker)
    if sp != "NARRATOR":
        tag_font = load_font(22, heavy=True)
        accent = SPEAKER_COLORS.get(sp, (255, 255, 255))
        tb = draw.textbbox((0, 0), sp, font=tag_font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        tx = (w - tw) // 2
        ty = y_base - th - 16
        draw.rounded_rectangle(
            (tx - 12, ty - 5, tx + tw + 12, ty + th + 6),
            radius=8,
            fill=(12, 18, 28, 210),
            outline=accent + (240,),
            width=2,
        )
        draw.text((tx - tb[0], ty - tb[1]), sp, font=tag_font, fill=accent + (255,))

    for i, line in enumerate(wrapped):
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=5)
        tw = bbox[2] - bbox[0]
        x = int((w - tw) / 2 - bbox[0])
        y = y_base + i * line_h
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255), stroke_width=5, stroke_fill=(10, 12, 18, 255))


def composite_frame(raw_frame: Image.Image, shot: dict, global_frame: int, local_frame: int) -> Image.Image:
    local_t = local_frame / float(OUT_FPS)
    img = raw_frame.convert("RGB")
    if img.size != (W, H):
        img = img.resize((W, H), Image.Resampling.LANCZOS)
    img = apply_mood_grade(img, shot["mood"])
    if shot.get("shake"):
        img = apply_shake(img, local_frame, local_t)
    if shot.get("flash"):
        img = apply_flash(img, local_t)

    rgba = img.convert("RGBA")
    if shot["mood"] == "storm" or shot.get("badge") or (not shot.get("title_card") and shot.get("text")):
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        if shot["mood"] == "storm":
            _draw_rain_on(overlay, global_frame)
        if shot.get("badge"):
            _draw_badge_on(overlay, shot["badge"])
        if not shot.get("title_card") and shot.get("text"):
            _draw_subtitle_on(overlay, shot["text"], shot.get("speaker", "NARRATOR"))
        rgba = Image.alpha_composite(rgba, overlay)

    if shot.get("title_card"):
        rgba = _composite_title_card(rgba, shot["title_card"], local_t)

    return rgba.convert("RGB")


def composite_and_encode(
    story: dict,
    shot_spans: list[dict],
    render_ranges: list[tuple[int, int]],
    rendered_frames: list[Path],
    mixed_wav: Path,
    out_mp4: Path,
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(OUT_FPS), "-i", "-",
        "-i", str(mixed_wav),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    total_out_frames = shot_spans[-1]["end_frame"]
    rf_total = len(rendered_frames)
    expected_total = sum(cnt for _st, cnt in render_ranges)
    use_per_shot = rf_total == expected_total and len(render_ranges) == len(shot_spans)

    cached_idx = -1
    cached_img: Image.Image | None = None

    try:
        for shot, sp, (rf_start, rf_count) in zip(story["shots"], shot_spans, render_ranges):
            out_n = sp["frames"]
            for lf in range(out_n):
                gf = sp["start_frame"] + lf
                if use_per_shot:
                    local_r = min(rf_count - 1, int(round((lf / max(1, out_n - 1)) * max(0, rf_count - 1))))
                    src_idx = rf_start + local_r
                else:
                    src_idx = min(rf_total - 1, int(round((gf / max(1, total_out_frames - 1)) * max(0, rf_total - 1))))
                if src_idx != cached_idx or cached_img is None:
                    with Image.open(rendered_frames[src_idx]) as im:
                        cached_img = im.convert("RGB")
                    cached_idx = src_idx
                frame_img = composite_frame(cached_img, shot, gf, lf)
                proc.stdin.write(frame_img.tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    stderr_out = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
    rc = proc.wait()
    if rc != 0:
        sys.exit(f"ERROR: ffmpeg encode failed (exit {rc}): {stderr_out.strip()}")
    if not out_mp4.exists() or out_mp4.stat().st_size == 0:
        sys.exit(f"ERROR: Output MP4 was not created properly: {out_mp4}")
    log(f"Exported {out_mp4} ({out_mp4.stat().st_size / (1024 * 1024):.2f} MB, {total_out_frames / OUT_FPS:.1f}s).")


# ---------- CLI ----------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Automated Headless Blender 3D 'What If...' Episode Builder")
    p.add_argument("--mode", choices=["voice_test", "demo", "file", "generate"], default="demo")
    p.add_argument("--story", default="", help="Path to story JSON (required when --mode file)")
    p.add_argument("--topic", default="", help="Episode premise (required when --mode generate)")
    p.add_argument("--min-minutes", type=float, default=5.0)
    p.add_argument("--max-minutes", type=float, default=7.0)
    p.add_argument("--test", action="store_true", help="Short 4-shot smoke test in --mode demo")
    p.add_argument("--tts", choices=["kokoro", "edge", "gtts", "espeak"], default="kokoro")
    p.add_argument("--narrator-voice", default="", help="Optional Kokoro narrator override (e.g. am_michael)")
    p.add_argument("--engine", choices=["workbench", "eevee"], default="workbench")
    p.add_argument("--scale", type=int, default=75, help="Render scale percent (25-200)")
    p.add_argument("--render-fps", type=int, default=12, help="Blender render FPS (doubled to 24fps)")
    p.add_argument("--no-music", action="store_true", help="Disable background music bed")
    p.add_argument("--out", default=str(OUT_DIR / "episode.mp4"))
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    t0 = time.time()

    if args.mode == "voice_test":
        run_voice_test(narrator_voice=args.narrator_voice)
        log(f"Voice test finished in {time.time() - t0:.1f}s.")
        return

    need_espeak = args.tts in ("kokoro", "espeak")
    check_bins(need_blender=True, need_espeak=need_espeak)
    if args.tts == "kokoro":
        check_kokoro_installed()

    scale = int(clamp(args.scale, 25, 200))
    render_fps = int(clamp(args.render_fps, 1, 60))

    if args.mode == "demo":
        raw_story = build_demo_story(quick_test=args.test)
    elif args.mode == "file":
        if not args.story:
            sys.exit("ERROR: --story is required when --mode file.")
        story_path = Path(args.story)
        if not story_path.is_file():
            sys.exit(f"ERROR: Story JSON not found: {story_path}")
        raw_story = json.loads(story_path.read_text(encoding="utf-8"))
    else:
        if not args.topic.strip():
            sys.exit("ERROR: --topic is required when --mode generate.")
        raw_story = generate_long_story_with_gemini(args.topic.strip(), args.min_minutes, args.max_minutes)

    story = validate_and_normalize_story(raw_story)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(BUILD_DIR / "story.json", story)

    tts_dir = BUILD_DIR / "tts"
    tts_dir.mkdir(parents=True, exist_ok=True)
    shot_wavs: list[Path] = []
    for idx, shot in enumerate(story["shots"]):
        wav_path = tts_dir / f"shot_{idx:03d}.wav"
        used = synthesize_line(
            text=shot["text"],
            speaker=shot["speaker"],
            beat=shot["beat"],
            tts_engine=args.tts,
            narrator_voice=args.narrator_voice,
            out_wav=wav_path,
        )
        log(f"[TTS {idx + 1}/{len(story['shots'])}] {shot['speaker']} ({used}): {shot['text'][:60]}")
        shot_wavs.append(wav_path)

    mixed_wav = BUILD_DIR / "episode_mix.wav"
    shot_spans, total_dur = mix_episode_audio(
        story=story,
        shot_wavs=shot_wavs,
        enable_music=not args.no_music,
        out_wav=mixed_wav,
    )
    log(f"Audio mixed: {total_dur:.2f}s across {len(shot_spans)} shots (music={'off' if args.no_music else 'on'}).")

    frames_dir = BUILD_DIR / "frames"
    manifest_path = BUILD_DIR / "manifest.json"
    render_ranges = write_blender_manifest(
        story=story,
        shot_spans=shot_spans,
        engine=args.engine,
        render_fps=render_fps,
        scale=scale,
        frames_dir=frames_dir,
        manifest_path=manifest_path,
    )
    blender_tail = run_blender_render(manifest_path, frames_dir)
    rendered_frames = collect_rendered_frames(frames_dir, manifest_path=manifest_path, tail_lines=blender_tail)

    out_mp4 = Path(args.out)
    composite_and_encode(
        story=story,
        shot_spans=shot_spans,
        render_ranges=render_ranges,
        rendered_frames=rendered_frames,
        mixed_wav=mixed_wav,
        out_mp4=out_mp4,
    )
    log(f"Done in {time.time() - t0:.1f}s -> {out_mp4}")


if __name__ == "__main__":
    main()
