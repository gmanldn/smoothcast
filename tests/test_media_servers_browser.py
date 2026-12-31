"""The home's own media server on the real page: the host connects it, a guest picks and steers a film (#493)."""
from __future__ import annotations

import time

import pytest

import media_servers
from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Room, chromium
from media_servers_fake import PASSWORD, FakeServer
from test_major_browser_journeys_settings import _join, _select_group

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, SKIP_UNLESS_BROWSER_SMOKE]


@pytest.fixture
def home(tmp_path):
    room, fake = Room([]), FakeServer()
    room.server.media_servers = media_servers.MediaServers(tmp_path / "media-servers.json")
    yield room, fake
    room.close()
    fake.close()


def says(page, where, words):
    page.wait_for_function("([where, words]) => (document.querySelector(where)?.innerText || '').includes(words)",
                           arg=[where, words], timeout=15000)


def fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def connect(page, fake, password=PASSWORD):
    page.locator("#mediaServersAddress").fill(fake.address)
    page.locator("#mediaServersName").fill("host")
    page.locator("#mediaServersPassword").fill(password)
    page.locator("#mediaServersAdd").click()


@pytest.mark.parametrize("size", [(1366, 800), (390, 844)])
def test_the_host_connects_a_server_and_a_guest_plays_from_it(home, size):
    room, fake = home
    with chromium() as browser:
        host = _join(browser, room, "Host", size, host=True)
        host.open("advancedPanel")
        page = host.page
        _select_group(page, "mediaServersPanel")
        connect(page, fake, "wrong")
        says(page, "#mediaServersStatus", "did not match")
        connect(page, fake)
        says(page, "#mediaServersList", fake.address)
        assert page.locator("#mediaServersPassword").input_value() == "" and fits(page)

        guest = _join(browser, room, "Guest", size, host=False)
        page = guest.page
        assert not page.locator("#mediaServersPanel").is_visible()
        guest.open("findPanel")
        films = page.locator("#serverFilms li")
        films.first.wait_for()
        assert films.count() == len(fake.said["latest"]["Items"])
        page.locator("#findInput").fill("tears")
        page.wait_for_function("() => document.querySelectorAll('#serverFilms li').length === 1")

        ready, fake.said = fake.said, {**fake.said, "sessions_idle": []}
        page.get_by_role("button", name="Choose where to play Tears of Steel").click()
        says(page, "#serverFilms li", "No app is connected")
        fake.said = ready
        page.get_by_role("button", name="Choose where to play Tears of Steel").click()
        page.locator("#serverFilms li button", has_text="Lounge test app").click()
        steer = page.locator("#serverNow button")
        for word, order in (("Pause", "Playing/Pause"), ("Resume", "Playing/Unpause"),
                            ("Forward 30 s", "Playing/Seek"), ("Stop", "Playing/Stop")):
            steer.filter(has_text=word).click(timeout=15000)
            says(page, "#serverNow", {"Pause": "Paused on", "Resume": "Playing on"}.get(word, ""))
            deadline = time.monotonic() + 15
            while fake.told()[-1][0] != order and time.monotonic() < deadline:
                page.evaluate("() => new Promise(requestAnimationFrame)")
            assert fake.told()[-1][0] == order
        page.wait_for_function("() => !document.getElementById('serverNow').children.length", timeout=15000)
        assert fits(page)
        guest.assert_clean()
        assert host.http_errors == ["POST /api/settings/servers -> 400"] and not host.errors + host.console_errors


def test_a_guest_reads_why_there_are_no_films_and_the_host_can_mend_it(home):
    room, fake = home
    with chromium() as browser:
        host = _join(browser, room, "Host", (1366, 800), host=True)
        host.open("advancedPanel")
        _select_group(host.page, "mediaServersPanel")
        connect(host.page, fake)
        says(host.page, "#mediaServersList", fake.address)
        fake.odd = lambda handler: handler.reply(401) or True
        guest = _join(browser, room, "Guest", (390, 844), host=False)
        guest.open("findPanel")
        says(guest.page, "#serverFilms", "The host can sign in again in Settings")
        fake.odd = None
        connect(host.page, fake)
        says(host.page, "#mediaServersStatus", "Connected")
        guest.page.locator("#findInput").fill("tears")
        says(guest.page, "#serverFilms", "Tears of Steel")
        fake.http.shutdown()
        fake.http.server_close()
        guest.page.locator("#findInput").fill("tear")
        says(guest.page, "#serverFilms", "not answering")
        host.page.locator("#mediaServersList button").click()
        says(host.page, "#mediaServersStatus", "no longer shown")
        assert not guest.errors + guest.console_errors


def test_quick_connect_shows_the_code_and_finishes_by_itself(home):
    room, fake = home
    with chromium() as browser:
        host = _join(browser, room, "Host", (1366, 800), host=True)
        host.open("advancedPanel")
        _select_group(host.page, "mediaServersPanel")
        host.page.locator("#mediaServersAddress").fill(fake.address)
        host.page.locator("#mediaServersCode").click()
        says(host.page, "#mediaServersStatus", fake.said["quick_start"]["Code"])
        fake.code_typed = True
        says(host.page, "#mediaServersList", fake.address)
        host.assert_clean()
