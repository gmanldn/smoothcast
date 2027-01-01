"""Open & Play Locally (#5586) in a real headless browser, on a phone and a desktop.

A guest opens a film from their own device on the Live pane and gets a complete
player there: it plays, the bar scrubs to any point and playback continues from it,
full screen is one press away, and one subtitles button adds, switches and hides
subtitles. Nothing is uploaded and the room and its TV are never touched.
Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import wave
from pathlib import Path

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

QUEUED = "/media/Queued.Film.2020.mkv"
LENGTH = 60
# The page's own background presence beat; anything else from a local play is a leak.
BACKGROUND = ("/api/room/access",)
# This loopback browser is the host, so its panels poll POST /api/update on their own; none of
# these is a room command, and none is caused by playing a local file.
HOST_POLLS = ("threads", "store_notice", "failures")
SRT = ("1\n00:00:00,000 --> 00:00:59,000\nHello from the English file\n")
VTT = ("WEBVTT\n\n00:00.000 --> 00:59.000\nBonjour du fichier français\n")

STATE = r"""() => {
  const $ = id => document.getElementById(id);
  const shown = el => !!el && !el.hidden && el.offsetParent !== null
    && getComputedStyle(el).visibility !== 'hidden';
  const video = $('openLocalVideo'), root = $('openLocal');
  const tracks = [...video.textTracks].filter(t => t.kind === 'subtitles');
  const showing = tracks.find(t => t.mode === 'showing');
  return {
    open: shown(root), title: $('openLocalTitle').textContent, status: $('openLocalStatus').textContent,
    tone: $('openLocalStatus').dataset.tone || '', kind: $('openLocalStage').dataset.kind,
    src: video.getAttribute('src') || '', paused: video.paused, time: video.currentTime,
    duration: video.duration, width: video.videoWidth, muted: video.muted, rate: video.playbackRate,
    volume: video.volume, error: video.error ? video.error.code : 0,
    toggle: $('openLocalToggle').textContent, elapsed: $('openLocalElapsed').textContent,
    length: $('openLocalDuration').textContent, seekDisabled: $('openLocalSeek').disabled,
    seekValue: Number($('openLocalSeek').value), seekMax: Number($('openLocalSeek').max),
    seekSpoken: $('openLocalSeek').getAttribute('aria-valuetext') || '',
    subs: $('openLocalSubs').textContent, subsPressed: $('openLocalSubs').getAttribute('aria-pressed'),
    subsLabel: $('openLocalSubs').getAttribute('aria-label') || '', subAdd: shown($('openLocalSubAdd')),
    tracks: tracks.map(t => t.label), showing: showing ? showing.label : '',
    cue: showing && showing.activeCues && showing.activeCues.length ? showing.activeCues[0].text : '',
    fullShown: shown($('openLocalFullscreen')), fullText: $('openLocalFullscreen').textContent,
    isFull: document.fullscreenElement === $('openLocalStage'),
    controlsInFull: !!document.fullscreenElement && document.fullscreenElement.contains($('openLocalSeek')),
    focus: document.activeElement ? document.activeElement.id : '',
    sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    small: [...root.querySelectorAll('button,input[type=range],select')].filter(shown)
      .map(el => [el.id, Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)])
      .filter(([, w, h]) => w < 44 || h < 44),
  };
}"""


def _blue_glow(shadow: str) -> bool:
    """The 9px blue halo a greyed-out main button keeps (#9978): no offset, no spread."""
    match = re.fullmatch(r"color\(srgb ([\d.]+) ([\d.]+) ([\d.]+) / [\d.]+\) 0px 0px 9px 0px", shadow)
    return bool(match) and float(match[3]) > float(match[1])


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, Path]:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "ffmpeg is required to make the journey's film"
    root = tmp_path_factory.mktemp("open-local")
    film = root / "Holiday Film.webm"
    subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=5:duration={LENGTH}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={LENGTH}", "-c:v", "libvpx", "-b:v", "60k",
         "-deadline", "realtime", "-cpu-used", "8", "-g", "5", "-c:a", "libopus", "-b:a", "24k", "-y", str(film)],
        check=True, timeout=300)   # one keyframe a second, so a scrub lands where it was dropped
    song = root / "Song.wav"
    with wave.open(str(song), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 8000 * 5)
    english, french = root / "Holiday Film.en.srt", root / "Holiday Film.fr.vtt"
    english.write_text(SRT, encoding="utf-8")
    french.write_text(VTT, encoding="utf-8")
    broken = root / "Broken.mkv"
    broken.write_bytes(b"this is not a film" * 64)
    notes = root / "notes.pdf"
    notes.write_bytes(b"%PDF-1.4 not media")
    return {"film": film, "song": song, "en": english, "fr": french, "broken": broken, "notes": notes}


class Journey:
    def __init__(self, browser, viewport):
        self.room = Room([QUEUED])
        self.sent: list[str] = []
        self.guest = Guest(browser, self.room, "Ann", viewport)
        self.page = self.guest.page
        self.page.on("request", self._record)
        self.guest.open("homePanel")
        # The host's Settings panels read their state once, after the settings arrive (#9128).
        # On a slow runner that is after the join, so wait for both before recording.
        self.page.wait_for_function("() => document.querySelector('#hostSpeed option') !== null"
                                    " && document.getElementById('hostStorageCurrent').textContent !== ''")
        self.before = (self.room.app.now_playing, self.room.app.state, len(self.room.app.queue))
        self.sent.clear()

    def state(self) -> dict:
        return self.page.evaluate(STATE)

    def wait(self, condition: str, what: str) -> dict:
        try:
            self.page.wait_for_function("() => { const s = (%s)(); return %s; }" % (STATE, condition), timeout=15000)
        except Exception as exc:  # noqa: BLE001 - report the page's own state with the timeout
            raise AssertionError(f"{what}: {self.state()}") from exc
        return self.state()

    def choose(self, *paths: Path) -> None:
        with self.page.expect_file_chooser() as chooser:
            self.page.locator("#openLocalNow").click()
        chooser.value.set_files([str(path) for path in paths])

    def playing(self) -> dict:
        self.wait("s.open && s.duration > 0 && !s.seekDisabled", "the film never became ready")
        if self.state()["paused"]:
            self.page.locator("#openLocalToggle").click()
        return self.wait("!s.paused && s.time > 0.2", "the film never started playing")

    def _record(self, request) -> None:
        if request.method == "GET":
            return
        # The transcript panel asks once after a load (#8530); any other op is a room command.
        if request.url.split("?", 1)[0].endswith("/api/transcript") and request.post_data == '{"op":"status"}':
            return
        if request.url.split("?", 1)[0].endswith("/api/update"):
            try:
                if json.loads(request.post_data or "{}").get("action") in HOST_POLLS:
                    return
            except (ValueError, AttributeError):
                pass
        self.sent.append(f"{request.method} {request.url} {(request.post_data or '')[:120]}".rstrip())

    def scrub(self, seconds: float) -> None:
        self.page.eval_on_selector("#openLocalSeek", """(el, value) => {
          el.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
          el.value = String(value);
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          el.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}));
        }""", seconds)

    def expire_session(self) -> None:
        # The page only declares expiry from its status poll, never with one still in flight.
        self.page.wait_for_function("() => statusRequest === null && (expireSession(), true)")

    def finish(self) -> None:
        leaked = [entry for entry in self.sent if not entry.split()[1].split("?", 1)[0].endswith(BACKGROUND)]
        assert leaked == [], f"local playback sent room requests: {leaked}"
        assert (self.room.app.now_playing, self.room.app.state, len(self.room.app.queue)) == self.before
        self.guest.assert_clean()

    def close(self) -> None:
        self.room.close()


VIEWPORTS = pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])


@VIEWPORTS
def test_button_is_prominent_beside_the_cast_button(viewport):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            layout = journey.page.evaluate("""() => {
              const box = id => document.getElementById(id).getBoundingClientRect();
              const cast = box('uploadCastNow'), local = box('openLocalNow');
              const node = document.getElementById('openLocalNow');
              return {sameRow: Math.abs(cast.top - local.top) < 2, stacked: local.top >= cast.bottom - 1,
                      cast: [cast.width, cast.height], local: [local.width, local.height],
                      sibling: node.previousElementSibling.id, text: node.textContent,
                      border: getComputedStyle(node).borderTopWidth, weight: getComputedStyle(node).fontWeight,
                      firstScreen: local.top >= 0 && local.bottom <= innerHeight,
                      columns: getComputedStyle(node.parentElement).gridTemplateColumns.split(' ').length,
                      sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                      playerHidden: document.getElementById('openLocal').hidden};
            }""")
            assert layout["sibling"] == "uploadCastNow" and layout["text"] == "Open & Play Locally"
            assert layout["sameRow"] or layout["stacked"], layout
            assert layout["local"][1] >= 44 and layout["local"][0] >= 120, layout
            # A true sibling: never smaller than the cast button beside it.
            assert layout["local"][0] >= layout["cast"][0] - 1 and layout["local"][1] >= layout["cast"][1] - 1, layout
            assert layout["border"] == "2px" and int(layout["weight"]) >= 600, layout
            assert layout["sideways"] == 0 and layout["playerHidden"], layout
            if viewport[0] >= 1000:   # one row of five on a desktop, on the first screen
                assert layout["firstScreen"] and layout["sameRow"] and layout["columns"] == 5, layout
            else:                     # phones pair it with the cast button, after the transport
                assert layout["sameRow"] and layout["columns"] == 2, layout
            journey.finish()
        finally:
            journey.close()


@VIEWPORTS
def test_open_play_scrub_and_keep_playing_from_there(viewport, media):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            journey.choose(media["film"])
            state = journey.playing()
            assert state["title"] == "Holiday Film.webm" and state["kind"] == "video" and state["width"] == 160
            assert state["src"].startswith("blob:") and state["error"] == 0
            assert state["length"] == "1:00" and abs(state["seekMax"] - LENGTH) < 1
            assert state["toggle"] == "Pause" and "nothing is uploaded" in state["status"].lower()
            assert state["small"] == [], f"controls under 44 px: {state['small']}"
            assert state["sideways"] == 0, "the player scrolls sideways"

            journey.scrub(12)
            state = journey.wait("s.time >= 12.3 && !s.paused", "playback did not continue from the scrubbed point")
            assert state["time"] < 16 and state["elapsed"] == "0:12" and "12 seconds of 1 minute" in state["seekSpoken"]
            assert abs(state["seekValue"] - state["time"]) < 1.5

            journey.scrub(3)   # and back again
            state = journey.wait("s.time >= 3.2 && s.time < 8 && !s.paused", "scrubbing back did not resume")

            journey.page.locator("#openLocalToggle").click()
            journey.wait("s.paused && s.toggle === 'Play'", "pause did not pause")
            journey.scrub(15)  # scrubbed while paused: stays paused at the new point
            state = journey.wait("Math.abs(s.time - 15) < 0.5 && s.paused && s.elapsed === '0:15'", "paused scrub was lost")
            journey.page.locator("#openLocalToggle").click()
            journey.wait("!s.paused && s.time > 15.2", "play did not resume from the paused scrub point")

            journey.page.locator("#openLocalBack").click()
            journey.wait("s.time < 8", "-10s did not go back")
            journey.page.locator("#openLocalForward").click()
            journey.wait("s.time > 14", "+10s did not go forward")
            journey.finish()
        finally:
            journey.close()


@VIEWPORTS
def test_full_screen_keeps_the_controls_and_returns(viewport, media):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            journey.choose(media["film"])
            state = journey.playing()
            assert state["fullShown"] and state["fullText"] == "Full screen"
            journey.page.locator("#openLocalFullscreen").click()
            state = journey.wait("s.isFull", "full screen was not entered")
            assert state["controlsInFull"] and state["fullText"] == "Exit full screen" and not state["paused"]
            journey.scrub(10)  # scrubbing still works in full screen
            journey.wait("s.isFull && s.time >= 10.2 && !s.paused", "scrub failed in full screen")
            journey.page.locator("#openLocalFullscreen").click()
            state = journey.wait("!s.isFull", "full screen was not left")
            assert state["fullText"] == "Full screen" and not state["paused"]
            journey.page.locator("#openLocalVideo").dblclick()
            journey.wait("s.isFull", "double-click did not enter full screen")
            journey.page.locator("#openLocalVideo").dblclick()
            journey.wait("!s.isFull", "double-click did not leave full screen")
            journey.finish()
        finally:
            journey.close()


@VIEWPORTS
def test_one_subtitles_button_adds_switches_and_hides(viewport, media):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            journey.choose(media["film"])
            state = journey.playing()
            assert state["subs"] == "Add subtitles…" and state["subsPressed"] == "false" and not state["subAdd"]
            assert state["tracks"] == []
            journey.page.locator("#openLocalSmartSubs").click()
            assert journey.page.locator("#openLocalSubtitleDialog").evaluate("el => el.open")

            with journey.page.expect_file_chooser() as chooser:   # nothing yet: the button asks for a file
                journey.page.locator("#openLocalSubs").click()
            chooser.value.set_files(str(media["en"]))
            state = journey.wait("s.tracks.length === 1 && s.showing === 'English' && s.cue", "the subtitle file was not shown")
            assert state["cue"] == "Hello from the English file"
            assert state["subs"] == "Subtitles: English" and state["subsPressed"] == "true" and state["subAdd"]
            assert not state["paused"], "adding subtitles interrupted playback"

            with journey.page.expect_file_chooser() as chooser:
                journey.page.locator("#openLocalSubAdd").click()
            chooser.value.set_files(str(media["fr"]))
            state = journey.wait("s.tracks.length === 2 && s.showing && s.showing !== 'English' && s.cue",
                                 "the second subtitle file was not shown")
            french = state["showing"]
            assert state["cue"] == "Bonjour du fichier français" and state["subs"] == f"Subtitles: {french}"

            journey.page.locator("#openLocalSubs").click()        # last track -> off
            state = journey.wait("s.subs === 'Subtitles: Off'", "subtitles did not turn off")
            assert state["showing"] == "" and state["subsPressed"] == "false" and "English" in state["subsLabel"]
            journey.page.locator("#openLocalSubs").click()        # off -> first
            journey.wait("s.showing === 'English' && s.cue === 'Hello from the English file'", "English did not return")
            journey.page.locator("#openLocalSubs").click()        # first -> second
            journey.wait(f"s.showing === {french!r}", "the button did not move to the second subtitles")

            journey.page.locator("#openLocalSubPosition").select_option("top")
            journey.page.locator("#openLocalSubSize").select_option("large")
            journey.page.locator("#openLocalSubBackground").select_option("transparent")
            assert journey.page.locator("#openLocalVideo").evaluate("v => v.dataset.subSize === 'large' && v.dataset.subBackground === 'transparent'")
            journey.page.wait_for_function("() => [...document.getElementById('openLocalVideo').textTracks].some(t => t.mode === 'showing' && t.activeCues?.[0]?.line === 0)")
            journey.page.locator("#openLocalSubtitleDialog button[type=submit]").click()
            journey.page.locator("#openLocalSmartSubs").focus()
            journey.page.keyboard.press("c")                      # the same step from the keyboard
            journey.wait("s.subs === 'Subtitles: Off'", "C did not switch subtitles")

            journey.page.locator("#openLocalSmartSubs").click()
            with journey.page.expect_file_chooser() as chooser:   # a file that is not subtitles is refused
                journey.page.locator("#openLocalSubAdd").click()
            chooser.value.set_files(str(media["notes"]))
            state = journey.wait("s.tone === 'error'", "an unreadable subtitle file was not reported")
            assert len(state["tracks"]) == 2 and not state["paused"]
            journey.page.locator("#openLocalSubtitleDialog button[type=submit]").click()
            journey.finish()
        finally:
            journey.close()


def test_film_and_subtitles_chosen_together_start_with_subtitles_on(media):
    with chromium() as browser:
        journey = Journey(browser, (1280, 900))
        try:
            journey.choose(media["fr"], media["film"], media["en"])
            journey.playing()
            state = journey.wait("s.tracks.length === 2 && s.cue", "subtitles chosen with the film were not shown")
            assert state["title"] == "Holiday Film.webm", state
            assert "English" in state["tracks"] and len(state["tracks"]) == 2, state
            assert journey.page.evaluate("""() => [...document.getElementById('openLocalVideo').textTracks]
              .filter(t => t.mode !== 'disabled').length""") == 1, "two sets of subtitles overlap"
            # The browser's own language decides which of the two starts on.
            assert state["showing"] == "English" and state["cue"] == "Hello from the English file", state
            journey.finish()
        finally:
            journey.close()


def test_keyboard_plays_scrubs_mutes_and_changes_speed_and_volume(media):
    with chromium() as browser:
        journey = Journey(browser, (1280, 900))
        try:
            journey.choose(media["film"])
            journey.playing()
            journey.scrub(12)
            journey.wait("s.time >= 12", "scrub")
            # A click on the player (not on a control) is how the keyboard reaches it.
            journey.page.locator("#openLocalControls").click(position={"x": 3, "y": 3})
            assert journey.state()["focus"] == "openLocalStage"
            journey.page.keyboard.press("k")
            journey.wait("s.paused", "K did not pause")
            # Keys that command the room elsewhere on the page do nothing here: not to this
            # player, and (checked by ``finish``) never to the TV.
            for room_key in ("s", "j", "l", ",", ".", "Home", "n", "p"):
                journey.page.keyboard.press(room_key)
            state = journey.state()
            assert state["paused"] and state["open"] and abs(state["time"] - 12) < 3, state
            journey.page.keyboard.press("Space")
            journey.wait("!s.paused", "Space did not play")
            journey.page.keyboard.press("ArrowLeft")
            journey.wait("s.time < 6", "Left did not go back 10 s")
            journey.page.keyboard.press("5")
            journey.wait("s.time >= 30 && s.time < 36", "5 did not jump to the middle")
            journey.page.keyboard.press("m")
            journey.wait("s.muted", "M did not mute")
            journey.page.keyboard.press("m")
            journey.wait("!s.muted", "M did not unmute")
            journey.page.keyboard.press("f")
            journey.wait("s.isFull", "F did not enter full screen")
            journey.page.keyboard.press("f")
            journey.wait("!s.isFull", "F did not leave full screen")

            journey.page.locator("#openLocalSeek").focus()        # the bar itself steps with the arrows
            before = journey.state()["time"]
            journey.page.keyboard.press("ArrowRight")
            journey.wait(f"s.time > {before} && s.time < {before} + 5", "the bar's own arrow step was hijacked")

            journey.page.locator("#openLocalRate").select_option("1.5")
            journey.wait("s.rate === 1.5", "speed did not change")
            journey.page.eval_on_selector("#openLocalVolume", """el => {
              el.value = '40'; el.dispatchEvent(new Event('input', {bubbles: true})); }""")
            journey.wait("Math.abs(s.volume - 0.4) < 0.01", "volume did not change")
            journey.finish()
        finally:
            journey.close()


def test_close_releases_the_file_and_returns_focus_then_another_file_opens(media):
    with chromium() as browser:
        journey = Journey(browser, (320, 800))
        try:
            journey.choose(media["film"])
            journey.playing()
            journey.page.locator("#openLocalClose").click()
            state = journey.wait("!s.open", "close did not hide the player")
            assert state["src"] == "" and state["focus"] == "openLocalNow" and state["tracks"] == []

            journey.choose(media["song"])                          # audio: no picture, no full screen
            state = journey.wait("s.open && s.kind === 'audio' && s.duration > 0", "the song did not open")
            assert state["title"] == "Song.wav" and not state["fullShown"] and state["length"] == "0:05"
            assert state["small"] == [] and state["sideways"] == 0

            with journey.page.expect_file_chooser() as chooser:    # replace it without closing first
                journey.page.locator("#openLocalAnother").click()
            chooser.value.set_files(str(media["film"]))
            state = journey.wait("s.kind === 'video' && s.duration > 30 && s.title === 'Holiday Film.webm'",
                                 "the next file did not replace the song")
            assert state["fullShown"] and state["tracks"] == []
            journey.finish()
        finally:
            journey.close()


def test_a_file_the_browser_cannot_play_says_so_and_points_to_casting(media):
    with chromium() as browser:
        journey = Journey(browser, (320, 800))
        try:
            journey.choose(media["broken"])
            state = journey.wait("s.tone === 'error'", "an unplayable file was not reported")
            assert "Broken.mkv" in state["status"] and "Choose a file to cast" in state["status"]
            assert state["seekDisabled"] and state["open"]

            journey.choose(media["notes"])                         # not media at all
            state = journey.wait("s.tone === 'error' && !s.status.includes('Broken')", "a non-media file was not refused")
            assert "not a video or audio file" in state["status"]

            journey.choose(media["film"])                          # and the player recovers
            state = journey.playing()
            assert state["tone"] == "" and state["error"] == 0
            journey.finish()
        finally:
            journey.close()

@VIEWPORTS
def test_entry_action_style_is_identical_and_accessible(viewport):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            page = journey.page
            for scheme in ("dark", "light"):
                page.emulate_media(color_scheme=scheme, forced_colors="none", reduced_motion="reduce")
                result = page.evaluate("""() => {
                  const ids = ['uploadCastNow','openLocalNow','homeChooseScreen','homeAddToggle','identifyExternal'];
                  const identify = document.getElementById('identifyExternal');
                  const wasDisabled = identify.disabled;
                  const paint = node => {
                    const s = getComputedStyle(node);
                    return [s.backgroundImage,s.backgroundColor,s.color,s.boxShadow,s.opacity,s.borderRadius];
                  };
                  const disabled = getComputedStyle(identify);
                  const disabledAppearance = [disabled.boxShadow, disabled.opacity, disabled.backgroundColor, disabled.backgroundImage];
                  identify.disabled = false;
                  const styles = ids.map(id => {
                    const node = document.getElementById(id), s = getComputedStyle(node);
                    if (node.dataset.entryAction !== "true") throw new Error("Missing primary role: " + id);
                    return [s.backgroundImage,s.color,s.borderTopColor,s.borderTopWidth,
                            s.borderRadius,s.boxShadow,s.fontWeight,s.fontSize];
                  });
                  const heights = ids.map(id => document.getElementById(id).getBoundingClientRect().height);
                  identify.disabled = wasDisabled;
                  // Enumerate controls independently of the styling hook, including hidden fine
                  // controls. Exercise their CSS state without sending any playback commands.
                  const selectors = [
                    ...ids.map(id => '#' + id),
                    ...['previous','play_pause','next','stop'].map(action =>
                      '#playback .np-transport button[data-action="' + action + '"]'),
                    ...['seekBackTen','seekForwardTen','toggleMute','pictureOpen','subtitlesOpen']
                      .map(id => '#' + id)
                  ];
                  const category = selectors.map(selector => {
                    const matches = document.querySelectorAll(selector);
                    if (matches.length !== 1) return {selector,count:matches.length};
                    const node = matches[0], original = node.disabled;
                    try {
                      if (node.tagName === 'BUTTON') node.disabled = false;
                      const enabled = paint(node);
                      let disabled = null;
                      if (node.tagName === 'BUTTON') {
                        node.disabled = true;
                        disabled = paint(node);
                        node.disabled = false;
                      }
                      const typography = getComputedStyle(node);
                      return {selector,count:1,hook:node.getAttribute('data-entry-action'),
                              enabled,disabled,restored:paint(node),
                              weight:typography.fontWeight,size:parseFloat(typography.fontSize),
                              family:typography.fontFamily,inherited:getComputedStyle(node.parentElement).fontFamily,
                              expectedSize:parseFloat(getComputedStyle(document.documentElement).fontSize) *
                                (matchMedia('(max-width:480px)').matches || node.closest('#quickCastCard .actions') ? 1 : 1.0625)};
                    } finally {
                      if (node.tagName === 'BUTTON') node.disabled = original;
                    }
                  });
                  return {styles, heights, wasDisabled, disabledAppearance, category};
                }""")
                first = result["styles"][0]
                # #7509: all five entry actions (identify included) share one style. Since #10652 it is
                # the quiet one: the paste box's Add above them is the bright button.
                assert all(style == first for style in result["styles"]), result
                assert first[0] == "none" and first[3] == "2px" and first[5] == "none"
                assert all(height >= 44 for height in result["heights"])
                assert result["wasDisabled"], result
                assert result["disabledAppearance"] == ["none", "1", "rgba(0, 0, 0, 0)", "none"]
                resting_glow = next(control["disabled"][3] for control in result["category"]
                                    if control["selector"] == "#seekBackTen")
                assert _blue_glow(resting_glow), result
                disabled_blue = ["none", "rgb(40, 93, 140)", "rgb(244, 247, 251)", resting_glow, "1", "12px"]
                quiet = {"#uploadCastNow", "#openLocalNow", "#homeChooseScreen", "#homeAddToggle", "#identifyExternal"}
                assert len(result["category"]) == 14
                for control in result["category"]:
                    assert control["count"] == 1 and control["hook"] == "true", control
                    assert control["weight"] == "800" and control["family"] == control["inherited"], control
                    assert control["size"] == pytest.approx(control["expectedSize"], abs=0.02), control
                    paint = control["enabled"]
                    if control["selector"] in quiet:
                        assert paint[0] == "none" and paint[3:] == ["none", "1", "12px"], control
                        if control["disabled"] is not None:    # off must never look the same as on
                            assert control["disabled"][1] != paint[1] and control["disabled"][2] != paint[2], control
                        assert control["restored"] == paint, control
                        continue
                    assert "linear-gradient(135deg" in paint[0], control
                    assert "rgb(36, 227, 237)" in paint[0] and "rgb(80, 173, 255)" in paint[0], control
                    assert paint[2] == "rgb(7, 27, 45)" and paint[3] != "none", control
                    assert paint[4:] == ["1", "12px"], control
                    if control["disabled"] is not None:
                        # Independent transport inventory: these four retain
                        # primary paint even when playback is unavailable.
                        expected_disabled = paint if ".np-transport " in control["selector"] else disabled_blue
                        assert control["disabled"] == expected_disabled, control
                    assert control["restored"] == paint, control
            page.emulate_media(forced_colors="active")
            assert page.locator("#openLocalNow").evaluate("(el) => getComputedStyle(el).boxShadow") == "none"
            page.emulate_media(forced_colors="none")
            greyed = page.locator("#openLocalNow").evaluate(
                "(el) => {const on=getComputedStyle(el).color;el.disabled=true;return [on,getComputedStyle(el).color]}")
            assert greyed[0] != greyed[1], greyed
            page.locator("#openLocalNow").evaluate("(el) => {el.disabled=false}")
            page.locator("#uploadCastNow").focus()
            page.keyboard.press("Tab")
            assert page.locator("#openLocalNow").evaluate("(el) => document.activeElement === el")
            assert page.locator("#openLocalNow").evaluate(
                "(el) => getComputedStyle(el).outlineStyle") == "solid"
        finally:
            journey.close()


@VIEWPORTS
def test_queue_and_smart_upload_share_live_entry_style(viewport):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            page = journey.page
            for scheme in ("dark", "light"):
                page.emulate_media(color_scheme=scheme, forced_colors="none")
                result = page.evaluate("""() => {
                  // Fill, colour, border, radius, glow and weight must match; the compact
                  // Live row (#5924) deliberately sets a smaller font size.
                  const style = el => {
                    const s = getComputedStyle(el);
                    return [s.backgroundImage,s.color,s.borderTopColor,s.borderTopWidth,
                            s.borderRadius,s.boxShadow,s.fontWeight];
                  };
                  const share = document.getElementById('queueShareFolder');
                  const start = document.getElementById('smartUploadStart');
                  const disabledGlow = getComputedStyle(start).boxShadow;
                  const wasDisabled = start.disabled;
                  start.disabled = false;
                  // Queue's other add routes are deliberately quiet beside its paste box (#10652).
                  const ids = ['linkSubmit','smartUploadStart'];
                  const same = ids.every(id => JSON.stringify(style(document.getElementById(id))) ===
                      JSON.stringify(style(document.getElementById('liveLinkGo'))));
                  start.disabled = wasDisabled;
                  share.hidden = true;
                  return {same, disabledGlow, hiddenDisplay:getComputedStyle(share).display,
                          neutral:getComputedStyle(document.getElementById('smartUploadPause')).backgroundImage,
                          entry:style(start)[0]};
                }""")
                assert result["same"], result
                assert _blue_glow(result["disabledGlow"]), result
                assert result["hiddenDisplay"] == "none"
                assert result["neutral"] != result["entry"]
        finally:
            journey.close()


@VIEWPORTS
def test_open_file_scrub_and_room_cast_are_independent_in_both_directions(viewport, media):
    """Real local decoder + portal transport; only the remote receiver is simulated."""
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            room, page = journey.room, journey.page
            room.app._cast_path(QUEUED, 120)
            page.evaluate("refresh()")
            page.wait_for_function("() => document.getElementById('title').textContent.includes('Queued')")
            journey.before = (room.app.now_playing, room.app.state, len(room.app.queue))
            journey.sent.clear()
            journey.choose(media["film"])
            state = journey.playing()
            local_src = state["src"]
            journey.scrub(12)
            journey.wait("s.time >= 12.2 && !s.paused", "local seek did not continue during cast")
            page.locator("#openLocalToggle").click()
            journey.wait("s.paused", "local pause failed")
            journey.scrub(20)
            journey.wait("s.paused && Math.abs(s.time-20)<0.5", "local paused seek failed")
            assert room.app.position == 120
            journey.finish()  # no local commands or uploads escaped to the room

            page.locator("#openLocalViewSwitch").click()
            page.locator('[data-action="play_pause"]').first.click()
            page.wait_for_function("() => document.getElementById('state').textContent.includes('Paused')")
            assert room.app.state == "PAUSED"
            assert journey.state()["src"] == local_src and journey.state()["paused"]
            assert abs(journey.state()["time"] - 20) < 0.5
            page.locator("#openLocalViewSwitch").click()
            page.locator("#openLocalToggle").click()
            journey.wait("!s.paused && s.time>20.2", "local playback did not resume")
            page.locator("#openLocalViewSwitch").click()
            page.locator('[data-action="stop"]').first.click()
            page.wait_for_function("() => document.getElementById('title').textContent === 'Nothing playing'")
            assert room.app.now_playing is None
            journey.wait("s.time>20.5 && !s.paused", "room stop interrupted local playback")
            assert journey.state()["src"] == local_src

            room.app._cast_path(QUEUED, 30)
            page.evaluate("refresh()")
            page.wait_for_function("() => document.getElementById('title').textContent.includes('Queued')")
            journey.before = (room.app.now_playing, room.app.state, len(room.app.queue))
            journey.sent.clear()
            page.locator("#openLocalViewSwitch").click()
            page.locator("#openLocalClose").click()
            journey.wait("!s.open && !s.src", "local close failed")
            assert room.app.position == 30
            journey.finish()
        finally:
            journey.close()


@VIEWPORTS
def test_private_file_survives_pane_changes_and_blocks_roll_during_cast(viewport, media):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            room, page = journey.room, journey.page
            room.app._cast_path(QUEUED, 120)
            page.evaluate("refresh()")
            page.wait_for_function("() => document.getElementById('title').textContent.includes('Queued')")
            journey.before = (room.app.now_playing, room.app.state, len(room.app.queue))
            journey.sent.clear()
            journey.choose(media["film"])
            source = journey.playing()["src"]
            journey.scrub(12)
            journey.wait("s.time >= 12.2 && !s.paused", "local file never reached seek")
            assert page.evaluate("reloadBlocked()")
            journey.guest.open("queuePanel")
            assert page.evaluate("retainedLocalFile() && reloadBlocked()")
            journey.wait("s.time > 12.5 && !s.paused", "pane change interrupted decoder")
            assert journey.state()["src"] == source
            journey.guest.open("homePanel")
            page.locator("#openLocalToggle").click()
            journey.wait("s.paused", "local pause failed")
            assert page.evaluate("retainedLocalFile() && reloadBlocked()")
            assert room.app.position == 120
            page.locator("#openLocalClose").click()
            journey.wait("!s.open && !s.src", "local file not released")
            assert not page.evaluate("retainedLocalFile()")
            journey.finish()
        finally:
            journey.close()


@VIEWPORTS
@pytest.mark.parametrize("atomic", [True, False], ids=["native-move", "connected-fallback"])
def test_private_file_remains_accessible_during_room_reconnection(viewport, media, atomic):
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            room, page = journey.room, journey.page
            room.app._cast_path(QUEUED, 120)
            page.evaluate("refresh()")
            page.wait_for_function("() => document.getElementById('title').textContent.includes('Queued')")
            journey.before = (room.app.now_playing, room.app.state, len(room.app.queue))
            journey.sent.clear()
            journey.choose(media["film"])
            source = journey.playing()["src"]
            if not atomic:
                page.evaluate("() => Object.defineProperty(Element.prototype,'moveBefore',{value:undefined,configurable:true})")
            page.evaluate("() => {window.localFixture=document.getElementById('openLocalVideo');}")
            journey.scrub(12)
            journey.wait("s.time >= 12.2 && !s.paused", "local file never reached seek")
            page.locator("#openLocalToggle").focus()
            journey.expire_session()
            page.locator("#dashboard").wait_for(state="hidden")
            page.locator("#login").wait_for(state="visible")
            page.locator("#localFileRecovery #openLocal").wait_for(state="visible")
            journey.wait("s.time>12.5 && !s.paused", "room expiry interrupted private playback")
            assert journey.state()["src"] == source
            assert page.evaluate("() => localFixture===document.getElementById('openLocalVideo')")
            # A keyboard user on the player keeps focus, and with it the player's keys.
            assert journey.state()["focus"] == "openLocalToggle"
            page.keyboard.press("k")
            journey.wait("s.paused", "local keys lost after the player was parked")
            page.keyboard.press("k")
            journey.wait("!s.paused", "local keys could not resume while disconnected")
            page.locator("#openLocalToggle").click()
            journey.wait("s.paused", "local pause unavailable while disconnected")
            journey.scrub(25)
            journey.wait("s.paused && Math.abs(s.time-25)<0.5", "disconnected scrub failed")
            assert room.app.position == 120
            journey.finish()

            # Rejoin through the real login form; local playback is not an upload.
            page.locator("#name").fill("Ann")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            page.locator("#localFileRecovery").wait_for(state="hidden")
            # Focus left the hidden login form for the room, as on any other join.
            assert journey.state()["focus"] == "homeHeading"
            journey.guest.open("homePanel")
            assert page.locator("#playback #openLocal").is_visible()
            assert page.evaluate("() => localFixture===document.getElementById('openLocalVideo')")
            assert journey.state()["src"] == source
            journey.wait("s.paused && Math.abs(s.time-25)<0.5", "rejoin changed local pause or position")
            journey.sent.clear()
            page.locator("#openLocalToggle").click()
            journey.wait("!s.paused && s.time>25.2", "local resume after reconnect failed")
            # Closing during another expiry must also remove the recovery surface.
            page.locator("#homeHeading").focus()
            journey.expire_session()
            page.locator("#localFileRecovery #openLocal").wait_for(state="visible")
            # Focus outside the player still goes to the form that reconnects.
            assert journey.state()["focus"] == "name"
            # Focus held in the player survives both moves of a background rejoin and expiry.
            page.locator("#openLocalToggle").focus()
            # Submitting from script leaves focus on the player, unlike a click on Join.
            # Joining posts the login, then the page's own project read; both are expected.
            with page.expect_response(lambda r: r.url.endswith("/api/mix-projects")):
                page.evaluate("""() => {document.getElementById('name').value='Ann';
                  document.getElementById('loginForm').requestSubmit();}""")
            page.locator("#dashboard").wait_for(state="visible")
            journey.sent.clear()
            page.locator("#localFileRecovery").wait_for(state="hidden")
            assert journey.state()["focus"] == "openLocalToggle"
            journey.expire_session()
            page.locator("#localFileRecovery #openLocal").wait_for(state="visible")
            assert journey.state()["focus"] == "openLocalToggle"
            with page.expect_file_chooser() as chooser:
                page.locator("#openLocalAnother").click()
            chooser.value.set_files(str(media["song"]))
            journey.wait("s.open && s.title === 'Song.wav' && s.duration > 0", "open another failed while parked")
            assert page.locator("#localFileRecovery #openLocal").is_visible()
            assert page.evaluate("() => localFixture===document.getElementById('openLocalVideo')")
            page.locator("#openLocalClose").click()
            page.locator("#localFileRecovery").wait_for(state="hidden")
            assert not page.evaluate("retainedLocalFile()")
            assert room.app.position == 120
            journey.finish()
        finally:
            journey.close()


@VIEWPORTS
@pytest.mark.parametrize("media_key", ["song", "film"])
def test_local_file_occupies_the_only_visible_live_playback_surface(viewport, media, media_key):
    """Local selection replaces the room presentation without touching its state."""
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            page = journey.page
            journey.choose(media[media_key])
            state = journey.wait("s.open && s.duration > 0", "local file never became ready")
            if not state["paused"]:
                page.locator("#openLocalToggle").click()
                journey.wait("s.paused", "local pause failed")
            source = state["src"]
            assert page.locator("#openLocalControls").is_visible()
            assert page.locator("#openLocalAudioPreview").is_visible() == (media_key == "song")
            for selector in ("#playback .np-overview", "#playback .np-timeline",
                             "#playback .np-control-deck", "#livePlaybackExtras"):
                assert not page.locator(selector).is_visible(), selector
            page.evaluate("refresh()")
            assert page.locator("#openLocalControls").is_visible()
            assert not page.locator("#playback .np-overview").is_visible()
            page.locator("#openLocalViewSwitch").click()
            assert not page.locator("#openLocalControls").is_visible()
            assert page.locator("#playback .np-overview").is_visible()
            assert page.locator("#playback .np-control-deck").is_visible()
            assert page.evaluate("retainedLocalFile() && reloadBlocked()")
            page.locator("#openLocalViewSwitch").click()
            assert page.locator("#openLocalControls").is_visible()
            assert journey.state()["src"] == source and journey.state()["paused"]
            page.locator("#openLocalClose").click()
            assert not page.locator("#openLocalViewSwitch").is_visible()
            assert page.locator("#playback .np-overview").is_visible()
            assert page.locator("#playback .np-control-deck").is_visible()
            journey.finish()
        finally:
            journey.close()
