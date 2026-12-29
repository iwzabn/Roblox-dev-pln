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
from PIL import Image, ImageDraw, ImageFont

# ---------- CONFIG ----------
W, H = 1280, 720
FPS = 24
SR = 44100
GAP_SEC = 0.35          # short natural pause after every line
SPRITE_W, SPRITE_H = 320, 480
EDGE_TIMEOUT_SEC = 30.0 # prevent a single stalled TTS request from hanging the runner

BASE_DIR = Path(__file__).parent.resolve()
ROOMS_DIR = BASE_DIR / "rooms"
MASKS_DIR = BASE_DIR / "masks"
CHARS_DIR = BASE_DIR / "characters"
BUILD_DIR = BASE_DIR / "build"
OUT_DIR = BASE_DIR / "output"

# Coordinates = top-left corner of a 320x480 character sprite on 1280x720
SLOT_POS = {
    "left_seat": (175, 165),
    "right_seat": (785, 165),
    "left_stand": (150, 175),
    "center_stand": (480, 175),
    "right_stand": (810, 175),
}

# Speaker colors + default voices (edge-tts with fallbacks, and Kokoro)
CAST_STYLE = {
    "MIA": {
        "tag_color": (255, 118, 138),
        "shirt": (92, 130, 214),
        "hair": (68, 44, 34),
        "skin": (244, 206, 178),
        "edge_voice": "en-US-AriaNeural",
        "edge_voices": [
            "en-US-AriaNeural",
            "en-US-JennyNeural",
            "en-US-AvaNeural",
            "en-GB-SoniaNeural",
            "en-AU-NatashaNeural",
        ],
        "kokoro_voice": "af_heart",
    },
    "LEO": {
        "tag_color": (86, 198, 160),
        "shirt": (214, 118, 72),
        "hair": (38, 34, 42),
        "skin": (222, 178, 144),
        "edge_voice": "en-US-GuyNeural",
        "edge_voices": [
            "en-US-GuyNeural",
            "en-US-ChristopherNeural",
            "en-US-AndrewNeural",
            "en-GB-RyanNeural",
            "en-AU-WilliamNeural",
        ],
        "kokoro_voice": "am_fenrir",
    },
    "NARRATOR": {
        "tag_color": (250, 204, 92),
        "shirt": (120, 120, 130),
        "hair": (60, 60, 60),
        "skin": (235, 205, 180),
        "edge_voice": "en-US-AndrewNeural",
        "edge_voices": [
            "en-US-AndrewNeural",
            "en-US-ChristopherNeural",
            "en-US-EricNeural",
            "en-US-GuyNeural",
            "en-GB-RyanNeural",
        ],
        "kokoro_voice": "bm_george",
    },
}

ROOM_DEFAULTS = {
    "classroom_wide": {"plate": "classroom_wide.mp4", "mask": "classroom_desk_front.png"},
    "hallway": {"plate": "hallway.mp4", "mask": None},
}


# ---------- UTILITIES ----------
def log(msg: str):
    """Print immediately so GitHub Actions shows live progress."""
    print(msg, flush=True)


def check_ffmpeg():
    if not shutil.which("ffmpeg"):
        sys.exit("ERROR: ffmpeg not found on PATH. Install FFmpeg and restart your terminal.")


def load_font(size: int):
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


# ---------- STARTER PLACEHOLDER ASSETS ----------
def _save_zoom_loop(img: Image.Image, out_mp4: Path, seconds: float = 5.0):
    """Turn a slightly oversized room illustration into a gentle drifting MP4 loop."""
    total = int(seconds * FPS)
    big_w, big_h = img.size
    enc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
            "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            str(out_mp4),
        ],
        stdin=subprocess.PIPE,
    )
    for i in range(total):
        # Smooth back-and-forth gentle push-in so the loop never jumps
        phase = 0.5 - 0.5 * math.cos(2 * math.pi * i / total)
        crop_w = int(big_w - phase * 64)
        crop_h = int(crop_w * H / W)
        x0 = (big_w - crop_w) // 2 + int(math.sin(2 * math.pi * i / total) * 14)
        y0 = (big_h - crop_h) // 2
        x0 = max(0, min(big_w - crop_w, x0))
        y0 = max(0, min(big_h - crop_h, y0))
        frame = img.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((W, H), Image.Resampling.LANCZOS)
        enc.stdin.write(frame.tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError(f"Failed creating room loop {out_mp4}")


def _draw_classroom_assets():
    bw, bh = 1408, 792
    img = Image.new("RGB", (bw, bh), (235, 226, 206))
    d = ImageDraw.Draw(img)
    # Walls, floor, baseboard
    d.rectangle([0, 0, bw, 460], fill=(238, 229, 208))
    d.rectangle([0, 445, bw, 470], fill=(168, 134, 96))
    d.rectangle([0, 470, bw, bh], fill=(196, 162, 118))
    for fx in range(0, bw, 120):
        d.line([(fx, 470), (fx - 90, bh)], fill=(176, 142, 98), width=3)
    # Windows on left
    for wx in (60, 260):
        d.rectangle([wx, 90, wx + 150, 340], fill=(182, 222, 245), outline=(145, 118, 86), width=10)
        d.line([(wx + 75, 90), (wx + 75, 340)], fill=(145, 118, 86), width=6)
        d.line([(wx, 215), (wx + 150, 215)], fill=(145, 118, 86), width=6)
    # Whiteboard center
    d.rounded_rectangle([470, 95, 1020, 345], radius=12, fill=(248, 250, 246), outline=(120, 132, 142), width=10)
    f_board = load_font(34)
    d.text((545, 155), "Welcome, Room 7!", fill=(45, 62, 82), font=f_board)
    d.text((545, 210), "Be someone's good day.", fill=(74, 118, 108), font=load_font(26))
    # Bulletin poster right
    d.rectangle([1090, 120, 1320, 330], fill=(198, 148, 100), outline=(112, 80, 52), width=8)
    d.rectangle([1118, 148, 1202, 240], fill=(252, 236, 142))
    d.rectangle([1218, 170, 1295, 260], fill=(172, 226, 206))
    # Back row desks hint
    for dx in (240, 820):
        d.rectangle([dx, 395, dx + 260, 425], fill=(166, 120, 76), outline=(92, 64, 38), width=4)
    _save_zoom_loop(img, ROOMS_DIR / "classroom_wide.mp4")

    # Foreground occlusion mask (wooden desk fronts hiding seated characters' laps)
    mask = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    md = ImageDraw.Draw(mask)
    for dx in (120, 730):
        # Desk top edge + front panel
        md.rounded_rectangle([dx, 448, dx + 430, 480], radius=8, fill=(196, 142, 84, 255), outline=(78, 52, 30, 255), width=5)
        md.rectangle([dx + 16, 480, dx + 414, 595], fill=(168, 118, 66, 255), outline=(78, 52, 30, 255), width=5)
        # Cute notebook prop on desk
        md.polygon([(dx + 60, 452), (dx + 145, 452), (dx + 155, 474), (dx + 50, 474)], fill=(250, 248, 236, 255), outline=(80, 80, 80, 255))
    mask.save(MASKS_DIR / "classroom_desk_front.png")


def _draw_hallway_asset():
    bw, bh = 1408, 792
    img = Image.new("RGB", (bw, bh), (218, 226, 234))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, bw, 460], fill=(214, 222, 232))
    d.rectangle([0, 460, bw, bh], fill=(164, 170, 178))
    # Locker bank left & right
    for lx in list(range(60, 480, 100)) + list(range(920, 1320, 100)):
        d.rectangle([lx, 120, lx + 92, 460], fill=(82, 122, 168), outline=(42, 62, 88), width=5)
        for vy in (160, 178, 196):
            d.line([(lx + 18, vy), (lx + 74, vy)], fill=(42, 62, 88), width=4)
        d.ellipse([lx + 72, 285, lx + 82, 295], fill=(224, 224, 210))
    # Center double door
    d.rectangle([575, 110, 835, 460], fill=(182, 148, 106), outline=(72, 54, 34), width=8)
    d.line([(705, 110), (705, 460)], fill=(72, 54, 34), width=6)
    d.rectangle([600, 150, 680, 280], fill=(176, 216, 236), outline=(72, 54, 34), width=4)
    d.rectangle([730, 150, 810, 280], fill=(176, 216, 236), outline=(72, 54, 34), width=4)
    # Ceiling lights
    for cx in (220, 704, 1188):
        d.rounded_rectangle([cx - 90, 26, cx + 90, 56], radius=8, fill=(252, 250, 230), outline=(170, 176, 184), width=3)
    _save_zoom_loop(img, ROOMS_DIR / "hallway.mp4")


def _draw_character_sprite(char_id: str, pose: str, eyes: str, mouth: str) -> Image.Image:
    st = CAST_STYLE[char_id]
    img = Image.new("RGBA", (SPRITE_W, SPRITE_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    ol = (30, 28, 34, 255)
    cx = SPRITE_W // 2

    # Ground shadow (only visible for standing sprites in hallway)
    if pose == "stand":
        d.ellipse([cx - 88, 434, cx + 88, 466], fill=(20, 24, 30, 85))
        # Legs
        d.rounded_rectangle([cx - 52, 340, cx - 10, 446], radius=14, fill=(56, 62, 78, 255), outline=ol, width=6)
        d.rounded_rectangle([cx + 10, 340, cx + 52, 446], radius=14, fill=(56, 62, 78, 255), outline=ol, width=6)
    else:
        # Seated lower body tucked behind desk
        d.rounded_rectangle([cx - 66, 330, cx + 66, 405], radius=18, fill=(56, 62, 78, 255), outline=ol, width=6)

    # Torso / hoodie
    d.rounded_rectangle([cx - 78, 206, cx + 78, 362], radius=30, fill=st["shirt"] + (255,), outline=ol, width=7)
    # Arms
    d.rounded_rectangle([cx - 106, 224, cx - 64, 336], radius=20, fill=st["shirt"] + (255,), outline=ol, width=6)
    d.rounded_rectangle([cx + 64, 224, cx + 106, 336], radius=20, fill=st["shirt"] + (255,), outline=ol, width=6)
    # Hands
    d.ellipse([cx - 102, 322, cx - 68, 356], fill=st["skin"] + (255,), outline=ol, width=5)
    d.ellipse([cx + 68, 322, cx + 102, 356], fill=st["skin"] + (255,), outline=ol, width=5)

    # Back hair (slightly longer for Mia)
    if char_id == "MIA":
        d.rounded_rectangle([cx - 86, 54, cx + 86, 224], radius=42, fill=st["hair"] + (255,), outline=ol, width=7)

    # Head
    d.ellipse([cx - 78, 56, cx + 78, 218], fill=st["skin"] + (255,), outline=ol, width=7)

    # Front hair cap
    d.chord([cx - 82, 46, cx + 82, 178], start=180, end=360, fill=st["hair"] + (255,), outline=ol, width=7)

    # Eyes & brows
    ey = 136
    for ex in (cx - 30, cx + 30):
        if eyes == "blink":
            d.line([(ex - 13, ey + 2), (ex + 13, ey + 2)], fill=ol, width=6)
        elif eyes == "happy":
            d.arc([ex - 14, ey - 8, ex + 14, ey + 14], start=190, end=350, fill=ol, width=6)
        else:
            d.ellipse([ex - 9, ey - 10, ex + 9, ey + 10], fill=ol)
            d.ellipse([ex - 4, ey - 7, ex + 1, ey - 2], fill=(255, 255, 255, 255))

    if eyes == "worried":
        d.line([(cx - 44, ey - 18), (cx - 18, ey - 26)], fill=ol, width=5)
        d.line([(cx + 18, ey - 26), (cx + 44, ey - 18)], fill=ol, width=5)
    elif eyes == "open":
        d.line([(cx - 42, ey - 22), (cx - 18, ey - 22)], fill=ol, width=5)
        d.line([(cx + 18, ey - 22), (cx + 42, ey - 22)], fill=ol, width=5)

    # Mouth
    my = 178
    if mouth == "open":
        d.ellipse([cx - 14, my - 9, cx + 14, my + 12], fill=(168, 56, 66, 255), outline=ol, width=5)
    else:
        if eyes == "worried":
            d.arc([cx - 18, my, cx + 18, my + 20], start=195, end=345, fill=ol, width=5)
        elif eyes == "happy":
            d.arc([cx - 20, my - 12, cx + 20, my + 12], start=10, end=170, fill=ol, width=5)
        else:
            d.line([(cx - 16, my + 2), (cx + 16, my + 2)], fill=ol, width=5)
    return img


def ensure_starter_assets():
    for folder in (ROOMS_DIR, MASKS_DIR, CHARS_DIR, BUILD_DIR, OUT_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    if not (ROOMS_DIR / "classroom_wide.mp4").exists() or not (MASKS_DIR / "classroom_desk_front.png").exists():
        log("Creating placeholder classroom 2.5D room loop + desk mask...")
        _draw_classroom_assets()
    if not (ROOMS_DIR / "hallway.mp4").exists():
        log("Creating placeholder hallway 2.5D room loop...")
        _draw_hallway_asset()
    for char_id in ("MIA", "LEO"):
        cdir = CHARS_DIR / char_id.lower()
        cdir.mkdir(parents=True, exist_ok=True)
        for pose in ("stand", "sit"):
            for eyes in ("open", "blink", "worried", "happy"):
                for mouth in ("closed", "open"):
                    p = cdir / f"{pose}_{eyes}_{mouth}.png"
                    if not p.exists():
                        _draw_character_sprite(char_id, pose, eyes, mouth).save(p)


def load_sprite(char_id: str, pose: str, eyes: str, mouth: str) -> Image.Image:
    cdir = CHARS_DIR / char_id.lower()
    for candidate in (
        f"{pose}_{eyes}_{mouth}.png",
        f"{pose}_open_{mouth}.png",
        f"{pose}_open_closed.png",
        "stand_open_closed.png",
    ):
        p = cdir / candidate
        if p.exists():
            return Image.open(p).convert("RGBA")
    raise FileNotFoundError(f"No sprite found for {char_id} in {cdir}")


# ---------- STORY GENERATION ----------
def build_demo_story(quick_test: bool) -> dict:
    shots = [
        {"room": "classroom_wide", "speaker": "NARRATOR", "text": "Room Seven was always quiet before the first bell, except for the squeak of desk chair four.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "worried"}]},
        {"room": "classroom_wide", "speaker": "MIA", "text": "Okay, breathe. First day in a new school. Just sit near the window and don't trip on your own backpack.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "worried"}]},
        {"room": "hallway", "speaker": "LEO", "text": "Wait, I definitely grabbed the wrong locker schedule. Room Seven... left door, right door?", "cast": [{"id": "LEO", "slot": "center_stand", "pose": "stand", "eyes": "worried"}]},
        {"room": "classroom_wide", "speaker": "LEO", "text": "Hey! Is anyone sitting here, or is this seat officially reserved for someone invisible?", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "open"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "MIA", "text": "Unless my backpack counts as a transfer student, it's all yours.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "happy"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "NARRATOR", "text": "And that was how a very awkward Monday turned into the weirdest treasure hunt the school had ever seen.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "happy"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
    ]
    if quick_test:
        return {"title": "Save Me a Seat (Test)", "shots": shots}
    log("TIP: Demo mode creates a short sample. Use --mode file or --mode auto for full 10-12 minute episodes.")
    return {"title": "Save Me a Seat (Demo)", "shots": shots}


def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    """Generates a 4-act 10-12 minute episode (~1,500-1,850 spoken words) via Gemini API."""
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: str = Field(description="MIA or LEO")
        slot: str = Field(description="left_seat, right_seat, left_stand, center_stand, or right_stand")
        pose: str = Field(description="sit or stand")
        eyes: str = Field(description="open, worried, or happy")

    class Shot(BaseModel):
        room: str = Field(description="classroom_wide or hallway")
        speaker: str = Field(description="MIA, LEO, or NARRATOR")
        text: str = Field(description="Natural spoken line, 1-2 sentences (14-28 words).")
        cast: list[CastMember]

    class ActScript(BaseModel):
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY environment variable first (or use --mode file / demo).")

    client = genai.Client(api_key=api_key)
    model_id = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    target_words = int(((target_min + target_max) / 2) * 150)  # ~150 wpm => ~1,650 words for 11 min
    words_per_act = max(250, target_words // 4)

    acts = [
        ("Act 1: Hook & Setup", "Introduce the problem fast in the first 30 seconds and raise a clear mystery or goal."),
        ("Act 2: Rising Complications", "Mia and Leo try solving it, run into a funny setback, and uncover a surprising clue."),
        ("Act 3: Midpoint Twist", "Everything they assumed flips upside down and the stakes rise."),
        ("Act 4: Climax & Warm Ending", "Resolve the mystery cleanly with a satisfying payoff and a quick closing beat."),
    ]
    all_shots = []
    recap = ""
    for idx, (act_name, act_goal) in enumerate(acts, start=1):
        log(f"Writing {act_name} (~{words_per_act} words) with {model_id}...")
        prompt = (
            f"Write {act_name} of a fun, wholesome, original school-story YouTube episode titled around: '{topic}'.\n"
            f"Goal for this act: {act_goal}\n"
            f"Target spoken length for THIS ACT: roughly {words_per_act} words across 22-30 shots.\n"
            f"Previous act recap: {recap or 'None (this is the opening).'}\n"
            "Rules: Use only characters MIA and LEO (plus NARRATOR). Keep dialogue punchy and varied. "
            "Use 'classroom_wide' with seated slots (left_seat/right_seat, pose='sit') OR 'hallway' with "
            "standing slots (left_stand/center_stand/right_stand, pose='stand'). Never repeat the same room for more than 6 shots straight."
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
        act_dicts = [s.model_dump() for s in act.shots]
        all_shots.extend(act_dicts)
        recap = " ".join(s["text"] for s in act_dicts[-4:])

    story = {"title": topic, "shots": all_shots}
    out_json = BUILD_DIR / "story.json"
    out_json.write_text(json.dumps(story, indent=2), encoding="utf-8")
    log(f"Saved {len(all_shots)} shots to {out_json} (edit this file anytime before re-rendering).")
    return story


# ---------- TTS + AUDIO ANALYSIS ----------
_KOKORO_PIPELINE = None


def _write_silence_wav(wav_path: Path, seconds: float = 1.0) -> float:
    silence = np.zeros(max(1, int(round(SR * seconds))), dtype=np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(silence.tobytes())
    return len(silence) / float(SR)


def _normalize_audio_to_wav(raw_audio: Path, wav_path: Path) -> float:
    """Normalize any audio file to 44.1 kHz mono PCM WAV + trailing breath pause."""
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(raw_audio),
            "-af", f"apad=pad_dur={GAP_SEC}",
            "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le",
            str(wav_path),
        ],
        check=True,
    )
    raw_audio.unlink(missing_ok=True)
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


async def _edge_save_async(text: str, voice: str, out_path: Path):
    import edge_tts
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
    for bin_name in ("espeak-ng", "espeak"):
        exe = shutil.which(bin_name)
        if exe:
            try:
                subprocess.run([exe, "-s", "160", "-w", str(raw_wav), text], check=True)
                return raw_wav.exists() and raw_wav.stat().st_size > 200
            except Exception as exc:
                log(f"  [TTS] {bin_name} backup failed: {exc}")
    return False


def synthesize_line(text: str, speaker: str, wav_path: Path, tts_engine: str) -> float:
    """Create a 44.1 kHz mono PCM WAV with a short trailing pause and return exact duration (s)."""
    style = CAST_STYLE.get(speaker.upper(), CAST_STYLE["NARRATOR"])
    raw_mp3 = wav_path.with_suffix(".mp3")
    raw_wav = wav_path.with_suffix(".raw.wav")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()

    if not text:
        return _write_silence_wav(wav_path, 1.5)
    if not re.search(r"[A-Za-z0-9]", text):
        return _write_silence_wav(wav_path, 0.7)

    if tts_engine == "kokoro":
        global _KOKORO_PIPELINE
        import soundfile as sf
        from kokoro import KPipeline
        if _KOKORO_PIPELINE is None:
            _KOKORO_PIPELINE = KPipeline(lang_code="a")
        chunks = []
        for _, _, audio in _KOKORO_PIPELINE(text, voice=style["kokoro_voice"], speed=1.0):
            if audio is None:
                continue
            if hasattr(audio, "cpu"):
                audio = audio.cpu().numpy()
            chunks.append(audio)
        if not chunks:
            raise RuntimeError(f"Kokoro returned no audio for: {text}")
        sf.write(str(raw_wav), np.concatenate(chunks), 24000, format="WAV")
        return _normalize_audio_to_wav(raw_wav, wav_path)

    if tts_engine == "gtts":
        if _try_gtts(text, raw_mp3):
            return _normalize_audio_to_wav(raw_mp3, wav_path)
        raise RuntimeError("gTTS failed or is not installed (run: pip install gtts).")

    if tts_engine == "espeak":
        if _try_espeak(text, raw_wav):
            return _normalize_audio_to_wav(raw_wav, wav_path)
        raise RuntimeError("espeak-ng/espeak is not installed.")

    # Default: edge-tts with timeout, retries, backoff, and alternate voice rotation
    voices = style.get("edge_voices") or [style["edge_voice"]]
    plan = [voices[0], voices[0]] + voices[1:5]
    waits = [1.5, 3.0, 4.0, 6.0, 8.0, 0.0]

    last_err = None
    for idx, voice in enumerate(plan):
        raw_mp3.unlink(missing_ok=True)
        try:
            asyncio.run(_edge_save_async(text, voice, raw_mp3))
            if raw_mp3.exists() and raw_mp3.stat().st_size > 200:
                return _normalize_audio_to_wav(raw_mp3, wav_path)
            raise RuntimeError("Empty audio returned by edge-tts.")
        except Exception as exc:
            last_err = exc
            if idx < len(plan) - 1:
                delay = waits[idx] + random.uniform(0.2, 0.8)
                log(f"  [TTS] {voice} failed ({type(exc).__name__}). Retrying in {delay:.1f}s...")
                time.sleep(delay)

    # Automatic backups if Microsoft blocks all Edge voices on this runner IP
    if _try_gtts(text, raw_mp3):
        log("  [TTS] Edge blocked; using gTTS backup voice.")
        return _normalize_audio_to_wav(raw_mp3, wav_path)

    if _try_espeak(text, raw_wav):
        log("  [TTS] Edge blocked; using espeak backup voice.")
        return _normalize_audio_to_wav(raw_wav, wav_path)

    raise RuntimeError(
        f"All Edge TTS attempts failed ({last_err}). Microsoft appears to be blocking "
        "this GitHub runner IP. Re-run later or add `gtts` to `pip install` in "
        "`.github/workflows/render_episode.yml` for an automatic backup voice."
    )


def compute_mouth_flags(wav_path: Path, total_frames: int) -> list[bool]:
    with wave.open(str(wav_path), "rb") as wf:
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        sr = wf.getframerate()
    rms = np.zeros(total_frames, dtype=np.float32)
    for i in range(total_frames):
        s0 = int(i * sr / FPS)
        s1 = min(len(data), int((i + 1) * sr / FPS))
        if s1 > s0:
            rms[i] = float(np.sqrt(np.mean(data[s0:s1] ** 2)))
    nonzero = rms[rms > 0.005]
    thresh = float(max(0.015, np.percentile(nonzero, 45) * 0.65)) if len(nonzero) else 0.02
    raw = [bool(v > thresh) for v in rms]
    # Light smoothing so mouth doesn't flutter on single noisy frames
    smoothed = raw[:]
    for i in range(1, total_frames - 1):
        if raw[i - 1] and raw[i + 1]:
            smoothed[i] = True
    return smoothed


def make_caption_pill(speaker: str, text: str) -> Image.Image:
    pill = Image.new("RGBA", (W, 140), (0, 0, 0, 0))
    d = ImageDraw.Draw(pill)
    tag_color = CAST_STYLE.get(speaker.upper(), CAST_STYLE["NARRATOR"])["tag_color"]
    lines = textwrap.wrap(text, width=58)[:3]
    f_tag = load_font(22)
    f_txt = load_font(28)
    box_w = 1040
    box_h = 34 + len(lines) * 34 + 16
    x0 = (W - box_w) // 2
    y0 = 130 - box_h
    d.rounded_rectangle([x0, y0, x0 + box_w, 130], radius=20, fill=(18, 22, 30, 215), outline=(255, 255, 255, 45), width=2)
    d.text((x0 + 28, y0 + 10), speaker.upper(), fill=tag_color + (255,), font=f_tag)
    for idx, line in enumerate(lines):
        d.text((x0 + 28, y0 + 40 + idx * 34), line, fill=(248, 248, 252, 255), font=f_txt)
    return pill


# ---------- SHOT RENDERING & CONCAT ----------
def render_shot(idx: int, shot: dict, wav_path: Path, dur: float, out_mp4: Path):
    room_cfg = ROOM_DEFAULTS.get(shot.get("room", "classroom_wide"), ROOM_DEFAULTS["classroom_wide"])
    plate_path = ROOMS_DIR / room_cfg["plate"]
    mask_name = room_cfg["mask"]
    fg_mask = Image.open(MASKS_DIR / mask_name).convert("RGBA") if mask_name and (MASKS_DIR / mask_name).exists() else None

    total_frames = max(1, math.ceil(dur * FPS))
    speaker = shot.get("speaker", "NARRATOR").upper()
    mouth_flags = compute_mouth_flags(wav_path, total_frames)
    caption_pill = make_caption_pill(speaker, shot.get("text", ""))

    # Pre-load only sprites needed for this shot
    cast = shot.get("cast", [])
    sprite_cache = {}
    for c_idx, member in enumerate(cast):
        cid = member["id"].upper()
        pose = member.get("pose", "stand")
        eyes = member.get("eyes", "open")
        for e in (eyes, "blink"):
            for m in ("closed", "open"):
                sprite_cache[(c_idx, e, m)] = load_sprite(cid, pose, e, m)

    # Deterministic blink times per character
    blink_offsets = [1.4 + c_idx * 1.1 for c_idx in range(len(cast))]
    frame_bytes = W * H * 3

    dec = subprocess.Popen(
        [
            "ffmpeg", "-v", "error", "-stream_loop", "-1", "-i", str(plate_path),
            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS}",
            "-t", f"{total_frames / FPS:.3f}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        stdout=subprocess.PIPE,
    )
    enc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-s", f"{W}x{H}", "-pix_fmt", "rgb24", "-r", str(FPS),
            "-i", "-",
            "-i", str(wav_path),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", str(SR), "-ac", "2",
            "-shortest",
            str(out_mp4),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    last_bg = Image.new("RGB", (W, H), (30, 34, 42))
    try:
        for f_idx in range(total_frames):
            raw = dec.stdout.read(frame_bytes)
            if len(raw) == frame_bytes:
                bg = Image.frombytes("RGB", (W, H), raw)
                last_bg = bg
            frame = last_bg.copy()
            t = f_idx / FPS

            for c_idx, member in enumerate(cast):
                cid = member["id"].upper()
                sx, sy = SLOT_POS.get(member.get("slot", "center_stand"), (480, 175))
                # Breathing bob + quick hop when starting a line
                bob = int(round(math.sin(t * 2.2 + c_idx * 1.4) * 3))
                hop = int(round(math.sin(t / 0.18 * math.pi) * 14)) if (cid == speaker and t < 0.18) else 0
                # Blink for 3 frames every ~3.8s
                cycle = (t + blink_offsets[c_idx]) % 3.8
                eyes = "blink" if cycle < 0.125 else member.get("eyes", "open")
                mouth = "open" if (cid == speaker and mouth_flags[f_idx]) else "closed"
                spr = sprite_cache[(c_idx, eyes, mouth)]
                frame.paste(spr, (sx, sy + bob - hop), spr)

            if fg_mask is not None:
                frame.paste(fg_mask, (0, 0), fg_mask)
            frame.paste(caption_pill, (0, H - 148), caption_pill)
            enc.stdin.write(frame.tobytes())
        enc.stdin.close()
    except BrokenPipeError:
        pass

    dec.stdout.close()
    dec.wait()
    enc_err = enc.stderr.read().decode("utf-8", errors="replace").strip()
    enc.stderr.close()
    if enc.wait() != 0:
        raise RuntimeError(f"FFmpeg encode failed on shot {idx}: {enc_err}")


def concat_shots(shot_paths: list[Path], out_mp4: Path):
    list_file = BUILD_DIR / "concat.txt"
    lines = []
    for p in shot_paths:
        safe = p.name.replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    list_file.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", str(out_mp4)],
        cwd=str(BUILD_DIR),
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description="Automated 2.5D long-form video builder.")
    parser.add_argument("--mode", choices=["demo", "file", "auto"], default="demo")
    parser.add_argument("--tts", choices=["edge", "kokoro", "gtts", "espeak"], default="edge")
    parser.add_argument("--story", type=str, help="Path to story.json (for --mode file)")
    parser.add_argument("--topic", type=str, default="The Mystery Note Left in Room 7")
    parser.add_argument("--target-min", type=float, default=10.0)
    parser.add_argument("--target-max", type=float, default=12.0)
    parser.add_argument("--test", action="store_true", help="Quick ~30-second test run")
    parser.add_argument("--out", type=str, default=str(OUT_DIR / "episode.mp4"))
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    t_start = time.time()
    check_ffmpeg()
    ensure_starter_assets()

    if args.mode == "file":
        if not args.story:
            sys.exit("ERROR: Pass --story path/to/story.json with --mode file.")
        story = json.loads(Path(args.story).read_text(encoding="utf-8-sig"))
    elif args.mode == "auto":
        story = generate_long_story_with_gemini(args.topic, args.target_min, args.target_max)
    else:
        story = build_demo_story(args.test)

    shots = story["shots"]
    log(f"Synthesizing audio for {len(shots)} shots using {args.tts}...")
    wavs, durs = [], []
    for i, shot in enumerate(shots):
        wp = BUILD_DIR / f"shot_{i:03d}.wav"
        dur = synthesize_line(shot["text"], shot.get("speaker", "NARRATOR"), wp, args.tts)
        wavs.append(wp)
        durs.append(dur)
        log(f"  Audio {i + 1}/{len(shots)} ({shot.get('speaker', 'NARRATOR')}): {dur:.1f}s")
        # Short polite delay between Edge requests to reduce rate-limiting
        if args.tts == "edge" and i < len(shots) - 1:
            time.sleep(random.uniform(0.25, 0.55))

    total_sec = sum(durs)
    log(f"Total audio length: {total_sec / 60:.2f} minutes ({total_sec:.1f}s)")
    if not args.test and total_sec < args.target_min * 60:
        log(f"WARNING: Under {args.target_min} min! Add more shots (about ~150 words/min) to hit {args.target_min}-{args.target_max} min.")
    elif not args.test and total_sec > args.target_max * 60:
        log(f"WARNING: Over {args.target_max} min! Trim a few shots if you want to stay under {args.target_max} min.")

    shot_mp4s = []
    for i, (shot, wp, dur) in enumerate(zip(shots, wavs, durs)):
        s_t0 = time.time()
        mp4 = BUILD_DIR / f"shot_{i:03d}.mp4"
        log(f"Rendering shot {i + 1}/{len(shots)} ({dur:.1f}s)...")
        render_shot(i, shot, wp, dur, mp4)
        log(f"  Shot {i + 1}/{len(shots)} finished in {time.time() - s_t0:.1f}s")
        shot_mp4s.append(mp4)

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    log("Joining all shots into final MP4...")
    concat_shots(shot_mp4s, out_path)
    log(f"DONE -> {out_path} ({total_sec / 60:.2f} min) | elapsed {time.time() - t_start:.1f}s")

    if not args.keep_temp:
        for p in wavs + shot_mp4s + [BUILD_DIR / "concat.txt"]:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
