"""Deterministic artwork acceptance, ambiguity, cancellation and cache tests."""
from types import SimpleNamespace

import pytest

import portal_catalogue_art as art
import portal_cover as pc

APPLE = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
CANON = APPLE.replace("100x100bb", "600x600bb")
FILM = ("film", "promising young woman", 2020, 0)
JPEG = b"\xff\xd8\xffimage\xff\xd9"


def row(**kw):
    return dict(kind="feature-movie", trackName="Promising Young Woman",
                releaseDate="2020-12-25", artworkUrl100=APPLE, **kw)


@pytest.mark.parametrize("url", [
    "https://is1-ssl.mzstatic.com.evil.org/image/thumb/Video/a/b/c.jpg/100x100bb.jpg",
    "https://user@is1-ssl.mzstatic.com/image/thumb/Video/a/b/c.jpg/100x100bb.jpg",
    APPLE + "?private=secret", APPLE.replace("https:", "http:"),
    APPLE.replace("/v4/", "/../"), "https://192.168.0.1/film.jpg",
])
def test_reject_untrusted_art_url(url):
    assert art.image_url(url) is None


def test_exact_movie_not_first_search_result():
    wrong = {**row(), "releaseDate": "2021-12-25"}
    assert art.catalogue_url(FILM, lambda _: {"results": [wrong, row()]}, lambda: False) == CANON
    assert art.catalogue_url(FILM, lambda _: {"results": [wrong]}, lambda: False) is None
    ambiguous = {**row(), "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")}
    assert art.catalogue_url(FILM, lambda _: {"results": [row(), ambiguous]}, lambda: False) is None


def test_episode_prefers_exact_landscape_still():
    show = {"id": 123, "name": "Example", "image": {"medium": "https://static.tvmaze.com/uploads/images/medium_portrait/1/2.jpg"}}
    image = "https://static.tvmaze.com/uploads/images/medium_landscape/3/4.jpg"
    episode = {"season": 2, "number": 3, "image": {"medium": image}}
    def fetch(url):
        return [{"show": show}] if "search/shows" in url else episode
    assert art.catalogue_url(("episode", "example", 2, 3), fetch, lambda: False) == image
    assert art.catalogue_url(("episode", "example", 2, 4), fetch, lambda: False) is None


def test_positive_cache_survives_restart_and_cancel(tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    calls = []
    def fetch_image(url):
        calls.append(url)
        return JPEG
    kwargs = dict(fetch=lambda _: {"results": [row()]}, fetch_image=fetch_image)
    assert art.resolve(FILM, object(), lambda: False, cache=PreparedCoverCache(tmp_path), **kwargs) == pc.Art(JPEG, "image/jpeg")
    assert art.resolve(FILM, object(), lambda: False, cache=PreparedCoverCache(tmp_path), **kwargs) == pc.Art(JPEG, "image/jpeg")
    assert calls == [CANON]
    assert art.resolve(FILM, object(), lambda: True, cache=PreparedCoverCache(tmp_path), **kwargs) is None


def test_headless_missing_receiver_art_qualifies_title_and_respects_consent(monkeypatch):
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner
    host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
    jobs = []
    bridge = pc.CoverBridge(lambda work: pytest.fail("wrong lane"))
    host._portal = SimpleNamespace(server=SimpleNamespace(cover_bridge=bridge, link_readiness_provider=object()))
    monkeypatch.setattr(host, "_preview_submit", lambda work, lane: jobs.append(work))
    seen = []
    def resolve(query, provider, cancelled):
        seen.append(query)
        return pc.Art(JPEG, "image/jpeg")
    monkeypatch.setattr(art, "resolve", resolve)
    doc = {"external": {"title": "Promising Young Woman 2020 1080p BluRay.mkv", "receiver": "TV"}}
    host._publish_preview(doc, None)
    token = doc["cover_id"]
    assert token and len(jobs) == 1
    jobs.pop()()
    assert seen == [FILM] and bridge.request(token) == pc.Art(JPEG, "image/jpeg")
    host.cfg["external_title_duration_lookup"] = False
    host._publish_preview(doc, None)
    assert doc["cover_id"] is None and not bridge.current(token)
