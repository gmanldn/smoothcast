"""Subtitles on ``/screen`` in a real browser: the right words, at the right time, clear of everything else."""
from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace

import pytest

import media_tools
import transcript_track
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_film_subtitles_http import heard
from test_portal_screens_http import PIN, Rig
from test_subtitle_pictures import HEAD, line

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

ENGLISH = "1\n00:00:02,000 --> 00:00:04,000\n<i>First</i> <img src=x> 2 < 3\n\n2\n00:00:06,000 --> 00:00:08,000\nSecond\nline\n\n"
HEBREW = "1\n00:00:02,000 --> 00:00:04,000\nשלום עולם!\n\n"
STYLED = (HEAD + line(2, 4, r"{\an7\pos(5,5)\1c&H00FFFF&}SIGN") + line(6, 8, "low")).encode()
# What drawn subtitles put on the picture: how many dots in the upper and the lower half, and whether the upper ones are yellow.
DRAWN = """()=>{const c=document.querySelector('.caption-picture');if(c.hidden)return null;
  const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data,half=d.length/2;let up=0,low=0,yellow=0;
  for(let i=0;i<d.length;i+=4)if(d[i+3]>128){if(i<half){up++;if(d[i]>200&&d[i+1]>200&&d[i+2]<60)yellow++}else low++}
  return [up>200,low>200,yellow>200]}"""
SHOWN = "[...document.querySelectorAll('#captionView p')].map(p=>p.innerText)"


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    path = tmp_path_factory.mktemp("film") / "Film.webm"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=navy:s=320x180:r=10:d=12",
                    "-c:v", "libvpx", "-b:v", "200k", "-g", "10", str(path)], check=True, timeout=60)
    return path.read_bytes()


@pytest.fixture
def screen(tmp_path, film):
    rig = Rig(tmp_path)
    try:
        with chromium() as browser:
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://{rig.host}/screen")
            page.locator("#name").fill("Den")
            page.locator("#pin").fill(PIN)
            page.locator("#loginSubmit").click()
            page.locator("#startButton").click()
            page.locator("#slate").wait_for()
            cookie, csrf = rig.login("Host")

            def play(name, choices=2, **beside):
                item = rig.add(name, film)
                for tags, text in beside.items():
                    ending = "ass" if text is STYLED else "srt"
                    (tmp_path / name).with_suffix(f".{tags}.{ending}").write_bytes(text)
                _status, listed = rig.json("GET", "/api/screens", cookie=cookie)
                rig.request("POST", f"/api/screens/{listed['screens'][0]['id']}/command", {"action": "play", "item": item},
                            cookie=cookie, csrf=csrf)
                page.wait_for_function("([name,n])=>current?.title===name&&video.readyState>1&&captionTrack.options.length>=n", arg=[name, choices])
                page.evaluate("video.pause()")

            def at(seconds):
                page.evaluate("t=>new Promise(done=>{video.onseeked=done;video.currentTime=t})", seconds)
                page.evaluate("new Promise(done=>setTimeout(()=>requestAnimationFrame(done),250))")
                return page.evaluate(SHOWN)

            page.play, page.at = play, at
            yield page
            assert errors == []
    finally:
        rig.close()


def test_words_follow_the_film_and_the_timing_buttons(screen):
    screen.play("One.webm", en=ENGLISH.encode())
    assert screen.at(1) == []
    assert screen.at(3) == ["First 2 < 3"]                         # text, never markup
    assert screen.evaluate("document.querySelector('#captionView i').textContent") == "First"
    assert screen.at(7) == ["Second\nline"]
    screen.locator("#captionOpen").click()
    for _ in range(4):
        screen.locator("#captionLater").click()
    assert screen.locator("#captionDelay").inner_text() == "1.00 s later"
    assert screen.at(6.5) == [] and screen.at(8.5) == ["Second\nline"]


def test_a_choice_is_kept_for_the_next_film_and_off_stays_off(screen):
    screen.play("One.webm", en=ENGLISH.encode(), fr=ENGLISH.replace("Second", "Autre").encode())
    screen.locator("#captionOpen").click()
    screen.locator("#captionTrack").select_option(label="French · file beside the film")
    screen.wait_for_function("()=>captionStatus.textContent===''")
    assert screen.at(7) == ["Autre\nline"]
    screen.play("Two.webm", en=ENGLISH.encode(), fr=ENGLISH.replace("Second", "Suite").encode())
    screen.wait_for_function("()=>captionStatus.textContent===''")
    assert screen.at(7) == ["Suite\nline"]
    screen.locator("#captionOpen").click()
    screen.locator("#captionTrack").select_option("")
    screen.play("Three.webm", en=ENGLISH.encode())
    assert screen.at(7) == []


def test_nothing_of_the_last_film_can_be_picked_while_the_next_list_is_on_its_way(screen):
    screen.play("One.webm", en=ENGLISH.encode(), fr=ENGLISH.encode())
    held = []
    screen.route("**/api/media/*subtitles=list*", lambda route: held.append(route))
    screen.play("Two.webm", choices=1, en=ENGLISH.encode())
    screen.wait_for_function("()=>captionTrack.disabled&&captionTrack.options.length===1")
    deadline = time.monotonic() + 15
    while not held and time.monotonic() < deadline:
        screen.evaluate("() => new Promise(requestAnimationFrame)")
    held.pop().continue_()
    screen.unroute("**/api/media/*subtitles=list*")
    screen.wait_for_function("()=>!captionTrack.disabled&&captionTrack.options.length===2")
    assert screen.at(7) == ["Second\nline"]


def test_wrong_letters_can_be_put_right_from_the_panel(screen):
    screen.play("One.webm", ru=HEBREW.encode("cp1255"))               # says Russian, is Hebrew
    screen.locator("#captionOpen").click()
    screen.locator("#captionEncoding").select_option(label="Cyrillic (Windows)")
    screen.wait_for_function("()=>captionStatus.textContent===''")
    assert screen.at(3) not in ([], ["שלום עולם!"])
    screen.locator("#captionEncoding").select_option(label="Hebrew")
    screen.wait_for_function("()=>captionStatus.textContent===''&&document.querySelector('#captionView p')?.innerText==='שלום עולם!'")
    assert screen.evaluate("getComputedStyle(document.querySelector('#captionView p')).direction") == "rtl"


@pytest.mark.parametrize("width, height", [(1280, 720), (390, 844), (844, 390)])
def test_words_never_lie_on_the_lyrics_or_the_controls(screen, width, height):
    screen.play("One.webm", en=ENGLISH.encode())
    screen.set_viewport_size({"width": width, "height": height})

    def boxes():
        screen.at(6.9)
        screen.evaluate("wake()")
        screen.at(7)
        return screen.evaluate("""()=>{const box=id=>{const r=document.getElementById(id).getBoundingClientRect();return [r.top,r.bottom]};
            return {words:box("captionView"),hud:box("hud"),lyrics:box("karaokeView"),high:innerHeight,wide:document.documentElement.scrollWidth}}""")

    plain = boxes()
    assert plain["words"][1] <= plain["hud"][0] and plain["wide"] <= width
    screen.evaluate("karaokeLine.textContent='A sung line';karaokeNext.textContent='and the next';karaokeView.hidden=false")
    sung = boxes()
    top, bottom = sung["words"]
    assert 0 <= top < bottom <= sung["high"]
    assert bottom <= sung["lyrics"][0] or top >= sung["lyrics"][1]


def test_styled_subtitles_keep_their_places_and_colours_or_become_plain_words(screen):
    screen.play("One.webm", en=STYLED)
    drawn = lambda want: screen.wait_for_function("want=>JSON.stringify((" + DRAWN + ")())===want", arg=want)  # noqa: E731
    screen.at(3)
    drawn("[true,false,true]")
    assert screen.at(5) == [] and screen.evaluate(DRAWN) is None
    screen.at(7)
    drawn("[false,true,false]")
    screen.evaluate("wake()")
    screen.wait_for_function("""()=>document.querySelector('.caption-picture').getBoundingClientRect().bottom<innerHeight""")    # out of the way
    screen.locator("#captionOpen").click()
    assert not screen.locator("#captionSize").is_visible()
    screen.locator("#captionDrawer").select_option("here")
    screen.wait_for_function("()=>document.querySelector('#captionView p')?.innerText==='low'")
    assert screen.evaluate(DRAWN) is None and screen.locator("#captionSize").is_visible()


def test_words_heard_by_speech_recognition_are_offered_and_grow_while_they_show(screen, tmp_path):
    screen.play("Heard.webm", choices=1)
    screen.wait_for_function("()=>!captionTrack.disabled")
    screen.clock.install()
    text = heard(tmp_path / "Heard.webm", (2, "Hello <b> there"))
    try:
        screen.clock.run_for(16000)                                # it was started after the film
        screen.wait_for_function("()=>captionTrack.options.length===2")
        assert screen.evaluate("captionTrack.value") == ""         # and never comes on by itself
        screen.locator("#captionOpen").click()
        screen.locator("#captionTrack").select_option(label="Made by speech recognition")
        screen.wait_for_function("()=>captionStatus.textContent.includes('still listening')")
        text.session.cues.append(SimpleNamespace(start=6, end=8, text="Later words", language="en"))
        text.finished = True
        screen.clock.run_for(3500)
        screen.wait_for_function("()=>captionStatus.textContent===''")
        screen.clock.resume()
        assert screen.at(7) == ["Later words"]
    finally:
        transcript_track.drop(text)


def test_a_busy_computer_is_asked_for_pictures_that_will_still_be_ahead(screen):
    asked = screen.evaluate("""async()=>{
      const asked=[],answers=[];let now=0;performance.now=()=>now;
      const film={paused:false,videoWidth:16,videoHeight:9,getBoundingClientRect:()=>player.getBoundingClientRect()};
      const drawer=CaptionPictures.create(player,film,()=>{},()=>{});
      const answer=async seconds=>{now+=seconds*1000;answers.shift()({pictures:[],shape:1.78});await new Promise(done=>setTimeout(done))};
      drawer.start(at=>{asked.push(at);return new Promise(done=>answers.push(done))});
      drawer.draw(1);await answer(90);       // the first may have to wait for the words themselves: it does not count
      drawer.draw(2);await answer(6);
      drawer.draw(11);drawer.draw(15);       // 20 is asked for and does not come
      drawer.draw(25);return asked}""")
    assert asked == [0, 10, 20, 30]


def test_a_room_too_busy_to_draw_leaves_the_words_to_the_device_and_says_so(screen):
    def first_piece_only(route):
        if route.request.url.endswith("at=0"):
            route.continue_()
        else:
            route.fulfill(status=202, json={"ok": True, "state": "working"})

    screen.route("**/api/media/**as=pictures**", first_piece_only)
    screen.play("Styled.webm", en=STYLED)
    screen.locator("#captionOpen").click()
    screen.locator("#captionTrack").select_option(index=1)
    screen.wait_for_function("()=>captionStatus.textContent===''&&captionDrawer.value==='room'")
    assert screen.at(3) == []                                   # drawn, not written
    screen.evaluate("""()=>{let now=performance.now();performance.now=()=>now+=900;       // time flies, the film stands at 11 s
      Object.defineProperty(video,'paused',{get:()=>false});video.currentTime=11}""")
    screen.wait_for_function("()=>captionStatus.textContent.includes('too busy')")
    assert screen.locator("#captionDrawer").input_value() == "here"
    screen.evaluate("video.currentTime=7")
    screen.wait_for_function("()=>captionView.innerText.trim()==='low'")
