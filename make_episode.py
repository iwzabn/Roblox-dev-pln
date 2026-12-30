#!/usr/bin/env python3
"""
make_episode.py - Automated Headless Blender 3D "What If..." Episode Builder.
Runs in standard Python (NO bpy import) and calls blender_scene.py inside Blender.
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
RESAMPLE_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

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
    "KAI": {
        "edge_voices": ["en-US-BrianNeural", "en-US-AndrewNeural", "en-US-GuyNeural"],
        "kokoro_voice": "am_fenrir",
        "kokoro_speed": {"normal": 1.08, "shock": 1.15, "dramatic": 1.02, "punchline": 1.05},
        "prosody": {
            "normal": ("+6%", "+4Hz"), "shock": ("+12%", "+8Hz"),
            "dramatic": ("+2%", "+2Hz"), "punchline": ("+4%", "+3Hz"),
        },
    },
    "NOVA": {
        "edge_voices": ["en-US-AriaNeural", "en-US-AvaNeural", "en-US-JennyNeural", "en-US-EmmaNeural"],
        "kokoro_voice": "af_heart",
        "kokoro_speed": {"normal": 1.10, "shock": 1.15, "punchline": 1.12, "dramatic": 1.02},
        "prosody": {
            "normal": ("+8%", "+2Hz"), "shock": ("+12%", "+6Hz"),
            "punchline": ("+10%", "+5Hz"), "dramatic": ("+2%", "+0Hz"),
        },
    },
    "JAX": {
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


def resolve_speaker(raw: str) -> str:
    sp = str(raw or "NARRATOR").upper().strip()
    sp = SPEAKER_ALIASES.get(sp, sp)
    return sp if sp in VOICE_PROFILES else "NARRATOR"


def get_voice_settings(speaker: str, beat: str, narrator_voice: str = "") -> dict:
    sp = resolve_speaker(speaker)
    profile = VOICE_PROFILES[sp]
    b = str(beat or "normal").lower().strip()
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
        room = str(shot.get("room", "city_street")).strip().lower()
        if room == "classroom_wide":
            room = "classroom"
        room = room if room in VALID_ROOMS else "city_street"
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
            cid = str(m.get("id", "KAI")).strip().upper()
            cid = SPEAKER_ALIASES.get(cid, cid)
            if cid not in VALID_CAST_IDS:
                cid = "KAI"
            slot = str(m.get("slot", "center")).strip().lower()
            if slot not in VALID_SLOTS:
                slot = "center"
            if slot in used_slots:
                alt = next((s for s in fallback_slots if s not in used_slots), None)
                if alt:
                    slot = alt
            used_slots.add(slot)
            action = str(m.get("action") or m.get("pose") or "idle").strip().lower()
            if action not in VALID_ACTIONS:
                action = "idle"
            eyes = str(m.get("eyes", "open")).strip().lower()
            if eyes not in VALID_EYES:
                eyes = "open"
            member: dict = {"id": cid, "slot": slot, "action": action, "eyes": eyes}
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
    return {**story, "title": str(story.get("title", "Untitled")).strip() or "Untitled", "shots": cleaned}


# ---------- BUILT-IN TEST DEMO ----------
def build_demo_story(quick_test: bool = False) -> dict:
    shots = [
        {"room": "bedroom_window", "mood": "storm", "camera": "low_hero", "speaker": "NARRATOR", "beat": "dramatic", "sfx": "whoosh", "badge": "3:00 AM", "text": "The worst blackout in the city just hit your street.", "cast": [{"id": "KAI", "slot": "center", "action": "shock", "eyes": "shock"}]},
        {"room": "bedroom_window", "mood": "storm", "camera": "closeup_face", "speaker": "NARRATOR", "beat": "fast", "text": "Your lamp blinks out. And your shadow stays standing.", "cast": [{"id": "KAI", "slot": "center", "action": "idle", "eyes": "worried"}]},
        {"room": "bedroom_window", "mood": "storm", "camera": "over_shoulder", "speaker": "NARRATOR", "beat": "twist", "sfx": "thunder", "flash": True, "shake": True, "text": "Then something forty feet tall leans down past your window.", "cast": [{"id": "KAI", "slot": "left", "action": "shock", "eyes": "shock", "rot_z": 160}, {"id": "TITAN", "slot": "window_outside", "action": "loom", "eyes": "angry"}]},
        {"room": "city_street", "mood": "gold_epic", "camera": "title_wide", "speaker": "NARRATOR", "beat": "title", "sfx": "boom", "title_card": "WHAT IF EVERY|SHADOW|OBEYED YOU?", "text": "What if every shadow in the world obeyed your voice?", "cast": [{"id": "KAI", "slot": "center", "action": "reach", "eyes": "open"}, {"id": "TITAN", "slot": "titan_far", "action": "loom", "eyes": "open"}]},
        {"room": "alleyway", "mood": "night_neon", "camera": "montage_snap", "speaker": "NARRATOR", "beat": "list", "sfx": "whoosh", "text": "Storm clouds.", "cast": [{"id": "ENTITY", "variant": "storm", "slot": "center", "action": "float", "eyes": "angry"}]},
        {"room": "rooftop", "mood": "gold_epic", "camera": "montage_snap", "speaker": "NARRATOR", "beat": "list", "sfx": "whoosh", "text": "Solar flares.", "cast": [{"id": "ENTITY", "variant": "solar", "slot": "center", "action": "float", "eyes": "open"}]},
        {"room": "subway_platform", "mood": "lab_alert", "camera": "dutch_twist", "speaker": "NARRATOR", "beat": "twist", "sfx": "boom", "shake": True, "text": "Every towering silhouette kneeling in silence before sunrise.", "cast": [{"id": "ENTITY", "variant": "crimson", "slot": "left", "action": "float", "eyes": "open"}, {"id": "ENTITY", "variant": "shadow", "slot": "right", "action": "float", "eyes": "open"}]},
        {"room": "city_street", "mood": "morning", "camera": "street_reveal", "speaker": "NARRATOR", "beat": "punchline", "sfx": "ding", "music_cut": True, "text": "Until morning hits... and they forget to park.", "cast": [{"id": "KAI", "slot": "center", "action": "wave", "eyes": "happy"}]},
        {"room": "city_street", "mood": "morning", "camera": "closeup_face", "speaker": "NOVA", "beat": "punchline", "sfx": "pop", "text": "Kai! Why is a skyscraper standing in my driveway?", "cast": [{"id": "NOVA", "slot": "left", "action": "shock", "eyes": "shock"}, {"id": "KAI", "slot": "right", "action": "idle", "eyes": "smug"}]},
    ]
    if quick_test:
        shots = shots[:4]
    return {"title": "What If Every Shadow Obeyed You? (3D Test)", "shots": shots}


# ---------- GEMINI STORY GENERATOR ----------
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
        text: str = Field(description="Punchy spoken line, 2-22 words.")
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
    words_per_act = max(60, int(((t_min + t_max) / 2.0) * 155) // 4)
    shots_lo = max(6, round(words_per_act / 13))
    shots_hi = max(shots_lo + 2, round(words_per_act / 8))

    acts = [
        ("Act 1: Cold Open Hook & Title Drop", "Drop into second-person present tense, escalate in storm/night_neon, reveal TITAN/ENTITY, hit title_card with camera='title_wide' and sfx='boom', do a list montage, snap to morning with music_cut=true."),
        ("Act 2: Testing the Rules & Escalation", "KAI tests rules in classroom, lab_interior, alleyway, subway_platform, and city_street with NOVA and JAX. No title_card."),
        ("Act 3: Midpoint Twist & Stakes Spike", "DOC warns of real danger, TITAN or ENTITY returns under lab_alert/storm/sunset lighting. No title_card."),
        ("Act 4: Climax, Payoff & Final Joke", "KAI, NOVA, and JAX solve the crisis on rooftop/city_street in gold_epic, ending with a morning joke. No title_card."),
    ]
    all_shots: list[dict] = []
    recap, last_context = "", ""
    for act_idx, (act_name, act_goal) in enumerate(acts, start=1):
        prompt = (
            f"Write {act_name} ({act_idx}/4) for an original 'What If...' 3D animated YouTube story about: '{topic}'.\n"
            f"Goal: {act_goal}\nTarget: ~{words_per_act} words, {shots_lo}-{shots_hi} shots.\n"
            f"Last scene: {last_context or 'Opening scene'}\nRecap: {recap or 'None'}\n"
            "Keep sentences short, visual, kid/teen-friendly. Vary room/camera every 1-2 shots."
        )
        dicts: list[dict] = []
        last_err: Exception | None = None
        for attempt in range(1, 4):
            try:
                interaction = client.interactions.create(
                    model=model_id,
                    input=prompt,
                    response_format={"type": "text", "mime_type": "application/json", "schema": ActScript.model_json_schema()},
                )
                act = ActScript.model_validate_json((interaction.output_text or "").strip())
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
    pitch_map = {"NARRATOR": "45", "KAI": "58", "NOVA": "72", "JAX": "54", "DOC": "38"}
    rate_map = {"NARRATOR": "175", "KAI": "182", "NOVA": "185", "JAX": "185", "DOC": "162"}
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


def _compute_mouth_track(samples: np.ndarray, n_frames: int, is_narrator: bool) -> tuple[list[bool], list[float]]:
    if is_narrator or samples.size == 0 or n_frames <= 0:
        return [False] * max(0, n_frames), [0.0] * max(0, n_frames)
    edges = np.linspace(0, samples.size, num=n_frames + 1, dtype=int)
    rms_vals = []
    for i in range(n_frames):
        seg = samples[edges[i]:max(edges[i] + 1, edges[i + 1])]
        rms_vals.append(float(np.sqrt(np.mean(seg ** 2))) if seg.size else 0.0)
    ref = max(float(np.percentile(rms_vals, 95)) if rms_vals else 0.0, 0.05)
    energies = [round(clamp(v / ref, 0.0, 1.0), 3) for v in rms_vals]
    flags = [e > 0.16 for e in energies]
    return flags, energies


def run_voice_test(narrator_voice: str = "") -> Path:
    check_bins(need_blender=False, need_espeak=True)
    check_kokoro_installed()
    out_dir = OUT_DIR / "voice_tests"
    out_dir.mkdir(parents=True, exist_ok=True)
    auditions = [
        ("NARRATOR", "am_michael", 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        ("NARRATOR", "am_adam", 1.08, "The worst blackout in the city just hit your street. Then your shadow stayed standing."),
        ("KAI", "am_fenrir", 1.08, "Wait a second... did the shadows on the sidewalk just move when I blinked?"),
        ("NOVA", "af_heart", 1.10, "Kai! Why is a forty-foot skyscraper standing right inside my driveway?"),
        ("JAX", "am_puck", 1.10, "Bro, no way! Tell them to do a backflip right now!"),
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


def mix_episode_audio(story: dict, shot_samples: list[np.ndarray], enable_music: bool, out_wav: Path, sr: int = SR) -> list[dict]:
    shot_spans: list[dict] = []
    speech_parts: list[np.ndarray] = []
    out_cursor = 1
    sec_cursor = 0.0

    for idx, (shot, arr) in enumerate(zip(story["shots"], shot_samples), start=1):
        pause_n = int(round(auto_pause_sec(shot) * sr))
        lead_n = int(round(0.05 * sr))
        clip = np.concatenate([np.zeros(lead_n, dtype=np.float32), arr, np.zeros(pause_n, dtype=np.float32)])
        dur = max(0.35, clip.size / float(sr))
        out_frames = max(1, int(round(dur * OUT_FPS)))
        target_n = int(round((out_frames / float(OUT_FPS)) * sr))
        if clip.size < target_n:
            clip = np.pad(clip, (0, target_n - clip.size))
        else:
            clip = clip[:target_n]
        speech_parts.append(clip)
        shot_spans.append({
            "index": idx,
            "room": shot["room"],
            "mood": shot["mood"],
            "sfx": shot.get("sfx", ""),
            "music_cut": bool(shot.get("music_cut", False)),
            "start_sec": sec_cursor,
            "end_sec": sec_cursor + target_n / float(sr),
            "duration": target_n / float(sr),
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
            if fx.size and s_idx < mix.size:
                e_idx = min(mix.size, s_idx + fx.size)
                mix[s_idx:e_idx] += fx[:e_idx - s_idx] * 0.55
        elif prev_room is not None and sp["room"] != prev_room and enable_music:
            ch = make_sfx("chime", sr=sr, seed=200 + sp["index"])
            if ch.size and s_idx < mix.size:
                e_idx = min(mix.size, s_idx + ch.size)
                mix[s_idx:e_idx] += ch[:e_idx - s_idx] * 0.14
        prev_room = sp["room"]

    mix = np.tanh(_normalize_peak(mix, 0.94) * 1.05) * 0.95
    _write_wav_mono(out_wav, mix, sr)
    return shot_spans


# ---------- BLENDER MANIFEST, CLI & DIAGNOSTICS ----------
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
) -> list[tuple[int, int]]:
    rw = max(160, (int(round(W * (scale / 100.0))) // 2) * 2)
    rh = max(90, (int(round(H * (scale / 100.0))) // 2) * 2)
    render_shots, render_ranges = [], []
    rf_cursor = 1
    for shot, sp, samples in zip(story["shots"], shot_spans, shot_samples):
        rf_count = max(1, int(round(sp["duration"] * render_fps)))
        flags, energies = _compute_mouth_track(samples, rf_count, shot["speaker"] == "NARRATOR")
        render_shots.append({
            **shot,
            "index": sp["index"],
            "start_frame": rf_cursor,
            "end_frame": rf_cursor + rf_count - 1,
            "frames": rf_count,
            "num_frames": rf_count,
            "duration": sp["duration"],
            "mouth_flags": flags,
            "energy": energies,
            "out_start_frame": sp["start_frame"],
            "out_end_frame": sp["end_frame"],
            "out_frames": sp["frames"],
        })
        render_ranges.append((rf_cursor - 1, rf_count))
        rf_cursor += rf_count

    manifest = {
        "title": story.get("title", "Untitled"),
        "engine": engine,
        "format": img_format.upper(),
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
    _atomic_write_json(manifest_path, manifest)
    return render_ranges


def build_blender_cmd(manifest_path: Path, extra_args: list[str] | None = None) -> list[str]:
    extra = extra_args if extra_args is not None else os.getenv("BLENDER_EXTRA_ARGS", "").split()
    return ["blender", "--background", "--python-exit-code", "1", "--python", str(BLENDER_SCRIPT), "--", str(manifest_path), *extra]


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


def run_blender_render(manifest_path: Path, frames_dir: Path) -> list[str]:
    if not BLENDER_SCRIPT.is_file() or BLENDER_SCRIPT.stat().st_size == 0:
        sys.exit(f"ERROR: Missing or empty Blender script: {BLENDER_SCRIPT}")
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.rglob("*"):
        if old.is_file() and old.suffix.lower() in IMAGE_EXTS:
            old.unlink(missing_ok=True)
    cmd = build_blender_cmd(manifest_path)
    log(f"Running Blender: {' '.join(cmd)}")
    tail_lines: list[str] = []
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip()
        if line:
            tail_lines.append(line)
            if len(tail_lines) > 80:
                tail_lines.pop(0)
            if line.startswith("[BLENDER]") or "ERROR" in line or "WARN" in line or "Traceback" in line:
                log(line)
    rc = proc.wait()
    if rc != 0:
        log(_dump_blender_diagnostics(frames_dir, manifest_path, tail_lines))
        sys.exit(f"ERROR: Blender render failed with exit code {rc}.")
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
def apply_mood_grade(img: Image.Image, mood: str) -> Image.Image:
    if mood == "storm":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] *= 0.90; arr[..., 1] *= 0.96; arr[..., 2] = np.minimum(255.0, arr[..., 2] * 1.12)
        return ImageEnhance.Contrast(Image.fromarray(arr.astype(np.uint8), "RGB")).enhance(1.08)
    if mood == "morning":
        return ImageEnhance.Color(ImageEnhance.Brightness(img).enhance(1.06)).enhance(1.08)
    if mood == "gold_epic":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] = np.minimum(255.0, arr[..., 0] * 1.10); arr[..., 2] *= 0.92
        return Image.fromarray(arr.astype(np.uint8), "RGB")
    if mood == "sunset":
        arr = np.asarray(img, dtype=np.float32)
        arr[..., 0] = np.minimum(255.0, arr[..., 0] * 1.12); arr[..., 1] *= 0.98; arr[..., 2] *= 0.85
        return Image.fromarray(arr.astype(np.uint8), "RGB")
    return img


def apply_shake(img: Image.Image, local_frame: int, local_t: float) -> Image.Image:
    amp = int(round(12.0 * math.exp(-3.5 * local_t)))
    if amp <= 0:
        return img
    dx = int(round(math.sin(local_frame * 2.9) * amp))
    dy = int(round(math.cos(local_frame * 3.7) * amp * 0.6))
    return img.transform(img.size, Image.Transform.AFFINE, (1, 0, -dx, 0, 1, -dy), resample=Image.Resampling.BILINEAR)


def apply_flash(img: Image.Image, local_t: float) -> Image.Image:
    if local_t >= 0.22:
        return img
    strength = (1.0 - local_t / 0.22) * 0.72
    white = Image.new("RGB", img.size, (255, 255, 255))
    return Image.blend(img, white, strength)


def _draw_rain(overlay: Image.Image, gf: int) -> None:
    d = ImageDraw.Draw(overlay)
    rng = random.Random(1000 + gf)
    for _ in range(75):
        x = rng.randint(-40, W + 40)
        y = rng.randint(-40, H + 40)
        ln = rng.randint(18, 42)
        d.line((x, y, x - ln // 3, y + ln), fill=(190, 225, 255, 95), width=2)


def _draw_badge(overlay: Image.Image, badge: str) -> None:
    d = ImageDraw.Draw(overlay)
    font = load_font(26, heavy=True)
    bb = d.textbbox((0, 0), badge, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pad_x, pad_y = 18, 10
    d.rounded_rectangle((36, 28, 36 + tw + pad_x * 2, 28 + th + pad_y * 2), radius=12, fill=(10, 16, 30, 210), outline=(56, 214, 255, 220), width=3)
    d.text((36 + pad_x, 28 + pad_y - bb[1]), badge, font=font, fill=(255, 255, 255, 255))


def _composite_title_card(rgba: Image.Image, title_card: str, local_t: float) -> Image.Image:
    lines = [ln.strip().upper() for ln in title_card.split("|") if ln.strip()]
    if not lines:
        return rgba
    scale = ease_out_back(min(1.0, local_t / 0.28), overshoot=1.18)
    layer = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = load_font(max(32, int(round(68 * scale))), heavy=True)
    y_cursor = H // 2 - int(len(lines) * 44 * scale)
    palette = [(255, 255, 255, 255), (255, 214, 64, 255), (72, 225, 255, 255)]
    for i, ln in enumerate(lines):
        bb = d.textbbox((0, 0), ln, font=font, stroke_width=6)
        x = (W - (bb[2] - bb[0])) // 2
        d.text((x, y_cursor), ln, font=font, fill=palette[i % len(palette)], stroke_width=6, stroke_fill=(8, 12, 24, 245))
        y_cursor += int(80 * scale)
    glow = layer.filter(ImageFilter.GaussianBlur(radius=6))
    return Image.alpha_composite(Image.alpha_composite(rgba, glow), layer)


def _draw_subtitle(overlay: Image.Image, text: str, speaker: str) -> None:
    d = ImageDraw.Draw(overlay)
    font = load_font(34, heavy=True)
    lines = textwrap.wrap(text, width=38)[:3]
    if not lines:
        return
    sp_col = SPEAKER_COLORS.get(speaker, (255, 255, 255))
    lh = 42
    total_h = len(lines) * lh
    y = H - total_h - 46
    for ln in lines:
        bb = d.textbbox((0, 0), ln, font=font, stroke_width=4)
        x = (W - (bb[2] - bb[0])) // 2
        d.text((x, y), ln, font=font, fill=(*sp_col, 255), stroke_width=4, stroke_fill=(0, 0, 0, 245))
        y += lh


def composite_frame(raw_frame: Image.Image, shot: dict, gf: int, lf: int) -> Image.Image:
    local_t = lf / float(OUT_FPS)
    img = raw_frame if raw_frame.size == (W, H) else raw_frame.resize((W, H), RESAMPLE_LANCZOS)
    img = apply_mood_grade(img, shot["mood"])
    if shot.get("shake"):
        img = apply_shake(img, lf, local_t)
    if shot.get("flash"):
        img = apply_flash(img, local_t)
    rgba = img.convert("RGBA")
    overlay = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    if shot["mood"] == "storm":
        _draw_rain(overlay, gf)
    if shot.get("badge"):
        _draw_badge(overlay, shot["badge"])
    rgba = Image.alpha_composite(rgba, overlay)
    if shot.get("title_card"):
        rgba = _composite_title_card(rgba, shot["title_card"], local_t)
    sub = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    _draw_subtitle(sub, shot["text"], shot["speaker"])
    return Image.alpha_composite(rgba, sub).convert("RGB")


def _build_title_layers(size: tuple[int, int], title_card: str, scale: float) -> tuple[Image.Image, Image.Image] | None:
    lines = [ln.strip().upper() for ln in title_card.split("|") if ln.strip()]
    if not lines:
        return None
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = load_font(max(32, int(round(68 * scale))), heavy=True)
    y_cursor = H // 2 - int(len(lines) * 44 * scale)
    palette = [(255, 255, 255, 255), (255, 214, 64, 255), (72, 225, 255, 255)]
    for i, ln in enumerate(lines):
        bb = d.textbbox((0, 0), ln, font=font, stroke_width=6)
        x = (W - (bb[2] - bb[0])) // 2
        d.text((x, y_cursor), ln, font=font, fill=palette[i % len(palette)], stroke_width=6, stroke_fill=(8, 12, 24, 245))
        y_cursor += int(80 * scale)
    glow = layer.filter(ImageFilter.GaussianBlur(radius=6))
    return glow, layer


def composite_and_encode(
    story: dict,
    shot_spans: list[dict],
    render_ranges: list[tuple[int, int]],
    rendered_frames: list[Path],
    mixed_wav: Path,
    out_mp4: Path,
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    preset = os.getenv("FFMPEG_PRESET", "veryfast").strip() or "veryfast"
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(OUT_FPS), "-i", "-",
        "-i", str(mixed_wav),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", preset, "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    total_out_frames = shot_spans[-1]["end_frame"]
    rf_total = len(rendered_frames)
    use_per_shot = rf_total == sum(cnt for _s, cnt in render_ranges) and len(render_ranges) == len(shot_spans)
    cached_key: tuple[int, str] | None = None
    cached_img: Image.Image | None = None
    last_static_key: tuple[int, int] | None = None
    last_static_bytes: bytes | None = None
    try:
        for s_idx, (shot, sp, (rf_start, rf_count)) in enumerate(zip(story["shots"], shot_spans, render_ranges)):
            out_n = sp["frames"]
            mood = shot["mood"]
            has_rain = (mood == "storm")
            badge_text = shot.get("badge", "")
            has_shake = bool(shot.get("shake"))
            has_flash = bool(shot.get("flash"))
            title_card = shot.get("title_card", "")

            badge_layer = None
            if badge_text and not has_rain:
                badge_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                _draw_badge(badge_layer, badge_text)
            sub_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            _draw_subtitle(sub_layer, shot["text"], shot["speaker"])
            title_settled = _build_title_layers((W, H), title_card, ease_out_back(1.0, overshoot=1.18)) if title_card else None

            for lf in range(out_n):
                gf = sp["start_frame"] + lf
                local_t = lf / float(OUT_FPS)
                if use_per_shot:
                    src_idx = rf_start + min(rf_count - 1, int(round((lf / max(1, out_n - 1)) * max(0, rf_count - 1))))
                else:
                    src_idx = min(rf_total - 1, int(round((gf / max(1, total_out_frames - 1)) * max(0, rf_total - 1))))

                key = (src_idx, mood)
                if key != cached_key or cached_img is None:
                    with Image.open(rendered_frames[src_idx]) as im:
                        base = im.convert("RGB")
                        if base.size != (W, H):
                            base = base.resize((W, H), RESAMPLE_LANCZOS)
                    cached_img = apply_mood_grade(base, mood)
                    cached_key = key

                shake_active = has_shake and int(round(12.0 * math.exp(-3.5 * local_t))) > 0
                flash_active = has_flash and local_t < 0.22
                title_animating = bool(title_card) and local_t < 0.28
                is_static = not (has_rain or shake_active or flash_active or title_animating)

                if is_static and last_static_key == (s_idx, src_idx) and last_static_bytes is not None:
                    proc.stdin.write(last_static_bytes)
                    continue

                img = cached_img
                if shake_active:
                    img = apply_shake(img, lf, local_t)
                if flash_active:
                    img = apply_flash(img, local_t)
                rgba = img.convert("RGBA")
                if has_rain:
                    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                    _draw_rain(overlay, gf)
                    if badge_text:
                        _draw_badge(overlay, badge_text)
                    rgba = Image.alpha_composite(rgba, overlay)
                elif badge_layer is not None:
                    rgba = Image.alpha_composite(rgba, badge_layer)
                if title_card:
                    tl = _build_title_layers((W, H), title_card, ease_out_back(local_t / 0.28, overshoot=1.18)) if title_animating else title_settled
                    if tl is not None:
                        glow, layer = tl
                        rgba = Image.alpha_composite(Image.alpha_composite(rgba, glow), layer)
                frame_bytes = Image.alpha_composite(rgba, sub_layer).convert("RGB").tobytes()
                if is_static:
                    last_static_key = (s_idx, src_idx)
                    last_static_bytes = frame_bytes
                proc.stdin.write(frame_bytes)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
    if proc.wait() != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
        sys.exit(f"ERROR: ffmpeg encode failed: {err.strip()}")
    log(f"Exported {out_mp4} ({out_mp4.stat().st_size / (1024 * 1024):.2f} MB, {total_out_frames / OUT_FPS:.1f}s).")


# ---------- CLI & MAIN ----------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Automated Headless Blender 3D 'What If...' Episode Builder")
    p.add_argument("--mode", choices=("demo", "file", "generate", "voice_test"), default="demo")
    p.add_argument("--test", action="store_true", help="Short 4-shot demo clip")
    p.add_argument("--story", default="", help="Story JSON path when --mode file")
    p.add_argument("--topic", default="", help="Episode topic when --mode generate")
    p.add_argument("--min-minutes", type=float, default=4.0)
    p.add_argument("--max-minutes", type=float, default=5.5)
    p.add_argument("--tts", choices=("kokoro", "edge", "gtts", "espeak", "silence"), default="edge")
    p.add_argument("--narrator-voice", default="")
    p.add_argument("--no-music", action="store_true")
    p.add_argument("--engine", choices=("workbench", "eevee"), default="workbench")
    p.add_argument("--render-fps", type=int, default=12)
    p.add_argument("--scale", type=int, default=100)
    p.add_argument("--format", dest="img_format", type=lambda s: str(s).strip().upper(), choices=("PNG", "JPEG"), default="PNG")
    p.add_argument("--fast", action="store_true", help="Disable Workbench shadows/cavity/AA for faster draft renders")
    p.add_argument("--aa", type=lambda s: str(s).strip().upper(), choices=("", "OFF", "FXAA", "5", "8", "11", "16"), default="", help="Override Workbench anti-aliasing")
    p.add_argument("--out", default=str(OUT_DIR / "episode.mp4"))
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    t0 = time.time()
    args = parse_args(argv)
    if args.mode == "voice_test":
        run_voice_test(narrator_voice=args.narrator_voice)
        log(f"Voice test finished in {time.time() - t0:.1f}s.")
        return

    check_bins(need_blender=True, need_espeak=args.tts in ("kokoro", "espeak"))
    if args.tts == "kokoro":
        check_kokoro_installed()

    scale = int(clamp(args.scale, 25, 100))
    render_fps = int(clamp(args.render_fps, 1, 60))

    if args.mode == "demo":
        raw_story = build_demo_story(quick_test=args.test)
    elif args.mode == "file":
        if not args.story:
            sys.exit("ERROR: --story is required when --mode file.")
        sp = Path(args.story)
        if not sp.is_file():
            sys.exit(f"ERROR: Story JSON not found: {sp}")
        raw_story = json.loads(sp.read_text(encoding="utf-8"))
    else:
        if not args.topic.strip():
            sys.exit("ERROR: --topic is required when --mode generate.")
        raw_story = generate_long_story_with_gemini(args.topic.strip(), args.min_minutes, args.max_minutes)

    story = validate_and_normalize_story(raw_story)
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

    shot_spans = mix_episode_audio(story, shot_samples, not args.no_music, mixed_wav, SR)
    render_ranges = write_blender_manifest(story, shot_spans, shot_samples, args.engine, render_fps, scale, args.img_format, frames_dir, manifest_path, fast=args.fast, aa=args.aa)
    tail = run_blender_render(manifest_path, frames_dir)
    rendered_frames = collect_rendered_frames(frames_dir, manifest_path, tail)
    composite_and_encode(story, shot_spans, render_ranges, rendered_frames, mixed_wav, Path(args.out))
    log(f"ALL DONE in {time.time() - t0:.1f}s.")


if __name__ == "__main__":
    main()
