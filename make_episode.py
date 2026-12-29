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
        exe = shutil.which(
