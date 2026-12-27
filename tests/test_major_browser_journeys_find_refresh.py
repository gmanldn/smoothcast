"""#9428/#9443/#10102/#10107: streamed Find refresh and held rows in a real headless browser.

The real ``CommandProvider.search_magnets`` answers the real progressive route; only
the host's addons (registry and lane), the source policy and the tracker work are
replaced, so no catalogue, peer or download is contacted. Every later search is made
by a guest with a fresh page, so a row it sees can only have come from the host.
Run through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

import threading

import pytest

import link_acquisition as la
import magnet_cache
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SILENT = "Incomplete search: Your addons did not answer. Try again shortly."
BUSY = "Incomplete search: Magnet search is busy. Try again shortly."
PARTIAL = "Incomplete search: one of the addons did not answer."


def _row(n: int, title: str) -> dict:
    return {"id": f"{n:040x}", "title": title, "kind": "film", "source": "Fixture addon",
            "seeders": None, "seed_provenance": "unknown"}


OLD = _row(1, "Sintel 2010")
NEW = _row(2, "Sintel 2012")
LIVE = _row(3, "Sintel 2013")


class Addons:
    """What the host's addons answer next; ``release`` holds a reply in flight."""

    def __init__(self) -> None:
        self.answer: tuple[list[dict], bool] = ([OLD], True)
        self.release = threading.Event()
        self.release.set()
        self.asked = 0
        self.live: list[dict] = []   # rows an addon reports before the whole search ends

    def lane(self, on_source):
        def join():
            self.asked += 1
            if self.live and on_source is not None:
                on_source("Fixture addon", [dict(row) for row in self.live])
            assert self.release.wait(15), "test never released the addons"
            rows, complete = self.answer
            return [dict(row) for row in rows], complete
        return join


class Provider(la.CommandProvider):
    """The production search over fake addons; the machine's tools are never looked for."""

    def __init__(self) -> None:
        self.kinds = frozenset({"magnet"})
        self.tools = {"magnet": "fixture"}
        self.probe = None
        self.launcher = self.search_curl = "fixture"
        self.playback_state = None

    def search_available(self) -> bool:
        return False

    def magnet_search_available(self) -> bool:
        return True


@pytest.fixture
def addons(monkeypatch, tmp_path):
    fake = Addons()
    addon = {"url": "https://streams.example.org/manifest.json", "on": True, "manifest": {
        "id": "x", "name": "Fixture", "version": "", "search": [],
        "stream": {"types": ["movie"], "prefixes": []}}}
    policy = dict(la.magnet_sources.DEFAULT_POLICY, trackers=[])
    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache())
    monkeypatch.setattr(la.stremio_addons.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(la.stremio_addons.Registry, "active", lambda self: [addon])
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(policy))
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: None)
    monkeypatch.setattr(la.CommandProvider, "_addon_lane", lambda self, text, rows, cancelled, on_source, cap: fake.lane(on_source))
    yield fake
    fake.release.set()


def _room() -> Room:
    room = Room([])
    room.server.link_readiness_provider = Provider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    return room


def _ask(browser, room: Room, name: str, width: int = 390) -> Guest:
    """A guest who has never seen a result asks for the title."""
    guest = Guest(browser, room, name, (width, 844))
    guest.open("findPanel")
    guest.page.locator("#findInput").fill("Sintel")
    guest.page.locator("#magnetSearch").click()
    return guest


def _titles(guest: Guest) -> list[str]:
    """Every result title on screen: the final groups and the in-flight stream list."""
    return guest.page.locator(
        "#magnetResults .queue-item strong, .find-progress-results:not([hidden]) .queue-item strong"
    ).all_inner_texts()


def _shows(guest: Guest, titles: list[str]) -> None:
    wait_until(lambda: _titles(guest) == titles, f"rows {titles}", pump=guest.page)


def _status(guest: Guest, text: str) -> str:
    status = guest.page.locator("#magnetSearchStatus")
    status.filter(has_text=text).wait_for(timeout=8000)
    return status.inner_text()


@pytest.mark.parametrize("width", [320, 1440])
def test_a_repeat_search_streams_held_rows_first_and_then_the_fresh_answer(addons, width):
    room = _room()
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann", width)
            _shows(ann, [OLD["title"]])
            addons.answer = ([NEW], True)
            addons.release.clear()
            ben = _ask(browser, room, "Ben", width)
            _shows(ben, [OLD["title"]])
            wait_until(lambda: addons.asked == 2, "the addons to be asked again", pump=ben.page)
            addons.release.set()
            _shows(ben, [NEW["title"]])
            assert "Incomplete search" not in _status(ben, "1 magnet result.")
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("case", ["silent", "busy", "partial"])
def test_a_refresh_that_did_not_finish_is_marked_incomplete_and_says_why(addons, case):
    room = _room()
    held_slot = False
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann")
            _shows(ann, [OLD["title"]])
            if case == "busy":
                la._take_search_slot()
                held_slot = True
            else:
                addons.answer = ([], False) if case == "silent" else ([NEW], False)
            ben = _ask(browser, room, "Ben")
            note = {"silent": SILENT, "busy": BUSY, "partial": PARTIAL}[case]
            status = _status(ben, note)
            _shows(ben, [NEW["title"] if case == "partial" else OLD["title"]])
            assert "1 magnet result." in status and "Copy a magnet" in status, status
            if case != "partial":
                assert PARTIAL not in status, "busy and silent are not one addon's failure"
            assert addons.asked == (1 if case == "busy" else 2)
            assert ben.http_errors == []
            ben.assert_clean()
    finally:
        if held_slot:
            la._release_search_slot()
        room.close()


def test_a_complete_empty_refresh_stops_the_older_answer_being_replayed(addons):
    room = _room()
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann")
            _shows(ann, [OLD["title"]])
            addons.answer = ([], True)
            ben = _ask(browser, room, "Ben")
            _status(ben, "No magnets returned.")
            _shows(ben, [])
            addons.release.clear()
            addons.live = [LIVE]
            cat = _ask(browser, room, "Cat")
            # The stream is ordered and held rows are sent before the addons are asked,
            # so once the live row is on screen a held one would be there too.
            _shows(cat, [LIVE["title"]])
            addons.release.set()
            _status(cat, "No magnets returned.")
            assert _titles(cat) == []
            ben.assert_clean()
            cat.assert_clean()
    finally:
        room.close()
