"""The face at the window is in the opening, and videos link to the repo that made them."""
import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import videos_index  # noqa: E402
import window_peek as wp  # noqa: E402

CAST = [{"id": "ZANE", "slot": "left"}, {"id": "TITAN", "slot": "window_outside"}]


def test_only_a_cottage_with_someone_outside_opens_the_window():
    assert wp.wanted("cottage", CAST)
    assert not wp.wanted("cottage", CAST[:1])
    assert not wp.wanted("medieval_town", CAST)


@pytest.mark.parametrize("size", [1.0, 1.32, 3.05])
def test_face_comes_down_into_the_opening(size):
    def head(u):
        (_, _, z), drawn = wp.layout(CAST, [1.0, size], u)[1]
        return z + wp.HEAD * drawn
    assert head(1.0) == pytest.approx(wp.WINDOW[2])
    assert head(0.0) > wp.WINDOW[2] + wp.OPENING[1]


def test_people_inside_keep_their_size_and_stay_inside():
    (x, y, z), size = wp.layout(CAST, [1.0, 3.05], 0.5)[0]
    assert size == 1.0 and z == 0.0 and y < wp.WINDOW[1]


def test_video_links_point_at_the_repo_that_rendered_them(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/their-fork")
    try:
        assert importlib.reload(videos_index).DOWNLOAD_BASE == "https://github.com/someone/their-fork/releases/download/videos"
    finally:
        monkeypatch.undo()
        importlib.reload(videos_index)


def test_catalog_links_this_repos_own_video():
    urls = [v["url"] for v in json.loads((ROOT / "videos/catalog.json").read_text())["videos"] if v["file"].startswith("20270102_131149")]
    assert urls and all("/lloydmwangi982/" in u for u in urls)
