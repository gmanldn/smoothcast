"""Headless Chromium: local preview first-frame latency and error recovery (#4410).

The portal is replaced by routed synthetic responses, so no receiver, room or
real GUI is involved. The page only contains the local preview panel.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_local_preview

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

ORIGIN = "http://preview.test"
GENERATION = "ab" * 32
STATE = {"queue": [{"id": "q1", "title": "Synthetic", "media_kind": "video"}],
         "active": False}


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required for synthetic media")
    path = tmp_path_factory.mktemp("film") / "film.webm"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=5:duration=2",
                    "-c:v", "libvpx", "-b:v", "100k", "-an", str(path)], check=True, timeout=60)
    return path.read_bytes()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield chromium
        chromium.close()


def _open(browser, stream_body, prepare_status=422, *, state=STATE, mime="video/webm", room_surface=False):
    page = browser.new_page()
    seen = []

    def route(r):
        url = r.request.url
        seen.append(url)
        if url == ORIGIN + "/":
            panel = portal_local_preview.panel_html()
            if room_surface:
                panel = ('<section id="playback"><div class="np-overview">TV preview</div>'
                         '<div class="np-timeline">TV timeline</div><div class="np-control-deck">TV controls</div>'
                         '<div id="livePlaybackExtras">' + panel + '</div></section>')
            return r.fulfill(status=200, content_type="text/html", body="<!doctype html><title>t</title>" + panel)
        if url == ORIGIN + "/sub.vtt":
            return r.fulfill(status=200, content_type="text/vtt",
                             body="WEBVTT\n\n00:00:00.600 --> 00:00:01.400\nHello preview\n")
        if "/api/media/q1" not in url:
            return r.fulfill(status=404, body="")
        if "prepare=1" in url:
            return r.fulfill(status=prepare_status, content_type="application/json",
                             body='{"error":"Could not prepare local media"}')
        if "generation=" not in url:
            return r.fulfill(status=200, content_type="application/json",
                             body='{"ok":true,"mime":"%s","generation":"%s"}' % (mime, GENERATION))
        rng = r.request.headers.get("range", "")
        if rng.startswith("bytes="):  # seekable like the real range-capable media route
            start, _, end = rng[6:].partition("-")
            first = int(start or 0)
            last = min(int(end) if end else len(stream_body) - 1, len(stream_body) - 1)
            return r.fulfill(status=206, content_type=mime, body=stream_body[first:last + 1],
                             headers={"Accept-Ranges": "bytes",
                                      "Content-Range": "bytes %d-%d/%d" % (first, last, len(stream_body))})
        r.fulfill(status=200, content_type=mime, body=stream_body, headers={"Accept-Ranges": "bytes"})

    page.route("**/*", route)
    page.goto(ORIGIN + "/", wait_until="load")
    page.evaluate("s => scLocalPreview.update(s, 'csrf-token')", state)
    assert page.locator("#localPreviewPlay").is_hidden()
    page.locator("#localPreviewDisclosure").click()
    return page, seen


def test_first_frame_latency_is_recorded_for_synthetic_media(browser, film):
    page, seen = _open(browser, film)
    try:
        assert page.evaluate("document.getElementById('localPreviewVideo').dataset.firstFrameMs") is None
        page.click("#localPreviewPlay")
        page.wait_for_function("document.getElementById('localPreviewVideo').dataset.firstFrameMs !== undefined",
                               timeout=15000)
        ms = int(page.evaluate("document.getElementById('localPreviewVideo').dataset.firstFrameMs"))
        assert 0 <= ms < 10000
        assert not any("/api/action" in url for url in seen)
        assert page.locator("#localPreviewChooser").is_hidden()
        assert page.locator("#localPreviewDevice").is_hidden()
        assert page.locator("#localPreviewVideo").is_visible()
    finally:
        page.close()


def test_undecodable_media_recovers_without_stuck_player_or_room_commands(browser):
    page, seen = _open(browser, b"this is not a video" * 50)
    try:
        page.click("#localPreviewPlay")
        page.wait_for_function("!document.getElementById('localPreviewPlay').hidden"
                               " && document.getElementById('localPreviewVideo').hidden", timeout=15000)
        assert any("prepare=1" in url for url in seen), "native decode failure must fall back to preparation"
        assert page.evaluate("document.getElementById('localPreviewVideo').dataset.firstFrameMs") is None
        assert page.evaluate("document.getElementById('localPreviewVideo').hasAttribute('src')") is False
        assert page.evaluate("document.getElementById('localPreviewStatus').textContent").strip()
        assert not page.evaluate("document.getElementById('localPreviewPlay').disabled")
        assert not any("/api/action" in url for url in seen)
    finally:
        page.close()


def test_paused_scrub_is_local_and_never_commands_the_room(browser, film):
    page, seen = _open(browser, film)
    try:
        page.click("#localPreviewPlay")
        page.wait_for_function("document.getElementById('localPreviewVideo').dataset.firstFrameMs !== undefined",
                               timeout=15000)
        page.wait_for_function("!document.getElementById('localPreviewForward').disabled", timeout=15000)
        page.evaluate("document.getElementById('localPreviewVideo').pause()")
        page.evaluate("document.getElementById('localPreviewVideo').currentTime = 0.5")
        page.wait_for_function("document.getElementById('localPreviewVideo').currentTime >= 0.4"
                               " && !document.getElementById('localPreviewVideo').seeking", timeout=15000)
        before = page.evaluate("document.getElementById('localPreviewVideo').currentTime")
        page.wait_for_function("!document.getElementById('localPreviewFrameNext').disabled", timeout=15000)
        page.click("#localPreviewFrameNext")
        page.wait_for_function("document.getElementById('localPreviewVideo').currentTime > %r"
                               " && !document.getElementById('localPreviewVideo').seeking" % before, timeout=15000)
        assert page.evaluate("document.getElementById('localPreviewVideo').paused")
        page.click("#localPreviewForward")
        page.wait_for_function("document.getElementById('localPreviewVideo').currentTime >= 1.5", timeout=15000)
        page.click("#localPreviewBack")
        page.wait_for_function("document.getElementById('localPreviewVideo').currentTime < 1.0", timeout=15000)
        assert not any("/api/action" in url for url in seen)
    finally:
        page.close()


def test_loaded_subtitle_track_shows_cues_at_the_right_time(browser, film):
    page, seen = _open(browser, film)
    try:
        page.click("#localPreviewPlay")
        page.wait_for_function("document.getElementById('localPreviewVideo').dataset.firstFrameMs !== undefined",
                               timeout=15000)
        page.evaluate("document.getElementById('localPreviewVideo').pause()")
        page.evaluate("""() => {
            const t = document.createElement('track');
            t.kind = 'subtitles'; t.srclang = 'en'; t.label = 'English'; t.src = '/sub.vtt'; t.default = true;
            document.getElementById('localPreviewVideo').append(t);
        }""")
        page.wait_for_function("(() => { const t = document.getElementById('localPreviewVideo').textTracks[0];"
                               " return t && t.cues && t.cues.length === 1 })()", timeout=15000)
        page.evaluate("document.getElementById('localPreviewVideo').textTracks[0].mode = 'showing'")
        assert page.evaluate("document.getElementById('localPreviewVideo').textTracks[0].mode") == "showing"

        def active_at(seconds):
            page.evaluate("s => { document.getElementById('localPreviewVideo').currentTime = s }", seconds)
            page.wait_for_function("(s => { const v = document.getElementById('localPreviewVideo');"
                                   " return !v.seeking && Math.abs(v.currentTime - s) < 0.1 })(%r)" % seconds,
                                   timeout=15000)
            return page.evaluate("Array.from(document.getElementById('localPreviewVideo').textTracks[0]"
                                 ".activeCues || []).map(c => c.text)")

        assert active_at(0.2) == []
        assert active_at(1.0) == ["Hello preview"]
        assert active_at(1.7) == []
        assert not any("/api/action" in url for url in seen)
    finally:
        page.close()


def test_disclosure_stays_closed_across_receiver_status_and_reconnect(browser):
    page, seen = _open(browser, b"")
    try:
        page.locator("#localPreviewChooserCancel").click()
        for patch in ({"state": "PLAYING", "active": True}, {"state": "EXTERNAL"},
                      {"external_view": True}, {"state": "BUFFERING"}, {"active": False}):
            page.evaluate("s => scLocalPreview.update(s, 'csrf-token')", {**STATE, **patch})
            assert page.locator("#localPreviewDisclosure").is_visible()
            assert page.locator("#localPreviewPlay").is_hidden()
            assert page.locator("#localPreviewItem").is_hidden()
        page.locator("#localPreviewDisclosure").click()
        assert page.locator("#localPreviewPlay").is_visible()
        assert page.locator("#localPreviewChooser").evaluate("el => el.matches(':modal')")
        assert page.locator("#localPreview").evaluate("el => !el.querySelector('#localPreviewPlay,#localPreviewDevice,#localPreviewItem')")
        page.evaluate("s => scLocalPreview.update(s, 'new-session')", STATE)
        assert page.locator("#localPreviewPlay").is_hidden()
        page.evaluate("scLocalPreview.reset()")
        assert page.locator("#localPreview").is_hidden()
        assert not any("/api/" in url for url in seen)
    finally:
        page.close()


@pytest.mark.parametrize("kind", ["audio", "video"])
def test_local_queue_view_switch_preserves_decoder_and_room_visibility(browser, film, tmp_path, kind):
    if kind == "audio":
        import wave

        path = tmp_path / "song.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(b"\0\0" * 8000 * 2)
        data, mime = path.read_bytes(), "audio/wav"
    else:
        data, mime = film, "video/webm"
    state = {"active": True, "queue": [{"id": "q1", "title": "Local test", "media_kind": kind}]}
    page, seen = _open(browser, data, state=state, mime=mime, room_surface=True)
    try:
        page.click("#localPreviewPlay")
        page.wait_for_function("document.getElementById('localPreviewVideo').readyState >= 1", timeout=15000)
        page.evaluate("document.getElementById('localPreviewVideo').pause()")
        source = page.locator("#localPreviewVideo").get_attribute("src")
        assert page.locator("#localPreviewTitle").text_content() == "Local test"
        assert page.locator("#localPreviewAudioCard").is_visible() == (kind == "audio")
        for selector in (".np-overview", ".np-timeline", ".np-control-deck"):
            assert page.locator(selector).is_hidden()
        page.locator("#localPreviewViewSwitch").click()
        assert page.locator("#localPreviewVideo").is_hidden()
        assert page.locator(".np-overview").is_visible()
        assert page.locator(".np-control-deck").is_visible()
        page.evaluate("s => scLocalPreview.update(s, 'csrf-token')", {**state, "active": False})
        assert page.locator(".np-timeline").is_visible()
        assert page.locator("#localPreviewVideo").is_hidden()
        page.locator("#localPreviewViewSwitch").click()
        assert page.locator("#localPreviewVideo").is_visible()
        assert page.locator("#localPreviewVideo").get_attribute("src") == source
        assert page.locator("#localPreviewVideo").evaluate("el => el.paused")
        page.locator("#localPreviewStop").click()
        assert page.locator("#localPreviewViewSwitch").is_hidden()
        assert page.locator(".np-overview").is_visible()
        assert page.locator(".np-control-deck").is_visible()
        assert page.locator(".np-timeline").is_visible()
        assert not any("/api/action" in url for url in seen)
    finally:
        page.close()
