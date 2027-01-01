"""Singing on ``/screen`` in a real browser: asked for, heard, judged, switched off for real (#9597 #9598).

The microphone is an oscillator inside the page, so its pitch, loudness and unplugging are exact and no
sound device is needed. Everything after ``getUserMedia`` is the page's own.
"""
from __future__ import annotations

import json
import subprocess

import pytest

import media_tools
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_portal_screens_http import PIN, Rig

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

FAKE = r"""(()=>{
  const fake=globalThis.fake={asks:[],tracks:[],refuse:"",wait:false,inputs:["mic","line"],outputs:["default","phones"],hz:220,loud:.3,left:true};
  const media=navigator.mediaDevices;if(!media)return;
  media.getUserMedia=async wanted=>{
    fake.asks.push(wanted);
    if(fake.wait)await new Promise(done=>{fake.allow=done});
    if(fake.refuse)throw new DOMException("no",fake.refuse);
    const id=wanted.audio.deviceId?.exact||fake.inputs[0];
    if(!fake.inputs.includes(id))throw new DOMException("gone","OverconstrainedError");
    const context=new AudioContext(),out=new MediaStreamAudioDestinationNode(context,{channelCount:2});
    const tone=new OscillatorNode(context,{frequency:fake.hz}),gain=new GainNode(context,{gain:fake.loud}),sides=new ChannelMergerNode(context,{numberOfInputs:2});
    tone.connect(gain).connect(sides,0,1);sides.connect(out);tone.start();
    const track=out.stream.getAudioTracks()[0],settings={deviceId:id,channelCount:2,latency:.01};
    track.getSettings=()=>settings;fake.tracks.push(track);fake.tone=tone;fake.gain=gain;
    // Somebody who sings the lines and is quiet between them, as people are.
    if(fake.lines)setInterval(()=>{gain.gain.value=fake.lines.some(([from,to])=>video.currentTime>from-.1&&video.currentTime<to+.2)?fake.loud:0},20);
    return out.stream;
  };
  media.enumerateDevices=async()=>[...fake.inputs.map(id=>({kind:"audioinput",deviceId:id,label:"In "+id})),...fake.outputs.map(id=>({kind:"audiooutput",deviceId:id,label:"Out "+id}))];
  AudioContext.prototype.setSinkId=async function(id){if(!fake.outputs.concat("").includes(id))throw new DOMException("gone","NotFoundError");this.sink=id};
  Object.defineProperty(AudioContext.prototype,"sinkId",{get(){return this.sink||""}});
})()"""
SUNG = [(3, 6), (7, 10), (13, 17)]


def document(melody=True, **unclear):
    lines = [{"t": start, "end": end, "text": f"Line {n}", "words": []} for n, (start, end) in enumerate(SUNG, 1)]
    hz = [220.0 if any(a <= k * .02 < b for a, b in SUNG) else 0 for k in range(1000)]
    if unclear:  # the second line, or the whole song
        hz = [-1 if hz[k] and (6 < k * .02 < 11 or unclear.get("unfit")) else hz[k] for k in range(1000)]
    return {"source": "aligned", "kind": "line", "lines": lines,
            **({"reference": {"hop": .02, "hz": hz, **unclear}} if melody else {})}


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
            page.add_init_script(FAKE)
            page.add_init_script(f"fake.lines={json.dumps(SUNG)}")
            page.melody, page.unclear = True, {}

            def lyrics(route):
                item, seq = (route.request.url.split(name + "=")[1].split("&")[0] for name in ("item", "play_seq"))
                route.fulfill(json={"ok": True, "item": item, "play_seq": int(seq), "state": "candidate", "source": "aligned",
                                    "document": document(page.melody, **page.unclear), "revision": "r", "delay": 0})

            page.route("**/lyrics?*", lyrics)

            def enter():
                page.locator("#name").fill("Den")
                page.locator("#pin").fill(PIN)
                page.locator("#loginSubmit").click()
                page.locator("#startButton").click()
                page.locator("#slate").wait_for()

            page.goto(f"http://{rig.host}/screen")
            enter()
            cookie, csrf = rig.login("Host")

            def sing(name="One.webm"):
                item = rig.add(name, film)
                here = page.evaluate("screenId")
                rig.request("POST", f"/api/screens/{here}/command", {"action": "play", "item": item},
                            cookie=cookie, csrf=csrf)
                page.wait_for_function("name=>current?.title===name&&video.readyState>1", arg=name)
                page.evaluate("wake()")
                if not page.locator("#karaokePanel").is_visible():
                    page.locator("#karaokeOpen").click()
                page.locator("#karaokeFind").click()
                page.locator("#karaokeView").wait_for()

            def mic_on():
                page.locator("#singMic").click()
                page.locator("#singMore").wait_for()

            def played(start, end):
                page.evaluate("t=>{video.currentTime=t;return video.play()}", start)
                page.wait_for_function("t=>!video.seeking&&video.currentTime>t", arg=end)

            page.enter, page.sing, page.mic_on, page.played = enter, sing, mic_on, played
            yield page
            assert errors == []
    finally:
        rig.close()


def says(page, text):
    page.locator("#singStatus", has_text=text).wait_for()


def test_the_microphone_is_asked_for_only_on_a_press_and_really_stops(screen):
    screen.sing()
    assert screen.evaluate("fake.asks.length") == 0
    assert not screen.locator("#singLane").is_visible()
    screen.mic_on()
    asked = screen.evaluate("fake.asks[0]")
    assert asked["video"] is False
    assert not any(asked["audio"][name] for name in ("echoCancellation", "noiseSuppression", "autoGainControl"))
    assert screen.locator("#singMic").get_attribute("aria-pressed") == "true"
    screen.locator("#singLane").wait_for()
    screen.locator("#singMic").click()
    says(screen, "The microphone is off.")
    assert screen.evaluate("fake.tracks.map(track=>track.readyState)") == ["ended"]
    assert not screen.locator("#singLane").is_visible()
    assert not screen.locator("#singMore").is_visible()


def test_a_refusal_is_explained_and_can_be_tried_again(screen):
    screen.sing()
    for name, text in (("NotAllowedError", "does not allow the microphone"), ("NotFoundError", "No microphone was found"),
                       ("NotReadableError", "Another program")):
        screen.evaluate("name=>{fake.refuse=name}", name)
        screen.locator("#singMic").click()
        says(screen, text)
    screen.evaluate("fake.refuse=''")
    screen.mic_on()
    says(screen, "The microphone is on. Nothing is recorded or sent.")
    screen.locator("#singLane").wait_for()
    assert screen.evaluate("fake.tracks.map(track=>track.readyState)") == ["live"]     # one, from the last try


def test_an_answer_that_comes_after_cancel_does_not_open_the_microphone(screen):
    screen.sing()
    screen.evaluate("fake.wait=true")
    screen.locator("#singMic").click()
    says(screen, "Waiting for you to allow")
    screen.locator("#singMic", has_text="Cancel").click()
    screen.evaluate("fake.allow()")
    screen.wait_for_function("()=>fake.tracks[0]?.readyState==='ended'")
    assert not screen.locator("#singMore").is_visible()


def test_unplugging_or_leaving_the_page_turns_it_off_and_the_song_plays_on(screen):
    screen.sing()
    screen.played(0, .2)
    screen.mic_on()
    screen.evaluate("fake.tracks[0].dispatchEvent(new Event('ended'))")
    says(screen, "unplugged or taken away")
    assert not screen.evaluate("video.paused")
    screen.mic_on()
    screen.evaluate("""()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});
      document.dispatchEvent(new Event('visibilitychange'));delete document.hidden}""")
    says(screen, "out of sight")
    assert screen.evaluate("fake.tracks.map(track=>track.readyState)") == ["ended", "ended"]


def test_singing_the_melody_is_scored_and_the_card_says_so(screen):
    screen.sing()
    screen.mic_on()
    screen.played(0, 4)
    screen.locator("#singNow", has_text="A3").wait_for()
    screen.wait_for_function("()=>video.currentTime>6.6")
    report = screen.evaluate("scSingReport()")
    assert report["lines"][0]["percent"] >= 90
    assert [line["percent"] for line in report["lines"][1:]] == [None, None]
    screen.locator("#singScore").click()
    screen.locator("#singCard").wait_for()
    assert "of the points for singing in tune" in screen.locator("#singCardText").inner_text()
    assert screen.locator("#singCardLines").inner_text().startswith("Only 1 of 3 lines were judged, so this is not")
    screen.locator("#singCardDone").click()
    assert not screen.locator("#singCard").is_visible()
    screen.locator("#songAgain").click()        # a new try starts with a clean sheet
    screen.wait_for_function("()=>scSingReport().lines[0].percent===null")


def test_nothing_is_judged_until_the_loudspeaker_is_known(screen):
    screen.sing()
    screen.mic_on()
    screen.played(2.9, 5)   # straight into the first line: no music without singing was heard yet
    screen.locator("#singNow", has_text="Listening to the room").wait_for()
    screen.wait_for_function("()=>video.currentTime>17.6")
    scores = [line["percent"] for line in screen.evaluate("scSingReport().lines")]
    assert scores[0] is None
    assert scores[2] >= 90


def test_a_wrong_note_and_silence_score_nothing_and_an_octave_costs_nothing(screen):
    screen.sing()
    screen.evaluate("fake.hz=110")
    screen.mic_on()
    screen.played(0, 6.6)
    screen.evaluate("fake.tone.frequency.value=277.18")
    screen.played(6.7, 8)
    screen.locator("#singNow", has_text="C♯4 · too high").wait_for()
    screen.wait_for_function("()=>video.currentTime>10.6")
    screen.evaluate("fake.loud=0")
    screen.played(12.5, 17.8)
    scores = [line["percent"] for line in screen.evaluate("scSingReport().lines")]
    assert scores[0] >= 90
    assert scores[1:] == [0, 0]


def test_the_tools_leave_the_song_alone_after_a_click_but_not_a_person_at_the_keys(screen):
    screen.sing()
    screen.mic_on()
    screen.locator("#karaokeDone").click()
    screen.played(.5, 1)
    screen.wait_for_function("()=>getComputedStyle(tools).opacity==='0'")
    screen.keyboard.press("Tab")
    screen.locator("#karaokeOpen").focus()
    screen.wait_for_function("()=>tools.classList.contains('hide')")
    assert screen.evaluate("getComputedStyle(tools).opacity") == "1"


def test_the_lane_shows_the_melody_and_what_was_sung(screen):
    screen.sing()
    screen.mic_on()
    screen.played(0, 5)
    painted = screen.evaluate("""()=>{const g=singLane.getContext("2d").getImageData(0,0,singLane.width,singLane.height).data;
      const line=Math.round(.3*singLane.width),count={sung:0,ahead:0};
      for(let i=3;i<g.length;i+=4)if(g[i]>60){const x=(i-3)/4%singLane.width;if(x<line-4)count.sung++;else if(x>line+4)count.ahead++}
      return count}""")
    assert painted["sung"] > 500
    assert painted["ahead"] > 500


def test_without_a_melody_there_is_a_tuner_and_no_score(screen):
    screen.melody = False
    screen.sing()
    screen.mic_on()
    screen.played(.5, 3)
    screen.locator("#singNow", has_text="no melody for this song, so no score").wait_for()
    assert not screen.locator("#singLane").is_visible()
    assert not screen.locator("#singScore").is_visible()
    assert screen.evaluate("scSingReport()") == {"lines": [], "percent": None}


def test_a_line_with_unclear_notes_is_left_out_and_the_page_says_so(screen):
    screen.unclear = {"unsure": 1}
    screen.sing()
    screen.mic_on()
    screen.played(0, 7.5)
    screen.locator("#singNow", has_text="the notes of this line are not clear, so it is not judged").wait_for()
    screen.wait_for_function("()=>video.currentTime>17.6")
    scores = [line["percent"] for line in screen.evaluate("scSingReport().lines")]
    assert scores[0] >= 90 and scores[1] is None and scores[2] >= 90  # the singer there was not taken for the loudspeaker
    screen.locator("#singScore").click()
    assert ("Lines judged: 2 of 3. Left out because their notes are not clear in this recording: 1."
            in screen.locator("#singCardLines").inner_text())


def test_a_song_with_mostly_unclear_notes_gets_no_score_and_a_reason(screen):
    screen.unclear = {"unsure": 2, "unfit": True}
    screen.sing()
    screen.mic_on()
    screen.played(.5, 4)
    screen.locator("#singNow", has_text="the notes of this song are not clear enough, so no score").wait_for()
    assert not screen.locator("#singLane").is_visible() and not screen.locator("#singScore").is_visible()
    assert screen.evaluate("scSingReport()") == {"lines": [], "percent": None}


def test_another_input_or_channel_can_be_chosen_and_a_lost_one_is_replaced(screen):
    screen.sing()
    screen.evaluate("fake.lines=[[-1,99]]")
    screen.mic_on()
    screen.locator("#singInput").select_option(label="In line")
    screen.wait_for_function("()=>fake.tracks.length===2&&singMic.getAttribute('aria-pressed')==='true'")
    assert screen.evaluate("[fake.asks[1].audio.deviceId.exact,fake.tracks[0].readyState]") == ["line", "ended"]
    screen.locator("#singNow", has_text="A3").wait_for()    # the tone is on the second channel only
    screen.locator("#singChannel").select_option("0")
    screen.wait_for_function("()=>singNow.textContent.startsWith('Mic on')")
    screen.locator("#singChannel").select_option("1")
    screen.locator("#singNow", has_text="A3").wait_for()
    screen.locator("#singMic").click()
    screen.evaluate("fake.inputs=['mic']")
    screen.mic_on()     # the remembered one is gone: use what there is
    assert screen.locator("#singInput").input_value() == "mic"


def test_hearing_yourself_is_off_until_asked_and_stops_when_the_headphones_go(screen):
    screen.sing()
    screen.played(0, .2)
    screen.mic_on()
    hear = screen.locator("#singHear")
    assert hear.get_attribute("aria-pressed") == "false"
    screen.locator("#singBoothBox summary").click()
    hear.click()
    assert hear.get_attribute("aria-pressed") == "true"
    screen.locator("#singBooth").select_option(label="Out phones")
    screen.evaluate("fake.outputs=['default'];navigator.mediaDevices.dispatchEvent(new Event('devicechange'))")
    says(screen, "The headphones were unplugged")
    assert hear.get_attribute("aria-pressed") == "false"
    assert not screen.evaluate("video.paused")
    hear.click()
    screen.locator("#singMic").click()
    screen.mic_on()     # every time the microphone comes on, it starts silent
    assert hear.get_attribute("aria-pressed") == "false"


def test_a_howl_is_cut(screen):
    screen.sing()
    screen.mic_on()
    screen.locator("#singBoothBox summary").click()
    screen.locator("#singHear").click()
    screen.evaluate("fake.lines=[[-1,99]];fake.loud=3")
    says(screen, "Hearing yourself was turned off")
    assert screen.locator("#singHear").get_attribute("aria-pressed") == "false"
    assert screen.locator("#singMic").get_attribute("aria-pressed") == "true"


def test_the_delay_can_be_set_by_hand_and_is_kept(screen):
    screen.sing()
    screen.mic_on()
    assert "a guess" in screen.locator("#singDelay").inner_text()
    screen.locator("#singLater").click()
    words = screen.locator("#singDelay").inner_text()
    assert "with this microphone" in words
    screen.locator("#singMic").click()
    screen.mic_on()
    assert screen.locator("#singDelay").inner_text() == words


def test_every_singing_control_fits_a_phone(screen):
    screen.set_viewport_size({"width": 390, "height": 844})
    screen.sing()
    screen.mic_on()
    screen.locator("#singBoothBox summary").click()
    wrong = screen.evaluate("""()=>[...document.querySelectorAll("#singPanel :is(button,select,input,summary)")].filter(one=>{
      if(!one.getClientRects().length)return false;
      one.scrollIntoView({block:"center"});const r=one.getBoundingClientRect();
      return r.height<43.5||r.left<0||r.right>innerWidth||!one.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    }).map(one=>one.id)""")
    assert wrong == []


@pytest.mark.parametrize("room", [{"secure_url": "https://tv.home.test:8443/"}, {"local_url": "http://127.0.0.1:8080/"}, {}])
def test_a_plain_address_says_where_the_microphone_works(screen, room):
    screen.add_init_script("Object.defineProperty(window,'isSecureContext',{get:()=>false})")
    screen.route("**/join-info.json", lambda route: route.fulfill(json={"url": None, **room}))
    screen.context.clear_cookies()
    screen.goto(screen.url)
    screen.enter()
    screen.sing()
    assert screen.locator("#singMic").is_disabled()
    where = screen.locator("#singWhere")
    if "secure_url" in room:
        assert where.locator("a").get_attribute("href") == "https://tv.home.test:8443/screen"
    else:
        where.filter(has_text="once the host switches on HTTPS in Settings").wait_for()
        # An address that is not served is never named.
        assert ("127.0.0.1" in where.inner_text()) is ("local_url" in room)
