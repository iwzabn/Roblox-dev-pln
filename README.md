# Roblox-dev-pln
develop Roblox vids

Automated headless Blender pipeline that turns a story JSON into a narrated,
stylised Roblox-style 3D episode (`make_episode.py` drives `blender_scene.py`).

## Visual look (bright YouTube grade)

The render used to come out dark and murky. Two things caused it and both are fixed:

1. **The contrast curve was inverted.** `_get_mood_luts` applied
   `x + contrast * sin(2π(x-0.5)) * -0.5`, which *flattened* contrast instead of
   adding it (shadows lifted, highlights pulled down). It is now a real S-curve
   (`_contrast_curve`) that keeps 0 / 0.5 / 1 fixed and pushes both ends out.
2. **Every mood lost light.** Gains below 1.0, negative channel offsets and a
   0.34-strength vignette stacked on top of an already dim Workbench render.

Each mood now carries its own `gamma` midtone lift, brighter channel gains,
higher saturation, a much gentler vignette (falloff starts at 0.55 radius instead
of 0.35) and a brighter sky colour. Blender side, each mood also sets
`scene.view_settings.exposure` / `gamma` and a brighter `studio_light`.

Measured on real frames from this repo (storm + morning shots):

| shot | metric | before | after |
|------|--------|--------|-------|
| storm | mean luma | 54.3 | 79.0 |
| storm | contrast (luma std) | 33.2 | 40.9 |
| storm | mean saturation | 125.4 | 128.4 |
| morning | mean luma | 61.2 | 74.1 |
| morning | contrast (luma std) | 34.7 | 46.8 |
| morning | mean saturation | 50.8 | 85.5 |

Highlight clipping stayed at ~0.5% of pixels, so nothing is blowing out.

A per-mood `clarity` pass (unsharp, radius 1.6, run *after* bloom so the glow
cannot soften it) adds local contrast so the blocky shapes read as solid form
rather than flat panels.

Tune it in `_MOOD_GRADE_PARAMS` in `make_episode.py` (`gamma`, `sat`, `contrast`,
`vig_strength`) and `MOOD_PRESETS` in `blender_scene.py` (`exposure`, `sky`).

## Cast roles: main character, best friend, crush

Every video is built around roles, not fixed names. A role keeps the same actor
for the whole episode, and any character in `assets/characters/registry.json`
can fill it. The casting layer is `cast_roles.py`.

| Role | Default title | Old names that still work |
| --- | --- | --- |
| `MAIN` | Main Character | ZANE, HERO, LEAD, PROTAGONIST |
| `BESTFRIEND` | Best Friend | JAKE, BEST_FRIEND, BESTIE, FRIEND |
| `CRUSH` | Crush | MAYA, LOVE_INTEREST, GIRLFRIEND |
| `RIVAL` | Rival | VEX, BULLY, ENEMY, ANTAGONIST |
| `MENTOR` | Mentor | DOC, TEACHER, COACH |
| `SIDEKICK` | Sidekick | BUDDY |
| `EXTRA` | Background Extra | NPC, CROWD, STUDENT |
| `TITAN` | Giant | GIANT, MONSTER |
| `ENTITY` | Entity | SHADOW, GHOST |

### Casting an episode

Name roles instead of character ids in the shot JSON:

```json
{
  "title": "Role Cast Demo",
  "cast": { "MAIN": "zane_frost", "BESTFRIEND": "pax_brooks", "CRUSH": "queenie" },
  "shots": [
    { "text": "Three friends at the park.", "room": "park",
      "cast": [
        { "id": "MAIN", "slot": "center" },
        { "id": "BESTFRIEND", "slot": "left" },
        { "role": "CRUSH", "slot": "right" }
      ] }
  ]
}
```

`"id"` and `"role"` both work. Every resolved member carries `role` and
`role_title` into the render manifest, so the manifest always says who is
playing what. `episodes/role-cast-demo.json` is a working example.

### Picking the actors

```bash
python3 cast_roles.py --list                                   # library + current cast
python3 cast_roles.py --assign MAIN=zane_frost --assign CRUSH=queenie --write
python3 cast_roles.py --auto --seed "The Mystery Note" --write  # stable auto-cast
python3 make_episode.py --list-characters                      # same list from the pipeline
```

`assets/characters/cast.json` is the saved book. Precedence, lowest to highest:
`cast.json`, then the episode's own `"cast"` block, then `--cast ROLE=id` on the
command line (also a workflow input). Delete `cast.json` to go back to the locked
ZANE / JAKE / MAYA trio.

Per-episode overrides without touching the file:

```bash
python3 make_episode.py --mode file --story episodes/role-cast-demo.json \
  --cast "MAIN=zane_reyes,CRUSH=queenie"
```

Auto-casting is deterministic: the same seed and the same library always produce
the same cast, and `CRUSH` prefers a character whose build is `female`.

### Picking characters in the Actions form

**Actions -> Render 3D Episode -> Run workflow** has one dropdown per role:
`main_character`, `bestfriend_character`, `crush_character`, `rival_character`,
`mentor_character`, `sidekick_character`, `extra_character`, `titan_character`,
`entity_character`. Each holds:

| value | what happens |
| --- | --- |
| `auto` | leave the role alone, `assets/characters/cast.json` decides (default) |
| `random` | a different library character each run, never reusing one in the same run |
| a character id | that exact character plays the role |

`resolve_cast.py` turns the picks into one `--cast` string and writes the cast plus
the whole character roster to the run summary, so a finished run shows who played
what. The free-text `cast` field still works and wins over the dropdowns
(`MAIN=zane_frost,CRUSH=queenie`).

The dropdowns are generated from `assets/characters/registry.json` because GitHub
needs a static option list:

```bash
python3 sync_workflow_characters.py          # rebuild the dropdowns after adding characters
python3 sync_workflow_characters.py --check  # CI fails if they are out of date
```

## Backgrounds: Poly Pizza set dressing

The rooms used to be built only from primitives. Now they can also be dressed
with real low-poly models, downloaded once and reused by every render.

```bash
python3 fetch_backgrounds.py                  # auto: Poly Pizza if keyed, else Poly Haven
python3 fetch_backgrounds.py --rooms park,shop --per-room 4
python3 backgrounds.py                        # inspect the placements + attribution
```

* **Poly Pizza** (`poly.pizza`) is the primary source: single-file `.glb`
  downloads, 10,000+ low-poly models, CC0 or CC-BY. It needs a free API key from
  https://poly.pizza/settings/api in `POLY_PIZZA_KEY` (add it as a repo secret so
  the Actions render uses it too).
* **Poly Haven** is the fallback: CC0, no key, geometry only (textures skipped),
  anything over 24 MB skipped. The catalogue is interiors and props, so rooms
  with no good match simply render as they do today.
* Props are placed by `backgrounds.py` at anchors behind the action
  (`back_center`, `back_left`, `mid_left`, ...), scaled to a real-world
  `target_height` against the 1.8 m cast, and linked into the room collection so
  they hide and show with their set.
* `assets/backgrounds/manifest.json` records every prop with its licence. CC-BY
  credits are printed by the fetcher and listed by `python3 backgrounds.py`.
* `--no-props` (or the workflow's `props` toggle) renders without any of it, and
  a missing manifest or missing file is always skipped, never fatal.

### Fixed while wiring the props in

`build_hospital`, `build_police_station`, `build_shop`, `build_park`,
`build_office` and `build_house` never returned their collection, so
`ROOM_BUILDERS` handed back `None` for all six. That silently disabled
`set_collection_visible` and `bind_cc0_textures` for those sets, which meant the
rooms were never hidden: with more than one room in an episode the camera could
end up inside another set's walls. All six now return their collection, so those
rooms hide, show and take textures like the older sets already did.

## Locked main cast

Every video uses the same three recurring characters. Their looks never change, and
old names still work as aliases so existing episodes pick up the new cast.

| Name | Role | Look | Old names |
|------|------|------|-----------|
| **ZANE** | Main character | Black "PRO" tee, bare forearms, rainbow glitch streaks, antlers | KAI, MAIN, HERO |
| **JAKE** | Best friend | Blond quiff, sunglasses, red hoodie with white drawstrings and black chest print | JAX, LEO, FRIEND |
| **MAYA** | Crush | Long brown hair, pink clips, pink cami, gold heart necklace, white cargo pants | NOVA, MIA, CRUSH |

`DOC`, `TITAN` and `ENTITY` remain as optional supporting roles. The story generator
prompt tells Gemini to use exactly these ids in every story, so new videos keep the
same cast and the same voices.

## Cinematic upgrade (lighting, cameras, environments, profiles)

### Lighting presets
Eight named presets, all reusable from the episode JSON (`"lighting": "sunset"`) or
globally with `--lighting`:

| Preset | Look |
| --- | --- |
| `bright_day` | clean morning daylight, high key, low shadow |
| `night` | cool blue night with neon rim |
| `classroom` | neutral bright interior, soft even fill |
| `suspense` | cold key, heavy shadow, storm sky |
| `sunset` | warm low sun, orange rim light |
| `indoor_warm` | tungsten interior, amber fill |
| `horror` | near-black sky, red rim, crushed shadows |
| `reveal` | deep blue key with a gold rim for big moments |

Shots that do not name a lighting get one automatically: room first, then dialogue
keywords (night, sunset, storm, horror, reveal), so old episodes stop rendering as
flat daylight.

### Render profiles
`--profile preview | standard | cinematic`

| Profile | Engine | Scale | AA | Output |
| --- | --- | --- | --- | --- |
| `preview` | Workbench | 50 | 5 | 720p |
| `standard` | Workbench | 75 | 8 | 720p |
| `cinematic` | Eevee | 100 | 16 | 1080p |

`cinematic` also turns on AgX colour management, ambient occlusion, soft shadows,
contact shadows, optional volumetrics and depth of field on close-ups. Workbench
ignores all of it, so the fast path is unchanged. If Eevee cannot start, the render
falls back to Workbench automatically.

### Camera moves
`wide_push`, `low_hero`, `closeup_face`, `over_shoulder`, `dutch_twist`,
`orbit_left`, `orbit_right`, `whip_pan`, `title_wide`, `montage_snap`,
`street_reveal`, plus the new `establishing`, `medium_dialogue`, `tracking`, `pan`,
`reveal`, `reaction` and `slow_zoom`. When a shot has no camera, one is chosen from
its beat: title → establishing, twist → reveal, punchline → reaction,
dramatic → slow_zoom, fast → tracking.

### Environments
Eighteen room keys, including six new fully dressed sets: `hospital`,
`police_station`, `shop`, `park`, `office` and `house` (plus `living_room` and
`store` aliases). Each has a shell, trim, floor detail, furniture, decor and ceiling
lights, and they are film sets with no fourth wall so the camera always has a clean
line on the action.

### Expressions
`happy`, `sad`, `angry`, `confused`, `shocked`, `scared`, `suspicious`, `excited`,
`smug`, `worried` and `neutral`. Brows, eyes and a matching head attitude are driven
together, so the body language agrees with the face.

## Cartoon look (3D faces, framing, captions)

- **Fully 3D faces**: every feature is real geometry parented to the head pivot,
  so it rotates with the head, catches the studio light, casts contact shadows
  and holds up from any camera angle.
  - Eyes: dark rim disc + white sclera + iris + pupil + glint (5 solids per eye).
  - Brows: beveled 3D bars that tilt for worried, angry, smug and happy.
  - Nose: a small beveled wedge, which gives the face a silhouette break.
  - Mouth: a rigged cavity with solid upper/lower lips, teeth and a tongue.
    The lips physically part and the cavity opens on the narration envelope, so
    lip sync is continuous rather than a swap between flat pictures.
  - There are no face PNGs any more: `assets/faces/` and `tools_make_faces.py`
    were removed with the 2D decal system.
- **Chest-up framing**: `closeup_face`, `over_shoulder`, `dutch_twist` and
  `montage_snap` aim at the character's face height, so faces fill the frame.
- **Captions**: bold white text with a thick black outline and soft drop shadow,
  no backing box, one keyword popped in yellow (`#FFD83B`), plus a small
  coloured speaker name. A yellow top hook banner (from the JSON `hook` field,
  else the title) shows for the first 3.5 s.

## Realistic sets

Hallway and classroom were rebuilt to match a real school: teal lockers with louvre
vents, handles and number plates, a blue wall band with white trim, glossy tile with
yellow floor markers, framed ceiling light panels, posters and a bulletin board;
classroom has a warm plank floor, wainscot, whiteboard with marker tray, daylight
windows with sills, cubbies and ceiling panels. The bedroom is now a warm wood room
instead of dark navy.

## Characters that actually speak

The mouth used to be a four-state switch (closed / open / shock / smile) driven by
a boolean loud/quiet flag, so it snapped open and shut and never matched the words.

Now `_compute_speech_track` analyses the narration audio for each shot and writes a
per-frame track into the manifest:

- **openness** follows the syllable envelope, with a fast attack (22 ms) and a slower
  release (85 ms) so the jaw snaps open on a vowel and eases shut. Values below the
  0.12 noise gate close the mouth completely.
- **wideness** follows the spectral centroid, so bright `ee`/`ih` sounds stretch the
  mouth sideways while `oh`/`oo` keep it round.

The track is computed on `_aligned_shot_clip`, the exact buffer the mixer places
(50 ms lead-in, the line, then the shot's pause). Computing it on the raw line
instead stretched a 1.4 s line across a 3 s shot, so the jaw ran slow and then
closed early. Verified: a 0.5 s line in a 2 s shot keeps the mouth open across
frames 1 to 14 and shut afterwards.

`pose_character` scales the jaw and mouth width from those values continuously, and
head nod, hand gesture amplitude and body bob follow the same envelope instead of a
fixed sine. A narrator line with exactly one character on screen drives that
character's mouth (`mouth_target`), so the on-screen cast is never frozen.

Verified by rendering the same 27 frames twice, once with the real track and once
with the mouth shut: pixel change in the mouth region correlates 0.962 with the
openness value, and is 7.5x larger when the mouth is open than when it is closed.

Character life also got:

- Organic blinks: irregular 2.6 to 5.0 s gaps with occasional double blinks, seeded
  per character so a crowd does not blink in unison. A blink changes the eye region
  3.5x more than one normal frame step.
- A slow idle weight shift through the hips with a counter-lean in the shoulders.

## Constant camera life

Workbench shots used to ease to a dead stop at the start and end of every camera
move. `camera_float` (on by default) adds a tiny handheld drift (about 4 cm of
travel plus 0.18 degrees of roll) on top of the preset move, so the frame keeps
breathing. Disable with `--no-camera-float` in `blender_scene.py`.

## Smooth motion (24 fps without a 24 fps render)

Frames were previously held (nearest-frame duplication) when going from the
render fps up to the 24 fps output, which read as stutter. The encoder now keeps
a fractional frame position and cross-blends the two nearest rendered frames, so
12 fps renders play back smoothly at 24 fps. Costs almost nothing: no extra
Blender frames. Disable with `--no-interp`.

## Resolution

Output was hard-coded to 1280x720. `--out-res` now selects `720p` (default),
`1080p` or `1440p`. Overlays are authored at 720p and scaled to the output size,
so subtitles, badges and title cards stay proportional.

```bash
python3 make_episode.py --mode file --story episodes/01-mystery-note.json \
  --out-res 1080p --scale 100 --render-fps 12 --out output/episode.mp4
```

1080p costs roughly 2x the render time of 720p, so keep episodes short or raise
the workflow timeout when using it.

## Presets

`python3 make_episode.py --list-presets`

```
fast     |  960x540 (75%) @  8 fps | AA=FXAA | JPEG q=88 | x264 veryfast crf=19
balanced | 1024x576 (80%) @ 10 fps | AA=FXAA | JPEG q=92 | x264 medium crf=17
sharp    | 1280x720 (100%) @ 12 fps | AA=5   | JPEG q=95 | x264 medium crf=16
youtube  | 1920x1080 (100%) @ 12 fps | AA=8  | PNG q=95  | x264 medium crf=15
shorts   | 1080x1920 (100%) @ 24 fps | AA=8  | JPEG q=95 | x264 medium crf=15
shorts8k | 4320x7680 (100%) @ 24 fps | AA=FXAA | JPEG q=95 | x265 fast crf=21
```

`youtube` is the upload grade: native 1080p, PNG frames, 8x MSAA, cross-blended
to 24 fps. Workbench anti-aliasing now defaults to 8x MSAA instead of FXAA, which
keeps the blocky Roblox edges crisp instead of smeared.

## GitHub Actions

`.github/workflows/render_episode.yml` gains an `out_res` input (720p / 1080p /
1440p). Existing inputs (`engine`, `scale`, `render_fps`, ...) still override the
preset values, so for a 1080p run pick `out_res=1080p`, `scale=100`,
`render_fps=12`.

## Shorts (60-90 s) and the 9-hour autopilot

Vertical shorts are a first-class mode now:

```bash
python3 make_episode.py --mode short --topic "the locker nobody opens" \
  --target-seconds 75 --aspect 9:16 --preset shorts --render-jobs 4 \
  --out output/shorts/short.mp4
```

`--mode short` asks Gemini for one 60-90 s story built around a proven Roblox
hook, `--aspect 9:16` turns the frame upright, 1080x1920 with the `shorts` preset (the camera keeps its horizontal field of
view and grows vertically, so shots are reframed rather than cropped), and
`--target-seconds` sets the length.

**Script check (every mode, before any voice or render work):** each line is read
for the things it names and the actions it describes. Those props are built and
those actions are performed in that shot (`staging.py` has both lists). If a line
needs something the renderer cannot show, the run stops and names the line; Gemini
stories get the rejected lines back and are rewritten, up to 5 attempts. During the
render, a shot stops the run if something it mentions is hidden from every camera
angle. `--allow-unshown` skips the script check. In a handwritten story file, a shot
can also ask for extras: `"show": ["bell"]` or
`"moves": [{"do": "shove", "who": "VEX", "to": "ZANE"}]`. An unusual object that is
not in the word lists can still slip through a handwritten story.

**Night and lights:** when a line says the lanterns die or the lights go out, the village
turns to night, windows and lamps go black, and only moonlight is left until a line says
morning or sunlight (`nightlight.py`). Flashbacks keep their own daylight.

**Papers can be read on mute:** a note, parchment or sign carries its words, and a large
copy comes up long enough to read. Put the words in `insert_text` with `"insert": "note"`.
Gemini stories with a blank paper are sent back; a handwritten story gets a note in the log.

**8K:** `--preset shorts8k` draws 4320x7680, 16 times the pixels of `shorts`. It wants a
big machine (16+ cores, 128 GB of memory and about 200 GB of free disk for a one-minute
short), so the autopilot stays on `shorts`. YouTube Shorts tops out at 1080p.

**Autopilot:** run the `shorts-autopilot` workflow with `max_hours=9` and it
generates and renders shorts back to back until the budget is gone. GitHub ends
a job at 6 hours, so each run stops around 5 h 30 m and re-dispatches itself
with the same deadline. Every short is uploaded as a workflow artifact.

The autopilot needs one repository secret: **`GEMINI_API_KEY`**
(Settings > Secrets and variables > Actions > New repository secret). The story
prompt is fixed to *"based on Roblox style videos doing well can you generate me
stories that have similar hooking points"*, with the retention structure spelled
out: hook in the first two seconds, escalate every 2-3 shots, one hard twist at
~65%, payoff plus a loop line at the end.
