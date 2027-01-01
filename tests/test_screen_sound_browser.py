"""The song in another key, and in time after a jump, on ``/screen`` (#9594).

The song climbs one step every second, so the pitch that is heard tells both where in the song the
sound is and in which key. Heard means the element that sounds, not what the page says of itself.
"""
from __future__ import annotations

import subprocess

import pytest

import media_tools
from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_portal_screens_http import PIN, Rig

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

WORDS = "".join(f"[00:{4 * n + 1:02d}.00]Line number {n}\n" for n in range(9))
URLS = """(()=>{const make=URL.createObjectURL,free=URL.revokeObjectURL;globalThis.held=new Set();
  URL.createObjectURL=x=>{const url=make.call(URL,x);held.add(url);return url};URL.revokeObjectURL=url=>{held.delete(url);free.call(URL,url)}})()"""
# For two seconds: how far the sound is from the clock, and how many of the looks fit there.
HEARD = """async()=>{
  const context=new AudioContext(),meter=context.createAnalyser(),bins=new Float32Array(4096),looks=[];await context.resume();
  meter.fftSize=8192;meter.smoothingTimeConstant=0;
  context.createMediaStreamSource(scSound.element().captureStream()).connect(meter);
  await new Promise(done=>setTimeout(done,400));
  for(let i=0;i<40;i++){
    await new Promise(done=>setTimeout(done,50));meter.getFloatFrequencyData(bins);
    const step=context.sampleRate/8192;let best=Math.round(100/step);for(let k=best;k<1400/step;k++)if(bins[k]>bins[best])best=k;
    looks.push([position()-4096/context.sampleRate*video.playbackRate,best*step]);
  }
  await context.close();
  const turn=2**((globalThis.scSongKey||0)/12);let most=[0,0];
  for(let off=-2;off<=2;off+=.02){const fit=looks.filter(([t,hz])=>Math.abs(hz/turn-(110+20*Math.floor(t+off)))<8).length;if(fit>most[1]||fit===most[1]&&Math.abs(off)<Math.abs(most[0]))most=[off,fit]}
  return {off:most[0],fit:most[1]/looks.length};
}"""


@pytest.fixture(scope="module")
def song(tmp_path_factory):
    """Forty seconds of MP3 with a changing bitrate: the first fifteen hiss, the rest is easy to pack."""
    path = tmp_path_factory.mktemp("song") / "Song.mp3"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc=.3*sin(2*PI*(110+20*floor(t))*t)+if(lt(t\\,15)\\,.3*(random(0)-.5)):s=44100:d=40",
                    "-ac", "2", "-c:a", "libmp3lame", "-q:a", "4", str(path)], check=True, timeout=60)
    return path.read_bytes()


@pytest.fixture
def screen(tmp_path, song):
    rig = Rig(tmp_path)
    try:
        with chromium() as browser:
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script(URLS)
            page.goto(f"http://{rig.host}/screen")
            page.locator("#name").fill("Den")
            page.locator("#pin").fill(PIN)
            page.locator("#loginSubmit").click()
            page.locator("#startButton").click()
            page.locator("#slate").wait_for()
            cookie, csrf = rig.login("Host")
            here = page.evaluate("screenId")

            def command(**order):
                status, answer = rig.json("POST", f"/api/screens/{here}/command", order, cookie=cookie, csrf=csrf)
                assert status in (200, 202), answer

            def play(name="One.mp3", words=False, data=song):
                item = rig.add(name, data)
                (tmp_path / name).with_suffix(".lrc").write_text(WORDS)
                command(action="play", item=item)
                page.wait_for_function("name=>current?.title===name&&video.currentTime>0", arg=name)
                page.evaluate("wake()")
                if not page.locator("#karaokePanel").is_visible():
                    page.locator("#karaokeOpen").click()
                if words:
                    page.locator("#karaokeFind").click()
                    page.wait_for_function("()=>scSinging().lines.length>0")

            def in_key(key):
                page.wait_for_function("key=>globalThis.scSongKey===key", arg=key)

            page.play, page.command, page.in_key = play, command, in_key
            yield page
            assert errors == []
    finally:
        rig.close()


def in_place(page):
    heard = page.evaluate(HEARD)
    assert heard["fit"] > .8 and abs(heard["off"]) < .15, heard


def test_the_song_is_heard_in_the_new_key_at_the_same_place(screen):
    screen.play()
    screen.evaluate("video.volume=.4")
    for _press in range(3):
        screen.locator("#songHigher").click()
    assert screen.locator("#songKey").text_content() == "3 semitones higher"
    screen.in_key(3)
    in_place(screen)
    assert screen.evaluate("[video.muted,scSound.element().muted,scSound.element().volume]") == [True, False, .4]
    screen.command(action="karaoke", value={"key": -4, "speed": .7})
    screen.in_key(-4)
    screen.evaluate("video.currentTime=25")
    in_place(screen)


def test_the_sound_stops_and_goes_on_with_the_film(screen):
    screen.play()
    screen.locator("#songLower").click()
    screen.in_key(-1)
    screen.command(action="pause")
    screen.wait_for_function("()=>video.paused&&scSound.element().paused")
    screen.command(action="resume")
    screen.wait_for_function("()=>!video.paused&&!scSound.element().paused")
    screen.locator("#songHigher").click()      # its own key: the film's own sound again, and nothing kept
    screen.in_key(0)
    assert screen.evaluate("[scSound.element()===video,video.muted,held.size]") == [True, False, 0]


def test_a_film_muted_in_the_browser_stays_muted(screen):
    screen.play()
    screen.evaluate("video.muted=true")
    screen.play("Two.mp3")
    assert screen.evaluate("video.muted")
    screen.locator("#songHigher").click()
    screen.in_key(1)
    assert screen.evaluate("[scSound.element()!==video,scSound.element().muted]") == [True, True]
    screen.locator("#songLower").click()
    screen.in_key(0)
    assert screen.evaluate("video.muted")


def test_words_and_sound_agree_after_a_jump_in_an_mp3(screen):
    screen.play(words=True)
    assert screen.evaluate("scSound.element()===video")       # from the start its own sound is exact
    screen.evaluate("video.currentTime=24")
    screen.wait_for_function("()=>scSound.element()!==video")
    assert screen.locator("#songKey").text_content() == "Own key"
    in_place(screen)
    screen.evaluate("video.currentTime=9")
    in_place(screen)


SINGER = """()=>{     // how loud the steps and the singer's one high note are, in dB
  const context=new AudioContext(),meter=context.createAnalyser(),bins=new Float32Array(4096);meter.fftSize=8192;meter.smoothingTimeConstant=0;
  context.createMediaStreamSource(scSound.element().captureStream()).connect(meter);
  return new Promise(done=>setTimeout(()=>{
    meter.getFloatFrequencyData(bins);const step=context.sampleRate/8192,most=(from,to)=>Math.max(...bins.slice(Math.round(from/step),Math.round(to/step)));
    done({steps:most(100,1000),singer:most(1900,2100)});context.close()},700));
}"""


@pytest.fixture(scope="module")
def sung(tmp_path_factory):
    """A song with a singer, its music alone that starts 20 ms later, and music of another song."""
    folder = tmp_path_factory.mktemp("sung")
    steps = ".25*sin(2*PI*(110+20*floor(t))*t)+if(lt(mod(t\\,5)\\,.5)\\,.2*(random(0)-.5))"
    made = {}
    for name, sound, more in (("song.mp3", steps + "+.15*sin(2*PI*2000*t)", ()), ("music.m4a", steps, ("-af", "adelay=20:all=1")),
                              ("other.m4a", ".3*(random(1)-.5)", ())):
        subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", f"aevalsrc={sound}:s=48000:d=40", *more,
                        "-ac", "2", str(folder / name)], check=True, timeout=60)
        made[name] = (folder / name).read_bytes()
    return made


def with_music(page, sung, name):
    def lyrics(route):
        answer = route.fetch()
        route.fulfill(response=answer, json={**answer.json(), "music": True})

    page.route("**/lyrics?*", lyrics)
    page.route("**/music?*", lambda route: route.fulfill(status=200, body=sung[name], content_type="audio/mp4", headers={"Content-Length": str(len(sung[name]))}))
    page.play("Sung.mp3", words=True, data=sung["song.mp3"])


def test_the_recorded_singer_gets_quieter_and_the_music_stays(screen, sung):
    with_music(screen, sung, "music.m4a")
    screen.evaluate("video.currentTime=20.2")
    screen.wait_for_function("()=>scSound.element()!==video")
    before = screen.evaluate(SINGER)
    for left in (60, 0):
        screen.command(action="karaoke", value={"voice": left})
        screen.wait_for_function("left=>scSound.element().voice===left", arg=left)
        assert screen.locator("#songVoice").text_content() == f"Singer {left} %"
        screen.evaluate("video.currentTime=20.2")
        now = screen.evaluate(SINGER)
        assert abs(now["steps"] - before["steps"]) < 3, (before, now)       # both recordings fit: nothing cancels
        assert -7 < now["singer"] - before["singer"] < -2 if left else now["singer"] - before["singer"] < -25, (before, now)
    screen.locator("#songHigher").click()       # together with another key
    screen.wait_for_function("()=>scSound.element().voice===0&&globalThis.scSongKey===1")
    in_place(screen)
    assert screen.evaluate("held.size") == 1
    screen.play("Next.mp3")
    assert screen.evaluate("[scSound.voice(),scSound.singer(),held.size]") == [100, False, 0]       # the last song is let go


def test_music_that_does_not_fit_leaves_the_singer_and_the_key_still_works(screen, sung):
    with_music(screen, sung, "other.m4a")
    screen.locator("#songQuieter").click()
    screen.locator("#songNote", has_text="so the singer stays").wait_for()
    assert not screen.locator("#songSinger").is_visible()
    screen.locator("#songHigher").click()
    screen.in_key(1)
    in_place(screen)


@pytest.mark.parametrize("bad, says", [("sound", "cannot take the sound out of this file"), ("answer", "could not be read again"), ("memory", "not enough memory")])
def test_a_song_that_cannot_be_changed_plays_on_and_says_why(screen, bad, says):
    if bad == "memory":
        screen.evaluate("""()=>{const own=OfflineAudioContext.prototype.decodeAudioData;
          OfflineAudioContext.prototype.decodeAudioData=async function(){OfflineAudioContext.prototype.decodeAudioData=own;throw new RangeError("Array buffer allocation failed")}}""")
    screen.route("**/api/media/**", lambda route: (route.fulfill(status=200, body=b"nothing", content_type="audio/mpeg") if bad == "sound"
                                                   else route.abort()) if route.request.resource_type == "fetch" and bad != "memory" else route.continue_())
    screen.play()
    screen.locator("#songHigher").click()
    screen.locator("#songNote", has_text=says).wait_for()
    assert screen.locator("#songKey").text_content() == "Own key"
    assert screen.locator("#songHigher").is_disabled() and screen.locator("#songLower").is_disabled()
    assert screen.evaluate("[scSongReport().can.includes('key'),video.paused,video.muted,held.size]") == [False, False, False, 0]
    phone = screen.context.browser.new_page(viewport={"width": 390, "height": 844})
    phone.goto(screen.url.replace("/screen", "/"))
    phone.locator("#name").fill("Guest")
    phone.locator("#pin").fill(PIN)
    phone.locator("#pin").press("Enter")
    phone.evaluate("location.hash='#screensPanel'")
    phone.locator("#screensList .screen-song summary").click()
    row = phone.locator("#screensList [data-setting=key]")
    row.locator("p", has_text=screen.locator("#songNote").text_content()).wait_for()
    assert row.locator("button:disabled").count() == 2
    phone.close()
    screen.unroute("**/api/media/**")
    screen.play("Two.mp3")                     # the next song has its own chance
    screen.wait_for_function("()=>!songHigher.disabled&&songNote.hidden")


def test_leaving_a_song_or_stopping_keeps_nothing(screen):
    for number in range(10):
        screen.play(f"Song {number}.mp3")
        assert screen.locator("#songKey").text_content() == "Own key"
        screen.locator("#songHigher").click()
        if number % 3 == 2:                    # the next one is chosen while this is still being made
            continue
        screen.in_key(1)
        assert screen.evaluate("held.size") == 1
    screen.command(action="stop")
    screen.wait_for_function("()=>!current&&held.size===0&&!video.muted&&scSound.element()===video")
