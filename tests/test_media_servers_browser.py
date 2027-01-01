"""The home's own media server on the real page: the host connects it, a guest picks and steers a film (#493)."""
from __future__ import annotations

import socket
import subprocess
import time
from types import SimpleNamespace

import pytest

import media_servers
import media_tools
import test_server_films
from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, Room, chromium
from media_servers_fake import PASSWORD, FakePlex, FakeServer, until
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


@pytest.mark.parametrize("size", [(1366, 800), (390, 844)])
def test_a_plex_server_is_connected_with_a_token(home, size):
    room, _jellyfin = home
    plex = FakePlex()
    try:
        with chromium() as browser:
            host = _join(browser, room, "Host", size, host=True)
            host.open("advancedPanel")
            page = host.page
            _select_group(page, "mediaServersPanel")
            page.locator("#mediaServersKind").select_option("plex")
            assert page.locator("#mediaServersPlexHint").is_visible() and fits(page)
            assert not page.locator("#mediaServersName").is_visible() and not page.locator("#mediaServersCode").is_visible()
            page.locator("#mediaServersAddress").fill(plex.address)
            page.locator("#mediaServersAdd").click()
            says(page, "#mediaServersStatus", "wants a token")
            page.locator("#mediaServersPassword").fill(plex.TOKEN)
            page.locator("#mediaServersAdd").click()
            says(page, "#mediaServersList", "Plex at " + plex.address)
            assert page.locator("#mediaServersPassword").input_value() == "" and plex.TOKEN not in page.content()

            guest = _join(browser, room, "Guest", size, host=False)
            page = guest.page
            guest.open("findPanel")
            page.locator("#findInput").fill("steel")
            page.wait_for_function("() => document.querySelectorAll('#serverFilms li').length === 1")
            assert [button.inner_text() for button in page.locator("#serverFilms li button").all()] == ["Add to Up Next"]
            assert page.get_by_role("button", name="Add to Up Next: Tears of Steel").is_visible() and fits(page)
            guest.assert_clean()
    finally:
        plex.close()


def test_find_offers_to_ask_a_server_again_that_was_off(home):
    room, fake = home
    room.server.media_servers.add(fake.address, "host", PASSWORD)
    fake.odd = lambda handler: handler.reply(500) or True
    with chromium() as browser:
        guest = _join(browser, room, "Guest", (390, 844), host=False)
        guest.open("findPanel")
        again = guest.page.locator("#serverFilms").get_by_role("button", name="Try again")
        again.wait_for()
        fake.odd = None
        again.click()
        says(guest.page, "#serverFilms", "Tears of Steel")
        assert again.count() == 0 and fits(guest.page)
        guest.assert_clean()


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


@pytest.fixture
def own(tmp_path, monkeypatch):
    """The real room, with a server whose film this browser opens by itself."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    film = tmp_path / "film.webm"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=navy:s=320x180:r=10:d=60",
                    "-c:v", "libvpx", "-b:v", "200k", "-g", "10", str(film)], check=True, timeout=60)
    room, fake = test_server_films.Room(tmp_path), FakeServer()
    try:
        fake.bytes, fake.words[1] = film.read_bytes(), test_server_films.SRT
        row = fake.said["film"]["Items"][0]
        row["MediaSources"][0]["Container"], row["RunTimeTicks"] = "webm", 60 * 10**7
        row["UserData"]["PlaybackPositionTicks"] = 5 * 10**7
        fake.ident = room.connect(fake)
        yield room, fake
    finally:
        room.close()
        fake.close()


def test_a_guest_adds_a_film_and_it_plays_on_a_room_screen(own):
    room, fake = own
    with chromium() as browser:
        origin = f"http://127.0.0.1:{room.served.port}"
        joined = Guest(browser, SimpleNamespace(origin=origin), "Bo", (390, 844))
        joined.open("findPanel")
        guest, errors = joined.page, joined.errors
        guest.locator("#findInput").fill("tears")
        guest.get_by_role("button", name="Add to Up Next: Tears of Steel").click()
        says(guest, "#serverFilms li", "Added to Up Next")
        assert fits(guest)

        fake.words.clear()
        joined.open("homePanel")
        guest.locator("#localPreviewDisclosure").click()
        guest.locator("#localPreviewPlay").click()
        guest.wait_for_function("()=>{const v=document.getElementById('localPreviewVideo');return v.videoWidth===320&&v.currentTime>5&&v.currentTime<20}")
        guest.locator("#localPreviewStop").click()
        fake.words[1] = test_server_films.SRT
        screen = browser.new_context().new_page()
        screen.on("pageerror", lambda error: errors.append(str(error)))
        screen.goto(origin + "/screen")
        screen.locator("#name").fill("Den")
        screen.locator("#loginSubmit").click()
        screen.locator("#startButton").click()
        screen.locator("#slate").wait_for()
        row, = room.ask("/api/screens")[1]["screens"]
        item, = room.queue()

        def order(action, **more):
            assert room.ask(f"/api/screens/{row['id']}/command", {"action": action, **more})[0] == 202
        order("play", item=item["id"])
        screen.wait_for_function("()=>video.videoWidth===320&&position()>5&&position()<20")
        order("seek", value=40)
        screen.wait_for_function("()=>position()>40.5&&captionTrack.options.length>1")
        order("pause")
        screen.wait_for_function("()=>video.paused")
        order("stop")
        screen.locator("#slate").wait_for()
        assert errors == [] and test_server_films.TOKEN not in screen.content() + guest.content()
        until(lambda: not room.servers.here._outbox)


def test_the_answer_to_a_press_survives_new_results(own):
    """People press Add while the list is still following what they type: the row they pressed is then replaced."""
    room, _fake = own
    with chromium() as browser:
        joined = Guest(browser, SimpleNamespace(origin=f"http://127.0.0.1:{room.served.port}"), "Bo", (390, 844))
        joined.open("findPanel")
        guest = joined.page
        add = guest.get_by_role("button", name="Add to Up Next: Tears of Steel")
        add.wait_for()
        guest.evaluate("document.querySelector('#serverFilms li').dataset.old='yes'")
        held = []
        guest.route("**/api/servers/queue", lambda route: held.append(route))
        add.click()
        says(guest, "#serverFilms li", "Adding…")
        guest.locator("#findInput").fill("tears")
        guest.wait_for_function("()=>{const li=document.querySelector('#serverFilms li');return li&&!li.dataset.old}")
        says(guest, "#serverFilms li", "Adding…")
        held[0].continue_()
        says(guest, "#serverFilms li", "Added to Up Next")
        assert len(room.queue()) == 1 and joined.errors == []


@pytest.mark.parametrize("comes_back", [True, False])
def test_a_converted_film_whose_server_drops_out_goes_on_or_says_why(own, tmp_path, monkeypatch, comes_back):
    room, fake = own
    monkeypatch.setattr(test_server_films.server_film_play, "READ", 0.3)
    monkeypatch.setattr(media_servers, "REST", 2.0)
    film = tmp_path / "film.mkv"                # MPEG-2, which no browser opens by itself
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=16",
                    "-c:v", "mpeg2video", "-b:v", "6M", "-g", "25", str(film)], check=True, timeout=60)
    fake.bytes, row = film.read_bytes(), fake.said["film"]["Items"][0]
    row["MediaSources"][0]["Container"], row["RunTimeTicks"] = "mkv", 16 * 10**7
    row["UserData"]["PlaybackPositionTicks"] = 0
    away, asked = [], []

    def odd(handler):
        if handler.path.partition("?")[0] == fake.film_path and not asked:
            if int(handler.headers["Range"].removeprefix("bytes=").split("-")[0]) > len(fake.bytes) * 0.4:
                away.append(1)
        if away and not (comes_back and asked):
            handler.connection.shutdown(socket.SHUT_RDWR)
            return True
        return False
    fake.odd = odd
    item = room.add(fake.ident, fake)
    # After a failure the room leaves a server alone for some seconds, and the test room's clock stands still.
    monkeypatch.setattr(test_server_films.Room, "now", property(lambda _room: time.monotonic(), lambda _room, _now: None), raising=False)
    with chromium() as browser:
        screen = browser.new_context().new_page()
        screen.goto(f"http://127.0.0.1:{room.served.port}/screen")
        screen.locator("#name").fill("Den")
        screen.locator("#loginSubmit").click()
        screen.locator("#startButton").click()
        screen.locator("#slate").wait_for()
        row, = room.ask("/api/screens")[1]["screens"]
        screen.on("request", lambda request: away and "mode=transcode" in request.url and asked.append(request.url))
        assert room.ask(f"/api/screens/{row['id']}/command", {"action": "play", "item": item})[0] == 202
        if comes_back:
            screen.wait_for_function("()=>video.ended&&position()>15", timeout=45000)
            assert screen.locator("#banner").is_hidden() and len(asked) <= 2
        else:
            says(screen, "#banner", "media server stopped answering")
            row, = room.ask("/api/screens")[1]["screens"]
            assert row["state"] == "error" and row["item"] == item and 1 < row["position"] < 15
            assert len(asked) <= 3
