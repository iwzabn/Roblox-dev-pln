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
```

`youtube` is the upload grade: native 1080p, PNG frames, 8x MSAA, cross-blended
to 24 fps. Workbench anti-aliasing now defaults to 8x MSAA instead of FXAA, which
keeps the blocky Roblox edges crisp instead of smeared.

## GitHub Actions

`.github/workflows/render_episode.yml` gains an `out_res` input (720p / 1080p /
1440p). Existing inputs (`engine`, `scale`, `render_fps`, ...) still override the
preset values, so for a 1080p run pick `out_res=1080p`, `scale=100`,
`render_fps=12`.
