"""If a line says it, the viewer has to see it."""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import make_episode as me  # noqa: E402
import staging  # noqa: E402


def story(*lines, **extra):
    shot = {"room": "cottage", "speaker": "NARRATOR", "cast": [{"id": "ZANE", "slot": "center"}], **extra}
    return me.validate_and_normalize_story({"title": "t", "shots": [{**shot, "text": t} for t in lines]})


def acts(line):
    shot = story(line)["shots"][0]
    return shot, [(m["do"], m.get("who"), m.get("to"), m.get("thing")) for m in (shot.get("stage") or {}).get("moves", [])]


@pytest.mark.parametrize("line,expected", [
    ("Vex laughed and shoved Zane straight into the street.", ("shove", "VEX", "ZANE", None)),
    ("Zane was pushed by Vex.", ("shove", "VEX", "ZANE", None)),
    ("He pushed me!", ("shove", "VEX", "ZANE", None)),
    ("Zane climbed the tower and struck the bell twice!", ("strike", "ZANE", None, "bell")),
    ("Zane climbed the tower and struck the bell twice!", ("climb", "ZANE", None, "bell")),
    ("Maya grabbed a torch and kicked open the barn.", ("kick", "MAYA", None, "barn")),
    ("She tossed Zane the secret scroll.", ("throw", "MAYA", "ZANE", "scroll")),
    ("The bell rang at midnight.", ("ring", None, None, "bell")),
])
def test_actions_are_acted_out_by_the_right_people(line, expected):
    shot, moves = acts(line)
    assert expected in moves
    assert {w for _, who, to, _ in moves for w in (who, to) if w} <= {m["id"] for m in shot["cast"]}


def test_things_said_are_put_in_the_shot():
    shot, _ = acts("Maya spotted a torn parchment nailed to the well.")
    assert set(shot["stage"]["things"]) == {"scroll", "well"}
    assert shot["room"] == "medieval_town"  # a well does not fit in a cottage


@pytest.mark.parametrize("line", ["You know that as well as I do.", "Nobody pushed Zane.", "Jake never opened the door."])
def test_figures_of_speech_and_denials_are_not_acted_out(line):
    assert acts(line)[1] == []


def test_a_recast_role_is_played_by_its_actor_only():
    made = me.validate_and_normalize_story({
        "title": "t", "cast_roles": {"roles": {"MAIN": "yusuf_reyes", "RIVAL": "zane_stone"}},
        "shots": [{"room": "medieval_town", "speaker": "NARRATOR", "text": "Vex pushed Zane.",
                   "cast": [{"id": "yusuf_reyes", "slot": "center"}]}]})
    assert {m["id"] for m in made["shots"][0]["cast"]} == {"YUSUF_REYES", "ZANE_STONE"}


def test_story_is_refused_when_it_cannot_be_shown(tmp_path):
    with pytest.raises(me.NotShown, match="dragon"):
        me.require_shown(story("A dragon landed on the gate."))
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"title": "t", "shots": [{"text": "A dragon landed.", "cast": []}]}))
    with pytest.raises(SystemExit, match="dragon"):  # before any voice or render work starts
        me.main(["--mode", "file", "--story", str(path), "--out", str(tmp_path / "o.mp4")])


def test_checking_twice_changes_nothing():
    once = story("At six, iron gates lock and lanterns die.", insert="clock", insert_text="6:00")
    twice = me.validate_and_normalize_story(json.loads(json.dumps(once)))
    assert twice["shots"][0]["stage"] == once["shots"][0]["stage"]
    assert once["shots"][0]["insert"] == "" and once["shots"][0]["badge"] == "6:00"


def test_a_pushed_character_ends_up_on_the_ground_further_away():
    shot = story("Vex shoved Zane.")["shots"][0]
    spots = staging.layout(shot)
    before, after = (staging.actor(shot, spots, "ZANE", t, 3.0) for t in (0.0, 2.5))
    assert after["act"] == "floor" and abs(after["pos"][0]) > abs(before["pos"][0]) + 1.0


def test_every_thing_has_a_model():
    source = (Path(staging.__file__).parent / "stage_props.py").read_text()
    assert set(staging.THINGS) <= set(re.findall(r'^    "([a-z]+)": \[', source, re.M))


def test_camera_holds_everything_with_faces_above_the_captions():
    points, faces = [(-2.0, 0.0, 0.0), (2.0, 3.0, 5.0)], [(-1.0, 0.0, 1.8)]
    (cx, cy, _cz), (_, _, aim), lens = staging.fit_camera(points, faces, 9 / 16)
    half = 18.0 / lens
    for x, y, z in points:
        assert abs(x - cx) < (y - cy) * half and abs(z - aim) < (y - cy) * half * 16 / 9
    assert (faces[0][2] - aim) / ((faces[0][1] - cy) * half * 16 / 9) > -0.25


def test_a_giant_is_never_staged_under_a_cottage_ceiling():
    made = me.validate_and_normalize_story({"title": "t", "shots": [
        {"room": "cottage", "speaker": "NARRATOR", "text": "Vex summoned Titan.", "cast": [{"id": "VEX", "slot": "center"}]}]})
    assert made["shots"][0]["room"] == "medieval_town"


def test_a_barn_is_not_hidden_behind_whoever_stands_by_it():
    beside, kicked = (staging.layout(story(t)["shots"][0])["things"]["barn"][0] for t in ("Jake waited beside the barn.", "Maya kicked open the barn."))
    assert beside > 2.0 and kicked == 0.0
