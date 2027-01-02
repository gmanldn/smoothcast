"""Typing in Find finds things: no Enter, no false "no matches" (#10772).

A real page on a loopback room; both online searches answer from fixtures, so no provider,
peer or download is contacted. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager

import pytest

import find_extras
from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, SKIP_UNLESS_BROWSER_SMOKE]


class Searches:
    """Both online searches, one at a time each as on a real host; words listed in ``held`` wait."""

    kinds = frozenset({"magnet"})
    tools = {"magnet": "fixture"}
    probe = launcher = None

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.dropped: list[tuple[str, str]] = []
        self.held: set[str] = set()
        self.slots = {"magnet": threading.Lock(), "youtube": threading.Lock()}

    def search_available(self) -> bool:
        return True

    def magnet_search_available(self) -> bool:
        return True

    def _answer(self, source: str, value: str, cancelled, rows: list[dict]) -> list[dict]:
        from link_acquisition import LinkError

        if not self.slots[source].acquire(blocking=False):
            raise LinkError(429, "This search is busy. Try again shortly.")
        try:
            self.asked.append((source, value))
            until = time.monotonic() + 30
            while value in self.held and time.monotonic() < until:
                if cancelled():
                    self.dropped.append((source, value))
                    return []
                time.sleep(0.05)
            return rows
        finally:
            self.slots[source].release()

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        return self._answer("magnet", value, cancelled, [
            {"id": f"{n:040x}", "title": "Sintel 2010", "kind": "film", "source": "Fixture",
             "seeders": None, "seed_provenance": "unknown"} for n in range(1, 4)])

    def search_youtube(self, value, cancelled) -> list[dict]:
        return self._answer("youtube", value, cancelled, [{"id": "video000001", "title": "Sintel trailer"}])


@contextmanager
def _find(width: int = 390):
    searches, room = Searches(), Room([])
    room.server.link_readiness_provider = searches
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (width, 844))
            ann.open("findPanel")
            ann.page.wait_for_function("() => linkCapabilities.magnet_search === true")
            yield ann.page, searches
            searches.held.clear()
            assert not ann.errors and not ann.console_errors, (ann.errors, ann.console_errors)
    finally:
        searches.held.clear()
        room.close()


def _type(page, text: str) -> None:
    page.locator("#findInput").click()
    page.keyboard.type(text, delay=30)


def _hold_the_clock(page) -> None:
    """From here the test moves the page's timers, and the page counts the searches it starts."""
    page.clock.install()
    page.evaluate("""() => {
      window.searchesStarted = 0;
      document.getElementById("findInput").addEventListener("sc-find-external", () => { window.searchesStarted++; });
    }""")


def _started(page, milliseconds: int = 0) -> int:
    """The searches the page started itself, once its timers ran for *milliseconds*."""
    page.clock.run_for(milliseconds)
    return page.evaluate("() => window.searchesStarted")


@pytest.mark.parametrize("width", [390, 1280])
def test_typing_a_title_and_waiting_brings_online_results(width):
    with _find(width) as (page, searches):
        searches.held.add("Sintel")
        _type(page, "Sintel")
        line, library = page.locator("#findOnlineStatus"), page.locator("#findStatus")
        line.filter(has_text="Searching magnets and YouTube").wait_for(timeout=10000)
        assert line.is_visible()
        library.filter(has_text="Not in your shared libraries").wait_for(timeout=10000)
        searches.held.clear()
        page.locator("#magnetResults .queue-item").nth(2).wait_for(timeout=15000)
        page.locator("#youtubeResults .queue-item").first.wait_for(timeout=15000)
        line.filter(has_text="Found 3 magnet results and 1 YouTube result.").wait_for(timeout=10000)
        assert "No shared library matches" not in library.inner_text()
        _hold_the_clock(page)
        page.keyboard.type(" ")
        assert _started(page, 2000) == 0, "a space at the end changes no words"
        assert sorted(searches.asked) == [("magnet", "Sintel"), ("youtube", "Sintel")]
        assert page.locator("#magnetResults .queue-item").count() == 3
        page.keyboard.type("x")     # other words do start a search on the same clock
        assert _started(page, 2000) == 1
        wait_until(lambda: len(searches.asked) == 4, "the search for the other words", timeout=15, pump=page)


def test_smartfind_takes_over_a_search_that_just_started_by_itself():
    with _find() as (page, searches):
        searches.held.add("Sintel")
        _type(page, "Sintel")
        wait_until(lambda: len(searches.asked) == 2, "the words to be searched after the pause", timeout=15, pump=page)
        sent = []
        page.on("request", lambda request: sent.append(request.url)
                if request.url.endswith(("/api/search/youtube", "/api/search/magnets", "/api/search/magnets/stream"))
                else None)
        _hold_the_clock(page)
        page.locator("#findSubmit").click()
        assert _started(page, 2000) == 1, "SmartFind was pressed once"
        assert sent == [], "it took over the running search instead of asking again"
        searches.held.clear()
        page.locator("#findOnlineStatus").filter(
            has_text="Found 3 magnet results and 1 YouTube result.").wait_for(timeout=20000)
        assert sorted(searches.asked) == [("magnet", "Sintel"), ("youtube", "Sintel")]


def test_changing_the_words_stops_the_old_search_and_answers_the_new_one():
    with _find() as (page, searches):
        searches.held.add("Sin")
        _type(page, "Sin")
        wait_until(lambda: len(searches.asked) == 2, "the first words to be searched", timeout=15, pump=page)
        _type(page, "tel")
        wait_until(lambda: len(searches.dropped) == 2, "the first searches to stop", timeout=15, pump=page)
        page.locator("#findOnlineStatus").filter(
            has_text="Found 3 magnet results and 1 YouTube result.").wait_for(timeout=20000)
        assert sorted(searches.asked[2:]) == [("magnet", "Sintel"), ("youtube", "Sintel")]


def test_a_search_waits_for_its_turn_while_someone_else_is_searching():
    with _find() as (page, searches):
        with searches.slots["magnet"], searches.slots["youtube"]:
            _type(page, "Sintel")
            page.locator("#youtubeSearchStatus").filter(has_text="Waiting for another search").wait_for(timeout=15000)
            page.locator("#findOnlineStatus").filter(has_text="Searching magnets and YouTube").wait_for(timeout=5000)
            assert searches.asked == [], "the other person's searches still hold both places"
        page.locator("#findOnlineStatus").filter(
            has_text="Found 3 magnet results and 1 YouTube result.").wait_for(timeout=20000)
        assert sorted(searches.asked) == [("magnet", "Sintel"), ("youtube", "Sintel")]


def test_a_host_who_turned_automatic_search_off_keeps_the_button():
    assert find_extras.Features().save({"auto_search": False})
    try:
        with _find() as (page, searches):
            _type(page, "Sintel")
            page.locator("#findOnlineStatus").filter(has_text="Press SmartFind to search online").wait_for(timeout=10000)
            _hold_the_clock(page)
            page.keyboard.type("x")
            page.keyboard.press("Backspace")    # typed again, now on the test's clock
            assert _started(page, 2000) == 0, "typing alone must not search"
            assert searches.asked == []
            page.locator("#findSubmit").click()
            page.locator("#youtubeResults .queue-item").first.wait_for(timeout=15000)
            assert sorted(searches.asked) == [("magnet", "Sintel"), ("youtube", "Sintel")]
    finally:
        assert find_extras.Features().save({"auto_search": True})
