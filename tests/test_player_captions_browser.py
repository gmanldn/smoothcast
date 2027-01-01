"""Subtitles in the room page's own two players: the film's tracks, loaded files, timing and old writings."""
from __future__ import annotations


import pytest

import transcript_track
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_film_subtitles_http import heard, said
from test_portal_screens_http import PIN, Rig
from test_screen_captions_browser import DRAWN, ENGLISH, HEBREW, STYLED, film  # noqa: F401 - the fixture

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]
WORDS = """name=>{const video=document.getElementById(name),track=[...video.textTracks].find(one=>one.mode==="showing");
  return track?[...(track.activeCues||[])].map(cue=>cue.getCueAsHTML().textContent):null}"""


@pytest.fixture
def room(tmp_path):
    rig = Rig(tmp_path)
    try:
        with chromium() as browser:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://{rig.host}/")
            page.locator("#name").fill("Bo")
            page.locator("#pin").fill(PIN)
            page.locator("#loginForm button[type=submit]").click()
            page.wait_for_function("()=>joinedAs.textContent.includes('Bo')")

            def at(player, seconds):
                page.evaluate("""([name,t])=>new Promise(done=>{const v=document.getElementById(name);v.pause();
                    v.onseeked=()=>requestAnimationFrame(()=>requestAnimationFrame(done));v.currentTime=t})""", [player, seconds])
                return page.evaluate(WORDS, player)

            page.at, page.rig = at, rig
            yield page
            assert errors == []
    finally:
        rig.close()


def play(page, item):
    page.wait_for_function("item=>[...localPreviewItem.options].some(one=>one.value===item)", arg=item)
    if not page.locator("#localPreviewPlay").is_visible():
        page.locator("#localPreviewDisclosure").click()
    page.locator("#localPreviewItem").select_option(item)
    page.locator("#localPreviewPlay").click()
    page.wait_for_function("()=>localPreviewVideo.textTracks.length>0&&localPreviewVideo.readyState>1")


def ready(page, player="localPreviewVideo"):
    page.wait_for_function("name=>[...document.getElementById(name).textTracks].find(one=>one.mode==='showing')?.cues?.length>0", arg=player)


def test_a_queued_film_shows_its_own_subtitles_and_the_choice_is_kept(room, film, tmp_path):  # noqa: F811
    for name, last in (("One", "Autre"), ("Two", "Suite")):
        (tmp_path / f"{name}.en.srt").write_text(ENGLISH, encoding="utf-8")
        (tmp_path / f"{name}.fr.srt").write_text(ENGLISH.replace("Second", last), encoding="utf-8")
    one, two = room.rig.add("One.webm", film), room.rig.add("Two.webm", film)
    for row in room.rig.queue:
        row["media_kind"] = "video"
    play(room, one)
    ready(room)
    assert room.at("localPreviewVideo", 3) == ["First  2 < 3"]                 # text, never markup
    room.locator("#localPreviewSmartSubs").click()
    room.locator("#localPreviewSubTrack").select_option(label="French · file beside the film")
    ready(room)
    assert room.at("localPreviewVideo", 7) == ["Autre\nline"]
    for _ in range(4):
        room.locator("#localPreviewSubLater").click()
    assert room.locator("#localPreviewSubDelay").inner_text() == "1.00 s later"
    assert room.evaluate("document.documentElement.scrollWidth") == 390
    room.keyboard.press("Escape")
    assert room.at("localPreviewVideo", 6.5) == [] and room.at("localPreviewVideo", 8.5) == ["Autre\nline"]
    room.locator("#localPreviewStop").click()
    play(room, two)
    ready(room)
    assert room.at("localPreviewVideo", 7) == ["Suite\nline"]                  # still French, and on time again


def test_a_file_from_this_device_in_an_old_writing_shows_the_right_letters(room, film):  # noqa: F811
    asked: list[str] = []
    room.on("request", lambda request: asked.append(request.url) if "/api/subtitles/text" in request.url else None)

    def choose(name, data):
        room.locator("#openLocalFile").set_input_files([
            {"name": "Mine.webm", "mimeType": "video/webm", "buffer": film}, {"name": name, "mimeType": "", "buffer": data}])
        room.wait_for_function("name=>openLocalVideo.textTracks.length===1&&openLocalVideo.readyState>1&&!openLocalSmartSubs.disabled", arg=name)
        ready(room, "openLocalVideo")
        return room.at("openLocalVideo", 3)

    assert choose("Mine.srt", HEBREW.encode()) == ["שלום עולם!"] and asked == []       # Unicode never leaves the browser
    assert choose("Mine.ru.srt", "1\n00:00:02,000 --> 00:00:04,000\nПривет, как дела сегодня?\n".encode("cp1251")) == [
        "Привет, как дела сегодня?"]
    assert len(asked) == 1
    ass = "[Events]\nFormat: Start, End, Style, Text\nDialogue: 0:00:02.00,0:00:04.00,Default,{\\b1}Styled{\\b0} words\n"
    assert choose("Mine.ass", ass.encode()) == ["Styled words"]
    choose("Mine.he.srt", HEBREW.encode("cp1255"))
    room.locator("#openLocalSmartSubs").click()
    room.locator("#openLocalSubEncoding").select_option(label="Cyrillic (Windows)")
    room.wait_for_function("()=>openLocalVideo.textTracks[0].cues?.length&&!openLocalVideo.textTracks[0].cues[0]?.text.includes('שלום')")
    room.locator("#openLocalSubEncoding").select_option(label="Hebrew")
    room.wait_for_function("()=>openLocalVideo.textTracks[0].cues[0]?.text==='שלום עולם!'")


def test_each_press_moves_the_words_and_the_letters_can_be_put_right(room, film, tmp_path):  # noqa: F811
    (tmp_path / "One.he.srt").write_bytes(HEBREW.encode("cp1255"))
    item = room.rig.add("One.webm", film)
    room.rig.queue[-1]["media_kind"] = "video"
    play(room, item)
    ready(room)
    assert room.at("localPreviewVideo", 3) == ["שלום עולם!"]                      # from 2 s to 4 s
    room.locator("#localPreviewSmartSubs").click()
    for _ in range(4):
        room.locator("#localPreviewSubEarlier").click()
    assert room.locator("#localPreviewSubDelay").inner_text() == "1.00 s earlier"
    assert room.at("localPreviewVideo", 1.5) == ["שלום עולם!"] and room.at("localPreviewVideo", 3.5) == []
    room.locator("#localPreviewSubEncoding").select_option(label="Cyrillic (Windows)")
    room.wait_for_function("()=>[...localPreviewVideo.textTracks].some(one=>one.mode==='showing'&&one.cues?.[0]&&!one.cues[0].text.includes('שלום'))")
    assert room.at("localPreviewVideo", 1.5) == [HEBREW.encode("cp1255").decode("cp1251").splitlines()[2]]
    room.locator("#localPreviewSubEncoding").select_option(label="Hebrew")
    room.wait_for_function("()=>[...localPreviewVideo.textTracks].some(one=>one.mode==='showing'&&one.cues?.[0]?.text.includes('שלום'))")
    room.keyboard.press("Escape")
    room.locator("#localPreviewStop").click()

    room.locator("#openLocalFile").set_input_files([
        {"name": "Mine.webm", "mimeType": "video/webm", "buffer": film}, {"name": "Mine.srt", "mimeType": "", "buffer": HEBREW.encode()}])
    ready(room, "openLocalVideo")
    room.locator("#openLocalSmartSubs").click()
    for _ in range(4):
        room.locator("#openLocalSubLater").click()
    assert room.locator("#openLocalSubDelay").inner_text() == "1.00 s later"
    assert room.at("openLocalVideo", 2.5) == [] and room.at("openLocalVideo", 4.5) == ["שלום עולם!"]
    for _ in range(8):
        room.locator("#openLocalSubEarlier").click()
    assert room.locator("#openLocalSubDelay").inner_text() == "1.00 s earlier"
    assert room.at("openLocalVideo", 1.5) == ["שלום עולם!"] and room.at("openLocalVideo", 4.5) == []


def test_drawn_subtitles_lie_over_the_queued_film_also_in_full_screen(room, film, tmp_path):  # noqa: F811
    (tmp_path / "One.en.ass").write_bytes(STYLED)
    item = room.rig.add("One.webm", film)
    room.rig.queue[-1]["media_kind"] = "video"
    play(room, item)
    assert room.at("localPreviewVideo", 3) == []                                 # nothing drawn twice
    room.wait_for_function("()=>JSON.stringify((" + DRAWN + ")())==='[true,false,true]'")
    room.locator(".caption-full").click()
    room.wait_for_function("()=>document.fullscreenElement?.id==='localPreviewStage'")
    room.wait_for_function("""()=>{const a=document.querySelector('.caption-picture').getBoundingClientRect();
        return a.width===innerWidth&&a.top>=0&&a.bottom<=innerHeight}""")
    room.locator(".caption-full").click()
    room.wait_for_function("()=>!document.fullscreenElement")
    room.locator("#localPreviewSmartSubs").click()
    assert not room.locator("#localPreviewSubSize").is_visible() and "Full screen".lower() in room.locator("#localPreviewSubNote").inner_text().lower()
    room.locator("#localPreviewSubDrawer").select_option("here")
    ready(room)
    assert room.at("localPreviewVideo", 7) == ["low"] and room.locator(".caption-full").is_hidden()


def test_drawn_subtitles_come_back_after_a_jump_that_opens_the_film_again(room, film, tmp_path):  # noqa: F811
    (tmp_path / "One.en.ass").write_bytes(STYLED)
    item = room.rig.add("One.webm", film)
    room.rig.queue[-1]["media_kind"] = "video"
    play(room, item)
    room.at("localPreviewVideo", 3)
    shows = "()=>JSON.stringify((" + DRAWN + ")())==='[true,false,true]'"
    room.wait_for_function(shows)
    room.evaluate("""async()=>{const video=localPreviewVideo,from=video.src;
        video.removeAttribute("src");video.load();await new Promise(done=>setTimeout(done,300));
        video.src=from;await new Promise(done=>video.addEventListener("loadeddata",done,{once:true}))}""")
    room.at("localPreviewVideo", 3)
    room.wait_for_function(shows, timeout=5000)
    room.at("localPreviewVideo", 5)
    room.wait_for_function("()=>document.querySelector('.caption-picture').hidden")     # and go again when they should
    room.at("localPreviewVideo", 7)
    room.wait_for_function("()=>(" + DRAWN + ")()?.[1]")
    assert room.evaluate("(" + DRAWN + ")()") == [False, True, False]


def test_words_heard_by_speech_recognition_join_the_choices_and_grow(room, film, tmp_path):  # noqa: F811
    item = room.rig.add("Heard.webm", film)
    room.rig.queue[-1]["media_kind"] = "video"
    text = heard(tmp_path / "Heard.webm", (2, "2 < 3 & so on"))
    try:
        play(room, item)
        assert room.at("localPreviewVideo", 3) is None                  # never by itself
        room.locator("#localPreviewSmartSubs").click()
        room.locator("#localPreviewSubTrack").select_option(label="Made by speech recognition")
        ready(room)
        assert room.at("localPreviewVideo", 3) == ["2 < 3 & so on"]
        text.session.cues.append(said(6, 8, "Later words"))
        text.finished = True
        room.wait_for_function("()=>[...localPreviewVideo.textTracks].some(one=>one.cues?.length===2)")
        assert room.at("localPreviewVideo", 7) == ["Later words"]
    finally:
        transcript_track.drop(text)
