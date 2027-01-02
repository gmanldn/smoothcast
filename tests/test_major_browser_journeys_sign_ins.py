"""Real pages over a restart: nobody types the PIN again, and an older page can still search (#10860).

The room server really stops and starts on the same port over the same saved sign-ins. The
searches answer from fixtures; no provider, peer or download is contacted.
Run through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

from contextlib import contextmanager

import time

import pytest

import portal
import portal_sign_ins
from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Room, chromium, wait_until
from test_major_browser_journeys_find_online import Searches

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, SKIP_UNLESS_BROWSER_SMOKE]

NEW_BUILD = "2.9.9999-aaaaaaaaaaaa"


class House:
    def __init__(self, monkeypatch, tmp_path, pin: bool) -> None:
        self.monkeypatch, self.path, self.pin = monkeypatch, tmp_path / "room-sign-ins" / "sign-ins.json", pin
        self.searches, self.loads, self.port, self.room = Searches(), [], 0, None
        self.library: list[str] = []
        page_sent = portal._Handler._public_page

        def counted(handler) -> None:
            self.loads.append(1)
            page_sent(handler)

        monkeypatch.setitem(portal._Handler._PUBLIC_GET, "page", counted)
        self.start()

    def start(self) -> None:
        real, port = portal._PortalHTTPServer.__init__, self.port

        def on_port(server, _address, *args, **kwargs):
            real(server, ("127.0.0.1", port), *args, **kwargs)

        portal._PortalHTTPServer.__init__ = on_port
        try:
            self.room = Room([])
        finally:
            portal._PortalHTTPServer.__init__ = real
        server, self.port = self.room.server, self.room.port
        kept = portal_sign_ins.SignIns(self.path, pin_required=self.pin, new_pin=portal.new_pin)
        server.pin, server.pin_required = kept.pin, self.pin
        kept.attach(server)
        server.link_readiness_provider = self.searches
        server.library_search_stream = self.library_search

    def library_search(self, text: str, _limit: int):
        self.library.append(text)
        until = time.monotonic() + 60
        while text in self.searches.held and time.monotonic() < until:
            time.sleep(0.05)
        yield "results", {"groups": [], "pending_origins": []}
        yield "done", {}

    def restart(self, *, build: str = "") -> None:
        self.room.server.sign_ins.save(self.room.server)
        self.room.close()
        if build:
            self.monkeypatch.setattr(portal, "page_build", lambda: build)
        self.start()

    def page(self, context, errors: list):
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(self.room.origin + "/", wait_until="domcontentloaded")
        return page

    def join(self, page, name: str) -> None:
        if self.pin:
            page.locator("#pin").fill(self.room.server.pin)
        page.locator("#name").fill(name)
        page.locator("#loginForm button").click()
        page.locator("#playbackHeading").wait_for(state="attached")

    def names(self) -> list[str]:
        return [person.name for person in self.room.server.room.participants.values()]


@contextmanager
def _house(monkeypatch, tmp_path, pin):
    house, errors = House(monkeypatch, tmp_path, pin), []
    try:
        with chromium() as browser:
            context = browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
            page = house.page(context, errors)
            house.join(page, "Ann")
            yield house, context, page
            assert errors == []
    finally:
        house.room.close()


PINS = pytest.mark.parametrize("pin", [True, False], ids=["with-a-PIN", "without-a-PIN"])
RENAME = "async name=>{try{await post('/api/profile',{name});return 'ok'}catch(error){return error.message}}"


@PINS
def test_two_tabs_go_on_after_a_restart_without_signing_in(monkeypatch, tmp_path, pin):
    with _house(monkeypatch, tmp_path, pin) as (house, context, page):
        errors: list = []
        other = house.page(context, errors)
        other.locator("#playbackHeading").wait_for(state="attached")
        before = [tab.evaluate("csrf") for tab in (page, other)]
        house.restart()
        for tab, token in zip((page, other), before, strict=True):
            tab.wait_for_function("token=>!!csrf&&csrf!==token", arg=token, timeout=40000)
            assert tab.locator("#login").is_hidden()
        assert house.names() == ["Ann"] and errors == []
        for tab, name in ((page, "Anna"), (other, "Annie")):
            assert tab.evaluate(RENAME, name) == "ok"
            assert house.names() == [name]


@PINS
def test_a_search_that_a_restart_interrupts_is_made_once_more(monkeypatch, tmp_path, pin):
    with _house(monkeypatch, tmp_path, pin) as (house, _context, page):
        page.locator('nav a[href="#findPanel"]').first.click()
        page.wait_for_function("() => linkCapabilities.magnet_search === true")
        house.searches.held.add("Sintel")
        page.locator("#findInput").fill("Sintel")
        once = [("magnet", "Sintel"), ("youtube", "Sintel")]
        wait_until(lambda: sorted(house.searches.asked) == once and house.library == ["Sintel"],
                   "all three searches to be under way", timeout=20, pump=page)
        before = page.evaluate("csrf")
        house.restart()
        page.wait_for_function("token=>!!csrf&&csrf!==token", arg=before, timeout=40000)
        house.searches.held.clear()     # the old host's searches end now, unheard
        page.locator("#magnetResults .queue-item").nth(2).wait_for(timeout=40000)
        page.locator("#youtubeResults .queue-item").first.wait_for(timeout=40000)
        page.locator("#findOnlineStatus").filter(
            has_text="Found 3 magnet results and 1 YouTube result.").wait_for(timeout=20000)
        wait_until(lambda: len(house.library) == 2, "the library search", timeout=20, pump=page)
        page.evaluate("() => refresh()")    # one more answer from the room changes nothing
        page.wait_for_function("() => !statusRequest")
        assert sorted(house.searches.asked) == sorted(once * 2) and house.library == ["Sintel"] * 2
        assert page.locator("#login").is_hidden() and house.names() == ["Ann"]


@PINS
def test_a_page_with_a_chosen_file_searches_after_an_update_and_refreshes_later(monkeypatch, tmp_path, pin):
    film = tmp_path / "held.mp4"
    film.write_bytes(b"\0" * 2048)
    with _house(monkeypatch, tmp_path, pin) as (house, _context, page):
        page.locator('nav a[href="#findPanel"]').first.click()
        page.wait_for_function("() => linkCapabilities.magnet_search === true")
        page.locator("#videoFile").set_input_files(str(film))
        loads = len(house.loads)
        house.restart(build=NEW_BUILD)
        page.locator("#findInput").fill("Sintel")
        page.locator("#findInput").press("Enter")
        page.locator("#magnetResults .queue-item").nth(2).wait_for(timeout=40000)
        page.locator("#youtubeResults .queue-item").first.wait_for(timeout=20000)
        assert sorted(house.searches.asked) == [("magnet", "Sintel"), ("youtube", "Sintel")]
        assert page.evaluate("document.getElementById('videoFile').files[0].name") == "held.mp4"
        assert len(house.loads) == loads and house.names() == ["Ann"]
        assert page.evaluate(RENAME, "Eve") != "ok" and house.names() == ["Ann"]

        # Without the file nothing holds the refresh: one refresh, and the full session is back.
        page.evaluate("document.getElementById('videoFile').value=''")
        wait_until(lambda: len(house.loads) == loads + 1, "the page to refresh", timeout=15, pump=page)
        page.wait_for_function("build=>typeof PAGE_BUILD!=='undefined'&&PAGE_BUILD===build&&!!csrf", arg=NEW_BUILD)
        assert page.locator("#login").is_hidden()
        assert page.evaluate(RENAME, "Anna") == "ok" and house.names() == ["Anna"]


@PINS
def test_an_older_page_that_is_signed_out_offers_a_refresh(monkeypatch, tmp_path, pin):
    film = tmp_path / "held.mp4"
    film.write_bytes(b"\0" * 2048)
    with _house(monkeypatch, tmp_path, pin) as (house, _context, page):
        page.locator('nav a[href="#findPanel"]').first.click()
        page.wait_for_function("() => linkCapabilities.magnet_search === true")
        page.locator("#videoFile").set_input_files(str(film))
        house.room.server.sign_ins._delete()
        house.room.server.sign_ins.save = lambda _server: False
        house.restart(build=NEW_BUILD)
        page.locator("#findInput").fill("Sintel")
        page.locator("#findInput").press("Enter")
        page.locator("#findOnlineStatus").filter(has_text="Refresh this page").wait_for(timeout=40000)
        refresh = page.locator("#findRefresh")
        assert refresh.is_visible() and refresh.bounding_box()["height"] >= 44
        assert house.searches.asked == [] and house.names() == []
        assert page.evaluate("document.getElementById('videoFile').files[0].name") == "held.mp4"


def test_a_removed_guest_does_not_rejoin_by_itself_after_a_restart(monkeypatch, tmp_path):
    with _house(monkeypatch, tmp_path, False) as (house, _context, page):
        page.evaluate("roomEvents.stop()")
        server = house.room.server
        assert server.revoke_participant(next(iter(server.room.participants))) == 1
        house.restart()
        # The page shows this form only after it has decided not to join by itself.
        page.locator("#login").wait_for(state="visible", timeout=40000)
        assert house.names() == []
        page.locator("#name").fill("Ann")
        page.locator("#loginForm button").click()
        wait_until(lambda: house.names() == ["Ann"], "Ann to join again by hand", timeout=15, pump=page)
