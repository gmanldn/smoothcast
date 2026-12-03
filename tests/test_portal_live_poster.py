"""Live poster for the web Now Playing card (#635, #2076).

Static checks always run. The real-browser behaviour runs in headless Chromium
against a minimal Now Playing page and a fake ``/api/preview``; opt in with
SMOOTHCAST_BROWSER_SMOKE=1 (Playwright + Chromium), like the other browser smokes.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

import portal_live_poster as poster

OPT_IN = os.environ.get("SMOOTHCAST_BROWSER_SMOKE") == "1"


def test_poster_is_self_hosted_text_safe_and_reuses_the_preview_route():
    html = poster.panel_html()
    for banned in ("http://", "https://", "innerHTML", "blob:", "eval(", "new Function"):
        assert banned not in html
    assert '"/api/preview"' in html and html.count("fetch(") == 1
    assert "X-CSRF-Token" in html and 'credentials:"same-origin"' in html
    assert "createImageBitmap" in html and "bitmap.close()" in html  # canvas: the CSP has no blob:
    assert "prefers-reduced-motion" in html


def test_poster_cadence_is_bounded():
    assert poster.REFRESH_PLAYING_MS >= 4000
    assert poster.MIN_GAP_MS >= 2000
    assert poster.MAX_BACKOFF_MS >= poster.REFRESH_PLAYING_MS
    assert "document.hidden" in poster.SCRIPT and "IntersectionObserver" in poster.SCRIPT
    assert 'blade==="homePanel"' in poster.SCRIPT


def _jpeg(width=64, height=36) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (40, 90, 160)).save(out, "JPEG")
    return out.getvalue()


PAGE = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<main id="dashboard"><section id="playback"><h2>Now Playing</h2><p id="title">Film</p>
<div class="np-timeline"><progress></progress></div></section></main>
__PANEL__</body></html>"""


class _Fake:
    def __init__(self, panel: str):
        self.calls: list[dict] = []
        self.mode = "frame"
        self.page = PAGE.replace("__PANEL__", panel).encode()
        self.jpeg = _jpeg()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy",
                                 "default-src 'self'; style-src 'unsafe-inline'; "
                                 "script-src 'unsafe-inline'; connect-src 'self'")
                self.end_headers()
                self.wfile.write(fake.page)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body["csrf"] = self.headers.get("X-CSRF-Token")
                fake.calls.append(body)
                if fake.mode == "pending":
                    self.send_response(202)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"ok":true,"pending":true}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("X-Preview-Position", str(body["position"]))
                self.end_headers()
                self.wfile.write(fake.jpeg)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _fast_panel() -> str:
    # Same script, shorter clocks, so the cadence is observable in seconds.
    return (poster.panel_html().replace("REFRESH=5000", "REFRESH=600")
            .replace("MIN_GAP=2500", "MIN_GAP=200").replace("MAX_BACKOFF=10000", "MAX_BACKOFF=1200"))


def _status(**fields) -> dict:
    return {"can_preview": True, "preview_id": "a" * 32, "position": 12.0,
            "duration": 600.0, "state": "PLAYING", **fields}


def _wait(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_live_poster_in_a_real_browser():
    from playwright.sync_api import sync_playwright

    fake = _Fake(_fast_panel())
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(fake.origin + "/")

            def update(**fields):
                page.evaluate("([s]) => window.scLivePoster.update(s, 'tok', {'X-Test': '1'})",
                              [_status(**fields)])

            # No preview available: nothing mounted visibly, nothing requested.
            page.evaluate("window.scLivePoster.update({can_preview:false}, 'tok', {})")
            assert page.evaluate("document.getElementById('livePoster').hidden")
            order = page.evaluate("""[...document.getElementById('playback').children]
                                     .map(e => e.id || e.className)""")
            assert order.index("livePoster") < order.index("np-timeline")
            time.sleep(0.4)
            assert fake.calls == []

            # Playing: a frame appears with a Live caption, then refreshes on the bounded cadence.
            update()
            assert _wait(lambda: len(fake.calls) >= 1)
            assert fake.calls[0]["exact"] is False and fake.calls[0]["csrf"] == "tok"
            assert _wait(lambda: page.evaluate(
                "document.querySelector('#livePoster figcaption').textContent").startswith("Live · 0:1"))
            assert page.evaluate("document.querySelectorAll('#livePoster canvas.on').length") == 1
            assert _wait(lambda: len(fake.calls) >= 3, timeout=4)
            assert fake.calls[2]["position"] > fake.calls[0]["position"]  # follows the playhead
            start = len(fake.calls)
            time.sleep(1.3)
            assert len(fake.calls) - start <= 3  # ~one per 600 ms test cadence, never a burst

            # Another pane open: no requests.
            page.evaluate("document.getElementById('dashboard').dataset.roomBlade='queuePanel'")
            time.sleep(0.8)
            quiet = len(fake.calls)
            time.sleep(1.0)
            assert len(fake.calls) == quiet
            page.evaluate("document.getElementById('dashboard').dataset.roomBlade='homePanel'")

            # Paused: one exact frame at the paused position, then silence until a seek.
            update(state="PAUSED", position=200.0)
            assert _wait(lambda: any(c["exact"] and c["position"] == 200.0 for c in fake.calls))
            assert _wait(lambda: page.evaluate(
                "document.querySelector('#livePoster figcaption').textContent") == "Paused · 3:20")
            settled = len(fake.calls)
            time.sleep(1.2)
            update(state="PAUSED", position=200.0)
            time.sleep(0.6)
            assert len(fake.calls) == settled
            update(state="PAUSED", position=320.0)
            assert _wait(lambda: any(c["exact"] and c["position"] == 320.0 for c in fake.calls))

            # Hidden tab: no requests while hidden.
            page.evaluate("""Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});
                             document.dispatchEvent(new Event('visibilitychange'))""")
            update()
            time.sleep(1.2)
            hidden = len(fake.calls)
            time.sleep(1.0)
            assert len(fake.calls) == hidden
            page.evaluate("""Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});
                             document.dispatchEvent(new Event('visibilitychange'))""")

            # Cache misses back off instead of hammering; a new film resets the poster.
            fake.mode = "pending"
            update(preview_id="b" * 32, position=5.0)
            assert page.evaluate("document.getElementById('livePoster').dataset.empty") == ""
            time.sleep(2.5)
            pending = [c for c in fake.calls if c["preview_id"] == "b" * 32]
            assert 1 <= len(pending) <= 4
            fake.mode = "frame"
            assert _wait(lambda: page.evaluate(
                "document.querySelectorAll('#livePoster canvas.on').length") == 1, timeout=4)
            assert not errors, errors
            browser.close()
    finally:
        fake.close()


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
            page.locator("#livePoster canvas.on").wait_for(timeout=15000)
            caption = page.locator("#livePoster figcaption").text_content()
            assert caption.startswith("Live · 12:3"), caption
            assert page.evaluate("""(() => {
              const poster = document.getElementById('livePoster');
              const line = document.querySelector('#playback .np-timeline');
              return poster.parentNode.id === 'playback' && !poster.hidden &&
                (poster.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0 &&
                poster.getBoundingClientRect().height > 100;
            })()""")
            assert frames and all(not exact for _position, exact in frames)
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
    import inspect
    import portal_live_poster
    src = inspect.getsource(portal_live_poster)
    assert "var(--sc-radius-md)" in src and "var(--sc-radius-pill)" in src
    assert "border-radius:14px" not in src and "border-radius:999px" not in src
