#!/usr/bin/env python3
"""
make_episode.py - Automated Headless Blender 3D "What If..." Episode Builder.
Generates expressive TTS voices (Kokoro or Edge), procedural SFX & music bed
(with optional royalty-free tracks + speech ducking + room ambience), includes a
standalone Kokoro voice audition mode (--mode voice_test), runs Blender once for
the entire episode, composites clean outlined subtitles / glowing title cards /
rain / flashes / mood grading / micro-shake, and exports a 24fps H.264 MP4.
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
import textwrap
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

# ---------- CONFIG ----------
W, H = 1280, 720
OUT_FPS = 24
SR = 44100
EDGE_TIMEOUT_SEC = 30.0

BASE_DIR = Path(__file__).parent.resolve()
BLENDER_SCRIPT = BASE_DIR / "blender_scene.py"
BUILD_DIR = BASE_DIR / "build"
OUT_DIR = BASE_DIR / "output"
MUSIC_DIR = BASE_DIR / "music"
AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".m4a", ".flac")

DARK_MOODS = {"storm", "night_neon", "lab_alert", "gold_epic"}
BRIGHT_MOODS = {"morning", "day"}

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
        },
    },
    "KAI": {
        "edge_voices": [
            "en-US-BrianNeural",
            "en-US-AndrewNeural",
            "en-US-GuyNeural",
        ],
        "kokoro_voice": "am_fenrir",
        "kokoro_speed": {
            "normal": 1.08,
            "shock": 1.15,
            "dramatic": 1.02,
            "punchline": 1.05,
        },
        "prosody": {
            "normal": ("+6%", "+4Hz"),
            "shock": ("+12%", "+8Hz"),
            "dramatic": ("+2%", "+2Hz"),
            "punchline": ("+4%", "+3Hz"),
        },
    },
    "NOVA": {
        "edge_voices": [
            "en-US-AriaNeural",
            "en-US-AvaNeural",
            "en-US-JennyNeural",
            "en-US-EmmaNeural",
        ],
        "kokoro_voice": "af_heart",
        "kokoro_speed": {
            "normal": 1.10,
            "shock": 1.15,
            "punchline": 1.12,
            "dramatic": 1.02,
        },
        "prosody": {
            "normal": ("+8%", "+2Hz"),
            "shock": ("+12%", "+6Hz"),
            "punchline": ("+10%", "+5Hz"),
            "dramatic": ("+2%", "+0Hz"),
        },
    },
    "JAX": {
        "edge_voices": [
            "en-US-GuyNeural",
            "en-US-EricNeural",
            "en-US-RogerNeural",
        ],
        "kokoro_voice": "am_puck",
        "kokoro_speed": {
            "normal": 1.10,
            "shock": 1.16,
            "punchline": 1.08,
        },
        "prosody": {
            "normal": ("+8%", "+2Hz"),
            "shock": ("+14%", "+5Hz"),
            "punchline": ("+6%", "+2Hz"),
        },
    },
    "DOC": {
        "edge_voices": [
            "en-US-ChristopherNeural",
            "en-US-RogerNeural",
            "en-US-EricNeural",
        ],
        "kokoro_voice": "am_onyx",
        "kokoro_speed": {
            "normal": 0.98,
            "dramatic": 0.93,
            "shock": 1.06,
        },
        "prosody": {
            "normal": ("-2%", "-4Hz"),
            "dramatic": ("-6%", "-6Hz"),
            "shock": ("+6%", "+0Hz"),
        },
    },
}
SPEAKER_ALIASES = {"MIA": "NOVA", "LEO": "JAX", "SCIENTIST": "DOC", "TEACHER": "DOC"}
_KOKORO_PIPELINES: dict[str, object] = {}


# ---------- UTILITIES ----------
def log(msg: str) -> None:
    print(msg, flush=True)


def check_bins(need_blender: bool = True) -> None:
    if not shutil.which("ffmpeg"):
        sys.exit("ERROR: ffmpeg not found on PATH.")
    if need_blender and not shutil.which("blender"):
        sys.exit("ERROR: blender not found on PATH. Install Blender in your workflow/machine.")


def check_kokoro_installed() -> None:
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


def load_font(size: int, heavy: bool = True):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    if heavy:
        for p in candidates:
            if "Impact" in p and os.path.exists(p):
                return ImageFont.truetype(p, size)
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def auto_pause_sec(shot: dict) -> float:
    if "pause" in shot and shot["pause"] is not None:
        return max(0.05, min(1.2, float(shot["pause"])))
    beat = str(shot.get("beat", "")).lower().strip()
    if beat == "list":
        return 0.11
    if beat == "fast":
        return 0.16
    if beat in ("twist", "title"):
        return 0.42
    if beat == "punchline":
        return 0.36
    words = len(str(shot.get("text", "")).split())
    if words <= 4:
        return 0.15
    if str(shot.get("title_card", "")).strip():
        return 0.45
    return 0.22


# ---------- BUILT-IN TEST DEMO (~30s original "What If..." clip) ----------
def build_demo_story(quick_test: bool) -> dict:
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
    return {"title": "What If Every Shadow Obeyed You? (3D Test)", "shots": shots}


# ---------- ORIGINAL "WHAT IF..." STORY GENERATOR ----------
def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: str = Field(description="KAI, NOVA, JAX, DOC, TITAN, or ENTITY")
        slot: str = Field(description="center, left, right, window_outside, titan_far, back_center, pod, left_seat, or right_seat")
        action: str = Field(default="idle", description="idle, talk, shock, wave, point, reach, cheer, walk, sit, loom, or float")
        eyes: str = Field(default="open", description="open, worried, happy, shock, angry, or smug")
        variant: str = Field(default="", description="Only for ENTITY: storm, solar, ocean, crimson, or shadow")

    class Shot(BaseModel):
        room: str = Field(description="bedroom_window, city_street, lab_interior, classroom, hallway, rooftop, alleyway, or subway_platform")
        mood: str = Field(description="storm, night_neon, morning, day, sunset, lab_alert, or gold_epic")
        camera: str = Field(description="wide_push, low_hero, over_shoulder, closeup_face, dutch_twist, orbit_left, orbit_right, whip_pan, title_wide, montage_snap, or street_reveal")
        speaker: str = Field(description="NARRATOR, KAI, NOVA, JAX, or DOC")
        beat: str = Field(default="normal", description="normal, dramatic, hype, title, list, fast, twist, or punchline")
        sfx: str = Field(default="", description="Optional: whoosh, boom, thunder, stone, chime, riser, alarm, ding, pop, or comic_boop")
        badge: str = Field(default="", description="Optional tiny corner label e.g. '3:00 AM' or 'DAY 1'")
        title_card: str = Field(default="", description="Only on title reveal shot: 2-3 lines separated by '|', last line is punchline word")
        flash: bool = Field(default=False)
        shake: bool = Field(default=False)
        music_cut: bool = Field(default=False)
        text: str = Field(description="Punchy spoken line, 2-22 words. Vary rhythm!")
        cast: list[CastMember]

    class ActScript(BaseModel):
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY first (or use --mode file / --test).")

    client = genai.Client(api_key=api_key)
    model_id = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    target_words = int(((target_min + target_max) / 2) * 155)
    words_per_act = max(280, target_words // 4)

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
            "Mix funny everyday consequences with rising mystery clues.",
        ),
        (
            "Act 3: Midpoint Twist & Stakes Spike",
            "A sharp twist flips everything upside down (DOC warns of the real danger, TITAN or ENTITY returns). "
            "Switch lighting to lab_alert/storm/sunset and use dutch_twist & low_hero cameras.",
        ),
        (
            "Act 4: Climax, Payoff & Final Joke",
            "KAI, NOVA, and JAX solve the crisis on rooftop/city_street in a big gold_epic visual climax, "
            "followed by a bright morning snap and one last short comedic reaction beat.",
        ),
    ]

    all_shots = []
    recap = ""
    for act_name, act_goal in acts:
        log(f"Writing {act_name} (~{words_per_act} words) with {model_id}...")
        prompt = (
            f"Write {act_name} for a 100% ORIGINAL high-concept 'What If...' 3D animated YouTube story video about: '{topic}'.\n"
            f"Goal: {act_goal}\n"
            f"Target spoken length for THIS ACT: ~{words_per_act} words across 26-34 fast, punchy shots.\n"
            f"Previous act recap: {recap or 'None (start immediately with the hook!).'}\n"
            "Cast consistency: KAI is ALWAYS the recurring hero protagonist ('you' in narration). "
            "NOVA is his sharp sarcastic friend. JAX is his hype friend. DOC is scientist/teacher. "
            "Use TITAN for towering silhouettes and ENTITY (with variant) for cosmic/mythic moments. "
            "Never keep the same room + camera for more than 2 shots in a row. "
            "Keep sentences short, visual, original, and kid/teen-friendly."
        )
        interaction = client.interactions.create(
            model=model_id,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": ActScript.model_json_schema(),
            },
        )
        act = ActScript.model_validate_json(interaction.output_text)
        dicts = [s.model_dump() for s in act.shots]
        all_shots.extend(dicts)
        recap = " ".join(s["text"] for s in dicts[-4:])

    story = {"title": topic, "shots": all_shots}
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    out_json = BUILD_DIR / "story.json"
    out_json.write_text(json.dumps(story, indent=2), encoding="utf-8")
    log(f"Saved {len(all_shots)} shots to {out_json}.")
    return story


# ---------- TTS + KOKORO AUDITION + AUDIO ENVELOPE ----------
def _write_silence_wav(wav_path: Path, seconds: float = 0.8) -> float:
    samples = np.zeros(max(1, int(round(SR * seconds))), dtype=np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(samples.tobytes())
    return len(samples) / float(SR)


def _normalize_to_wav(raw_path: Path, wav_path: Path, pad_sec: float) -> float:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(raw_path),
            "-af", f"apad=pad_dur={pad_sec:.3f}",
            "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le",
            str(wav_path),
        ],
        check=True,
    )
    raw_path.unlink(missing_ok=True)
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def _get_kokoro_pipeline(voice_id: str):
    from kokoro import KPipeline
    lang = "b" if str(voice_id or "").strip().lower().startswith(("bf_", "bm_")) else "a"
    if lang not in _KOKORO_PIPELINES:
        log(f"  [KOKORO] Loading KPipeline(lang_code='{lang}')...")
        _KOKORO_PIPELINES[lang] = KPipeline(lang_code=lang)
    return _KOKORO_PIPELINES[lang]


def _kokoro_synthesize_raw(text: str, voice_id: str, speed: float, raw_wav: Path) -> None:
    import soundfile as sf
    pipe = _get_kokoro_pipeline(voice_id)
    chunks = []
    for _, _, audio in pipe(text, voice=voice_id, speed=float(speed)):
        if audio is None:
            continue
        if hasattr(audio, "detach"):
            audio = audio.detach().cpu().numpy()
        elif hasattr(audio, "cpu"):
            audio = audio.cpu().numpy()
        chunks.append(np.asarray(audio, dtype=np.float32).reshape(-1))
    if not chunks:
        raise RuntimeError(f"Kokoro returned no audio for voice '{voice_id}'.")
    sf.write(str(raw_wav), np.concatenate(chunks), 24000, format="WAV")


def _read_wav_int16(wav_path: Path) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as wf:
        return np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).copy()


def _write_wav_int16(wav_path: Path, pcm: np.ndarray) -> float:
    pcm = np.asarray(pcm, dtype=np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    return len(pcm) / float(SR)


def _format_ts(sec: float) -> str:
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def run_kokoro_voice_test(out_dir: Path, narrator_override: str | None = None) -> None:
    """Generate a single audition reel + individual WAVs + timestamped report (no Blender needed)."""
    check_kokoro_installed()
    out_dir.mkdir(parents=True, exist_ok=True)
    narrator_sample = (
        "The worst blackout in the city just hit your street. "
        "Your lamp blinks out. And your shadow stays standing."
    )
    items = [
        ("01_narrator_am_michael", "NARRATOR (new default - US smooth)", "Michael.", "am_michael", 1.08, narrator_sample),
        ("02_narrator_am_adam", "NARRATOR (alt - US classic)", "Adam.", "am_adam", 1.06, narrator_sample),
        ("03_narrator_am_fenrir", "NARRATOR (alt - US punchy)", "Fenrir.", "am_fenrir", 1.08, narrator_sample),
        ("04_narrator_am_onyx", "NARRATOR (alt - US deep)", "Onyx.", "am_onyx", 1.05, narrator_sample),
        ("05_narrator_bm_george_OLD", "NARRATOR (old default - British)", "George.", "bm_george", 1.06, narrator_sample),
        ("06_kai_am_fenrir", "KAI (hero shock)", "Kai.", "am_fenrir", 1.14, "Wait. Did you just see something forty feet tall lean past my window?"),
        ("07_nova_af_heart", "NOVA (default reaction - US bright)", "Nova, Heart.", "af_heart", 1.12, "Kai! Why is a skyscraper standing in my driveway?"),
        ("08_nova_af_bella", "NOVA (alt reaction - US expressive)", "Nova, Bella.", "af_bella", 1.12, "Kai! Why is a skyscraper standing in my driveway?"),
        ("09_jax_am_puck", "JAX (hype friend - US lively)", "Jax.", "am_puck", 1.14, "Tell me you actually just ordered a whole storm cloud to sit down!"),
        ("10_doc_am_onyx", "DOC (scientist warning - US deep)", "Doc.", "am_onyx", 0.96, "Listen carefully. If sunrise hits while they are awake, the whole grid goes dark."),
    ]
    if narrator_override:
        nv = narrator_override.strip()
        seen_narr = {it[3] for it in items[:5]}
        if nv and nv not in seen_narr:
            safe_nv = re.sub(r"[^a-z0-9_]+", "_", nv.lower()).strip("_") or "custom"
            items.append((f"11_narrator_{safe_nv}", f"NARRATOR (override - {nv})", "Custom narrator.", nv, 1.08, narrator_sample))

    log(f"Running Kokoro voice audition ({len(items)} clips) -> {out_dir}")
    reel_chunks: list[np.ndarray] = []
    gap_pcm = np.zeros(int(round(SR * 0.40)), dtype=np.int16)
    cursor_sec = 0.0
    ok_count = 0
    report_lines = [
        "Kokoro Voice Audition Report (matched to American Roblox 'What If...' style)",
        "=" * 76,
        "",
    ]

    for stem, role_desc, spoken_label, voice_id, speed, sample_text in items:
        raw_lbl = out_dir / f"_{stem}_lbl.raw.wav"
        raw_body = out_dir / f"_{stem}_body.raw.wav"
        lbl_wav = out_dir / f"_{stem}_lbl.wav"
        body_wav = out_dir / f"_{stem}_body.wav"
        clip_wav = out_dir / f"{stem}.wav"
        try:
            _kokoro_synthesize_raw(spoken_label, voice_id, 1.02, raw_lbl)
            _normalize_to_wav(raw_lbl, lbl_wav, pad_sec=0.22)
            _kokoro_synthesize_raw(sample_text, voice_id, speed, raw_body)
            _normalize_to_wav(raw_body, body_wav, pad_sec=0.50)

            clip_pcm = np.concatenate([_read_wav_int16(lbl_wav), _read_wav_int16(body_wav)])
            dur = _write_wav_int16(clip_wav, clip_pcm)
            ts = _format_ts(cursor_sec)
            report_lines.append(f"[{ts}] OK     | {voice_id:12s} | speed={speed:.2f} | {dur:4.1f}s | {role_desc} -> {clip_wav.name}")
            log(f"  [{ts}] OK     {voice_id:12s} ({role_desc}) -> {clip_wav.name}")
            reel_chunks.append(clip_pcm)
            reel_chunks.append(gap_pcm)
            cursor_sec += dur + (len(gap_pcm) / float(SR))
            ok_count += 1
        except Exception as exc:
            report_lines.append(f"[--:--] FAILED | {voice_id:12s} | speed={speed:.2f} | {role_desc} -> {type(exc).__name__}: {exc}")
            log(f"  [SKIP] {voice_id}: {type(exc).__name__}: {exc}")
        finally:
            for tmp in (raw_lbl, raw_body, lbl_wav, body_wav):
                tmp.unlink(missing_ok=True)

    if ok_count == 0:
        report_path = out_dir / "voice_test_report.txt"
        report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
        sys.exit(f"ERROR: No Kokoro voices rendered. Check {report_path} for details.")

    reel_wav = out_dir / "kokoro_audition.wav"
    reel_mp3 = out_dir / "kokoro_audition.mp3"
    total_dur = _write_wav_int16(reel_wav, np.concatenate(reel_chunks))
    mp3_ok = True
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(reel_wav), "-c:a", "libmp3lame", "-b:a", "160k", str(reel_mp3)],
            check=True,
        )
    except Exception as exc:
        mp3_ok = False
        log(f"  [WARN] MP3 conversion failed ({exc}); use {reel_wav.name} instead.")

    report_lines.extend([
        "",
        f"Total clips rendered: {ok_count}/{len(items)} | Reel length: {total_dur:.1f}s",
        f"Reel file: {reel_mp3.name if mp3_ok else reel_wav.name}",
        "",
        "To use your favorite narrator voice in an episode run:",
        "  python3 make_episode.py --mode demo --tts kokoro --narrator-voice am_adam",
    ])
    report_path = out_dir / "voice_test_report.txt"
    report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    log(f"DONE -> {reel_mp3 if mp3_ok else reel_wav} ({total_dur:.1f}s)")
    log(f"Report -> {report_path}")


async def _edge_save(text: str, voice: str, out_path: Path, rate=None, pitch=None):
    import edge_tts
    if rate or pitch:
        kwargs = {"text": text, "voice": voice}
        if rate:
            kwargs["rate"] = rate
        if pitch:
            kwargs["pitch"] = pitch
        comm = edge_tts.Communicate(**kwargs)
    else:
        comm = edge_tts.Communicate(text=text, voice=voice)
    await asyncio.wait_for(comm.save(str(out_path)), timeout=EDGE_TIMEOUT_SEC)


def _try_gtts(text: str, raw_mp3: Path) -> bool:
    try:
        from gtts import gTTS
    except ImportError:
        return False
    try:
        gTTS(text=text, lang="en").save(str(raw_mp3))
        return raw_mp3.exists() and raw_mp3.stat().st_size > 200
    except Exception as exc:
        log(f"  [TTS] gTTS backup failed: {exc}")
        return False


def _try_espeak(text: str, raw_wav: Path) -> bool:
    for b in ("espeak-ng", "espeak"):
        exe = shutil.which(b)
        if exe:
            try:
                subprocess.run([exe, "-s", "168", "-w", str(raw_wav), text], check=True)
                return raw_wav.exists() and raw_wav.stat().st_size > 200
            except Exception as exc:
                log(f"  [TTS] {b} failed: {exc}")
    return False


def synthesize_line(
    text: str,
    speaker: str,
    beat: str,
    pause_sec: float,
    wav_path: Path,
    tts_engine: str,
    voice_override: str | None = None,
) -> float:
    sp = resolve_speaker(speaker)
    prof = VOICE_PROFILES[sp]
    pros = prof["prosody"].get(beat, prof["prosody"].get("normal", ("+6%", "-2Hz")))
    rate_str, pitch_str = pros
    raw_mp3 = wav_path.with_suffix(".mp3")
    raw_wav = wav_path.with_suffix(".raw.wav")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()

    if not text:
        return _write_silence_wav(wav_path, 0.8)
    if not re.search(r"[A-Za-z0-9]", text):
        return _write_silence_wav(wav_path, 0.5)

    if tts_engine == "kokoro":
        k_voice = voice_override.strip() if (voice_override and sp == "NARRATOR") else prof["kokoro_voice"]
        k_speeds = prof.get("kokoro_speed", {})
        speed = float(k_speeds.get(beat, k_speeds.get("normal", 1.06)))
        _kokoro_synthesize_raw(text, k_voice, speed, raw_wav)
        return _normalize_to_wav(raw_wav, wav_path, pause_sec)

    if tts_engine == "gtts":
        if _try_gtts(text, raw_mp3):
            return _normalize_to_wav(raw_mp3, wav_path, pause_sec)
        raise RuntimeError("gTTS failed or not installed.")

    if tts_engine == "espeak":
        if _try_espeak(text, raw_wav):
            return _normalize_to_wav(raw_wav, wav_path, pause_sec)
        raise RuntimeError("espeak not installed.")

    voices = prof["edge_voices"]
    attempts = [(voices[0], rate_str, pitch_str), (voices[0], None, None)]
    for v in voices[1:]:
        attempts.append((v, rate_str, pitch_str))
    last_err = None
    for idx, (voice, rt, pt) in enumerate(attempts):
        raw_mp3.unlink(missing_ok=True)
        try:
            asyncio.run(_edge_save(text, voice, raw_mp3, rate=rt, pitch=pt))
            if raw_mp3.exists() and raw_mp3.stat().st_size > 200:
                return _normalize_to_wav(raw_mp3, wav_path, pause_sec)
            raise RuntimeError("Empty audio returned by edge-tts.")
        except Exception as exc:
            last_err = exc
            if idx < len(attempts) - 1:
                delay = min(6.0, 1.2 + idx * 1.1) + random.uniform(0.15, 0.5)
                log(f"  [TTS] {voice} ({type(exc).__name__}), retrying in {delay:.1f}s...")
                time.sleep(delay)

    if _try_gtts(text, raw_mp3):
        log("  [TTS] Edge blocked; using gTTS backup.")
        return _normalize_to_wav(raw_mp3, wav_path, pause_sec)
    if _try_espeak(text, raw_wav):
        log("  [TTS] Edge blocked; using espeak backup.")
        return _normalize_to_wav(raw_wav, wav_path, pause_sec)
    raise RuntimeError(f"All TTS attempts failed: {last_err}")


def compute_audio_envelope(wav_path: Path, n_frames: int, fps: int) -> tuple[list[bool], list[float]]:
    with wave.open(str(wav_path), "rb") as wf:
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        sr = wf.getframerate()
    rms = np.zeros(n_frames, dtype=np.float32)
    for i in range(n_frames):
        s0 = int(i * sr / fps)
        s1 = min(len(data), int((i + 1) * sr / fps))
        if s1 > s0:
            rms[i] = float(np.sqrt(np.mean(data[s0:s1] ** 2)))
    nz = rms[rms > 0.005]
    thresh = float(max(0.015, np.percentile(nz, 45) * 0.65)) if len(nz) else 0.02
    peak = float(max(0.02, np.percentile(nz, 95))) if len(nz) else 1.0
    raw = [bool(v > thresh) for v in rms]
    sm = raw[:]
    for i in range(1, n_frames - 1):
        if raw[i - 1] and raw[i + 1]:
            sm[i] = True
    energy = [round(float(min(1.0, max(0.0, (float(v) - thresh * 0.5) / peak))), 3) for v in rms]
    return sm, energy


# ---------- PROCEDURAL SFX & TENSION BED (zero downloads!) ----------
def synth_sfx(kind: str, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed + 101)
    k = str(kind or "").lower().strip()
    if k == "whoosh":
        dur = 0.34
        n = int(SR * dur)
        noise = rng.standard_normal(n).astype(np.float32)
        env = np.sin(np.linspace(0, math.pi, n)) ** 1.6
        out = np.convolve(noise, np.ones(14, dtype=np.float32) / 14.0, mode="same")
        return (out * env * 0.55).astype(np.float32)
    if k == "boom":
        dur = 0.85
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        freq = 92.0 * np.exp(-t * 3.6) + 34.0
        phase = 2.0 * np.pi * np.cumsum(freq) / SR
        sub = np.sin(phase) * np.exp(-t * 3.4)
        punch = rng.standard_normal(len(t)).astype(np.float32) * np.exp(-t * 18.0) * 0.35
        return (np.tanh((sub * 1.4 + punch)) * 0.65).astype(np.float32)
    if k == "thunder":
        dur = 1.65
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        noise = rng.standard_normal(len(t)).astype(np.float32)
        rumble = np.convolve(noise, np.ones(80, dtype=np.float32) / 80.0, mode="same") * 3.2
        crack = noise * np.exp(-t * 16.0) * 0.55
        env = np.clip(t * 25.0, 0.0, 1.0) * np.exp(-t * 1.6)
        return (np.tanh((rumble + crack) * env * 1.3) * 0.62).astype(np.float32)
    if k == "stone":
        dur = 0.72
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        noise = rng.standard_normal(len(t)).astype(np.float32)
        grit = np.convolve(noise, np.ones(18, dtype=np.float32) / 18.0, mode="same")
        mod = 0.6 + 0.4 * np.sin(2 * np.pi * 17.0 * t)
        env = np.sin(np.linspace(0, math.pi, len(t))) ** 0.8
        return (grit * mod * env * 0.45).astype(np.float32)
    if k == "chime":
        dur = 0.90
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        sig = (
            np.sin(2 * np.pi * 587.3 * t) * 0.4
            + np.sin(2 * np.pi * 880.0 * t) * 0.35
            + np.sin(2 * np.pi * 1174.7 * t) * 0.25
        )
        return (sig * np.exp(-t * 3.2) * 0.32).astype(np.float32)
    if k == "ding":
        dur = 0.65
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        sig = np.sin(2 * np.pi * 1046.5 * t) * 0.6 + np.sin(2 * np.pi * 1568.0 * t) * 0.3
        return (sig * np.exp(-t * 5.0) * 0.34).astype(np.float32)
    if k == "pop":
        dur = 0.14
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        freq = 280.0 + 480.0 * np.exp(-t * 24.0)
        return (np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t * 20.0) * 0.45).astype(np.float32)
    if k == "comic_boop":
        dur = 0.28
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        freq = 220.0 - 95.0 * (t / dur) + 45.0 * np.sin(2 * np.pi * 12.0 * t)
        return (np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t * 6.0) * 0.45).astype(np.float32)
    if k == "alarm":
        dur = 0.55
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        beep = (np.sin(2 * np.pi * 880.0 * t) > 0).astype(np.float32) * 2.0 - 1.0
        gate = ((t % 0.26) < 0.14).astype(np.float32)
        return (beep * gate * 0.16).astype(np.float32)
    if k == "riser":
        dur = 1.0
        t = np.linspace(0, dur, int(SR * dur), dtype=np.float32)
        freq = 110.0 * (4.0 ** (t / dur))
        return (np.sin(2 * np.pi * np.cumsum(freq) / SR) * (t / dur) ** 1.8 * 0.28).astype(np.float32)
    return np.zeros(1, dtype=np.float32)


# ---------- OPTIONAL ROYALTY-FREE MUSIC LOADER (falls back to synth drone) ----------
_MUSIC_CACHE: dict[str, dict[str, np.ndarray]] = {}


def _decode_audio_mono(path: Path) -> np.ndarray | None:
    """Load .wav natively or .mp3/.ogg/.m4a/.flac via ffmpeg as mono float32 @ SR."""
    try:
        if path.suffix.lower() == ".wav":
            with wave.open(str(path), "rb") as wf:
                ch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr_in = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            if sw == 2:
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 4:
                pcm = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            elif sw == 1:
                pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            else:
                pcm = None
            if pcm is not None:
                if ch > 1:
                    pcm = pcm.reshape(-1, ch).mean(axis=1)
                if sr_in != SR and len(pcm) > 1:
                    new_len = max(1, int(round(len(pcm) * (SR / float(sr_in)))))
                    pcm = np.interp(
                        np.linspace(0, len(pcm) - 1, new_len, dtype=np.float32),
                        np.arange(len(pcm), dtype=np.float32),
                        pcm,
                    ).astype(np.float32)
                if len(pcm) > SR // 4:
                    rms = float(np.sqrt(np.mean(pcm ** 2))) + 1e-6
                    return np.clip(pcm * (0.20 / rms), -0.95, 0.95).astype(np.float32)
        if shutil.which("ffmpeg"):
            proc = subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-i", str(path),
                    "-ac", "1", "-ar", str(SR), "-f", "s16le", "-",
                ],
                capture_output=True,
                check=False,
            )
            if proc.returncode == 0 and len(proc.stdout) > 2:
                pcm = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
                if len(pcm) > SR // 4:
                    rms = float(np.sqrt(np.mean(pcm ** 2))) + 1e-6
                    return np.clip(pcm * (0.20 / rms), -0.95, 0.95).astype(np.float32)
    except Exception as exc:
        log(f"  [MUSIC] Could not load {path.name}: {exc}")
    return None


def _load_music_bank(music_dir: Path | None = None) -> dict[str, np.ndarray]:
    """Scan music/ for dark & bright royalty-free tracks; concatenate each mood pool into a seamless loop."""
    mdir = (music_dir or MUSIC_DIR).resolve()
    key = str(mdir)
    if key in _MUSIC_CACHE:
        return _MUSIC_CACHE[key]
    bank: dict[str, np.ndarray] = {}
    if not mdir.exists() or not mdir.is_dir():
        _MUSIC_CACHE[key] = bank
        return bank

    dark_kw = ("dark", "storm", "tense", "suspense", "epic", "night", "horror", "action")
    bright_kw = ("bright", "morning", "day", "happy", "comedy", "light", "fun", "chill")
    dark_parts, bright_parts, neutral_parts = [], [], []

    for fp in sorted(mdir.rglob("*")):
        if not fp.is_file() or fp.suffix.lower() not in AUDIO_EXTS:
            continue
        rel = fp.relative_to(mdir).as_posix().lower()
        pcm = _decode_audio_mono(fp)
        if pcm is None:
            continue
        if any(k in rel for k in bright_kw):
            bright_parts.append(pcm)
            log(f"  [MUSIC] Loaded bright track: {rel} ({len(pcm) / SR:.1f}s)")
        elif any(k in rel for k in dark_kw):
            dark_parts.append(pcm)
            log(f"  [MUSIC] Loaded dark track: {rel} ({len(pcm) / SR:.1f}s)")
        else:
            neutral_parts.append(pcm)
            log(f"  [MUSIC] Loaded track: {rel} ({len(pcm) / SR:.1f}s)")

    if not dark_parts and neutral_parts:
        dark_parts = neutral_parts
    if dark_parts:
        bank["dark"] = np.concatenate(dark_parts)
    if bright_parts:
        bank["bright"] = np.concatenate(bright_parts)
    _MUSIC_CACHE[key] = bank
    return bank


def _slice_loop(track: np.ndarray, offset_sec: float, n: int) -> np.ndarray:
    tl = len(track)
    if tl == 0 or n <= 0:
        return np.zeros(n, dtype=np.float32)
    start = int(round(offset_sec * SR)) % tl
    idx = (np.arange(n) + start) % tl
    return track[idx]


def _speech_duck_curve(voice: np.ndarray, bed_gain: float = 0.62, duck_gain: float = 0.28) -> np.ndarray:
    """Smoothly lowers background music while narration/dialogue RMS is active."""
    n = len(voice)
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    win = max(1, int(SR * 0.08))
    kernel = np.ones(win, dtype=np.float32) / float(win)
    env = np.sqrt(np.maximum(0.0, np.convolve(voice * voice, kernel, mode="same")))
    talking = np.clip((env - 0.015) / 0.05, 0.0, 1.0)
    return (bed_gain - (bed_gain - duck_gain) * talking).astype(np.float32)


def _synth_room_ambience(room: str, mood: str, n: int, seed: int) -> np.ndarray:
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    m = str(mood or "").lower()
    r = str(room or "").lower()
    rng = np.random.default_rng(seed + 409)
    if m == "storm":
        noise = rng.standard_normal(n).astype(np.float32)
        soft = np.convolve(noise, np.ones(10, dtype=np.float32) / 10.0, mode="same")
        return (soft * 0.024).astype(np.float32)
    if r == "lab_interior":
        t = np.arange(n, dtype=np.float32) / SR
        hum = np.sin(2 * np.pi * 60.0 * t) * 0.65 + np.sin(2 * np.pi * 120.0 * t) * 0.35
        return (hum * 0.012).astype(np.float32)
    if r == "subway_platform":
        t = np.arange(n, dtype=np.float32) / SR
        rumble = np.convolve(rng.standard_normal(n).astype(np.float32), np.ones(45, dtype=np.float32) / 45.0, mode="same")
        return ((rumble * 0.030) + np.sin(2 * np.pi * 48.0 * t) * 0.008).astype(np.float32)
    return np.zeros(n, dtype=np.float32)


def mix_shot_audio(
    voice_wav: Path,
    out_wav: Path,
    shot: dict,
    bed_offset_sec: float,
    shot_idx: int,
    bed_active: bool,
    music_dir: Path | None = None,
    music_enabled: bool = True,
) -> None:
    with wave.open(str(voice_wav), "rb") as wf:
        voice = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    n = len(voice)
    mixed = voice.copy()
    mood = str(shot.get("mood", "storm")).lower()
    room = str(shot.get("room", "")).lower()
    music_cut = bool(shot.get("music_cut", False))

    if music_enabled and not music_cut:
        bank = _load_music_bank(music_dir)
        bed = np.zeros(n, dtype=np.float32)
        duck = _speech_duck_curve(voice, bed_gain=0.62, duck_gain=0.28)
        if bed_active:
            if "dark" in bank:
                bed = _slice_loop(bank["dark"], bed_offset_sec, n) * duck
            else:
                t = (np.arange(n, dtype=np.float32) / SR) + bed_offset_sec
                drone = (
                    np.sin(2 * np.pi * 55.0 * t) * 0.55
                    + np.sin(2 * np.pi * 82.4 * t) * 0.30
                    + np.sin(2 * np.pi * 110.3 * t) * 0.15
                )
                pulse = 0.65 + 0.35 * np.sin(2 * np.pi * 1.15 * t)
                bed = drone * pulse * (duck * 0.15)
        elif mood in BRIGHT_MOODS and "bright" in bank:
            bed = _slice_loop(bank["bright"], bed_offset_sec, n) * (duck * 0.85)

        if np.any(bed):
            micro = min(n // 2, int(SR * 0.015))
            if micro > 0:
                bed[:micro] *= np.linspace(0.0, 1.0, micro, dtype=np.float32)
                bed[-micro:] *= np.linspace(1.0, 0.0, micro, dtype=np.float32)
            fade_len = min(n, int(SR * 0.12))
            if fade_len > 0 and shot_idx == 0:
                bed[:fade_len] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
            mixed += bed

    amb = _synth_room_ambience(room, mood, n, seed=shot_idx)
    if np.any(amb):
        mixed += amb

    sfx_name = str(shot.get("sfx", "")).lower().strip()
    if sfx_name:
        fx = synth_sfx(sfx_name, seed=shot_idx)
        m_len = min(len(fx), n)
        mixed[:m_len] += fx[:m_len] * 0.62

    mixed = np.clip(mixed, -0.98, 0.98)
    pcm = (mixed * 32767.0).astype(np.int16)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


# ---------- PILLOW POST-COMPOSITE (glow, mood grade, rain, flash, clean subtitles, Title Card) ----------
MOOD_GRADES = {
    "storm":      {"gain": (0.78, 0.90, 1.18), "gamma": 1.06, "vig": 0.42},
    "night_neon": {"gain": (0.86, 0.80, 1.20), "gamma": 1.08, "vig": 0.45},
    "lab_alert":  {"gain": (1.16, 0.78, 0.92), "gamma": 1.05, "vig": 0.45},
    "gold_epic":  {"gain": (1.14, 0.98, 0.78), "gamma": 1.02, "vig": 0.34},
    "sunset":     {"gain": (1.18, 0.90, 0.76), "gamma": 1.02, "vig": 0.30},
    "morning":    {"gain": (1.03, 1.01, 0.98), "gamma": 0.97, "vig": 0.14},
    "day":        {"gain": (1.00, 1.00, 1.00), "gamma": 0.98, "vig": 0.12},
}

_yy, _xx = np.ogrid[:H, :W]
_cx, _cy = (W - 1) * 0.5, (H - 1) * 0.5
VIG_DIST = np.clip((((_xx - _cx) / _cx) ** 2 + ((_yy - _cy) / _cy) ** 2) * 0.55, 0.0, 1.0).astype(np.float32)[:, :, None]


def apply_soft_glow(rgb_img: Image.Image, strength: float = 0.48) -> Image.Image:
    """Fast CPU glow on bright cyan/gold emissives so Workbench renders pop like neon/Eevee."""
    small = rgb_img.resize((W // 4, H // 4), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32)
    luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    mask = np.clip((luma - 155.0) / 100.0, 0.0, 1.0)[:, :, None]
    bright = Image.fromarray((arr * mask).astype(np.uint8))
    blur = bright.filter(ImageFilter.GaussianBlur(radius=6)).resize((W, H), Image.Resampling.BILINEAR)
    b_arr = np.asarray(blur, dtype=np.float32)
    base_arr = np.asarray(rgb_img, dtype=np.float32)
    out = np.clip(base_arr + b_arr * strength, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(out)


def apply_mood_grade(rgb_img: Image.Image, mood: str) -> Image.Image:
    """Fast Pillow/NumPy color tint + gamma + subtle vignette to replace flat Workbench studio lighting."""
    g = MOOD_GRADES.get(str(mood or "day").lower(), MOOD_GRADES["day"])
    arr = np.power(np.clip(np.asarray(rgb_img, dtype=np.float32) / 255.0, 0.0, 1.0), g["gamma"])
    gain = np.array(g["gain"], dtype=np.float32).reshape(1, 1, 3)
    vig = 1.0 - VIG_DIST * g["vig"]
    return Image.fromarray(np.clip(arr * gain * vig * 255.0, 0.0, 255.0).astype(np.uint8))


def make_rain_overlay(frame_idx: int, seed: int) -> Image.Image:
    rng = random.Random(seed * 997 + frame_idx)
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for _ in range(42):
        x = rng.randint(0, W)
        y = rng.randint(-40, H)
        ln = rng.randint(24, 52)
        d.line([(x, y), (x - ln // 4, y + ln)], fill=(190, 224, 255, rng.randint(48, 92)), width=2)
    return ov


def make_subtitle_overlay(text: str) -> Image.Image:
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cleaned = str(text or "").strip()
    if not cleaned:
        return ov
    d = ImageDraw.Draw(ov)
    font = load_font(34, heavy=False)
    line_h = 42
    lines = []
    for font_sz, wrap_w, lh in ((34, 52, 42), (28, 62, 35), (24, 72, 30)):
        cand = textwrap.wrap(cleaned, width=wrap_w)
        if len(cand) <= 3:
            lines = cand
            font = load_font(font_sz, heavy=False)
            line_h = lh
            break
    else:
        lines = textwrap.wrap(cleaned, width=78)[:4]
        font = load_font(22, heavy=False)
        line_h = 27
    total_h = len(lines) * line_h
    y_start = H - 56 - total_h
    for i, line in enumerate(lines):
        bbox = d.textbbox((0, 0), line, font=font, stroke_width=4)
        tw = bbox[2] - bbox[0]
        x = (W - tw) // 2
        y = y_start + i * line_h
        d.text((x + 2, y + 3), line, fill=(0, 0, 0, 170), font=font, stroke_width=4, stroke_fill=(0, 0, 0, 170))
        d.text((x, y), line, fill=(255, 255, 255, 255), font=font, stroke_width=4, stroke_fill=(12, 16, 26, 255))
    return ov


def make_badge_overlay(badge: str) -> Image.Image | None:
    label = str(badge or "").strip().upper()
    if not label:
        return None
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f = load_font(26, heavy=True)
    bb = d.textbbox((0, 0), label, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pad_x, pad_y = 20, 10
    x0, y0 = 36, 30
    d.rounded_rectangle(
        [x0, y0, x0 + tw + pad_x * 2, y0 + th + pad_y * 2],
        radius=12,
        fill=(14, 22, 42, 225),
        outline=(92, 232, 255, 255),
        width=3,
    )
    d.text((x0 + pad_x, y0 + pad_y - bb[1]), label, fill=(255, 255, 255, 255), font=f)
    return ov


def make_title_card_overlay(title_card: str) -> Image.Image | None:
    raw = str(title_card or "").strip()
    if not raw:
        return None
    lines = [ln.strip().upper() for ln in raw.split("|") if ln.strip()]
    if not lines:
        return None
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f_top = load_font(58, heavy=True)
    f_big = load_font(96, heavy=True)
    heights = []
    for i, ln in enumerate(lines):
        fn = f_big if i == len(lines) - 1 else f_top
        bb = d.textbbox((0, 0), ln, font=fn, stroke_width=6)
        heights.append((ln, fn, bb[2] - bb[0], bb[3] - bb[1], bb[1]))
    total_h = sum(h[3] + 12 for h in heights)
    y = max(48, (H // 2 - 40) - total_h // 2)
    for i, (ln, fn, tw, th, yoff) in enumerate(heights):
        is_last = (i == len(lines) - 1)
        color = (255, 224, 51, 255) if is_last else (255, 255, 255, 255)
        x = (W - tw) // 2
        d.text((x + 4, y + 6 - yoff), ln, fill=(0, 0, 0, 180), font=fn, stroke_width=8, stroke_fill=(0, 0, 0, 180))
        d.text((x, y - yoff), ln, fill=color, font=fn, stroke_width=7, stroke_fill=(14, 18, 30, 255))
        y += th + 14
    return ov


def apply_shake(img: Image.Image, f_idx: int, fps: int, active: bool) -> Image.Image:
    if not active:
        return img
    t = f_idx / float(fps)
    if t > 0.34:
        return img
    decay = math.exp(-t * 10.0)
    dx = int(round(math.sin(t * 72.0) * 14.0 * decay))
    dy = int(round(math.cos(t * 58.0) * 10.0 * decay))
    if dx == 0 and dy == 0:
        return img
    canvas = Image.new("RGB", (W, H), (8, 12, 22))
    canvas.paste(img, (dx, dy))
    return canvas


def encode_shot(
    shot_idx: int,
    shot: dict,
    frames_dir: Path,
    mixed_wav: Path,
    out_mp4: Path,
    n_frames: int,
    render_fps: int,
    use_glow: bool,
) -> None:
    mood = str(shot.get("mood", "storm")).lower()
    sub_ov = make_subtitle_overlay(shot.get("text", ""))
    badge_ov = make_badge_overlay(shot.get("badge", ""))
    title_ov = make_title_card_overlay(shot.get("title_card", ""))
    do_shake = bool(shot.get("shake", False)) or str(shot.get("sfx", "")).lower() in ("boom", "thunder")
    do_flash = bool(shot.get("flash", False))
    do_rain = (mood == "storm")
    repeat_cnt = max(1, int(round(OUT_FPS / float(render_fps))))

    enc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(OUT_FPS),
            "-i", "-",
            "-i", str(mixed_wav),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", str(SR), "-ac", "2",
            "-shortest",
            str(out_mp4),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    last_frame = Image.new("RGB", (W, H), (16, 24, 42))
    try:
        for f_idx in range(n_frames):
            png = frames_dir / f"{f_idx + 1:04d}.png"
            if png.exists():
                im = Image.open(png).convert("RGB")
                if im.size != (W, H):
                    im = im.resize((W, H), Image.Resampling.LANCZOS)
                last_frame = im
            frame = last_frame.copy()

            if use_glow and mood in DARK_MOODS:
                frame = apply_soft_glow(frame, strength=0.48)

            frame = apply_mood_grade(frame, mood)
            frame = apply_shake(frame, f_idx, render_fps, do_shake)

            if do_flash and f_idx in (1, 2, 5):
                boost = 1.65 if f_idx == 1 else (1.35 if f_idx == 2 else 1.25)
                frame = ImageEnhance.Brightness(frame).enhance(boost)

            if do_rain:
                rain = make_rain_overlay(f_idx, shot_idx)
                frame.paste(rain, (0, 0), rain)

            if badge_ov is not None:
                frame.paste(badge_ov, (0, 0), badge_ov)

            if title_ov is not None:
                if f_idx < 2:
                    sc = 1.12 - f_idx * 0.06
                    tw, th = int(W * sc), int(H * sc)
                    pop = title_ov.resize((tw, th), Image.Resampling.BILINEAR)
                    crop = pop.crop(((tw - W) // 2, (th - H) // 2, (tw - W) // 2 + W, (th - H) // 2 + H))
                    frame.paste(crop, (0, 0), crop)
                else:
                    frame.paste(title_ov, (0, 0), title_ov)
            else:
                frame.paste(sub_ov, (0, 0), sub_ov)

            raw = frame.tobytes()
            for _ in range(repeat_cnt):
                enc.stdin.write(raw)
        enc.stdin.close()
    except BrokenPipeError:
        pass

    err = enc.stderr.read().decode("utf-8", errors="replace").strip()
    enc.stderr.close()
    if enc.wait() != 0:
        raise RuntimeError(f"FFmpeg encode failed on shot {shot_idx}: {err}")


def concat_shots(shot_mp4s: list[Path], out_mp4: Path) -> None:
    list_file = BUILD_DIR / "concat.txt"
    lines = [f"file '{p.name.replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in shot_mp4s]
    list_file.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
            "-i", "concat.txt", "-c", "copy", "-movflags", "+faststart", str(out_mp4),
        ],
        cwd=str(BUILD_DIR),
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Headless Blender 3D automated episode builder.")
    parser.add_argument("--mode", choices=["demo", "test", "file", "auto", "voice_test"], default="demo")
    parser.add_argument("--voice-test", action="store_true", help="Generate Kokoro voice audition reel (no Blender needed)")
    parser.add_argument("--voice-test-dir", type=str, default=str(OUT_DIR / "voice_tests"), help="Output folder for Kokoro audition files")
    parser.add_argument("--tts", choices=["edge", "kokoro", "gtts", "espeak"], default="kokoro")
    parser.add_argument("--narrator-voice", type=str, default="", help="Override Kokoro voice ID for NARRATOR (e.g. am_michael, am_adam)")
    parser.add_argument("--engine", choices=["workbench", "eevee"], default="workbench")
    parser.add_argument("--render-fps", choices=["12", "24"], default="12")
    parser.add_argument("--scale", choices=["100", "75"], default="100")
    parser.add_argument("--story", type=str, help="Path to story.json (for --mode file)")
    parser.add_argument("--topic", type=str, default="What If Every Shadow Obeyed You?")
    parser.add_argument("--target-min", type=float, default=10.0)
    parser.add_argument("--target-max", type=float, default=12.0)
    parser.add_argument("--test", action="store_true", help="Quick ~30s 3D showcase render")
    parser.add_argument("--music-dir", type=str, default=str(MUSIC_DIR), help="Folder with optional royalty-free dark/bright audio tracks")
    parser.add_argument("--no-music", action="store_true", help="Disable background music bed (keeps SFX and room ambience)")
    parser.add_argument("--out", type=str, default=str(OUT_DIR / "episode.mp4"))
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    narrator_override = args.narrator_voice.strip() or None

    if args.voice_test or args.mode == "voice_test":
        check_bins(need_blender=False)
        run_kokoro_voice_test(Path(args.voice_test_dir).resolve(), narrator_override=narrator_override)
        return

    t_start = time.time()
    check_bins(need_blender=True)
    if args.tts == "kokoro":
        check_kokoro_installed()
    if not BLENDER_SCRIPT.exists():
        sys.exit(f"ERROR: Missing {BLENDER_SCRIPT}. Upload blender_scene.py to the repo root.")

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    render_fps = int(args.render_fps)
    scale_pct = int(args.scale)

    if args.mode == "file":
        if not args.story:
            sys.exit("ERROR: Pass --story path/to/story.json with --mode file.")
        story = json.loads(Path(args.story).read_text(encoding="utf-8-sig"))
    elif args.mode == "auto":
        story = generate_long_story_with_gemini(args.topic, args.target_min, args.target_max)
    else:
        story = build_demo_story(args.test or args.mode == "test")

    shots = story["shots"]
    log(
        f"Story: {story.get('title', 'Untitled')} | {len(shots)} shots | "
        f"tts={args.tts} | music={'off' if args.no_music else 'on'} | "
        f"engine={args.engine} | render_fps={render_fps} | scale={scale_pct}%"
    )

    # 1. Synthesize voices + compute frame counts + mouth lip-sync envelopes
    log(f"Step 1/4: Synthesizing voices using {args.tts}...")
    voice_wavs, mixed_wavs, durs, manifest_shots = [], [], [], []
    bed_offset = 0.0
    bed_active = True

    for i, shot in enumerate(shots):
        v_wav = BUILD_DIR / f"voice_{i:03d}.wav"
        m_wav = BUILD_DIR / f"mix_{i:03d}.wav"
        pause = auto_pause_sec(shot)
        beat = str(shot.get("beat", "normal")).lower()
        dur = synthesize_line(
            shot.get("text", ""),
            shot.get("speaker", "NARRATOR"),
            beat,
            pause,
            v_wav,
            args.tts,
            voice_override=narrator_override,
        )
        n_frames = max(2, int(math.ceil(dur * render_fps)))
        mouth_flags, energy = compute_audio_envelope(v_wav, n_frames, render_fps)

        mood = str(shot.get("mood", "storm")).lower()
        if shot.get("music_cut") or mood in BRIGHT_MOODS:
            bed_active = False
        elif mood in DARK_MOODS and not shot.get("music_cut"):
            bed_active = True

        mix_shot_audio(
            v_wav,
            m_wav,
            shot,
            bed_offset,
            i,
            bed_active,
            music_dir=Path(args.music_dir),
            music_enabled=not args.no_music,
        )
        bed_offset += dur

        fdir = BUILD_DIR / "frames" / f"shot_{i:03d}"
        manifest_shots.append({
            "room": shot.get("room", "bedroom_window"),
            "mood": mood,
            "camera": shot.get("camera", "wide_push"),
            "speaker": shot.get("speaker", "NARRATOR"),
            "cast": shot.get("cast", []),
            "num_frames": n_frames,
            "mouth_flags": mouth_flags,
            "energy": energy,
            "frames_dir": str(fdir),
        })
        voice_wavs.append(v_wav)
        mixed_wavs.append(m_wav)
        durs.append(dur)
        log(f"  Audio {i + 1}/{len(shots)} ({shot.get('speaker', 'NARRATOR')}, {beat}): {dur:.2f}s ({n_frames}f)")
        if args.tts == "edge" and i < len(shots) - 1:
            time.sleep(random.uniform(0.18, 0.42))

    total_sec = sum(durs)
    log(f"Total audio length: {total_sec / 60:.2f} min ({total_sec:.1f}s)")

    # 2. Single persistent headless Blender 3D render pass for ALL shots!
    manifest_path = BUILD_DIR / "manifest.json"
    manifest = {
        "engine": args.engine,
        "width": W,
        "height": H,
        "scale": scale_pct,
        "render_fps": render_fps,
        "shots": manifest_shots,
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    log(f"Step 2/4: Running headless Blender ({args.engine})...")
    cmd = ["blender", "--background", "--python", str(BLENDER_SCRIPT), "--", str(manifest_path)]
    res = subprocess.run(cmd)
    if res.returncode != 0:
        sys.exit(f"ERROR: Blender exited with code {res.returncode}. Check the [BLENDER] logs above.")

    # 3. Composite clean subtitles, Title Cards, rain, flashes, glow, shake & encode MP4 shots
    log("Step 3/4: Compositing overlays & encoding H.264 shots...")
    shot_mp4s = []
    use_glow = (args.engine == "workbench")
    for i, (shot, m_wav, ms) in enumerate(zip(shots, mixed_wavs, manifest_shots)):
        fdir = Path(ms["frames_dir"])
        out_s = BUILD_DIR / f"shot_{i:03d}.mp4"
        encode_shot(i, shot, fdir, m_wav, out_s, ms["num_frames"], render_fps, use_glow)
        shot_mp4s.append(out_s)
        log(f"  Encoded shot {i + 1}/{len(shots)} -> {out_s.name}")
        if not args.keep_temp:
            shutil.rmtree(fdir, ignore_errors=True)

    # 4. Concat into final deliverable MP4
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    log("Step 4/4: Joining shots into final MP4...")
    concat_shots(shot_mp4s, out_path)
    size_mb = out_path.stat().st_size / (1024 * 1024)
    log(f"DONE -> {out_path} ({total_sec:.1f}s, {size_mb:.1f} MB) | elapsed {time.time() - t_start:.1f}s")

    if not args.keep_temp:
        for p in voice_wavs + mixed_wavs + shot_mp4s + [manifest_path, BUILD_DIR / "concat.txt"]:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
