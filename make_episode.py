import tempfile
from typing import Literal, get_args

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

# Add "shock" to VOICE_PROFILES["NARRATOR"] so every BeatId is covered:
#   "kokoro_speed": {..., "shock": 1.12}
#   "prosody": {..., "shock": ("+10%", "+4Hz")}

_FONT_CACHE: dict[tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def check_bins(need_blender: bool = True, need_espeak: bool = False) -> None:
    if not shutil.which("ffmpeg"):
        sys.exit("ERROR: ffmpeg not found on PATH.")
    if need_blender and not shutil.which("blender"):
        sys.exit("ERROR: blender not found on PATH. Install Blender in your workflow/machine.")
    if need_espeak and not shutil.which("espeak-ng") and not shutil.which("espeak"):
        sys.exit("ERROR: espeak-ng not found on PATH (required by Kokoro / espeak).")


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
        sys.exit("ERROR: Set GEMINI_API_KEY first (or use --mode file / --test).")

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
