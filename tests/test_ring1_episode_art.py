"""Offline episode artwork rendition and identity regression (#7781)."""
from types import SimpleNamespace

import pytest

import portal_catalogue_art as art
import portal_cover as pc
from external_identity import external_title_query

TITLE = "Curb.Your.Enthusiasm.S06E09.1080p.WEBRip.x265-RARBG"
QUERY = ("episode", "curb your enthusiasm", 6, 9)
BASE = "https://static.tvmaze.com/uploads/images/"
ORIGINAL = BASE + "original_untouched/10/11.jpg"
MEDIUM = BASE + "medium_landscape/10/11.jpg"
SERIES_ORIGINAL = BASE + "original_untouched/20/21.jpg"
SERIES_MEDIUM = BASE + "medium_portrait/20/21.jpg"
JPEG = b"\xff\xd8\xffsynthetic\xff\xd9"


def metadata(url, *, season=6, number=9, duplicate=False, unsafe=False):
    show = {"id": 551, "name": "Curb Your Enthusiasm",
            "image": {"original": SERIES_ORIGINAL, "medium": SERIES_MEDIUM}}
    if "/search/shows?" in url:
        return [{"show": show}, {"show": {**show, "id": 552}}] if duplicate else [{"show": show}]
    assert url == "https://api.tvmaze.com/shows/551/episodebynumber?season=6&number=9"
    return {"season": season, "number": number,
            "image": {"original": "https://evil.invalid/a.jpg" if unsafe else ORIGINAL,
                      "medium": MEDIUM}}


@pytest.mark.parametrize("winner,expected", [
    (ORIGINAL, [ORIGINAL]),
    (MEDIUM, [ORIGINAL, MEDIUM]),
    (SERIES_ORIGINAL, [ORIGINAL, MEDIUM, SERIES_ORIGINAL]),
    (SERIES_MEDIUM, [ORIGINAL, MEDIUM, SERIES_ORIGINAL, SERIES_MEDIUM]),
    (None, [ORIGINAL, MEDIUM, SERIES_ORIGINAL, SERIES_MEDIUM]),
])
def test_episode_artwork_uses_qualified_fallbacks(tmp_path, monkeypatch, winner, expected):
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    query = external_title_query({"title": TITLE})
    assert query == QUERY
    calls, saved = [], []
    cache = SimpleNamespace(root=tmp_path, _save=lambda path, data: saved.append((path, data)))

    def image(url):
        calls.append(url)
        if url == winner:
            return JPEG
        if url == ORIGINAL:
            raise TimeoutError("synthetic CDN timeout")
        return b"<html>not artwork</html>"

    result = art.resolve(query, None, lambda: False, cache=cache,
                         fetch=metadata, fetch_image=image)
    assert calls == expected
    assert result == (pc.Art(JPEG, "image/jpeg") if winner else None)
    assert [data for _, data in saved] == ([JPEG] if winner else [])


@pytest.mark.parametrize("kwargs", [{"season": 5}, {"number": 8}, {"duplicate": True}])
def test_wrong_or_ambiguous_episode_does_not_fetch_art(tmp_path, monkeypatch, kwargs):
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    cache = SimpleNamespace(root=tmp_path, _save=lambda *_: pytest.fail("unexpected cache write"))
    result = art.resolve(QUERY, None, lambda: False, cache=cache,
                         fetch=lambda url: metadata(url, **kwargs),
                         fetch_image=lambda _: pytest.fail("unqualified image fetch"))
    assert result is None


def test_unsafe_original_is_skipped_and_cancelled_art_is_not_published(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    cache = SimpleNamespace(root=tmp_path, _save=lambda *_: pytest.fail("cancelled cache write"))
    calls = []

    def image(url):
        calls.append(url)
        return JPEG

    result = art.resolve(QUERY, None, lambda: bool(calls), cache=cache,
                         fetch=lambda url: metadata(url, unsafe=True), fetch_image=image)
    assert result is None
    assert calls == [MEDIUM]
