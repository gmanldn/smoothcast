"""The song's speed on ``/screen``, and the room's page on a phone as its remote (#9594)."""
from __future__ import annotations

import subprocess

import pytest

import media_tools
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_portal_screens_http import PIN, Rig

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

WORDS = "".join(f"[00:{4 * n + 1:02d}.00]Line number {n}\n" for n in range(9))


@pytest.fixture(scope="module")
def song(tmp_path_factory):
    path = tmp_path_factory.mktemp("song") / "Song.webm"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=navy:s=320x180:r=10:d=40",
                    "-f", "lavfi", "-i", "sine=220:d=40", "-c:v", "libvpx", "-b:v", "100k", "-g", "10", "-c:a", "libopus",
                    str(path)], check=True, timeout=60)
    return path.read_bytes()


@pytest.fixture
def party(tmp_path, song):
    """A screen with a song of two in the queue on it, and a guest's phone in the same room."""
    rig = Rig(tmp_path)
    try:
        with chromium() as browser:
            errors: list[str] = []
            pages = []
            for size in ({"width": 1280, "height": 720}, {"width": 390, "height": 844}):
                page = browser.new_context(viewport=size).new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                pages.append(page)
            screen, phone = pages
            screen.goto(f"http://{rig.host}/screen")
            screen.locator("#name").fill("Den")
            screen.locator("#pin").fill(PIN)
            screen.locator("#loginSubmit").click()
            screen.locator("#startButton").click()
            screen.locator("#slate").wait_for()
            items = [rig.add(name, song) for name in ("One.webm", "Two.webm")]
            (tmp_path / "One.lrc").write_text(WORDS)
            cookie, csrf = rig.login("Host")
            here = screen.evaluate("screenId")
            rig.request("POST", f"/api/screens/{here}/command", {"action": "play", "item": items[0], "follow": True}, cookie=cookie, csrf=csrf)
            screen.wait_for_function("()=>current?.title==='One.webm'&&video.currentTime>0")
            phone.goto(f"http://{rig.host}/")
            phone.locator("#name").fill("Guest")
            phone.locator("#pin").fill(PIN)
            phone.locator("#pin").press("Enter")
            phone.evaluate("location.hash='#screensPanel'")
            phone.locator("#screensList .screen-song summary").click()
            screen.items, screen.rig = items, rig
            screen.play = lambda item: rig.request(
                "POST", f"/api/screens/{here}/command", {"action": "play", "item": item, "follow": True}, cookie=cookie, csrf=csrf)
            yield screen, phone
            assert errors == []
    finally:
        rig.close()


def shows(phone, setting, text):
    phone.locator(f"#screensList [data-setting={setting}] output", has_text=text).wait_for()


def press(phone, name):
    phone.locator("#screensList .screen-song").get_by_role("button", name=name).click()


def test_a_phone_changes_the_speed_at_once_and_the_song_does_not_start_again(party):
    screen, phone = party
    screen.evaluate("video.currentTime=10")
    screen.evaluate("starts=0;video.addEventListener('loadstart',()=>starts++)")
    for _press in range(4):
        press(phone, "Slower")
    shows(phone, "speed", "80 % speed")
    screen.wait_for_function("()=>video.playbackRate===.8")
    assert screen.locator("#songSpeed").text_content() == "80 % speed"
    assert screen.evaluate("[starts,video.currentTime>10,video.preservesPitch]") == [0, True, True]
    screen.evaluate("songFaster.click()")       # somebody at the screen itself
    shows(phone, "speed", "85 % speed")


def test_a_phone_moves_the_words_once_there_are_some(party):
    screen, phone = party
    assert not phone.locator("#screensList [data-setting=words]").is_visible()
    screen.locator("#karaokeOpen").click()
    screen.locator("#karaokeFind").click()
    shows(phone, "words", "Words as written")
    press(phone, "Words later")
    press(phone, "Words later")
    shows(phone, "words", "0.5 s later")
    screen.wait_for_function("()=>scSinging().delay===.5")


def test_the_words_of_a_song_that_is_ready_come_unasked(party, tmp_path):
    screen, _phone = party
    looked: list[str] = []
    screen.on("request", lambda request: looked.append(request.url) if "/lyrics" in request.url else None)
    one, two = screen.items
    shown = "()=>current?.title===%r&&!karaokeView.hidden&&karaokeLine.textContent.startsWith('Line number')"
    (tmp_path / "Two.lrc").write_text(WORDS)
    screen.rig.server.sung = {str(tmp_path / "Two.webm")}
    screen.play(two)
    screen.wait_for_function(shown % "Two.webm")
    # Words taken off the screen stay off while this song plays, also after a jump.
    screen.locator("#karaokeOpen").click()
    screen.locator("#karaokeClear").click()
    screen.evaluate("video.currentTime=20")
    screen.wait_for_function("()=>video.currentTime>20.5")
    assert screen.evaluate("karaokeView.hidden") and len(looked) == 1
    screen.play(one)  # nobody made this one ready: its words are not looked for
    screen.wait_for_function("()=>current?.title==='One.webm'&&video.currentTime>.5")
    assert screen.evaluate("karaokeView.hidden") and len(looked) == 1
    screen.play(two)
    screen.wait_for_function(shown % "Two.webm")


def test_a_phone_starts_the_song_again_and_goes_to_the_next(party):
    screen, phone = party
    screen.evaluate("video.currentTime=20")
    press(phone, "Slower")
    screen.wait_for_function("()=>video.playbackRate===.95")
    press(phone, "Start again")
    screen.wait_for_function("()=>video.currentTime<10")
    screen.evaluate("()=>{video.currentTime=20;video.pause()}")
    phone.locator("#screensList li", has_text="Paused").wait_for()
    press(phone, "Start again")         # a paused song starts too, as with the screen's own button
    screen.wait_for_function("()=>!video.paused&&video.currentTime<10")
    press(phone, "Play the next song")
    screen.wait_for_function("()=>current?.title==='Two.webm'&&video.playbackRate===1")
    shows(phone, "speed", "Normal speed")
    assert phone.locator("#screensList .screen-song").get_by_role("button", name="Play the next song").is_disabled()


def test_every_remote_control_can_be_pressed_on_a_phone(party):
    _screen, phone = party
    wrong = phone.evaluate("""()=>[...document.querySelectorAll("#screensList .screen-song :is(button,summary)")].filter(one=>{
      if(!one.getClientRects().length)return false;
      one.scrollIntoView({block:"center"});const r=one.getBoundingClientRect();
      return r.height<43.5||r.left<0||r.right>innerWidth;
    }).map(one=>one.textContent)""")
    assert wrong == []


def test_a_slowed_song_reports_seconds_of_the_song(party):
    screen, _phone = party
    screen.evaluate("video.currentTime=5;for(let i=0;i<6;i++)songSlower.click()")
    before = screen.evaluate("[position(),performance.now()]")
    screen.wait_for_function("from=>position()>from+2", arg=before[0])
    after = screen.evaluate("[position(),performance.now()]")
    rate = (after[0] - before[0]) / ((after[1] - before[1]) / 1000)
    assert .6 < rate < .8
    screen.evaluate("video.load()")     # the same song loaded anew keeps its speed
    assert screen.evaluate("video.playbackRate") == .7
