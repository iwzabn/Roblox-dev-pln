"""Lights out means night, and every paper can be read with the sound off."""
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import make_episode as me  # noqa: E402
import nightlight  # noqa: E402


def shots(*lines, **extra):
    base = {"room": "medieval_town", "speaker": "NARRATOR", "cast": [{"id": "ZANE", "slot": "center"}]}
    made = [{**base, **(line if isinstance(line, dict) else {"text": line}), **extra} for line in lines]
    return me.validate_and_normalize_story({"title": "t", "shots": made})


def test_it_stays_dark_from_lights_out_until_morning():
    out = shots("Zane walked home.", "The lanterns die.", "Zane laughed.", "In the morning sunlight Zane laughed.")["shots"]
    assert [bool(s["dark"]) for s in out] == [False, False, True, False]
    assert out[1]["lights_out"] is not None and out[1]["time"] == out[2]["time"] == "night"
    assert out[3]["time"] != "night"


def test_lights_that_stay_on_do_not_bring_the_night():
    assert not any(s["dark"] or s["lights_out"] for s in shots("The lanterns never die.", "Zane laughed.")["shots"])


def test_only_moonlight_is_darker_than_lanterns_but_not_black():
    day = Image.new("RGB", (270, 480), (200, 190, 180))
    lamp = [[0.5, 0.5, 0.5, 0.8, 1.0, 0.7, 0.4]]
    lit, moon = (np.asarray(nightlight.relight(day, *a)).mean() for a in ((lamp, 0.0), ([], 1.0)))
    assert 45 < moon < lit < 185


def test_a_paper_shows_its_words():
    said = shots("Zane found a parchment.", "It read: never blink at the bell.")["shots"]
    assert "never blink at the bell" in said[0]["words"].lower()
    own = shots({"text": "Zane found a parchment.", "insert": "note", "insert_text": "Ring twice"})["shots"]
    assert own[0]["words"] == "Ring twice"


def test_a_blank_paper_is_refused():
    with pytest.raises(me.NotShown, match="blank"):
        me.require_shown(shots("Zane found a parchment."))
