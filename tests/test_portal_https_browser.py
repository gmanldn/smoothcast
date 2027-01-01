"""A phone's browser on the room's HTTPS address: sign-in, live page, film, microphone (#340)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import media_tools
import paths
import portal_https
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_portal_screens_http import PIN, Rig

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

FILES = Path(__file__).resolve().parent / "fixtures" / "room_https"
NAME = "tv.home.test"
# SHA-256 of the fixture's public key: this browser trusts that one key and nothing else.
TRUSTED = "o8Ik/Io3WTfT6+pjfrILv+ujlMt7UwZIB7wVgqEZpTA="
MICROPHONE = ("async()=>{if(!navigator.mediaDevices)return 'none';"
              "const s=await navigator.mediaDevices.getUserMedia({audio:true});"
              "const live=s.getAudioTracks()[0].readyState;s.getTracks().forEach(t=>t.stop());return live}")


@pytest.fixture
def room(tmp_path, monkeypatch):
    (tmp_path / "https").mkdir()
    for name in ("cert.pem", "key.pem"):
        shutil.copyfile(FILES / name, tmp_path / "https" / name)
        os.chmod(tmp_path / "https" / name, 0o600)
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(portal_https, "_look_up", lambda *_args: None)
    rig = Rig(tmp_path)
    listener = portal_https.attach(SimpleNamespace(server=rig.server), {"SMOOTHCAST_HTTPS_PORT": "0"})
    assert listener is not None
    try:
        yield SimpleNamespace(rig=rig, listener=listener, secure=f"https://{NAME}:{listener.port}",
                              plain=f"http://{rig.host}", files=tmp_path)
    finally:
        listener.shutdown()
        listener.server_close()
        rig.close()


@pytest.fixture
def browser(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)     # the invented name must never leave this computer
    with chromium((f"--host-resolver-rules=MAP {NAME} 127.0.0.1", f"--ignore-certificate-errors-spki-list={TRUSTED}",
                        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream")) as started:
        yield started


def sign_in(page, address):
    page.goto(address + "/screen")
    page.locator("#name").fill("Phone")
    page.locator("#pin").fill(PIN)
    page.locator("#loginSubmit").click()
    page.locator("#startButton").click()
    page.locator("#slate").wait_for()


def test_a_film_plays_and_the_microphone_opens(room, browser, tmp_path):
    film = tmp_path / "source.webm"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=10:d=12",
                    "-c:v", "libvpx", "-b:v", "300k", "-g", "10", str(film)], check=True, timeout=60)
    item = room.rig.add("Film.webm", film.read_bytes())
    page = browser.new_page(viewport={"width": 390, "height": 844})
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("request", lambda request: problems.append(request.url) if request.url.startswith("http:") else None)
    sign_in(page, room.secure)
    assert page.evaluate(MICROPHONE) == "live"
    cookie, csrf = room.rig.login("Host")
    _status, listed = room.rig.json("GET", "/api/screens", cookie=cookie)
    room.rig.request("POST", f"/api/screens/{listed['screens'][0]['id']}/command", {"action": "play", "item": item},
                     cookie=cookie, csrf=csrf)
    page.wait_for_function("()=>video.readyState>1&&video.currentTime>0.5")
    page.evaluate("new Promise(done=>{video.onseeked=done;video.currentTime=9})")
    page.wait_for_function("()=>video.currentTime>9.3")
    assert problems == []


def test_the_room_page_stays_live(room, browser):
    page = browser.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("request", lambda request: problems.append(request.url) if request.url.startswith("http:") else None)
    page.goto(room.secure + "/")
    page.locator("#name").fill("Phone")
    page.locator("#pin").fill(PIN)
    page.locator("#login button[type=submit]").click()
    page.locator("#homeHeading").wait_for()
    room.rig.add("Added while the page is open.webm", b"x")
    page.get_by_text("Added while the page is open").first.wait_for(state="attached")
    assert page.evaluate("navigator.serviceWorker.ready.then(r=>r.active!==null)")
    assert problems == []


def test_turning_https_on_leaves_the_plain_room_usable_in_the_same_browser(room, browser):
    """Cookies ignore ports: under one shared name the Secure cookie would refuse the plain sign-in."""
    phone = browser.new_context()
    plain = room.plain.replace("127.0.0.1", NAME)
    room.rig.server._allowed_hosts.add(plain.removeprefix("http://"))
    first, second = phone.new_page(), phone.new_page()
    sign_in(first, room.secure)
    sign_in(second, plain)
    for page in (first, second):            # each still holds its own sign-in
        assert page.evaluate("fetch('/api/session').then(r=>r.status)") == 200
    assert second.evaluate(MICROPHONE) == "none"        # why HTTPS exists at all
    assert {cookie["name"] for cookie in phone.cookies()} == {portal_https.COOKIE, "sc_portal_session"}
