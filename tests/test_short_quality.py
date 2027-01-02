"""Checks for the three things that made vertical shorts look broken."""
import hashlib
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import camera_clear  # noqa: E402
import make_episode as me  # noqa: E402

FACE = (0.0, 0.0, 2.0)
CAMERA = (0.0, -3.0, 2.0)


def wall(x0, x1, y):
    """blocked() for a wall along x at the given y."""
    def blocked(a, b):
        if (a[1] - y) * (b[1] - y) >= 0:
            return False
        k = (y - a[1]) / (b[1] - a[1])
        return x0 <= a[0] + (b[0] - a[0]) * k <= x1
    return blocked


def test_camera_is_left_alone_when_nothing_is_in_the_way():
    assert camera_clear.choose_angle([(CAMERA, FACE, [FACE])], lambda a, b: False) == (0.0, 1.0)


@pytest.mark.parametrize("x0,x1", [(-9.0, 1.0), (-1.0, 9.0)])
def test_camera_moves_to_where_the_face_is_visible(x0, x1):
    blocked = wall(x0, x1, -1.5)
    yaw, dist = camera_clear.choose_angle([(CAMERA, FACE, [FACE])], blocked)
    assert blocked(FACE, CAMERA)
    assert not blocked(FACE, camera_clear.turn_about(CAMERA, FACE, yaw, dist))


def test_vertical_title_stays_above_the_faces():
    _, _, layer = me._build_title_layers((1080, 1920), "AFTER THE|BELL", 1.0)
    top, bottom = layer.getbbox()[1], layer.getbbox()[3]
    assert top > 1920 * 0.08 and bottom < 1920 * 0.30


def test_wide_title_stays_centred():
    _, _, layer = me._build_title_layers((1280, 720), "AFTER THE|BELL", 1.0)
    box = layer.getbbox()
    assert abs((box[1] + box[3]) / 2 - 360) < 50


def test_shorts_preset_is_full_hd_vertical():
    cfg = me.resolve_render_config(me.parse_args(["--aspect", "9:16", "--preset", "shorts"]))
    assert me.OUT_RES_PRESETS[cfg["out_res"]] == (1080, 1920)
    assert cfg["render_fps"] == 24  # every frame drawn, no blended ghosts


def test_8k_preset_is_real_8k():
    cfg = me.resolve_render_config(me.parse_args(["--aspect", "9:16", "--preset", "shorts8k"]))
    assert me.OUT_RES_PRESETS[cfg["out_res"]] == (4320, 7680)


def test_stretched_frames_stop_the_render(monkeypatch):
    monkeypatch.setattr(me, "W", 4320)
    monkeypatch.setattr(me, "H", 7680)
    me.check_frame_shape((4320, 7680))
    me.check_frame_shape((1080, 1920))
    with pytest.raises(RuntimeError, match="4320x4320"):
        me.check_frame_shape((4320, 4320))


def test_finishing_frames_in_parallel_changes_nothing(tmp_path, monkeypatch):
    me.apply_output_resolution("vertical")
    rng = np.random.default_rng(1)
    frames = []
    for i in range(8):
        small = Image.fromarray(rng.integers(0, 255, (16, 9, 3), np.uint8))
        frames.append(tmp_path / f"{i}.png")
        small.resize((720, 1280)).save(frames[-1])
    base = {"mood": "day", "speaker": "NARRATOR", "cast": [], "fx": ["rain"]}
    story = {"shots": [{**base, "text": "One two three.", "title_card": "AFTER THE|BELL", "shake": True},
                       {**base, "text": "Four five six.", "hit": "big", "flash": True}]}
    spans = [{"start_frame": i * 12, "end_frame": (i + 1) * 12, "frames": 12, "duration": 0.5}
             for i in range(2)]
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000)
        w.writeframes(b"\0\0" * 24000)
    sums = []
    for jobs in ("1", "4"):
        monkeypatch.setenv("COMPOSITE_JOBS", jobs)
        out = tmp_path / f"{jobs}.mp4"
        me.composite_and_encode(story, spans, [(0, 4), (4, 4)], frames, wav, out, "ultrafast", 20, render_fps=8)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-an", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        assert len(raw) == 720 * 1280 * 3 // 2 * 24
        sums.append(hashlib.md5(raw).hexdigest())
    assert sums[0] == sums[1]
