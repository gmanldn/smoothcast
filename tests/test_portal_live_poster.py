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


def test_poster_has_no_refresh_loop_and_bounded_retries():
    assert "setInterval" not in poster.SCRIPT and "document.hidden" not in poster.SCRIPT
    assert 0 < poster.MAX_TRIES <= 12 and poster.SETTLE_MS >= 100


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
            caption = page.locator("#livePoster figcaption").text_content()
            assert caption.startswith("SmoothCast"), caption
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
