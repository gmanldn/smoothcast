"""The singing screen on ``/screen`` in a real browser: words that can be read, on time, with the tools out of the way."""
from __future__ import annotations

import subprocess

import pytest

import design_tokens
import media_tools
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_portal_screens_http import PIN, Rig

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

WORDS = "".join(f"[00:{2 * n + 1:02d}.00]" + "".join(f"<00:{2 * n + 1 + i // 4:02d}.{25 * (i % 4):02d}>word{i} " for i in range(8)) + "\n"
                for n in range(8))
LINES = "[00:01.00]A line without word times\n[00:05.00]And the next one\n"
SIZES = [(390, 844), (844, 390), (1280, 720), (1920, 1080)]
BOX = """id=>{const e=document.getElementById(id);if(!e.getClientRects().length)return null;
  const r=e.getBoundingClientRect();return {left:r.left,top:r.top,right:r.right,bottom:r.bottom}}"""


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    path = tmp_path_factory.mktemp("song") / "Song.webm"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=navy:s=320x180:r=10:d=20",
                    "-f", "lavfi", "-i", "sine=220:d=20", "-c:v", "libvpx", "-b:v", "200k", "-g", "10", "-c:a", "libopus",
                    str(path)], check=True, timeout=60)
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

            def sing(name, lyrics):
                item = rig.add(name, film)
                (tmp_path / name).with_suffix(".lrc").write_text(lyrics)
                _status, listed = rig.json("GET", "/api/screens", cookie=cookie)
                rig.request("POST", f"/api/screens/{listed['screens'][0]['id']}/command", {"action": "play", "item": item},
                            cookie=cookie, csrf=csrf)
                page.wait_for_function("name=>current?.title===name&&video.readyState>1", arg=name)
                page.evaluate("video.pause();wake()")
                page.locator("#karaokeOpen").click()
                page.locator("#karaokeFind").click()
                page.locator("#karaokeView").wait_for()

            def at(seconds):
                page.evaluate("t=>new Promise(done=>{video.addEventListener('seeked',()=>requestAnimationFrame(done),{once:true});"
                              "video.currentTime=t})", seconds)

            page.sing, page.at = sing, at
            yield page
            assert errors == []
    finally:
        rig.close()


@pytest.mark.parametrize("size", SIZES)
def test_the_words_have_the_screen_and_every_tool_can_be_pressed(screen, size):
    screen.set_viewport_size({"width": size[0], "height": size[1]})
    screen.sing("One.webm", WORDS)
    screen.at(3.6)
    covered = screen.evaluate("""() => [...document.querySelectorAll("#karaokePanel button")].filter(b => {
      if (!b.getClientRects().length) return false;
      b.scrollIntoView({block: "center"});
      const r = b.getBoundingClientRect();
      return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) !== b;
    }).map(b => b.id)""")
    assert covered == []
    panel, words = screen.evaluate(BOX, "karaokePanel"), screen.evaluate(BOX, "karaokeView")
    assert words["bottom"] <= panel["top"] or words["right"] <= panel["left"]   # still in sight while it is open
    screen.locator("#karaokeDone").click()
    screen.evaluate("wake()")
    tools, words, hud = (screen.evaluate(BOX, name) for name in ("tools", "karaokeView", "hud"))
    assert tools["bottom"] <= words["top"] and words["bottom"] <= hud["top"]
    assert tools["bottom"] - tools["top"] <= 0.2 * size[1]
    assert screen.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert float(screen.evaluate("parseFloat(getComputedStyle(karaokeLine).fontSize)")) >= 0.03 * size[1]


def test_sung_words_stand_out_from_the_ground_and_from_words_to_come(screen):
    screen.sing("One.webm", WORDS)
    screen.at(4.0)
    look = screen.evaluate("""() => {const hex=c=>"#"+c.match(/\\d+/g).slice(0,3).map(v=>(+v).toString(16).padStart(2,"0")).join("");
      const sung=document.querySelector("#karaokeLine .sung"),line=getComputedStyle(karaokeLine);
      return {sung:hex(getComputedStyle(sung).color),coming:hex(line.color),ground:hex(line.backgroundColor),
        mark:getComputedStyle(sung).textDecorationLine}}""")
    assert design_tokens.contrast_ratio(look["sung"], look["ground"]) >= 7
    assert design_tokens.contrast_ratio(look["coming"], look["ground"]) >= 7
    assert look["mark"] == "underline" and look["sung"] != look["coming"]      # not by colour alone


def test_each_word_is_marked_when_it_starts_not_at_the_next_time_report(screen):
    screen.sing("One.webm", WORDS)
    screen.at(2.9)
    late = screen.evaluate("""async()=>{const late=[];let last="";await video.play();
      while(position()<6.9){await new Promise(done=>requestAnimationFrame(done));
        const now=karaokeLine.querySelectorAll(".sung").length;
        if(last!==""&&now!==last&&now)late.push(position()%0.25);last=now}
      return late.sort((a,b)=>a-b)}""")
    assert len(late) >= 12
    assert late[len(late) // 2] < 0.08                                          # was 0.11 s, and 0.24 s at worst


def test_a_word_fills_while_it_is_sung_and_follows_a_seek_inside_it(screen):
    screen.sing("One.webm", "[00:01.00]<00:01.00>long <00:03.00>short\n")
    filled = """parseFloat(getComputedStyle(document.querySelector("#karaokeLine .now")).backgroundSize)"""
    screen.at(1.5)
    assert screen.evaluate(filled) == pytest.approx(25, abs=4)
    screen.at(2.5)
    assert screen.evaluate(filled) == pytest.approx(75, abs=4)
    screen.at(3.5)                                                              # how long the last word lasts is not known
    assert screen.evaluate("karaokeLine.querySelectorAll('.now').length") == 0


def test_lines_without_word_times_never_pretend_to_have_them(screen):
    screen.sing("One.webm", LINES)
    screen.at(3)
    assert screen.locator("#karaokeLine").inner_text() == "A line without word times"
    assert screen.evaluate("karaokeLine.children.length") == 0
    assert screen.locator("#karaokeStatus").inner_text().count("timed by line") == 1
    assert screen.locator("#karaokeNext").inner_text() == "And the next one"


def test_the_panel_works_by_keyboard(screen):
    screen.sing("One.webm", LINES)
    screen.locator("#karaokeDone").press("Enter")
    assert screen.evaluate("[karaokePanel.hidden,document.activeElement.id]") == [True, "karaokeOpen"]
    screen.keyboard.press("Enter")
    assert screen.evaluate("[karaokePanel.hidden,document.activeElement.id]") == [False, "karaokeFind"]
    screen.keyboard.press("Escape")
    assert screen.evaluate("[karaokePanel.hidden,document.activeElement.id,karaokeOpen.getAttribute('aria-expanded')]") \
        == [True, "karaokeOpen", "false"]
