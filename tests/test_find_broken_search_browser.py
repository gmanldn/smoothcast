"""#10332 Find: a search that breaks part-way says why and keeps what had already arrived.

Headless browser over the production room page and the real stream routes; only the sources are fakes.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium
from test_find_movies_first_browser import Provider, _videos

expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

ROW = {"id": "a" * 40, "title": "Open film download", "kind": "film",
       "magnet": "magnet:?xt=urn:btih:" + "a" * 40}
FILM = {"id": "qh:" + "a" * 32, "key": "qh:" + "a" * 32, "title": "Shared open film", "kind": "video",
        "copies": [{"origin": "local", "online": True}]}


class Breaks(Provider):
    def search_magnets(self, value, cancelled, on_source=None):
        on_source("fixture", [ROW])
        raise RuntimeError("/home/someone/secret.sock is broken")


def _whole(text, limit):
    yield "results", {"groups": [], "pending_origins": []}
    yield "done", {}


def _broken(text, limit):
    yield "results", {"groups": [{"type": "videos", "items": [FILM]}], "pending_origins": []}
    raise ConnectionResetError("/home/someone/secret.sock was reset")


def _find(room, browser):
    ann = Guest(browser, room, "Ann", (1280, 800))
    ann.open("findPanel")
    ann.page.route("**/api/search/youtube", _videos)
    return ann


def test_a_broken_download_search_says_why_and_keeps_its_rows():
    room = Room([])
    room.server.link_readiness_provider = Breaks()
    room.server.library_search_stream = _whole
    try:
        with chromium() as browser:
            ann = _find(room, browser)
            ann.page.locator("#findInput").fill("open film")
            ann.page.locator("#magnetSearch").click()
            expect(ann.page.locator("#magnetLiveSummary")).to_contain_text(
                "Something went wrong on the SmoothCast computer, so this search stopped early.", timeout=20000)
            expect(ann.page.get_by_text("Open film download").first).to_be_visible()
            assert "secret" not in ann.page.locator("body").inner_text()
            ann.assert_clean()
    finally:
        room.close()


def test_a_broken_library_search_says_why_and_keeps_its_rows():
    room = Room([])
    room.server.link_readiness_provider = Provider()
    room.server.library_search_stream = _broken
    try:
        with chromium() as browser:
            ann = _find(room, browser)
            searches = []
            ann.page.on("request", lambda r: searches.append(r.url) if "/api/search/stream" in r.url else None)
            ann.page.locator("#findInput").fill("shared")
            said = ann.page.get_by_text("SmoothCast lost a connection this search needed. Search again.")
            expect(said).to_be_visible(timeout=20000)
            expect(ann.page.get_by_text("Shared open film").first).to_be_visible()
            count = len(searches)
            ann.page.wait_for_timeout(4000)
            assert len(searches) == count  # the browser does not reconnect and search again by itself
            ann.assert_clean()
    finally:
        room.close()
