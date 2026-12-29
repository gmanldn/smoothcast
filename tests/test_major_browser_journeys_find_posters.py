"""#8932: type in Find, pick a suggestion, read a film's poster and synopsis; phone and desktop.

Production room page and routes. The catalogue, TMDB and the poster bytes are fakes,
so nothing is contacted. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import json
import struct
import zlib
from types import SimpleNamespace

import pytest

import find_watch
import portal_catalogue_art
import task_runtime
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

KEY = "feedfacecafebeef0123456789abcdef"
SIZES = {"phone": (390, 844), "desktop": (1280, 900)}


def _png() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 3, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x20\x40\x80" * 2) * 3)) + chunk(b"IEND", b""))


class Magnets:
    kinds, tools, probe, launcher = frozenset({"magnet"}), {"magnet": "fixture"}, None, None

    def search_available(self):
        return False

    def magnet_search_available(self):
        return True

    def search_magnets(self, value, cancelled, on_source=None):
        return []


class Tmdb:
    def __init__(self):
        self.urls = []

    def __call__(self, url, timeout=None, max_bytes=None):
        self.urls.append(url)
        return json.dumps({"results": [{
            "title": "Alien", "release_date": "1979-05-25", "poster_path": "/alien_1.jpg",
            "overview": "The crew of a freighter wakes early."}]}).encode()


def _empty_library(text, limit):
    """A generator, like the real stream: the suggest route closes it early."""
    yield "results", {"groups": [], "pending_origins": []}
    yield "done", {}


@pytest.fixture(scope="module")
def browser():
    with chromium() as instance:
        yield instance


@pytest.fixture
def room(tmp_path, monkeypatch):
    room = Room([])
    runtime = task_runtime.Runtime()
    server = room.server
    room.tmdb, room.wikidata, room.posters = Tmdb(), [], []
    server.link_readiness_provider = Magnets()
    server.title_lookup_enabled = lambda: True
    server.library_search_stream = _empty_library
    server.find_lookup = lambda name: (
        [{"kind": "film", "title": "Alien", "year": 1979}] if name.lower().startswith("alie") else [])
    server.find_suggest_fetch = lambda url: room.wikidata.append(url) or {"search": [
        {"label": "Alien", "description": "1979 film by Ridley Scott"},
        {"label": "Alien Nation", "description": "American television series"}]}
    server.find_watch = find_watch.WatchService(tmp_path / "tmdb.json", http_get=room.tmdb, runtime=runtime)
    server.find_watch.set_key(KEY)
    monkeypatch.setattr(portal_catalogue_art, "candidate_art", lambda url, *a: (
        room.posters.append(url) or SimpleNamespace(data=_png(), mime="image/png")))
    yield room
    room.close()
    runtime.shutdown(0.5)


def _guest(browser, room, size):
    guest = Guest(browser, room, "Ann", SIZES[size])
    guest.bodies = []
    guest.page.on("requestfinished", lambda request: guest.bodies.append(request)
                  if "/api/find/" in request.url or "/api/search/" in request.url else None)
    guest.open("findPanel")
    return guest


def _pick_alien(guest):
    box = guest.page.locator("#findInput")
    box.press_sequentially("alie")
    option = guest.page.locator("#findSuggest [role=option]").filter(has_text="1979")
    option.first.wait_for()
    option.first.click()
    assert box.input_value() == "Alien"
    work = guest.page.locator(".find-work-details").filter(has_text="Alien (1979)")
    work.wait_for()
    return work


@pytest.mark.parametrize("size", SIZES)
def test_a_picked_suggestion_shows_the_film_with_poster_and_synopsis(browser, room, size):
    guest = _guest(browser, room, size)
    page = guest.page
    work = _pick_alien(guest)
    poster = work.locator("img")
    poster.wait_for()
    page.wait_for_function("() => [...document.querySelectorAll('.find-work-details img')]"
                           ".some(i => i.complete && i.naturalWidth > 0 && !i.hidden)")
    assert poster.get_attribute("src").startswith("/api/external/artwork?token=")
    box = poster.bounding_box()
    assert (box["width"], box["height"]) == (46, 69)
    work.locator("summary").click()
    work.get_by_text("The crew of a freighter wakes early.").wait_for()
    assert page.get_by_text("not endorsed or certified by TMDB").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll"
    assert room.posters == ["https://image.tmdb.org/t/p/w500/alien_1.jpg"]
    assert KEY not in page.content()
    for request in guest.bodies:
        assert KEY not in (request.response().body().decode("utf-8", "replace"))
    guest.assert_clean()
    assert not guest.blocked
    guest.context.close()


@pytest.mark.parametrize("size", SIZES)
def test_with_title_lookup_off_the_film_has_no_poster_and_no_poster_is_asked(browser, room, size):
    room.server.title_lookup_enabled = lambda: False
    guest = _guest(browser, room, size)
    work = _pick_alien(guest)
    guest.page.locator("#magnetSearchStatus").filter(has_text="No magnets returned").wait_for()
    assert work.locator("img").count() == 0
    tile = work.locator(".find-work-noposter").bounding_box()
    assert (tile["width"], tile["height"]) == (46, 69)  # #9016: same row height as a poster
    # "Where to watch" is documented as outside the switch; the poster search (by year) is not.
    assert not [url for url in room.tmdb.urls if "primary_release_year" in url]
    assert room.wikidata == [] and room.posters == []
    guest.assert_clean()
    guest.context.close()


def test_a_suggestion_reply_for_older_text_is_ignored(browser, room):
    guest = _guest(browser, room, "desktop")
    page, held, dropped = guest.page, [], []

    def suggest(route):
        body = json.loads(route.request.post_data)
        if body["q"] == "old":
            held.append((route.request, body["online"]))
            return
        route.fulfill(json={"ok": True, "online": False, "suggestions": [
            {"title": "Newer title", "year": 2001, "kind": "film", "source": "library"}]})

    page.route("**/api/find/suggest", suggest)
    page.on("requestfailed", lambda request: dropped.append(request))
    box = page.locator("#findInput")
    box.fill("old")
    # A pause in typing asks for local titles, then online ones; both are left unanswered here.
    wait_until(lambda: len(held) == 2, "both requests for the older text", pump=page)
    assert [online for _request, online in held] == [False, True]
    # Typing on abandons both, so neither late answer has anywhere to land.
    box.fill("new")
    wait_until(lambda: all(request in dropped for request, _online in held),
               "both older requests to be abandoned", pump=page)
    options = page.locator("#findSuggest [role=option]")
    options.filter(has_text="Newer title").wait_for()
    assert len(held) == 2
    assert options.count() == 1 and "Newer title" in options.first.inner_text()
    assert box.input_value() == "new"
    guest.context.close()
