"""Live poster for the web Now Playing card (#635, #2076).

Static checks always run. The real-browser behaviour runs in headless Chromium
against a minimal Now Playing page and a fake ``/api/preview``; opt in with
SMOOTHCAST_BROWSER_SMOKE=1 (Playwright + Chromium), like the other browser smokes.
"""
from __future__ import annotations

import io
import os
from types import SimpleNamespace

import pytest

import portal_live_poster as poster

OPT_IN = os.environ.get("SMOOTHCAST_BROWSER_SMOKE") == "1"


def test_poster_is_self_hosted_text_safe_and_reuses_the_preview_route():
    html = poster.panel_html()
    for banned in ("http://", "https://", "innerHTML", "blob:", "eval(", "new Function"):
        assert banned not in html
    assert '"/api/preview"' in html and '"/api/cover"' in html and html.count("fetch(") == 1
    assert "X-CSRF-Token" in html and 'credentials:"same-origin"' in html
    assert "createImageBitmap" in html and "bitmap.close()" in html  # canvas: the CSP has no blob:
    assert "prefers-reduced-motion" in html


def test_poster_style_is_emitted_once_before_the_script():
    import portal_live_poster_style

    assert poster.CSS == portal_live_poster_style.CSS
    assert poster.FADE_MS == portal_live_poster_style.FADE_MS
    html = poster.panel_html()
    style = f"<style>{poster.CSS}</style>"
    assert html.count(style) == 1
    assert html.index(style) < html.index('<script type="text/javascript">')
    assert "__FADE__" not in poster.CSS


def test_poster_has_no_refresh_loop_and_bounded_retries():
    assert "setInterval" not in poster.SCRIPT and "document.hidden" not in poster.SCRIPT
    assert 0 < poster.MAX_TRIES <= 12 and poster.SETTLE_MS >= 100


def test_cover_retry_budget_is_available_to_the_browser_harness():
    import portal_live_poster_js as script

    assert poster.COVER_MAX_TRIES == script.COVER_MAX_TRIES
    assert 0 < poster.MAX_TRIES < poster.COVER_MAX_TRIES <= 12


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_external_webp_art_decodes_to_visible_live_canvas():
    import base64
    from playwright.sync_api import sync_playwright

    image = base64.b64decode("UklGRhwAAABXRUJQVlA4TA8AAAAvAUAAAAcQ/Y/+ByKi/wEA")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.evaluate("""bytes => {
                window.coverCalls=[];
                window.fetch=async (url,options)=>{
                    coverCalls.push([url,JSON.parse(options.body).cover_id,
                                     options.headers["X-CSRF-Token"]]);
                    return new Response(new Uint8Array(bytes),{
                        status:200,headers:{"Content-Type":"image/webp"}});
                };
            }""", list(image))
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("""scLivePoster.update({active:true,title:"Darling",cover_year:1965,
                session_id:"film",external_view:true,cover_id:"a".repeat(32)},"session",{})""")
            page.wait_for_function("() => document.querySelector('#livePoster').dataset.kind==='art'")
            canvas = page.locator("#livePoster canvas.on")
            assert canvas.evaluate("c=>[c.width,c.height]") == [2, 2]
            assert canvas.evaluate("c=>Array.from(c.getContext('2d').getImageData(0,0,1,1).data)") == [255, 0, 0, 255]
            assert page.locator(".lp-card").evaluate("c=>c.hidden")
            assert page.evaluate("coverCalls") == [["/api/cover", "a" * 32, "session"]]
        finally:
            browser.close()


def _jpeg(width=64, height=36) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (40, 90, 160)).save(out, "JPEG")
    return out.getvalue()


def test_poster_markup_and_wiring_in_the_real_portal_page():
    import portal

    page = portal._HTML
    assert page.count('<figure id="livePoster" hidden></figure>') == 1
    assert page.index('id="livePoster"') < page.index('<div class="np-timeline">')
    assert "__SC_LIVE_POSTER__" not in page and "window.scLivePoster={" in page
    assert "window.scLivePoster&&window.scLivePoster.update(s,csrf,clientHeaders)" in page


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_live_poster_end_to_end_in_the_real_portal():
    from playwright.sync_api import sync_playwright
    from test_portal import PortalRig

    rig = PortalRig()
    rig.server.pin_required = False
    token = "c" * 32
    frames = []
    jpeg = _jpeg(640, 360)

    def dispatch(action, payload):
        rig.calls.append((action, payload))
        if action == "status":
            return {"title": "Poster film.mkv", "state": "PLAYING", "queue": [], "active": True,
                    "session_id": "s1", "duration": 5400.0, "position": 754.0,
                    "can_seek": True, "can_preview": True, "preview_id": token}
        return "accepted"

    class Bridge:
        def current(self, value):
            return value == token

        def request(self, value, position, *, exact=False):
            frames.append((position, exact))
            return SimpleNamespace(position=float(position), jpeg=jpeg)

    rig.server.dispatch = dispatch
    rig.server.preview_bridge = Bridge()
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True,
                                                 args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": 390, "height": 844},
                                          service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Poster test")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            page.locator('#livePoster[data-kind="placeholder"]').wait_for(timeout=15000)
            card = page.locator("#livePoster")
            assert card.locator("figcaption").is_hidden()  # no false cover-art caption
            assert card.locator(".lp-card strong").text_content() == "Poster film.mkv"
            assert card.locator(".sc-cityscape").is_visible()
            assert card.get_attribute("aria-label") == "SmoothCast title card for Poster film.mkv"
            geometry = card.bounding_box()
            assert abs(geometry["width"] / geometry["height"] - 16 / 9) < .05
            assert page.evaluate("""(() => {
              const poster = document.getElementById('livePoster');
              const line = document.querySelector('#playback .np-timeline');
              return document.getElementById('playback').contains(poster) && !poster.hidden &&
                (poster.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0 &&
                poster.getBoundingClientRect().height > 100;
            })()""")
            assert frames == []  # the window is not kept updated: no still until the user scrubs
            assert not errors, errors
            browser.close()
    finally:
        rig.server.shutdown()
        rig.server.server_close()


def test_poster_functions_never_shadow_page_functions():
    # Page harnesses slice the room script from "function clock(s){" and similar
    # anchors; a same-named poster function would be found first (#635).
    import re

    import portal

    for name in re.findall(r"function (\w+)\(", poster.SCRIPT):
        assert name.startswith("lp"), name
        assert portal._HTML.count(f"function {name}(") == 1, name


def test_live_poster_radii_use_shared_web_tokens():
    import portal_live_poster
    src = portal_live_poster.panel_html()
    assert "var(--sc-radius-md)" in src and "var(--sc-radius-pill)" in src
    assert "border-radius:14px" not in src and "border-radius:999px" not in src


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_preview_session_and_scrub_retries_are_independent():
    """Cached paint, authentication, scrub and rotation; no LAN or real receiver."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True,
                                             args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.clock.install()
            page.evaluate("""() => {
                window.calls=[];
                window.fetch=async (url, options)=>{
                    calls.push([url, options.headers["X-CSRF-Token"]]);
                    return new Response(JSON.stringify({pending:true}),{
                        status:202,headers:{"Content-Type":"application/json"}});
                };
                window.sample={active:true,title:"Film",session_id:"s1",
                    cover_id:"c".repeat(32),can_preview:true,preview_id:"p".repeat(32)};
            }""")
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,null,{})")
            assert page.evaluate("calls.length") == 0
            page.evaluate("scLivePoster.update(sample,'first',{})")
            page.clock.run_for(50)
            assert page.evaluate("calls") == [["/api/cover", "first"]]
            page.evaluate("scLivePoster.scrub(25)")
            page.clock.run_for(1250)
            calls = page.evaluate("calls")
            assert calls.count(["/api/cover", "first"]) >= 2
            assert calls.count(["/api/preview", "first"]) >= 2
            # A renewed credential on unchanged media cancels old retry work.
            old_count = len(calls)
            page.evaluate("scLivePoster.update(sample,'second',{})")
            page.clock.run_for(1200)
            new_calls = page.evaluate("calls")[old_count:]
            assert new_calls and all(call == ["/api/cover", "second"] for call in new_calls)
            # Logging out cancels every timer and does not start new work.
            page.evaluate("scLivePoster.update(sample,null,{})")
            count = page.evaluate("calls.length")
            page.clock.run_for(10000)
            assert page.evaluate("calls.length") == count
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("kind", ["audio", "video"])
def test_local_browser_preview_plays_and_scrubs_without_room_actions(tmp_path, kind):
    """Real native decoding through a fake same-origin, ranged media endpoint."""
    import subprocess
    import wave
    from playwright.sync_api import sync_playwright
    import portal_local_preview as local
    import portal_media

    if kind == "audio":
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(b"\0\0" * 80000)
        media, mime = output.getvalue(), "audio/wav"
    else:
        ffmpeg = portal_media.ffmpeg_path()
        assert ffmpeg, "FFmpeg is required for the synthetic video acceptance fixture"
        target = tmp_path / "local.webm"
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "testsrc2=size=160x90:rate=15", "-t", "8", "-c:v", "libvpx",
                        "-b:v", "100k", "-threads", "1", "-y", str(target)],
                       check=True, timeout=30)
        media, mime = target.read_bytes(), "video/webm"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            calls = []

            def route(request):
                url = request.request.url
                calls.append(url)
                if url == "http://localhost/":
                    request.fulfill(content_type="text/html", body=local.panel_html())
                elif url.endswith("?preview=1"):
                    request.fulfill(json={"ok": True, "generation": "a" * 64, "mime": mime})
                elif url.endswith("&generation=" + "a" * 64):
                    span = portal_media.parse_range(request.request.headers.get("range"), len(media))
                    if span is None:
                        request.fulfill(content_type=mime, body=media, headers={"Accept-Ranges": "bytes"})
                    else:
                        first, last = span
                        request.fulfill(status=206, content_type=mime, body=media[first:last + 1],
                                        headers={"Accept-Ranges": "bytes",
                                                 "Content-Range": f"bytes {first}-{last}/{len(media)}"})
                else:
                    request.abort()

            page.route("**/*", route)
            page.goto("http://localhost/")
            page.evaluate("""kind => {
              window.sample={active:false,queue:[{id:"item1",title:"Test media",media_kind:kind}]};
              scLocalPreview.update(sample,"auth");
            }""", kind)
            assert not any("/api/" in url for url in calls)
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return !v.paused && v.currentTime>0}")
            if kind == "video":
                assert page.locator("#localPreviewVideo").evaluate("(v)=>v.videoWidth") == 160
            page.evaluate("document.querySelector('#localPreviewVideo').pause()")
            page.evaluate("document.querySelector('#localPreviewVideo').currentTime=4")
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return v.paused && !v.seeking && Math.abs(v.currentTime-4)<.1}")
            # A native text track is enough for dialogue replay; no acquisition or receiver action.
            page.evaluate("""() => {
                const v=document.querySelector('#localPreviewVideo');
                window.replayTrack=v.addTextTrack('subtitles','English','en');
                replayTrack.mode='hidden';replayTrack.addCue(new VTTCue(0,4,'Test dialogue'));
            }""")
            page.wait_for_function("() => replayTrack.mode==='hidden'")
            page.locator("#localPlaybackOptions > summary").click()
            page.locator("#localDialogueLength").select_option("5")
            page.locator("#localDialogueReplay").click()
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return v.paused&&!v.seeking&&v.currentTime<.1&&replayTrack.mode==='showing'}")
            page.evaluate("document.querySelector('#localPreviewVideo').currentTime=4")
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return v.paused&&!v.seeking&&Math.abs(v.currentTime-4)<.1&&replayTrack.mode==='hidden'}")
            # Enhanced local controls must affect the HTML media element only.
            video = page.locator("#localPreviewVideo")
            assert page.locator("#localPreviewControls").is_visible()
            picture = page.locator("#localPicture")
            if kind == "video":
                assert picture.is_visible()
                assert not picture.evaluate("(el)=>el.open")
                picture.locator("summary").click()
                page.locator("#localPictureFit").select_option("cover")
                page.locator("#localPictureAspect").select_option("4:3")
                page.locator("#localPictureBrightness").fill("0.25")
                page.locator("#localPictureContrast").fill("1.25")
                page.locator("#localPictureSaturation").fill("0.5")
                page.locator("#localPictureHue").fill("45")
                assert video.evaluate("(v)=>getComputedStyle(v).objectFit") == "cover"
                assert video.evaluate("(v)=>getComputedStyle(v).aspectRatio") == "4 / 3"
                assert video.evaluate("(v)=>v.style.filter") == "brightness(1.25) contrast(1.25) saturate(0.5) hue-rotate(45deg)"
                assert video.evaluate("(v)=>v.paused")
                assert video.evaluate("(v)=>v.currentTime") == pytest.approx(4, abs=.1)
                assert page.locator("#localPictureBrightnessText").text_content() == "25%"
                page.set_viewport_size({"width": 360, "height": 780})
                assert picture.evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")
                page.locator("#localPictureReset").click()
                assert video.evaluate("(v)=>v.style.filter") == ""
                assert video.evaluate("(v)=>getComputedStyle(v).objectFit") == "contain"
                assert video.evaluate("(v)=>getComputedStyle(v).aspectRatio") == "16 / 9"
                picture.locator("summary").click()
                page.set_viewport_size({"width": 1280, "height": 720})
            else:
                assert picture.is_hidden()
            page.locator("#localPreviewRate").select_option("1.5")
            assert video.evaluate("(v)=>v.playbackRate") == 1.5
            page.locator("#localPreviewVolume").fill("37")
            assert video.evaluate("(v)=>v.volume") == pytest.approx(.37)
            page.locator("#localPreviewMute").click()
            assert video.evaluate("(v)=>v.muted")
            assert page.locator("#localPreviewMute").get_attribute("aria-pressed") == "true"
            video.focus()
            page.keyboard.press("m")
            assert not video.evaluate("(v)=>v.muted")
            page.keyboard.press("5")
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return !v.seeking && Math.abs(v.currentTime-v.duration/2)<.1}")
            page.keyboard.press("ArrowLeft")
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return !v.seeking && v.currentTime<.1}")
            page.locator("#localPreviewForward").click()
            page.wait_for_function("() => {const v=document.querySelector('#localPreviewVideo');return !v.seeking && Math.abs(v.currentTime-v.duration)<.1}")
            # Native controls remain reflected in the custom transport.
            video.evaluate("(v)=>{v.playbackRate=.75;v.volume=.2}")
            page.wait_for_function("() => document.querySelector('#localPreviewRate').value==='0.75' && document.querySelector('#localPreviewVolumeText').textContent==='20%'")
            page.locator("#localPreviewStop").click()
            assert page.locator("#localPreviewControls").is_hidden()
            assert page.locator("#localPreviewVideo").is_hidden()
            assert not page.locator("#localPreviewVideo").get_attribute("src")
            assert all("/api/action" not in url and "/api/screens" not in url for url in calls)
            before = len(calls)
            page.evaluate("scLocalPreview.update({...sample,external_view:true,position:999},'auth')")
            # The external stream itself remains unavailable; authorised queued media is independent.
            assert page.locator("#localPreview").is_visible()
            assert page.locator("#localPreviewPlay").is_hidden()
            page.locator("#localPreviewDisclosure").click()
            assert page.locator("#localPreviewPlay").is_visible() and page.locator("#localPreviewPlay").is_enabled()
            assert not page.locator("#localPreviewVideo").get_attribute("src")
            assert len(calls) == before
            page.evaluate("scLocalPreview.update({...sample,external_view:true,queue:[]},'auth')")
            assert page.locator("#localPreview").is_hidden()
            page.evaluate("scLocalPreview.update(sample,'auth')")
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            page.wait_for_function("() => scLocalPreview.active()")
            page.evaluate("scLocalPreview.update(sample,null)")
            assert page.locator("#localPreview").is_hidden()
            assert not page.locator("#localPreviewVideo").get_attribute("src")
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_local_playlist_is_independent_of_receiver_and_queue_edits():
    """Real audio playback, local navigation and autoplay; no receiver requests."""
    import wave
    from playwright.sync_api import sync_playwright
    import portal_local_preview as local
    import portal_media

    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\0\0" * 32000)
    media = output.getvalue()
    calls = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})

            def route(request):
                url = request.request.url
                calls.append(url)
                if url == "http://localhost/":
                    request.fulfill(content_type="text/html", body=local.panel_html())
                elif url.endswith("?preview=1") and "/api/media/" in url:
                    request.fulfill(json={"ok": True, "generation": "a" * 64, "mime": "audio/wav"})
                elif url.endswith("&generation=" + "a" * 64) and "/api/media/" in url:
                    span = portal_media.parse_range(request.request.headers.get("range"), len(media))
                    if span is None:
                        request.fulfill(content_type="audio/wav", body=media,
                                        headers={"Accept-Ranges": "bytes"})
                    else:
                        first, last = span
                        request.fulfill(status=206, content_type="audio/wav", body=media[first:last + 1],
                                        headers={"Accept-Ranges": "bytes",
                                                 "Content-Range": f"bytes {first}-{last}/{len(media)}"})
                else:
                    request.abort()

            page.route("**/*", route)
            page.goto("http://localhost/")
            page.evaluate("""() => {
                window.rows=["a","b","c"].map(id=>({id,title:"Item "+id,media_kind:"audio"}));
                window.sample={active:false,queue:rows};
                scLocalPreview.update(sample,"auth");
            }""")
            video = page.locator("#localPreviewVideo")
            picker = page.locator("#localPreviewItem")

            def playing(item):
                page.wait_for_function("""id=>{
                    const v=document.querySelector('#localPreviewVideo');
                    return v.getAttribute('src')?.includes('/api/media/'+id+'?') &&
                        !v.paused && v.readyState>=2;
                }""", arg=item)
                assert picker.input_value() == item

            assert picker.is_hidden()
            page.locator("#localPreviewDisclosure").click()
            assert picker.is_visible() and picker.is_enabled()
            before = len(calls)
            picker.select_option("b")
            assert len(calls) == before and video.is_hidden()
            page.evaluate("""scLocalPreview.update({active:true,external_view:true,
                queue_playing_id:'c',position:999,queue:rows},'auth')""")
            assert picker.input_value() == "b"
            assert page.locator("#localPreviewChooser").evaluate("(el)=>el.open")
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            playing("b")
            assert video.evaluate("(v)=>v.currentTime<1")
            page.locator("#localPreviewPrevious").click()
            playing("a")
            assert page.locator("#localPreviewPrevious").is_disabled()
            page.locator("#localPreviewNext").click()
            playing("b")
            page.locator("#localPreviewPrevious").click()
            playing("a")
            page.locator("#localPreviewDisclosure").click()
            picker.select_option("b")
            page.locator("#localPreviewChooserCancel").click()
            playing("b")
            # Receiver changes do not reset an independent local source.
            page.evaluate("""scLocalPreview.update({active:true,session_id:'tv-new',
                queue_playing_id:'c',position:99,queue:rows},'auth')""")
            playing("b")
            # Reordering updates the next candidate, without reopening current media.
            page.evaluate("""scLocalPreview.update({active:true,session_id:'tv-newer',
                queue_playing_id:'a',queue:[rows[2],rows[1],rows[0]]},'auth')""")
            playing("b")
            video.evaluate("(v)=>{v.currentTime=v.duration-.15}")
            playing("a")
            assert page.locator("#localPreviewNext").is_disabled()
            # With autoplay disabled, the browser stays at the end of this item.
            page.locator("#localPlaybackOptions > summary").click()
            page.locator("#localPreviewAutoplay").uncheck()
            page.locator("#localPreviewPrevious").click()
            playing("b")
            video.evaluate("(v)=>{v.currentTime=v.duration-.15}")
            page.wait_for_function("() => document.querySelector('#localPreviewVideo').ended")
            assert picker.input_value() == "b"
            assert "Finished here" in page.locator("#localPreviewStatus").inner_text()
            # Removal must stop, clear the media URL, and stay visibly explained.
            page.evaluate("scLocalPreview.update({active:false,queue:[rows[0],rows[2]]},'auth')")
            assert video.is_hidden()
            assert not video.get_attribute("src")
            assert "removed" in page.locator("#localPreviewStatus").inner_text()
            page.evaluate("scLocalPreview.update({active:false,queue:[rows[0],rows[2]]},'auth')")
            assert "removed" in page.locator("#localPreviewStatus").inner_text()
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            playing("a")
            page.evaluate("scLocalPreview.update(sample,null)")
            assert video.is_hidden()
            assert not video.get_attribute("src")
            assert all(url == "http://localhost/" or "/api/media/" in url for url in calls)
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("mode", ["unsupported_container", "unsupported_mime", "decode_error", "paused_zero", "paused_seek"])
def test_local_player_prepares_incompatible_media_and_seeks(tmp_path, mode):
    import subprocess
    from playwright.sync_api import sync_playwright
    import portal_local_preview as local
    import portal_media

    ffmpeg = portal_media.ffmpeg_path()
    assert ffmpeg
    target = tmp_path / "prepared.mp4"
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc2=size=160x90:rate=15", "-t", "4", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-threads", "1", "-movflags", "+faststart",
                    str(target)], check=True, timeout=30)
    media = target.read_bytes()
    generation, rendition = "a"*64, "b"*64
    calls, prepares = [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()

            def route(request):
                url = request.request.url
                calls.append(url)
                if url == "http://localhost/":
                    request.fulfill(content_type="text/html", body=local.panel_html())
                elif "&prepare=1" in url:
                    prepares.append(url)
                    assert request.request.headers.get("x-csrf-token") == "session"
                    if len(prepares) == 1:
                        request.fulfill(status=202, json={"ok": True, "state": "verifying", "generation": generation})
                    else:
                        request.fulfill(json={"ok": True, "generation": generation,
                                              "rendition": rendition, "mime": "video/mp4"})
                elif url.endswith("?preview=1"):
                    if mode == "unsupported_container":
                        request.fulfill(status=415, json={"ok": False})
                    else:
                        request.fulfill(json={"ok": True, "generation": generation,
                                              "mime": "video/not-supported" if mode == "unsupported_mime" else "video/mp4"})
                elif "&rendition=" in url or ("&generation=" in url and mode.startswith("paused_")):
                    span = portal_media.parse_range(request.request.headers.get("range"), len(media))
                    if span is None:
                        request.fulfill(content_type="video/mp4", body=media,
                                        headers={"Accept-Ranges": "bytes"})
                    else:
                        first, last = span
                        request.fulfill(status=206, content_type="video/mp4", body=media[first:last + 1],
                                        headers={"Accept-Ranges": "bytes",
                                                 "Content-Range": f"bytes {first}-{last}/{len(media)}"})
                elif "&generation=" in url:
                    request.fulfill(content_type="video/mp4", body=b"not a valid video")
                else:
                    request.abort()

            page.route("**/*", route)
            page.goto("http://localhost/")
            page.evaluate("""mode=>scLocalPreview.update({
                active:mode.startsWith('paused_'),queue_playing_id:'sample',position:1,
                queue:[{id:'sample',title:'Synthetic film',media_kind:'video'}]},'session')""", mode)
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            video = page.locator("#localPreviewVideo")
            if mode.startswith("paused_"):
                page.wait_for_function("""() => {
                    const v=document.querySelector('#localPreviewVideo');
                    return !v.paused && v.currentTime>=1 && v.videoWidth===160;
                }""")
                # Advanced local options are deliberately collapsed by default.
                options = page.locator("#localPlaybackOptions")
                rate = page.locator("#localPreviewRate")
                assert not options.evaluate("(el)=>el.open")
                assert rate.is_hidden()
                summary = options.locator("summary").first
                if mode == "paused_zero":
                    summary.click()
                else:
                    summary.press("Enter")
                assert options.evaluate("(el)=>el.open")
                assert rate.is_visible()
                rate.select_option("1.5")
                assert video.evaluate("(v)=>v.playbackRate") == 1.5
                position = 0 if mode == "paused_zero" else 2
                video.evaluate("(v,p)=>{v.pause();v.currentTime=p}", position)
                page.wait_for_function("""p=>{
                    const v=document.querySelector('#localPreviewVideo');
                    return v.paused&&!v.seeking&&Math.abs(v.currentTime-p)<.08 &&
                        document.querySelector('#localPreviewStatus').textContent.includes('Paused');
                }""", arg=position)
                # Inject the media error after a genuine pause and seek; prepared
                # delivery still uses a real decoder and actual media bytes.
                video.evaluate("""v=>{
                    Object.defineProperty(v,'error',{configurable:true,value:{code:3}});
                    v.dispatchEvent(new Event('error'));delete v.error;
                }""")
                page.wait_for_function("""p=>{
                    const v=document.querySelector('#localPreviewVideo');
                    return v.src.includes('&rendition=') && v.readyState>=1 &&
                        v.paused&&!v.seeking&&Math.abs(v.currentTime-p)<.08;
                }""", arg=position, timeout=15000)
                assert video.evaluate("(v)=>v.playbackRate") == 1.5
                assert video.evaluate("(v)=>v.paused")
            else:
                page.wait_for_function("""() => {
                    const v=document.querySelector('#localPreviewVideo');
                    return v.src.includes('&rendition=') && !v.paused && v.currentTime>0;
                }""", timeout=15000)
            assert video.evaluate("(v)=>v.videoWidth") == 160
            assert video.evaluate("(v)=>v.duration") == pytest.approx(4, abs=.2)
            video.evaluate("(v)=>{v.pause();v.currentTime=2}")
            page.wait_for_function("""() => {
                const v=document.querySelector('#localPreviewVideo');
                return v.paused && !v.seeking && Math.abs(v.currentTime-2)<.1;
            }""")
            assert len(prepares) == 2 and "&retry=1" in prepares[0]
            assert "&retry=1" not in prepares[1] and "&generation="+generation in prepares[1]
            if mode != "unsupported_container":
                assert "&generation="+generation in prepares[0]
            page.locator("#localPreviewStop").click()
            assert not video.get_attribute("src")
            assert all(url == "http://localhost/" or "/api/media/sample?" in url for url in calls)
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("action", ["stop", "logout", "remove", "stale_generation"])
def test_local_preparation_cancellation_and_generation_fences(action):
    from playwright.sync_api import sync_playwright
    import portal_local_preview as local

    generation = "a"*64
    prepares, tracks, streams = [], [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.clock.install()

            def route(request):
                url = request.request.url
                if url == "http://localhost/":
                    request.fulfill(content_type="text/html", body=local.panel_html())
                elif url.endswith("?preview=1"):
                    request.fulfill(status=415, json={"ok": False})
                elif "&tracks=1" in url:
                    tracks.append(url)
                    assert "&generation=" + generation in url
                    request.fulfill(json={"ok": True, "generation": generation, "audio_tracks": []})
                elif "&prepare=1" in url:
                    prepares.append(url)
                    if len(prepares) == 1:
                        request.fulfill(status=202, json={"ok": True, "state": "pending", "generation": generation})
                    else:
                        request.fulfill(json={"ok": True, "generation": "c"*64,
                                              "rendition": "b"*64, "mime": "video/mp4"})
                else:
                    streams.append(url)
                    request.abort()

            page.route("**/*", route)
            page.goto("http://localhost/")
            page.evaluate("""window.sample={active:false,queue:[
                {id:'sample',title:'Synthetic film',media_kind:'video'}]};
                scLocalPreview.update(sample,'session')""")
            with page.expect_response(lambda response: "&prepare=1" in response.url) as pending:
                if page.locator("#localPreviewChooser:not([open])").count():
                    page.locator("#localPreviewDisclosure").click()
                page.locator("#localPreviewPlay").click()
            assert pending.value.status == 202
            page.wait_for_function("() => document.querySelector('#localPreviewStatus').textContent.includes('Preparing')")
            # The first request must finish before stopping the polling loop.
            page.wait_for_function("() => scLocalPreview.active()")
            if action == "stop":
                page.locator("#localPreviewStop").click()
            elif action == "logout":
                page.evaluate("scLocalPreview.update(sample,null)")
            elif action == "remove":
                page.evaluate("scLocalPreview.update({active:false,queue:[]},'session')")
            else:
                page.clock.run_for(2000)
                page.wait_for_function("() => !scLocalPreview.active()")
                assert "source changed" in page.locator("#localPreviewStatus").inner_text()
            page.clock.run_for(5000)
            assert not sc_active(page)
            assert not page.locator("#localPreviewVideo").get_attribute("src")
            assert not streams  # descriptors and track metadata are not media bytes
            assert len(tracks) <= 1
            assert all(url == f"http://localhost/api/media/sample?preview=1&tracks=1&generation={generation}" for url in tracks)
            assert len(prepares) <= (2 if action == "stale_generation" else 1)
        finally:
            browser.close()


def sc_active(page):
    return page.evaluate("scLocalPreview.active()")


def test_local_preview_component_preserves_served_room_controller_script_boundary():
    """The security/upload Node harnesses execute the bare room script, not a component."""
    import portal
    import portal_local_preview

    component = portal_local_preview.panel_html()
    assert "<script>" not in component
    assert '<script type="text/javascript">' + portal_local_preview.SCRIPT + "</script>" in component
    page = portal._HTML
    source = page.split("<script>", 1)[1].split("</script>", 1)[0]
    assert "function refresh(" in source
    assert "function applyStatus(" in source
    assert "async function sendChunk(" in source
    assert "window.scLocalPreview?.update(s,csrf)" in source
    assert "window.scLocalPreview={" not in source
    import ui_scale
    # The page serves the component with its styles on the one page scale (#9854).
    assert page.index(ui_scale.snap_page(component)) < page.index("<script>")



@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_cover_pending_and_missing_json_bodies_finish_before_releasing_request():
    """Real browser Fetch bodies, not a headers-only mocked promise."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True,
                                             args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.clock.install()
            page.evaluate("""() => {
                window.replies=[];
                window.fetch=async () => {
                    const pending=replies.length===0;
                    const response=new Response(JSON.stringify(pending?{ok:true,pending:true}:
                        {ok:false,error:"No cover art"}),{status:pending?202:404,
                        headers:{"Content-Type":"application/json"}});
                    replies.push(response);
                    return response;
                };
                window.sample={active:true,title:"Film",session_id:"s1",external_view:true,
                    cover_id:"c".repeat(32)};
            }""")
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            page.clock.run_for(1000)
            assert page.evaluate("replies.map(r=>[r.status,r.bodyUsed])") == [[202, True], [404, True]]
            assert page.locator("#livePoster").get_attribute("data-kind") == "placeholder"
            assert page.locator(".lp-card span").text_content() == "External media"
            assert page.evaluate("scLivePoster._debug().cover") is False
            page.clock.run_for(10000)
            assert page.evaluate("replies.length") == 2
        finally:
            browser.close()

@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_cover_body_survives_metadata_enrichment_but_not_identity_rotation():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.evaluate("""() => {
                window.requests=[];
                window.fetch=async (url, options)=>{
                    const request={signal:options.signal};
                    const stream=new ReadableStream({
                        start(controller){request.finish=()=>{
                            controller.enqueue(new TextEncoder().encode('{"ok":false,"error":"No cover art"}'));
                            controller.close();
                        };options.signal.addEventListener("abort",()=>controller.error(new DOMException("Aborted","AbortError")))}
                    });
                    request.response=new Response(stream,{status:404,headers:{"Content-Type":"application/json"}});
                    requests.push(request);
                    return request.response;
                };
                window.sample={active:true,title:"Film",session_id:"s1",external_view:true,
                    cover_id:"c".repeat(32)};
            }""")
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            page.wait_for_function("() => requests.length===1 && requests[0].response.bodyUsed")
            page.evaluate("scLivePoster.update({...sample,cover_title:'Film enriched',cover_year:2026},'session',{})")
            assert page.evaluate("requests.length") == 1
            assert not page.evaluate("requests[0].signal.aborted")
            assert page.locator(".lp-card strong").text_content() == "Film enriched"
            page.evaluate("requests[0].finish()")
            page.wait_for_function("() => !scLivePoster._debug().cover")
            assert "Finding artwork" not in page.locator(".lp-card span").text_content()
            page.evaluate("scLivePoster.update({...sample,cover_id:'d'.repeat(32)},'session',{})")
            page.wait_for_function("() => requests.length===2 && requests[1].response.bodyUsed")
            page.evaluate("scLivePoster.update({...sample,cover_id:'d'.repeat(32)},'new-session',{})")
            page.wait_for_function("() => requests.length===3 && requests[2].response.bodyUsed")
            assert page.evaluate("requests[1].signal.aborted")
            page.evaluate("scLivePoster.update(sample,null,{})")
            assert page.evaluate("requests[2].signal.aborted")
        finally:
            browser.close()

@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("status", [202, 404])
def test_completed_stale_cover_json_is_consumed_without_retry_or_repaint(status):
    """A buffered response resolves after its request has been superseded."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True,
                                             args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.clock.install()
            page.evaluate("""status => {
                window.requests=[];
                window.fetch=(url, options)=>new Promise(resolve=>{
                    const response=new Response(JSON.stringify(status===202?
                        {ok:true,pending:true}:{ok:false,error:"No cover art"}),
                        {status,headers:{"Content-Type":"application/json"}});
                    requests.push({signal:options.signal,response,resolve:()=>resolve(response)});
                });
                window.sample={active:true,title:"Film",session_id:"s1",
                    external_view:true,cover_id:"c".repeat(32)};
            }""", status)
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'first',{})")
            page.evaluate("scLivePoster.update({...sample,title:'Next',cover_id:'d'.repeat(32)},'second',{})")
            assert page.evaluate("requests.length") == 2
            assert page.evaluate("requests[0].signal.aborted")
            # The test double models Fetch having already buffered its response
            # before cancellation, with its continuation delivered afterwards.
            page.evaluate("requests[0].resolve()")
            page.wait_for_function("() => requests[0].response.bodyUsed")
            page.clock.run_for(2000)
            assert page.evaluate("requests.length") == 2
            assert page.evaluate("scLivePoster._debug().cover")
            assert page.locator(".lp-card strong").text_content() == "Next"
            assert "Finding artwork" in page.locator(".lp-card span").text_content()
            page.evaluate("scLivePoster.update(sample,null,{})")
            assert page.evaluate("requests[1].signal.aborted")
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("timeout", [False, True], ids=["body-drained", "bounded-timeout"])
def test_same_session_cover_rotation_drains_only_one_flight_and_fences_aba(timeout):
    """Changing media before headers arrive must neither abort a normal JSON miss
    nor allow an old result to paint a later visit to the same cover token."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.clock.install()
            page.evaluate("""() => {
                window.requests=[];
                window.fetch=(url,options)=>new Promise((resolve,reject)=>{
                    const req={signal:options.signal,token:JSON.parse(options.body).cover_id};
                    const stream=new ReadableStream({start(controller){
                        req.finish=()=>{
                            controller.enqueue(new TextEncoder().encode('{"ok":false,"error":"No cover art"}'));
                            controller.close();
                        };
                        options.signal.addEventListener("abort",()=>{
                            controller.error(new DOMException("Aborted","AbortError"));
                            reject(new DOMException("Aborted","AbortError"));
                        });
                    }});
                    req.response=new Response(stream,{status:404,headers:{"Content-Type":"application/json"}});
                    req.headers=()=>resolve(req.response);
                    requests.push(req);
                });
                window.sample={active:true,title:"Film A",session_id:"a",external_view:true,
                    cover_id:"a".repeat(32)};
            }""")
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            page.evaluate("scLivePoster.update({...sample,title:'Film B',session_id:'b',cover_id:'b'.repeat(32)},'session',{})")
            page.evaluate("scLivePoster.update(sample,'session',{})")
            assert page.evaluate("requests.length") == 1
            assert not page.evaluate("requests[0].signal.aborted")
            page.evaluate("requests[0].headers()")
            page.wait_for_function("() => requests[0].response.bodyUsed")
            if timeout:
                page.clock.run_for(5001)
                assert page.evaluate("requests[0].signal.aborted")
            else:
                page.evaluate("requests[0].finish()")
                assert not page.evaluate("requests[0].signal.aborted")
            page.wait_for_function("() => requests.length===2")
            assert page.evaluate("requests[1].token") == "a" * 32
            assert "Finding artwork" in page.locator(".lp-card span").text_content()
            assert page.evaluate("scLivePoster._debug().cover")
            page.evaluate("requests[1].headers(); requests[1].finish()")
            page.wait_for_function("() => !scLivePoster._debug().cover")
            assert page.locator(".lp-card span").text_content() == "External media"
            assert page.evaluate("requests.length") == 2
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("ready_after", [20_000, None])
def test_slow_external_artwork_fallback_is_visible_or_exhausts_bounded_retry(ready_after):
    """An actual decoded raster must replace the placeholder after slow fallback."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.evaluate("""async () => {
                const canvas=document.createElement("canvas");
                canvas.width=canvas.height=2;
                const ctx=canvas.getContext("2d");
                ctx.fillStyle="#ff0000";ctx.fillRect(0,0,2,2);
                window.image=await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
            }""")
            page.clock.install()
            page.evaluate("""ready => {
                const begin=Date.now();
                window.calls=[];
                window.fetch=async (url,options)=>{
                    calls.push([url,JSON.parse(options.body).cover_id,options.headers["X-CSRF-Token"]]);
                    if(ready!==null&&Date.now()-begin>=ready)
                        return new Response(image,{status:200,headers:{"Content-Type":"image/png"}});
                    return new Response(JSON.stringify({ok:true,pending:true}),{status:202,
                        headers:{"Content-Type":"application/json"}});
                };
                window.sample={active:true,title:"Darling",cover_year:1965,session_id:"s1",
                    cover_id:"c".repeat(32),external_view:true};
            }""", ready_after)
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            # Drain real Fetch bodies between virtual-time advances. Otherwise the
            # clock can jump through the network deadline before browser I/O runs.
            for attempt in range(1, poster.COVER_MAX_TRIES + 1):
                page.wait_for_function(
                    "n => calls.length===n&&!scLivePoster._debug().cover", arg=attempt)
                if attempt == poster.MAX_TRIES:
                    assert "Finding artwork" in page.locator(".lp-card span").text_content()
                if (attempt == poster.COVER_MAX_TRIES
                        or page.locator("#livePoster").get_attribute("data-kind") == "art"):
                    break
                page.clock.run_for(poster.RETRY_MS * attempt)
            if ready_after is None:
                assert page.locator("#livePoster").get_attribute("data-kind") == "placeholder"
                assert "Finding artwork" not in page.locator(".lp-card span").text_content()
                assert page.evaluate("calls.length") == poster.COVER_MAX_TRIES
            else:
                page.wait_for_function("() => document.querySelector('#livePoster').dataset.kind==='art'")
                assert page.locator("#livePoster canvas.on").evaluate(
                    "c => Array.from(c.getContext('2d').getImageData(0,0,1,1).data)") == [255, 0, 0, 255]
                assert poster.MAX_TRIES < page.evaluate("calls.length") <= poster.COVER_MAX_TRIES
            assert page.evaluate("calls.every(c=>c[0]==='/api/cover'&&c[1]==='c'.repeat(32)&&c[2]==='session')")
            count = page.evaluate("calls.length")
            page.clock.run_for(60_000)
            assert page.evaluate("calls.length") == count
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_metadata_enrichment_preserves_retry_and_painted_cover():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.evaluate("""async () => {
                const canvas=document.createElement('canvas');canvas.width=canvas.height=2;
                const ctx=canvas.getContext('2d');ctx.fillStyle='#ff0000';ctx.fillRect(0,0,2,2);
                window.image=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
            }""")
            page.clock.install(time=0)
            page.clock.pause_at(1000)   # time moves only through run_for, never with host load
            page.evaluate("""() => {
                window.calls=[];window.ready=false;
                window.fetch=async (url,options)=>{
                    calls.push(JSON.parse(options.body).cover_id);
                    if(ready)return new Response(image,{status:200,headers:{'Content-Type':'image/png'}});
                    return {status:202,json:async()=>({ok:true,pending:true})};
                };
                window.sample={active:true,title:'Darling',session_id:'s1',
                    cover_id:'c'.repeat(32),external_view:true};
            }""")
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            page.wait_for_function("() => calls.length===1&&!scLivePoster._debug().cover")
            page.evaluate("scLivePoster.update({...sample,cover_year:1965},'session',{})")
            assert page.evaluate("calls.length") == 1  # do not skip the existing backoff
            page.evaluate("ready=true")
            page.clock.run_for(1000)
            page.wait_for_function("() => document.querySelector('#livePoster').dataset.kind==='art'")
            assert page.evaluate("calls.length") == 2
            page.evaluate("scLivePoster.update({...sample,cover_year:1965,cover_title:'Darling (1965)'},'session',{})")
            assert page.locator('#livePoster').get_attribute('data-kind') == 'art'
            assert page.locator('#livePoster').get_attribute('aria-label') == 'Cover art for Darling (1965)'
            assert page.locator('#livePoster canvas.on').evaluate(
                "c => Array.from(c.getContext('2d').getImageData(0,0,1,1).data)") == [255, 0, 0, 255]
            assert page.evaluate("calls.length") == 2
            # Credential renewal must not reuse a previous session's pixels.
            page.evaluate("ready=false;scLivePoster.update(sample,'new-session',{})")
            assert page.locator('#livePoster').get_attribute('data-kind') == 'placeholder'
            assert page.evaluate("calls.length") == 3
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_local_transport_reports_metadata_buffering_and_seek_state():
    """Drive the real component with deterministic browser media events, no receivers."""
    from playwright.sync_api import sync_playwright
    import portal_local_preview as local

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content(local.HTML)
            page.evaluate("""() => {
                const video=document.getElementById("localPreviewVideo");
                const state={paused:false,ended:false,error:null,seeking:false,
                             readyState:4,duration:120,currentTime:20};
                for(const key of Object.keys(state)){
                    Object.defineProperty(video,key,{get:()=>state[key],
                        set:value=>state[key]=value,configurable:true});
                }
                video.play=async()=>{};
                video.pause=()=>{state.paused=true};
                video.load=()=>{};
                window.calls=[];
                window.fetch=async url=>{
                    calls.push(url);
                    return {status:200,json:async()=>({ok:true,generation:"a".repeat(64),mime:"audio/wav"})};
                };
                window.drive=(changes,event)=>{
                    Object.assign(state,changes);
                    video.dispatchEvent(new Event(event));
                    return document.getElementById("localPreviewStatus").textContent;
                };
                window.keySeek=()=>{
                    video.dispatchEvent(new KeyboardEvent("keydown",{
                        key:"ArrowRight",bubbles:true,cancelable:true}));
                    return state.currentTime;
                };
            }""")
            page.add_script_tag(content=local.SCRIPT)
            page.evaluate("""scLocalPreview.update({active:false,
                queue:[{id:"a",title:"Synthetic",media_kind:"audio"}]},"auth")""")
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            page.wait_for_function("() => document.getElementById('localPreviewVideo').hasAttribute('src')")
            assert page.locator("#localPreviewForward").is_disabled()
            assert page.locator("#localPreviewBack").is_disabled()
            assert page.evaluate("keySeek()") == 20
            page.evaluate("drive({},'loadedmetadata')")
            assert page.locator("#localPreviewForward").is_enabled()
            assert page.evaluate("keySeek()") == 30
            cases = [
                ("drive({},'playing')", "Playing here"),
                ("drive({readyState:2},'waiting')", "Buffering here"),
                ("drive({readyState:4},'playing')", "Playing here"),
                ("drive({},'stalled')", "Playing here"),
                ("drive({readyState:2},'stalled')", "Buffering here"),
                ("drive({seeking:true},'seeking')", "Seeking here"),
                ("drive({},'waiting')", "Seeking here"),
                ("drive({seeking:false},'seeked')", "Buffering here"),
                ("drive({readyState:4},'playing')", "Playing here"),
                ("drive({paused:true,seeking:true},'seeking')", "Seeking here"),
                ("drive({seeking:false},'seeked')", "Paused here"),
                ("drive({readyState:2},'waiting')", "Paused here"),
                ("drive({paused:false,readyState:4},'playing')", "Playing here"),
                ("drive({seeking:true},'seeking')", "Seeking here"),
                ("drive({seeking:false},'seeked')", "Playing here"),
            ]
            for expression, expected in cases:
                assert page.evaluate(expression).startswith(expected), expression
            page.evaluate("drive({ended:true},'ended')")
            assert page.evaluate("drive({readyState:2},'waiting')").startswith("Finished here")
            page.locator("#localPreviewStop").click()
            stopped = page.locator("#localPreviewStatus").text_content()
            assert page.evaluate("drive({ended:false,paused:false},'waiting')") == stopped
            assert page.evaluate("calls") == [
                "/api/media/a?preview=1",
                "/api/media/a?preview=1&tracks=1&generation=" + "a"*64,
            ]
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("status", [404, 202])
def test_terminal_cover_survives_enrichment(status):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.clock.install()
            page.evaluate("""status => {
                window.calls=[];
                window.fetch=async (url,options)=>{
                    calls.push([JSON.parse(options.body).cover_id,options.headers['X-CSRF-Token']]);
                    return {status,json:async()=>({pending:status===202})};
                };
                window.sample={active:true,title:'Film',session_id:'s1',external_view:true,cover_id:'a'.repeat(32)};
            }""", status)
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            page.clock.run_for(35_000)
            expected = 1 if status == 404 else poster.COVER_MAX_TRIES
            assert page.evaluate("calls.length") == expected
            assert page.locator(".lp-card span").text_content() == "External media"
            for year in (2024, 2025, 2026):
                page.evaluate("year=>scLivePoster.update({...sample,cover_year:year},'session',{})", year)
                assert page.locator(".lp-card span").text_content() == f"{year} · External media"
                assert page.evaluate("calls.length") == expected
            page.clock.run_for(60_000)
            assert page.evaluate("calls.length") == expected
            page.evaluate("scLivePoster.update({...sample,cover_id:'b'.repeat(32)},'session',{})")
            assert page.evaluate("calls.at(-1)") == ["b" * 32, "session"]
            assert page.evaluate("calls.length") == expected + 1
            page.evaluate("scLivePoster.update(sample,'renewed',{})")
            assert page.evaluate("calls.at(-1)") == ["a" * 32, "renewed"]
            assert page.evaluate("calls.length") == expected + 2
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_timeout_late_success_clears_pending():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<div id="playback"><figure id="livePoster"></figure>'
                             '<div class="np-timeline"></div></div>')
            page.clock.install()
            page.evaluate("""() => {
                window.requests=[];
                window.fetch=async (url,options)=>{
                    const req={signal:options.signal};requests.push(req);
                    return {status:202,json:()=>new Promise(resolve=>{req.finish=()=>resolve({pending:true})})};
                };
                window.sample={active:true,title:'Film',session_id:'s1',external_view:true,cover_id:'a'.repeat(32)};
            }""")
            page.add_script_tag(content=poster.SCRIPT)
            page.evaluate("scLivePoster.update(sample,'session',{})")
            page.clock.run_for(5001)
            assert page.evaluate("requests[0].signal.aborted")
            assert page.locator(".lp-card span").text_content() == "External media"
            page.evaluate("requests[0].finish()")
            page.wait_for_function("() => !scLivePoster._debug().cover")
            assert page.locator(".lp-card span").text_content() == "External media"
            page.clock.run_for(60_000)
            assert page.evaluate("requests.length") == 1
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_local_track_discovery_is_cancelled_and_source_scoped():
    from playwright.sync_api import sync_playwright
    import portal_local_preview as local

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content(local.HTML)
            page.evaluate("""() => {
                const video=document.getElementById("localPreviewVideo");
                video.play=async()=>{};video.pause=()=>{};video.load=()=>{};
                Object.defineProperty(video,"error",{get:()=>null});
                window.trackCalls=[];window.cancelled=0;
                window.fetch=async(url,options)=>{
                    const generation=url.includes("/a?")?"a".repeat(64):"b".repeat(64);
                    if(!url.includes("&tracks=1"))return {
                        status:200,json:async()=>({ok:true,generation,mime:"audio/wav"})};
                    return new Promise(resolve=>{
                        options.signal.addEventListener("abort",()=>{
                            cancelled++;resolve({status:503,json:async()=>({ok:false})});
                        },{once:true});
                        trackCalls.push({url,finish:(echo,rows)=>resolve({
                            status:200,json:async()=>({ok:true,generation:echo,audio_tracks:rows})})});
                    });
                };
                window.selectSource=id=>scLocalPreview.update({active:false,
                    queue:[{id,title:id,media_kind:"audio"}]},"auth");
                window.rows=[{index:1,label:"English",available:true},
                             {index:2,label:"French",available:true}];
            }""")
            page.add_script_tag(content=local.SCRIPT)
            page.evaluate("selectSource('a')")
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            page.wait_for_function("() => trackCalls.length===1")
            page.locator("#localPreviewStop").click()
            assert page.evaluate("cancelled") == 1
            page.evaluate("selectSource('b')")
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            page.wait_for_function("() => trackCalls.length===2")
            # A successful HTTP response for another generation is not a valid menu.
            page.evaluate("trackCalls[1].finish('a'.repeat(64),rows)")
            page.evaluate("async()=>{await new Promise(resolve=>setTimeout(resolve,0))}")
            assert page.locator("#localPreviewAudio option").count() <= 1
            assert page.locator("#localPreviewAudioRow").is_hidden()
            page.locator("#localPreviewStop").click()
            page.evaluate("selectSource('a')")
            if page.locator("#localPreviewChooser:not([open])").count():
                page.locator("#localPreviewDisclosure").click()
            page.locator("#localPreviewPlay").click()
            page.wait_for_function("() => trackCalls.length===3")
            page.evaluate("trackCalls[2].finish('a'.repeat(64),rows)")
            page.locator("#localPreviewAudio option[value='2']").wait_for(state="attached")
            assert page.locator("#localPreviewAudioRow").is_visible()
            page.locator("#localPreviewStop").click()
            assert page.locator("#localPreviewAudio option").count() == 1
            assert page.locator("#localPreviewAudioRow").is_hidden()
        finally:
            browser.close()
