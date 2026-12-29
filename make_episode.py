_FONT_CACHE: dict[tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def load_font(size: int, heavy: bool = True):
    key = (int(size), bool(heavy))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]

    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    font = None
    if heavy:
        for p in candidates:
            if "impact" in p.lower() and os.path.exists(p):
                font = ImageFont.truetype(p, size)
                break
    if font is None:
        for path in candidates:
            if os.path.exists(path):
                font = ImageFont.truetype(path, size)
                break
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
            return max(0.05, min(1.2, float(raw_pause)))
        except (TypeError, ValueError):
            pass
    beat = str(shot.get("beat", "")).lower().strip()
    if beat == "list":
        return 0.11
    if beat == "fast":
        return 0.16
    if beat in ("twist", "title"):
        return 0.42
    if beat == "punchline":
        return 0.36
    if str(shot.get("title_card", "")).strip():
        return 0.45
    words = len(str(shot.get("text", "")).split())
    if words <= 4:
        return 0.15
    return 0.22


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


def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: Literal["KAI", "NOVA", "JAX", "DOC", "TITAN", "ENTITY"]
        slot: Literal[
            "center", "left", "right", "window_outside", "titan_far",
            "back_center", "pod", "left_seat", "right_seat",
        ]
        action: Literal[
            "idle", "talk", "shock", "wave", "point", "reach",
            "cheer", "walk", "sit", "loom", "float",
        ] = "idle"
        eyes: Literal["open", "worried", "happy", "shock", "angry", "smug"] = "open"
        variant: Literal["", "storm", "solar", "ocean", "crimson", "shadow"] = Field(
            default="",
            description="Only for ENTITY.",
        )
        rot_z: float | None = Field(default=None, description="Optional facing override in degrees.")

    class Shot(BaseModel):
        room: Literal[
            "bedroom_window", "city_street", "lab_interior", "classroom",
            "hallway", "rooftop", "alleyway", "subway_platform",
        ]
        mood: Literal["storm", "night_neon", "morning", "day", "sunset", "lab_alert", "gold_epic"]
        camera: Literal[
            "wide_push", "low_hero", "over_shoulder", "closeup_face",
            "dutch_twist", "orbit_left", "orbit_right", "whip_pan",
            "title_wide", "montage_snap", "street_reveal",
        ]
        speaker: Literal["NARRATOR", "KAI", "NOVA", "JAX", "DOC"]
        beat: Literal[
            "normal", "dramatic", "hype", "title", "list",
            "fast", "twist", "punchline", "shock",
        ] = "normal"
        sfx: Literal[
            "", "whoosh", "boom", "thunder", "stone", "chime",
            "riser", "alarm", "ding", "pop", "comic_boop",
        ] = ""
        badge: str = Field(default="", description="Optional tiny corner label e.g. '3:00 AM' or 'DAY 1'")
        title_card: str = Field(default="", description="Only on title reveal shot: 2-3 lines separated by '|', last line is punchline word")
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

    all_shots: list[dict] = []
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
                act = ActScript.model_validate_json(interaction.output_text)
                if not act.shots:
                    raise ValueError(f"{act_name} returned zero shots.")
                dicts = [s.model_dump(exclude_none=True) for s in act.shots]
                break
            except Exception as exc:
                last_err = exc
                log(f"WARN: {act_name} attempt {attempt}/3 failed: {exc}")
                if attempt < 3:
                    time.sleep(2 ** attempt)

        if not dicts:
            raise RuntimeError(f"Failed to generate {act_name} after 3 attempts: {last_err}")

        all_shots.extend(dicts)
        recap = " | ".join(f"[{s['room']}/{s['speaker']}] {s['text']}" for s in dicts[-6:])

    # Warn if consecutive room+camera repeats more than twice in a row
    run = 1
    for i in range(1, len(all_shots)):
        prev_pair = (all_shots[i - 1]["room"], all_shots[i - 1]["camera"])
        curr_pair = (all_shots[i]["room"], all_shots[i]["camera"])
        run = run + 1 if curr_pair == prev_pair else 1
        if run == 3:
            log(f"WARN: Shots {i-1}-{i+1} repeat room/camera {curr_pair}.")

    story = {"title": topic, "shots": all_shots}
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    out_json = BUILD_DIR / "story.json"
    out_json.write_text(json.dumps(story, indent=2), encoding="utf-8")
    log(f"Saved {len(all_shots)} shots to {out_json}.")
    return story
