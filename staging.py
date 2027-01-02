"""What the words say is what the viewer sees.

Every line is read for things ("the bell", "the well") and physical actions ("shoved",
"climbed"). stage_story() puts them on screen: it adds the prop, brings in the people
named, and gives each of them a move timed to the word. problems() is the gate: a story
that mentions something we cannot show does not get rendered.

Plain Python with no Blender import, so it can be tested without rendering.
"""
from __future__ import annotations

import math
import re

# ---------------------------------------------------------------- vocabulary
# BIG things stand in the scene; SMALL things are held or sit on a crate.
BIG = {
    "bell": r"bells?|belfry|bell ?tower|towers?|chimes?",
    "well": r"wells?",
    "gate": r"gates?",
    "door": r"doors?|doorway|doorstep",
    "barn": r"barns?",
    "lantern": r"lanterns?|lamps?|street ?lights?|lights(?= (?:all )?(?:went|go|goes|died|die|dying|turn|turned|flickered|blinked)\b)",
    "house": r"houses?|cottages?|huts?|cabins?",
    "tree": r"trees?|oak",
    "cart": r"carts?|wagons?",
    "barrel": r"barrels?",
    "chest": r"chests?|treasure",
    "statue": r"statues?",
    "grave": r"graves?|gravestones?|tombstones?|tombs?",
    "ladder": r"ladders?",
    "table": r"tables?",
    "bonfire": r"fires?|bonfires?|campfires?|flames?",
    "throne": r"thrones?",
    "cage": r"cages?",
    "signpost": r"signs?|signposts?|notice ?board",
    "scarecrow": r"scarecrows?",
    "cauldron": r"cauldrons?",
    "mirror": r"mirrors?|reflections?",
    "trapdoor": r"trap ?doors?|cellars?|tunnels?",
}
SMALL = {
    "scroll": r"scrolls?|parchments?|notes?|letters?|maps?|papers?|messages?",
    "torch": r"torch(?:es)?",
    "sword": r"swords?|blades?",
    "shield": r"shields?",
    "key": r"keys?",
    "crown": r"crowns?",
    "book": r"books?|diary|journal",
    "candle": r"candles?",
    "rope": r"ropes?",
    "bucket": r"buckets?",
    "bread": r"bread|loaf|loaves|pies?|cakes?",
    "apple": r"apples?",
    "potion": r"potions?|bottles?|poison",
    "coin": r"coins?",
    "stone": r"stones?|rocks?|pebbles?",
    "bone": r"bones?|skulls?",
    "hammer": r"hammers?",
    "axe": r"axes?",
    "shovel": r"shovels?|spades?",
    "amulet": r"amulets?|necklaces?|medallions?|(?:magic|gold|golden|silver|cursed) ring",
    "mask": r"masks?",
    "crystal": r"crystals?|gems?|jewels?|diamonds?",
    "egg": r"eggs?",
    "flower": r"flowers?|roses?",
    "bag": r"bags?|sacks?",
    "hat": r"hats?",
    "horn": r"horns?",
    "clock": r"clocks?|watches",
}
THINGS = {**BIG, **SMALL}
# Needs open sky or a street to stand in.
OUTDOOR = {"door", "house", "bell", "well", "gate", "tree", "cart", "barn", "grave", "statue", "scarecrow", "bonfire"}

DOES = {
    # needs a second person
    "shove": r"push(?:ed|es|ing)?|shov(?:e|ed|es|ing)|tackl(?:e|ed|es|ing)|knock(?:ed|s)? (?:\w+ )?(?:over|down)",
    "hit": r"punch(?:ed|es|ing)?|slap(?:ped|s|ping)?|hit(?:s|ting)?|smack(?:ed|s)?|attack(?:ed|s|ing)?|kick(?:ed|s|ing)?|struck|strikes?",
    "hug": r"hug(?:ged|s|ging)?|embrac(?:ed|es|ing)",
    "fight": r"fight(?:s|ing)?|fought|battl(?:ed|es|ing)|duel(?:ed|s)?",
    "chase": r"chas(?:e|ed|es|ing)|hunt(?:ed|s|ing)?|pursu(?:ed|es|ing)",
    "throw": r"toss(?:ed|es|ing)?|threw|throws?|throwing|hurl(?:ed|s)?|hand(?:ed|s)|gave|gives?|pass(?:ed|es)",
    # needs a thing
    "ring": r"rang|rings?|ringing|rung|toll(?:ed|s|ing)?|chimes?|chimed|chiming",
    "strike": r"strikes?|struck|hit(?:s|ting)?|rang|rings?|bang(?:ed|s)?",
    "close": r"slam(?:med|s|ming)?|shut(?:s|ting)?|clos(?:ed|es|ing)|lock(?:ed|s|ing)?",
    "open": r"open(?:ed|s|ing)?|burst|unlock(?:ed|s)?",
    "die": r"die(?:s|d)?|dying|(?:go|goes|went|burn(?:ed|s|t)?|bl[eo]w|snuff(?:ed|s)?|turn(?:ed|s)?|blink(?:ed|s)?|flicker(?:ed|s)?) (?:out|off|dark|black)",
    "break": r"broke|breaks?|smash(?:ed|es)?|shatter(?:ed|s)?|crack(?:ed|s)?|destroy(?:ed|s)?",
    "grab": r"grab(?:bed|s|bing)?|tak(?:es|e|ing)|took|pick(?:ed|s)? up|snatch(?:ed|es)?|stole|steals?|found|finds?|"
            r"h[eo]ld(?:s|ing)?|carr(?:y|ied|ies|ying)|lift(?:ed|s)?|rais(?:ed|es)|pull(?:ed|s)?|dr[ae]w(?:s)?|clutch(?:ed|es)?|wield(?:ed|s)?",
    "read": r"read(?:s|ing)?",
    "drop": r"dropp(?:ed|ing)|drops?",
    "drink": r"dr[aiu]nk(?:s|ing)?|eat(?:s|ing)?|ate|bit|bites?",
    # one person
    "run": r"r[ua]n(?:s|ning)?|sprint(?:ed|s|ing)?|rush(?:ed|es|ing)?|dash(?:ed|es)?|rac(?:ed|es|ing)|fle[ed](?:s)?|fleeing|escap(?:ed|es|ing)|bolt(?:ed|s)",
    "walk": r"walk(?:ed|s|ing)?|step(?:ped|s|ping)?|enter(?:ed|s)?|arriv(?:ed|es)|march(?:ed|es)?|sneak(?:s|ed|ing)?|snuck|cre[ep](?:p?s|pt|ping)?|wander(?:ed|s)?|follow(?:ed|s|ing)?|approach(?:ed|es)?",
    "climb": r"climb(?:ed|s|ing)?",
    "jump": r"jump(?:ed|s|ing)?|leap(?:ed|s|t)?",
    "fall": r"f[ae]ll(?:s|ing)?|tripp(?:ed|ing)|trips|collaps(?:ed|es)|stumbl(?:ed|es)|faint(?:ed|s)?",
    "vanish": r"vanish(?:ed|es|ing)?|disappear(?:ed|s|ing)?",
    "appear": r"appear(?:ed|s|ing)?|emerg(?:ed|es)",
    "hide": r"hid(?:es|e|ing|den)?",
    "peek": r"peek(?:ed|s|ing)?|peer(?:ed|s|ing)?",
    "laugh": r"laugh(?:ed|s|ing)?|giggl(?:ed|es|ing)|chuckl(?:ed|es)|cackl(?:ed|es)",
    "smile": r"smil(?:ed|es|ing)|grin(?:ned|s)?",
    "cry": r"cr(?:ied|ies|ying)|sobb?(?:ed|s|ing)?|wept|weep(?:s|ing)?",
    "scream": r"scream(?:ed|s|ing)?|yell(?:ed|s|ing)?|shout(?:ed|s|ing)?|gasp(?:ed|s)?",
    "point": r"point(?:ed|s|ing)?|spot(?:ted|s)?|notic(?:ed|es)",
    "freeze": r"froze|frozen|freez(?:es|e|ing)",
    "kneel": r"kne(?:lt|els?|eling)|bow(?:ed|s|ing)",
    "dance": r"danc(?:ed|es|ing)",
    "wave": r"wav(?:ed|es|ing)",
    "dig": r"dug|dig(?:s|ging)?",
    "knock": r"knock(?:ed|s|ing)?",
    "sleep": r"sle(?:pt|eps?|eping)|fell asleep|falls asleep",
    "sit": r"s[ai]t(?:s|ting)?",
    "summon": r"summon(?:ed|s|ing)?|cast(?:s|ing)?",
}
NEED_TWO = {"hit", "hug", "fight"}
NEED_THING = {"grab", "read", "drop", "throw", "break", "drink"}
FACE_ONLY = {"laugh", "smile", "cry", "scream", "wave", "dance", "kneel", "sit", "sleep", "jump", "fall", "summon",
             "freeze", "point"}

# Real, visible things we have no model for. A line using one is sent back to be rewritten.
NO_MODEL = (r"dragons?|horses?|wol(?:f|ves)|dogs?|cats?|birds?|ravens?|crows?|owls?|rats?|spiders?|snakes?|bats?|cows?|pigs?|"
            r"sheep|goats?|bears?|ships?|boats?|cars?|trucks?|bridges?|rivers?|lakes?|oceans?|mountains?|castles?|caves?|"
            r"windmills?|phones?|computers?|helicopters?|planes?|trains?|robots?|arrows?|wings?|tentacles?")
NO_MOVE = (r"sw[aiu]m(?:s|ming)?|fl(?:ew|ies|ying)|rid(?:es|ing)|rode|cook(?:ed|s|ing)|juggl(?:ed|es|ing)|"
           r"explod(?:ed|es)|melt(?:ed|s|ing)?|drown(?:ed|s|ing)?|wrestl(?:ed|es|ing)|"
           r"sewed|sewing|chopp(?:ed|ing)|tied")

NAMES = {
    "zane": "ZANE", "hero": "ZANE", "jake": "JAKE", "brother": "JAKE", "friend": "JAKE", "maya": "MAYA", "girl": "MAYA",
    "sister": "MAYA", "vex": "VEX", "bully": "VEX", "rival": "VEX", "doc": "DOC", "doctor": "DOC", "healer": "DOC",
    "titan": "TITAN", "giant": "TITAN", "guardian": "TITAN", "shadow": "ENTITY", "shadows": "ENTITY", "entity": "ENTITY",
    "ghost": "ENTITY", "spirit": "ENTITY", "monster": "ENTITY", "creature": "ENTITY", "beast": "ENTITY", "stranger": "ENTITY",
}
MALE = {"ZANE", "JAKE", "VEX", "DOC", "TITAN"}
SCALE = {"TITAN": 3.05, "ENTITY": 1.32}
ROLES = {"ZANE": "MAIN", "JAKE": "BESTFRIEND", "MAYA": "CRUSH", "VEX": "RIVAL", "DOC": "MENTOR"}
EYES = ("red", "green", "blue", "yellow", "white", "golden", "orange", "purple")
MAX_THINGS = 3
MAX_PEOPLE = 4


def _find(pattern: str, text: str):
    return re.finditer(rf"\b(?:{pattern})\b", text)


def things_in(text: str, every: bool = False) -> list[tuple[int, str]]:
    """(position, thing) for every thing named, in order; each once unless every mention is wanted."""
    low, found, mentions = text.lower(), {}, []
    for name, pat in THINGS.items():
        for m in _find(pat, low):
            before = low[:m.start()].split()[-1:] or [""]
            after = low[m.end():].split()[:1] or [""]
            if name == "well" and (before[0] not in ("the", "a", "old", "village", "that", "this", "dark", "deep", "stone", "into", "town's")
                                   or after[0].strip(",.!?") in ("known", "done", "enough", "as")):
                continue  # "as well", "very well"
            if name == "house" and re.search(r"\b(?:in|inside|into|from|at|left|leaves|entered|enters|of)\s+(?:\w+\s+){0,2}$", low[:m.start()]):
                continue  # somebody indoors, not a house seen from the street
            if name == "tree" and m.group() == "oak" and after[0].startswith(("door", "table", "chest", "barrel")):
                continue
            if name == "stone" and after[0].strip(",.!?") in THINGS_WORDS:
                continue  # "stone well" is one thing
            if name == "book" and before[0] == "to" or name == "sword" and before[0] == "grass":
                continue
            mentions.append((m.start(), name))
            found[name] = min(found.get(name, m.start()), m.start())
    if every:
        return sorted(mentions)
    return sorted((at, name) for name, at in found.items())


THINGS_WORDS = {"well", "gate", "door", "tower", "statue", "table", "bridge", "throne"}


def _first_person(low: str) -> bool:
    return bool(re.search(r"\b(?:i|me|my)\b", low))


def players_of(story: dict) -> dict:
    """Who plays whom: the script says ZANE, the cast book may have given that part to another character."""
    roles = (story.get("cast_roles") or {}).get("roles") or {}
    return {part: str(roles.get(role) or part).upper() for part, role in ROLES.items()}


def people_in(text: str, cast: list[str], speaker: str = "", players: dict | None = None) -> list[tuple[int, str, bool]]:
    """(position, character id, named outright) for names, roles and pronouns."""
    low, hits = text.lower(), []
    play = lambda part: (players or {}).get(part, part)
    men = {play(c) for c in MALE}
    names = {**{w: play(c) for w, c in NAMES.items()}, **{c.lower().replace("_", " "): c for c in cast if c not in NAMES.values()}}
    for word, cid in names.items():
        hits += [(m.start(), cid, True) for m in _find(re.escape(word), low)]
    narrator = speaker if speaker and speaker != "NARRATOR" else play("ZANE")
    for m in _find(r"he|him|she|it|i|me|you", low):
        word, earlier = m.group(), [c for at, c, _ in sorted(hits) if at < m.start()]
        if word in ("i", "me"):
            who = narrator
        elif word == "you":
            who = next((c for c in cast if c != speaker), play("ZANE"))
        elif word in ("he", "him"):
            near = [c for c in (earlier if word == "he" else earlier[::-1]) + cast if c in men]
            if _first_person(low):
                near = [c for c in near if c != narrator] or [play("VEX")]
            who = (near or [play("ZANE")])[0]
        elif word == "she":
            who = play("MAYA")
        else:
            who = next((c for c in earlier[::-1] if c in ("TITAN", "ENTITY")), None)
        if who:
            hits.append((m.start(), who, False))
    return sorted(set(hits))


_NOT = r"(?:\bnot|n't|\bnever|\bnobody|\bno one|\bcannot|\bcan|\bmust|\bwill|\bif|\bwithout|\brefused to|\balmost)(?:\s+\w+){0,2}\s*$"
_NOUN = r"\b(?:the|a|an|his|her|their|my|your|its|this|that|every)\s+$"


def moves_in(text: str, people: list, cast: list[str], players: dict | None = None) -> list[dict]:
    """Every physical action in the line: who does what, to whom, with what, and when."""
    low, out, used = text.lower(), [], []
    play = lambda part: (players or {}).get(part, part)
    things = things_in(text, every=True)
    said = [name for _, name in things]
    small = [n for n in said if n in SMALL]
    total = max(1, len(low))
    for do, pat in DOES.items():
        for m in _find(pat, low):
            a, b = m.span()
            head = low[:a]
            if re.search(_NOT, head) or (re.search(_NOUN, head) and do not in ("ring",)):
                continue
            before = [c for at, c, _ in people if at < a]
            after = [c for at, c, _ in people if at > b]
            passive = bool(re.search(r"\b(?:was|were|is|are|got|gets|being|been)\s+(?:\w+ly\s+)?$", head))
            who, to = (before or [None])[-1], next((c for c in after if c != (before or [None])[-1]), None)
            if passive and do in ("shove", "hit", "chase"):
                by = re.search(r"\bby\b", low[b:])
                to = who
                who = next((c for c in after if c != to), None) if by else None
                who = who or next((c for c in cast if c != to), play("VEX") if to != play("VEX") else play("ZANE"))
            if do == "freeze" and to and not passive:
                who = to  # "froze Titan": Titan is the one who stops
            nxt = next((n for at, n in things if at > b), None)
            prev = next((n for at, n in reversed(things) if at < a), None)
            thing = nxt or prev
            if do == "ring":
                if "bell" not in said or "bell" not in (nxt, prev):
                    continue
                thing = "bell"
                if before and nxt == "bell" and prev != "bell":
                    continue  # a person rings it: "strike"
                who = None
            elif do == "strike":
                if nxt != "bell" or not before or to and low.find("bell", b) > min(at for at, c, _ in people if at > b):
                    continue
            elif do in ("close", "open"):
                near = [n for n in (nxt, prev) if n in ("door", "gate", "barn", "chest", "trapdoor", "book", "cage")]
                if not near:
                    continue
                thing = near[0]
                who = who if nxt == thing else None
            elif do == "die":
                thing = next((n for n in (prev, nxt) if n in ("lantern", "torch", "candle", "bonfire")), None)
                if not thing:
                    continue
                who = None
            elif do == "climb":
                thing = next((n for n in said if n in ("bell", "ladder", "tree")), "ladder")
            elif do == "dig":
                thing = "shovel"
            elif do == "sleep" or do in FACE_ONLY and do != "point":
                thing = None
            elif do in NEED_THING:
                thing = next((n for n in (nxt, prev) if n in small), None)
                if do == "break":
                    thing = nxt
                if not thing or (do == "grab" and nxt != thing and not passive):
                    continue
            elif do == "knock" or do == "peek":
                thing = "door"
            elif do == "hide":
                thing = next((n for n in said if n in ("barrel", "tree", "cart", "well")), "barrel")
            elif do in ("run", "walk") and not before:
                continue
            if do in NEED_TWO and to is None:
                if do == "hit" and re.search(r"\bopen\b", low[b:b + 9]) and nxt:
                    do_now, thing = "kick", nxt
                elif do == "fight":
                    to, do_now = next((c for c in cast if c != who), None), do
                    if not to:
                        continue
                else:
                    continue
            else:
                do_now = do
            if do == "hit" and nxt and to and "bell" == nxt and low.find("bell", b) < min([at for at, c, _ in people if at > b] + [999]):
                continue
            if do not in ("ring", "die", "close", "open", "break") and not who:
                who = (cast or [play("ZANE")])[0]
            if do == "shove" and not to:
                to = next((c for c in cast if c != who), play("ZANE") if who != play("ZANE") else play("JAKE"))
            if do == "chase" and not to:  # "hunt anyone outside": show it happening to someone
                to = next((c for c in [play("ZANE"), play("JAKE")] if c != who), None)
            if do in NEED_TWO | {"shove"} and who == to:
                continue
            if any(s < b and a < e for s, e in used):
                continue
            used.append((a, b))
            move = {"do": do_now, "at": round(a / total, 3)}
            for k, v in (("who", who), ("to", to if do in NEED_TWO | {"shove", "chase", "throw", "hug", "point", "smile"} else None),
                         ("thing", thing if do_now not in ("run", "walk", "shove", "hug", "fight", "chase", "hit") else None)):
                if v:
                    move[k] = v
            out.append(move)
    kicked = {mv.get("thing") for mv in out if mv["do"] == "kick"}
    out = [mv for mv in out if not (mv["do"] == "open" and mv.get("thing") in kicked)]
    return sorted(out, key=lambda mv: mv["at"])


def _unshowable(text: str) -> list[str]:
    return sorted({m.group() for pat in (NO_MODEL, NO_MOVE) for m in _find(pat, text.lower())})


def problems(shots: list[dict], blank_ok: bool = False) -> list[str]:
    """The gate. One line for everything said but not shown; an empty list means go."""
    out = []
    for i, shot in enumerate(shots, start=1):
        text = str(shot.get("text", ""))
        where = f"shot {i} \"{text}\""
        cast = [m["id"] for m in shot.get("cast", [])]
        who_plays = shot.get("players") or {}
        things, plan = things_in(text), shot.get("stage") or {}
        shown = set(plan.get("things", [])) | ({"scroll", "clock"} if shot.get("insert") else set())
        for name in [n for _, n in things if n not in shown]:
            out.append(f"{where}: '{name}' is mentioned but not on screen")
        for mv in moves_in(text, people_in(text, cast, shot.get("speaker", ""), who_plays), cast, who_plays):
            if not any(p["do"] == mv["do"] for p in plan.get("moves", [])):
                out.append(f"{where}: nobody is seen doing '{mv['do']}'")
        for _, cid, named in people_in(text, cast, shot.get("speaker", ""), who_plays):
            if named and cid not in cast:
                out.append(f"{where}: {cid} is named but not on screen")
        for mv in plan.get("moves", []):
            for k in ("who", "to"):
                if mv.get(k) and mv[k] not in cast:
                    out.append(f"{where}: {mv[k]} is needed for '{mv['do']}' but not on screen")
        if has_paper(shot) and not shot.get("words") and not blank_ok and not any(has_paper(s) and s.get("words") for s in shots[:i]):
            out.append(f"{where}: the paper is blank, so set insert=note and put what it says in insert_text")
        declared = [str(w).lower().strip() for w in shot.get("physical_things") or []]
        known = {**{w: 1 for w in NAMES}, "street": 1, "village": 1, "town": 1, "house": 1, "cottage": 1, "houses": 1}
        extra = [w for w in declared if w and not any(re.search(rf"\b(?:{p})\b", w) for p in THINGS.values())
                 and not any(part in known for part in w.replace("'s", "").split()) and w.upper() not in cast]
        for word in sorted(set(_unshowable(text)) | set(extra)):
            out.append(f"{where}: no way to show '{word}' yet")
    return out


def stage_shot(shot: dict, outdoor_room: str, players: dict | None = None) -> None:
    """Put everything the line mentions into the shot."""
    shot.pop("stage", None), shot.pop("sfx_at", None)
    text, cast = shot["text"], shot["cast"]
    ids = [m["id"] for m in cast]
    speaker = str(shot.get("speaker") or "NARRATOR")
    shot["players"] = players or {}
    people, things = people_in(text, ids, speaker, players), things_in(text)
    moves = moves_in(text, people, ids, players)
    for extra in shot.get("moves") or []:  # written out in the story file
        if isinstance(extra, dict) and extra.get("do") in DOES and not any(m["do"] == extra["do"] for m in moves):
            extra = {k: (players or {}).get(v, v) if k in ("who", "to") else v for k, v in extra.items()}
            moves.append({k: v for k, v in {"at": 0.4, **extra}.items() if v or k == "at"})
    show = [n for _, n in things]
    show += [n for n in shot.get("show") or [] if n in THINGS and n not in show]
    show += [mv["thing"] for mv in moves if mv.get("thing") and mv["thing"] not in show]
    if "door" in show or "barn" in show:  # the door already comes with its house
        show = [n for n in show if n != "house"]
    show = list(dict.fromkeys(show))[:MAX_THINGS]
    eyes = re.search(rf"\b({'|'.join(EYES)})\b(?: \w+)? eyes\b|\beyes (?:\w+ )?({'|'.join(EYES)})\b", text.lower())
    if eyes:
        owner = next((c for at, c, _ in reversed(people) if at < eyes.start()), None)
        shot["eye_glow"] = {"who": owner, "colour": eyes.group(1) or eyes.group(2)} if owner else None

    named = list(dict.fromkeys([c for _, c, sure in people if sure] + [mv[k] for mv in moves for k in ("who", "to") if mv.get(k)]))
    physical = show or [mv for mv in moves if mv["do"] != "smile"] or [c for c in named if c in ("TITAN", "ENTITY")]
    if physical:  # only the people this moment is about, so the action is easy to read
        keep = named + ([speaker] if speaker in ids and speaker not in named else [])
        keep = keep or [m for m in ids if m not in ("TITAN", "ENTITY")][:3] or ids[:3]
        if all(c in ("TITAN", "ENTITY") for c in keep):  # someone for it to be scary to
            keep += [m for m in ids if m not in keep][:1]
        cast[:] = [m for m in cast if m["id"] in keep and not (m.get("to_slot") and m["id"] not in named)]
    for cid in named:
        if all(m["id"] != cid for m in cast) and len(cast) < MAX_PEOPLE:
            free = next((s for s in ("center", "left", "right", "back_center") if all(m["slot"] != s for m in cast)), "center")
            slot = "titan_far" if cid == "TITAN" and cast else free
            cast.append({"id": cid, "slot": slot, "action": "idle", "eyes": "open", **({"variant": "shadow"} if cid == "ENTITY" else {})})
    if not physical and not moves:
        return
    giant = any(m["id"] == "TITAN" for m in cast)  # twice as tall as a cottage ceiling
    if giant or set(show) & OUTDOOR or any(m["do"] in ("run", "chase", "climb") for m in moves):
        if shot["room"] not in ("medieval_town", "city_street", "park", "alleyway", "rooftop"):
            shot["room"] = outdoor_room
    for mv in moves:
        for m in cast:
            face = {"laugh": "happy", "smile": "happy", "scream": "shock", "cry": "worried", "fight": "angry",
                    "shove": "angry", "hit": "angry", "run": "worried"}.get(mv["do"])
            if m["id"] == mv.get("who") and face:
                m["eyes"] = face
            if m["id"] == mv.get("to") and mv["do"] in ("shove", "hit", "chase"):
                m["eyes"] = "shock"
    if shot.get("insert"):
        # A full-screen note or clock would cover the action: keep its words as a badge.
        covers = [n for n in show if n not in ("scroll", "clock")] or [mv for mv in moves if mv["do"] not in ("read", "point")]
        if covers:
            if shot["insert"] == "note":
                shot["words"] = str(shot.get("insert_text", "")).strip()
            else:
                shot["badge"] = shot.get("badge") or str(shot.get("insert_text", ""))[:24].strip()
            shot["insert"] = shot["insert_text"] = ""
        else:
            shot["stage"] = {"things": show, "moves": moves}
            return
    shot["stage"] = {"things": show, "moves": moves}
    if not physical:  # just a face: the normal close-up shows it best
        return
    for m in cast:
        m.pop("to_slot", None)
    shot["camera"] = "stage"
    sound = {"ring": "bell", "strike": "bell", "shove": "boom", "hit": "boom", "close": "boom", "kick": "boom", "throw": "whoosh",
             "vanish": "whoosh", "break": "stone", "fall": "stone"}
    loud = next((mv for mv in moves if mv["do"] in sound), None)
    if loud:
        shot["sfx"], shot["sfx_at"] = sound[loud["do"]], loud["at"]


def stage_story(shots: list[dict], outdoor_room: str = "medieval_town", players: dict | None = None) -> None:
    for shot in shots:
        stage_shot(shot, outdoor_room, players)
    give_words(shots)


_MAP = r"\bmaps?\b"
_QUOTE = re.compile(r"[\"\u201c]([^\"\u201d]{3,80})[\"\u201d]")
_READS = re.compile(r"^(?:rule \w+|(?:it|the (?:note|letter|scroll|parchment|message|paper|sign)) (?:said|says|read|reads))\s*[:,]?\s+(.{3,80})$", re.I)


def has_paper(shot: dict) -> bool:
    """A paper or sign is in view, so the viewer will want to read it."""
    return bool({"scroll", "signpost"} & set((shot.get("stage") or {}).get("things", []))) and not re.search(_MAP, shot.get("text", "").lower())


def give_words(shots: list[dict]) -> None:
    """Decide what each paper says: its own insert_text, a quote in the line, or what the next lines read out."""
    told = ""
    for i, shot in enumerate(shots):
        own = str(shot.get("words") or "").strip()
        if not own and shot.get("insert") == "note":
            own = str(shot.get("insert_text") or "").strip()
        if has_paper(shot) and not own:
            quote = _QUOTE.search(shot["text"])
            own = quote.group(1) if quote else ""
            for later in shots[i + 1:i + 3]:
                said = _READS.match(later["text"].strip())
                own = own or str(later.get("words") or "").strip() or (later.get("insert") == "note" and str(later.get("insert_text") or "").strip()) or (said.group(1) if said else "")
        own = own.strip(" .\"'")[:80]
        if own and own.lower() == told and not has_paper(shot) and not shot.get("insert"):
            own = ""  # the viewer has just read it
        shot["words"] = own
        told = own.lower() or told


def words_time(shot: dict, dur: float) -> tuple[float, float]:
    """Second at which the paper comes up close, and the second by which everyone has read it."""
    moves = (shot.get("stage") or {}).get("moves", [])
    paper = [mv for mv in moves if mv.get("thing") in ("scroll", "signpost")]
    at = next((at for at, n in things_in(shot["text"]) if n in ("scroll", "signpost")), 0) / max(1, len(shot["text"]))
    up = max([clock({"at": at}, dur) + 0.25] + [clock(mv, dur) + 0.75 for mv in (paper if has_paper(shot) else moves)])
    return up, up + 0.8 + 0.34 * len(shot["words"].split())


DARK = (r"(?:lights|lanterns?|lamps?)\b.{0,24}\b(?:di(?:e|es|ed)|(?:went|go|goes|turned|turn|blew|flickered|blinked|burned) (?:out|off|dark|black))|"
        r"(?:everything|town|village|street|world|sky) (?:\w+ )?(?:went|goes|turned|fell) (?:dark|black)|darkness (?:fell|falls)|blackout|pitch[- ]black")


def lights_out(shot: dict) -> float | None:
    """How far into the line the village lights die, or None when they stay on."""
    die = next((mv for mv in (shot.get("stage") or {}).get("moves", []) if mv["do"] == "die" and mv.get("thing") == "lantern"), None)
    if die:
        return die["at"]
    low = shot.get("text", "").lower()
    said = next(iter(_find(DARK, low)), None)
    return None if said is None or re.search(_NOT, low[:said.start()]) or re.search(r"\b(?:not|never|no)\b|n't", said.group()) else round(said.start() / max(1, len(low)), 3)


PROMPT = (
    "SHOW WHAT YOU SAY. Everything a line mentions is built and acted out on screen, so only mention things and actions "
    "from these lists. Things: " + ", ".join(THINGS) + ". Actions: " + ", ".join(k for k in DOES if k != "strike") + ". "
    "No animals, vehicles, castles, rivers or bridges. At most two things and two actions per line. "
    "Say who does it and to whom by name ('Vex shoved Zane'). Put the actors in cast. In physical_things list every physical "
    "object the line names, one or two words each. "
    "When a line shows a note, letter, scroll, parchment or sign, set insert=note and put its exact words in insert_text, at most "
    "8 words: the viewer reads them on screen. Start the story by day; when the lanterns die it turns to night until a line says morning or sunlight. "
)


# ---------------------------------------------------------------- choreography
def ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


def layout(shot: dict) -> dict:
    """Where people and things stand, relative to the middle of the scene (x right, y away from camera)."""
    plan, ids = shot["stage"], [m["id"] for m in shot["cast"]]
    moves, things = plan["moves"], plan["things"]
    lead = [mv[k] for mv in moves for k in ("who", "to") if mv.get(k)]
    ids = sorted(ids, key=lambda c: lead.index(c) if c in lead else 99)
    small_folk = [c for c in ids if SCALE.get(c, 1.0) < 2.0]
    giants = [c for c in ids if c not in small_folk]
    gap = {1: 0.0, 2: 1.7, 3: 1.45}.get(len(small_folk), 1.3)
    people = {c: ((i - (len(small_folk) - 1) / 2) * gap, 0.0, 0.0) for i, c in enumerate(small_folk)}
    for i, c in enumerate(giants):
        people[c] = (0.9 if small_folk else 0.0, 6.5 if small_folk else 2.0, 0.0)
    travels = any(mv["do"] in ("run", "chase", "walk") for mv in moves)
    if giants and "bell" in things:
        people[giants[0]] = (2.4, 6.5, 0.0)
    if giants and "house" in things:  # in the gap beside it, not behind it
        people[giants[0]] = (-1.5, 6.5, 0.0)
    edge = max([abs(p[0]) for c, p in people.items() if c in small_folk] + [0.0])
    places, side = {}, 1
    for name in things:
        if name == "bell":
            places[name] = (-2.6, 3.6, 0.0) if travels or giants else (0.0, 2.6, 0.0)
        elif name == "house":  # beside the street, with its door and windows facing us
            places[name] = (side * (3.3 if travels or giants else 2.2), 4.2 if travels or giants else 2.6, 0.0)
            side = -side
        elif name in ("gate", "barn", "tree"):
            aside = {"tree": 1.6 * side, "barn": 0.0 if any(mv.get("thing") == "barn" or mv["do"] in ("kick", "open", "close") for mv in moves) else 2.6}.get(name, 0.0)  # not hidden behind whoever stands there
            places[name] = (aside, 3.0, 0.0)
        else:
            reach = {"door": 1.5, "well": 1.75, "cart": 1.9, "table": 1.6, "ladder": 1.3}.get(name, 1.25)
            places[name] = (side * (edge + reach), 1.3 if name == "door" else 0.5 if name in BIG else 0.0, 0.0)
            side = -side
    wall = next((n for n in things if n in BIG), None)
    if wall and re.search(r"\b(?:nailed|pinned|stuck|tied|attached|hung|hanging|carved|written)\b", shot.get("text", "")):
        for name in things:  # "a parchment nailed to the well"
            if name in SMALL:
                x, y, _ = places[wall]
                places[name] = (x, y - {"well": 1.05, "tree": 0.5, "door": 0.3}.get(wall, 0.8), {"well": -0.75}.get(wall, 0.3))
    return {"people": people, "things": places}


def clock(mv: dict, dur: float) -> float:
    """Second at which the action lands: on its word, but early enough to be seen."""
    return max(0.25, min(mv.get("at", 0.3) * dur * 0.92, dur - 1.1))


def actor(shot: dict, spots: dict, who: str, t: float, dur: float) -> dict:
    """Body of one character at time t: position, facing (deg, 0 = camera), pose, tilt, hidden."""
    x, y, z = spots["people"][who]
    s = {"pos": [x, y, z], "rot": None, "act": None, "tilt": 0.0, "hidden": False, "still": False, "k": 0.0}
    people, things = spots["people"], spots["things"]

    def toward(p, strength=0.62):
        side = 1.0 if p[0] >= s["pos"][0] else -1.0
        return side * 90.0 * strength

    for mv in shot["stage"]["moves"]:
        do, at = mv["do"], clock(mv, dur)
        k = t - at
        me, them = mv.get("who") == who, mv.get("to") == who
        other = people.get(mv.get("to") if me else mv.get("who"))
        thing = things.get(mv.get("thing"))
        if them and do in ("shove", "hit"):
            away = 1.0 if other is None or x >= other[0] else -1.0
            s["rot"] = toward(other) if other else 0.0
            if do == "shove" and k > 0:
                f = ease(k / 0.5)
                s["pos"][0] += away * 1.15 * f
                s["pos"][2] += 0.45 * math.sin(math.pi * min(1.0, k / 0.5))
                s["act"] = "floor" if k > 0.38 else "flail"
                s["tilt"] = -0.55 * math.sin(math.pi * min(1.0, k / 0.6))
            elif k > 0:
                s["act"] = "flail" if k < 0.45 else "stagger"
                s["pos"][0] += away * 0.5 * ease(k / 0.3)
                s["tilt"] = -0.4 * math.exp(-k * 2.2)
        elif me and do in ("shove", "hit"):
            s["rot"] = toward(other) if other else 0.0
            near = (abs(other[0] - x) - 1.05) if other else 0.0
            step = (1.0 if other and other[0] >= x else -1.0) * max(0.0, near)
            s["pos"][0] += step * ease((k + 0.35) / 0.35)
            s["act"] = "windup" if -0.4 < k < -0.08 else (("shove" if do == "shove" else "punch") if -0.08 <= k < 0.9 else s["act"])
            s["tilt"] = 0.18 * math.exp(-(k * 4.0) ** 2)
        elif do == "kick" and me:
            s["rot"] = toward(thing) if thing and abs(thing[0]) > 0.3 else 180.0 * 0.6
            if thing:
                f = ease((k + 0.7) / 0.6)
                s["pos"][0] += (thing[0] - 0.9 - x) * f if thing[1] > 1.5 else 0.0
                s["pos"][1] += (thing[1] - 1.1 - y) * f if thing[1] > 1.5 else 0.0
                s["rot"] = 140.0 if thing[1] > 1.5 and f > 0.05 else s["rot"]
            s["act"] = "kick" if -0.15 < k < 0.5 else s["act"]
        elif do == "hug" and (me or them) and other:
            s["rot"], f = toward(other), ease((k + 0.4) / 0.5)
            s["pos"][0] += (1.0 if other[0] >= x else -1.0) * max(0.0, abs(other[0] - x) / 2 - 0.36) * f
            s["act"] = "hug" if f > 0.3 else None
        elif do == "fight" and (me or them) and other:
            s["rot"] = toward(other)
            beat = (k * 1.6 + (0.0 if me else 0.5)) % 1.0
            s["act"] = "punch" if k > -0.2 and beat < 0.4 else ("stagger" if k > -0.2 else None)
            s["pos"][0] += (1.0 if other[0] >= x else -1.0) * 0.25 * ease((k + 0.3) / 0.3)
        elif do in ("run", "chase") and (me or them):
            f = ease((k + 0.35) / max(0.8, dur - at))
            lag = 1.9 if (do == "chase" and me and other) else 0.0
            far = 6.0
            s["pos"][0] = x * 0.5 + (1.0 - f) * -1.2
            s["pos"][1] = y * (0.4 if SCALE.get(who, 1) > 2 else 1.0) + lag + (1.0 - f) * far
            s["act"], s["rot"] = ("run" if f < 0.98 else None), 12.0
        elif me and do == "walk":
            f = ease((k + 0.45) / max(0.9, dur - at))
            s["pos"][1] = y + (1.0 - f) * 2.6
            s["act"] = "walk" if 0.0 < f < 0.98 else s["act"]
        elif me and do == "climb":
            top = 2.05 if mv.get("thing") == "bell" else 1.3
            f = max(0.0, min(1.0, (k + 0.2) / 1.0))
            bx, by, _ = thing or (x, y, 0.0)
            off = 0.72 if mv.get("thing") == "bell" else 0.0
            s["pos"] = [bx + off, by - 1.45 + (0.9 * ease((f - 0.85) / 0.15) if mv.get("thing") == "bell" else 0.75), top * f]
            s["act"], s["rot"] = ("climb", 180.0) if f < 1.0 or mv.get("thing") != "bell" else (None, -35.0)
        elif me and do == "strike":
            if not any(m["do"] == "climb" and m.get("who") == who for m in shot["stage"]["moves"]) and thing:
                s["pos"] = [thing[0] + 0.72, thing[1] - 0.55, 2.05]
            if k > -0.5 and s["act"] != "climb":
                s["rot"] = -62.0
                s["act"] = "punch" if (k % 0.7) < 0.35 and k >= -0.05 else "windup"
        elif me and do == "jump" and k > 0:
            s["pos"][2] += 0.75 * abs(math.sin(k * 4.2)) if k < 1.5 else 0.0
            s["act"] = "cheer"
        elif me and do == "fall" and k > -0.1:
            s["act"] = "floor" if k > 0.3 else "flail"
            s["tilt"] = -0.5 * math.sin(math.pi * max(0.0, min(1.0, k / 0.5)))
        elif me and do == "vanish":
            s["hidden"] = k > 0.12
        elif me and do == "appear":
            s["hidden"] = k < 0.0
        elif me and do == "hide" and thing:
            f = ease((k + 0.5) / 0.8)
            s["pos"][0] += (thing[0] - x) * f
            s["pos"][1] += (thing[1] + 0.75 - y) * f
            s["act"] = "walk" if 0.02 < f < 0.95 else ("crouch" if f >= 0.95 else None)
        elif me and do == "peek" and thing:
            s["pos"][0], s["pos"][1] = thing[0] + 0.1, thing[1] + 0.45
            s["tilt"] = 0.22 * ease((k + 0.3) / 0.4)
            s["act"] = "peek"
        elif me and do == "knock" and thing:
            s["pos"][0], s["rot"] = thing[0] - (0.75 if thing[0] > x else -0.75), toward(thing, 1.6)
            s["pos"][1] = thing[1] - 0.95
            s["act"] = "windup" if int(max(0.0, k) * 5) % 2 and k < 1.3 else "punch"
        elif me and do == "close" and mv.get("thing") == "door":  # standing in the doorway, gone once it shuts
            s["pos"][0], s["pos"][1] = thing[0], thing[1] + 0.75
            s["act"] = "shove" if -0.3 < k else None
            s["rot"] = -15.0
        elif do == "close" and mv.get("thing") == "door" and mv.get("who"):
            s["rot"], s["act"] = toward(thing, 0.7), ("stagger" if 0.1 < k < 0.8 else s["act"])
        elif me and do in ("close", "open") and thing:
            s["rot"] = toward(thing, 0.5)
            s["act"] = "shove" if -0.2 < k < 0.6 else s["act"]
        elif me and do == "throw":
            target = other or (x + 2.4, y, 0.0)
            s["rot"] = toward(target, 0.6)
            s["act"] = "windup" if k < 0.0 else ("punch" if k < 0.45 else s["act"])
        elif them and do == "throw":
            s["rot"], s["act"] = toward(other, 0.6) if other else 0.0, ("reach" if k < 0.9 else "hold")
        elif me and do == "grab":
            s["act"] = "pickup" if -0.35 < k < 0.25 else ("hold" if k >= 0.25 and s["act"] is None else s["act"])
        elif me and do in ("read", "drink", "drop"):
            s["act"] = {"read": "readit", "drink": "drinkit", "drop": "hold" if k < 0 else "shock"}[do]
        elif me and do == "point":
            aim = thing or (other if other else None)
            if aim and abs(aim[0] - x) > 0.3:
                s["rot"] = toward(aim, 0.55)
            s["act"] = "point" if k > -0.15 else s["act"]
        elif me and do == "freeze" and k > 0:
            s["still"], s["k"] = True, at
        elif me and k > -0.15 and do in ("laugh", "cry", "scream", "kneel", "dance", "wave", "dig", "sleep", "sit", "summon"):
            s["act"] = {"scream": "shock", "sit": "floor", "sleep": "lie"}.get(do, do)
    return s


def item(shot: dict, name: str, t: float, dur: float) -> dict:
    """Where a small thing is: {'hand': who} or {'fly': (from, to, 0..1)} or {} when it rests on its crate."""
    state: dict = {}
    for mv in shot["stage"]["moves"]:
        if mv.get("thing") != name:
            continue
        k, do = t - clock(mv, dur), mv["do"]
        if do == "grab" and k > 0.0 or do in ("read", "drink", "dig"):
            state = {"hand": mv["who"]}
        elif do == "drop":
            state = {"hand": mv["who"]} if k < 0 else {"fall": min(1.0, k / 0.35), "from": mv["who"]}
        elif do == "throw":
            if k < 0.05:
                state = {"hand": mv["who"]}
            elif k < 0.6:
                state = {"fly": (k - 0.05) / 0.55, "from": mv["who"], "to": mv.get("to")}
            else:
                state = {"hand": mv["to"]} if mv.get("to") else {"fall": 1.0, "from": mv["who"]}
    return state


def thing_state(shot: dict, name: str, t: float, dur: float) -> dict:
    """Moving parts of a thing: bell swing, door opening (0 shut, 1 open), lamp lit, toppled."""
    does = {m["do"] for m in shot["stage"]["moves"] if m.get("thing") == name}
    out = {"swing": 0.0, "open": 1.0 if "close" in does else 0.0, "lit": True, "fallen": 0.0}
    for mv in shot["stage"]["moves"]:
        if mv.get("thing") != name:
            continue
        k, do = t - clock(mv, dur), mv["do"]
        if do in ("ring", "strike") and k > 0:
            out["swing"] = 0.55 * math.sin(k * 7.5) * math.exp(-max(0.0, k - 1.5) * 0.8)
        elif do == "close" and k > 0:
            out["open"] = 1.0 - ease(k / 0.22)
        elif do in ("open", "kick") and k > 0:
            out["open"] = max(out["open"], ease(k / (0.25 if do == "kick" else 0.6)))
        elif do == "peek":
            out["open"] = 1.0
        elif do == "die" and k > 0:
            out["lit"] = False
        elif do == "break" and k > 0:
            out["fallen"] = ease(k / 0.4)
    return out


def moments(shot: dict, dur: float) -> list[float]:
    """Times at which the action must be visible."""
    marks = [min(dur - 0.05, clock(mv, dur) + d) for mv in shot["stage"]["moves"] for d in (-0.15, 0.5)]
    return sorted({round(max(0.0, v), 2) for v in marks} | {round(dur * 0.1, 2), round(dur * 0.9, 2)})


def fit_camera(points: list, faces: list, aspect: float, yaw_deg: float = 0.0, lens: float = 32.0, roof: float = 0.72):
    """Camera position, target and lens that hold every point in frame with faces above the captions."""
    half_w = 18.0 / lens
    half_h = half_w / aspect
    top, low, face_low = (roof, 0.94, 0.22) if aspect < 1 else (0.84, 0.94, 0.30)
    xs, ys, zs = zip(*points)
    mx, my = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    a = math.radians(yaw_deg)
    fwd, right = (-math.sin(a), math.cos(a)), (math.cos(a), math.sin(a))
    marks = [(p, low) for p in points] + [(p, face_low) for p in faces]
    dist, aim = 2.6, (min(zs) + max(zs)) / 2
    while dist < 40.0:
        floor, roof, wide = -99.0, 99.0, False
        for (px, py, pz), under in marks:
            dx, dy = px - mx, py - my
            depth = dist + dx * fwd[0] + dy * fwd[1]
            if depth < 1.2 or abs(dx * right[0] + dy * right[1]) > depth * half_w * 0.88:
                wide = True
                break
            floor, roof = max(floor, pz - depth * half_h * top), min(roof, pz + depth * half_h * under)
        if not wide and floor <= roof:
            aim = floor + (roof - floor) * 0.6
            break
        dist += 0.15
    return (mx - fwd[0] * dist, my - fwd[1] * dist, max(0.7, aim + 0.03 * dist)), (mx, my, aim), lens
