"""A guest searches on a page the host has replaced: one refresh, then the results (#3155).

The host refuses the searches of the page that was already open with its own real 409. Only
the search routes are refused, so nothing else on the page can cause the refresh being
counted. The searches answer from fixtures; no provider, peer or download is contacted.
Run through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest

import portal
from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, SKIP_UNLESS_BROWSER_SMOKE]

WORDS = "Sintel"
MAGNET, YOUTUBE = "/api/search/magnets/stream", "/api/search/youtube"


class Searches:
    """Answers both online searches and says which page loads are out of date."""

    kinds = frozenset({"magnet"})
    tools = {"magnet": "fixture"}
    probe = launcher = None

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.refused: list[str] = []
        self.loads = 0
        self.on_refusal = lambda: None
        self.stale_loads = 1     # how many document loads the host treats as out of date
        self.hold_youtube = threading.Event()
        self.hold_youtube.set()

    def search_available(self) -> bool:
        return True

    def magnet_search_available(self) -> bool:
        return True

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        self.asked.append(("magnet", value))
        return [{"id": f"{1:040x}", "title": "Sintel 2010", "kind": "film", "source": "Fixture",
                 "seeders": None, "seed_provenance": "unknown"}]

    def search_youtube(self, value, cancelled) -> list[dict]:
        self.asked.append(("youtube", value))
        return [{"id": "video000001", "title": "Sintel trailer"}]


@contextmanager
def _guest(monkeypatch, *, host: bool = False):
    searches, room = Searches(), Room([])
    compatible = portal._Handler._client_compatible

    def judged(handler) -> bool:
        path = handler._path()
        if path in (MAGNET, YOUTUBE) and searches.loads <= searches.stale_loads:
            if path == YOUTUBE:
                searches.hold_youtube.wait(15)
            searches.refused.append(path)
            searches.on_refusal()
            handler.headers.replace_header("X-SmoothCast-Client-Build", "2.8.0-000000000000")
        return compatible(handler)

    monkeypatch.setattr(portal._Handler, "_client_compatible", judged)
    room.server.link_readiness_provider = searches
    page_sent = portal._Handler._public_page

    def counted(handler) -> None:  # counted before the page can ask for anything
        searches.loads += 1
        page_sent(handler)

    monkeypatch.setitem(portal._Handler._PUBLIC_GET, "page", counted)
    room.server.is_host_client = lambda client: host
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.page.wait_for_function("host => lastRoom?.can_rename === host", arg=host)
            assert searches.loads == 1
            ann.open("findPanel")
            yield ann, room, searches
            searches.hold_youtube.set()
            assert not ann.errors and not ann.console_errors, (ann.errors, ann.console_errors)
    finally:
        searches.hold_youtube.set()
        room.close()


def _search(ann: Guest) -> None:
    ann.page.locator("#findInput").fill(WORDS)
    ann.page.locator("#findInput").press("Enter")


def _results(ann: Guest) -> None:
    ann.page.locator("#magnetResults .queue-item strong").filter(has_text="Sintel 2010").wait_for(timeout=15000)
    ann.page.locator("#youtubeResults .queue-item strong").filter(has_text="Sintel trailer").wait_for(timeout=15000)


def _settled(ann: Guest, searches: Searches, loads: int) -> None:
    ann.page.wait_for_timeout(2500)  # negative hold: a second refresh would arrive within its 1 s watch
    assert searches.loads == loads
    assert ann.page.evaluate("sessionStorage.getItem('sc_reload_draft_v1')") is None
    assert WORDS not in ann.page.url and ann.page.url.endswith("#findPanel")


@pytest.mark.parametrize("host", [False, True], ids=["guest", "host"])
def test_the_results_arrive_after_exactly_one_refresh(monkeypatch, host):
    with _guest(monkeypatch, host=host) as (ann, room, searches):
        searches.hold_youtube.clear()  # still out when the Magnet refusal refreshes the page
        _search(ann)
        wait_until(lambda: searches.loads == 2, "the page to refresh", timeout=15, pump=ann.page)
        searches.hold_youtube.set()
        _results(ann)
        _settled(ann, searches, 2)
        assert sorted(searches.asked) == [("magnet", WORDS), ("youtube", WORDS)]
        assert ann.page.locator("#findInput").input_value() == WORDS
        assert ann.page.locator("#findSuggest:not([hidden])").count() == 0


def test_a_host_that_stays_out_of_date_refreshes_the_page_once_only(monkeypatch):
    with _guest(monkeypatch) as (ann, room, searches):
        searches.stale_loads = 1000
        _search(ann)
        ann.page.locator("#magnetSearchStatus").filter(has_text="Search again in a moment").wait_for(
            state="attached", timeout=15000)
        ann.page.locator("#youtubeSearchStatus").filter(has_text="Search again in a moment").wait_for(timeout=15000)
        _settled(ann, searches, 2)
        assert searches.asked == [] and len(searches.refused) <= 4


def test_a_guest_who_must_sign_in_again_gets_the_search_only_afterwards(monkeypatch):
    with _guest(monkeypatch) as (ann, room, searches):
        page = ann.page
        # The restarted host has a House PIN and knows none of the old sessions.
        def restarted() -> None:
            room.server.pin, room.server.pin_required = "123456", True  # the page asks for six digits
            room.server._sessions.clear()
        searches.on_refusal = restarted
        _search(ann)
        page.locator("#pin").wait_for(state="visible", timeout=20000)
        assert searches.loads == 2 and searches.asked == []
        page.locator("#name").fill("Ann")
        page.locator("#pin").fill("123456")
        page.locator("#loginForm button").click()
        _results(ann)
        _settled(ann, searches, 2)


def test_a_typed_list_is_kept_and_the_refresh_waits_for_it(monkeypatch):
    with _guest(monkeypatch) as (ann, room, searches):
        page = ann.page
        # The other typed fields the page guards by where they are, not by name.
        assert page.evaluate("!!document.querySelector('#advancedPanel input#displayName')")
        page.locator("#findLists > summary").click()
        page.locator("#findListText").fill("A film I typed")
        _search(ann)
        page.locator("#magnetSearchStatus").filter(has_text="refreshes by itself when").wait_for(
            state="attached", timeout=15000)
        page.wait_for_timeout(2500)  # negative hold: the page must not refresh over the typed list
        assert searches.loads == 1 and page.locator("#findListText").input_value() == "A film I typed"
        page.locator("#findListText").fill("")
        _results(ann)
        _settled(ann, searches, 2)


def test_an_update_waits_for_a_pasted_share_link_and_keeps_the_library_tab_and_filters(monkeypatch):
    with _guest(monkeypatch, host=True) as (ann, room, searches):
        page = ann.page
        assert page.evaluate("scHasDrafts()") is False  # the untouched forms hold nothing back
        ann.open("mediaPanel")
        page.locator("#mediaTabPictures").click()
        page.locator("#mediaSort").select_option("size-desc")
        page.locator("#mediaAvailability").select_option("ready")
        page.evaluate("document.getElementById('smartShareImportUrl').value='http://192.0.2.7/private-token'")
        assert page.evaluate("flipForward()") is False and searches.loads == 1
        page.evaluate("scSaveDrafts();document.getElementById('smartShareImportUrl').value=''")
        assert "private-token" not in page.evaluate("JSON.stringify({...sessionStorage,...localStorage})")
        page.evaluate("void flipForward()")
        wait_until(lambda: searches.loads == 2, "the page to refresh", timeout=15, pump=page)
        page.locator("#mediaTabPictures[aria-selected=true]").wait_for(timeout=15000)
        assert page.locator("#mediaSort").input_value() == "size-desc"
        assert page.locator("#mediaAvailability").input_value() == "ready"
