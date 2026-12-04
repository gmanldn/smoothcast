"""Real headless-Chromium checks of the installable web app (#341, #2007).

Loopback http://127.0.0.1 is a secure context, so the daemon's own page must register the
shell worker, never cache private routes, and offer an install button when the browser
fires ``beforeinstallprompt``. Run: ``SMOOTHCAST_BROWSER_SMOKE=1 python3 -m pytest tests/test_pwa_browser.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium
import pwa_manifest

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


@pytest.fixture
def room():
    r = Room(["/private/pwa/track.mp3"])
    yield r
    r.close()


def test_loopback_page_registers_the_shell_worker_and_caches_only_the_shell(room):
    with chromium() as browser:
        context = browser.new_context()           # service workers allowed, unlike Guest
        page = context.new_page()
        page.goto(room.origin + "/", wait_until="load")
        scope = page.evaluate("navigator.serviceWorker.ready.then(r => r.scope)")
        assert scope == room.origin + "/"
        page.evaluate("fetch('/api/status').catch(() => 0)")     # private route, must never be stored
        cached = page.evaluate("""async () => {
          const out = []; for (const n of await caches.keys())
            for (const r of await (await caches.open(n)).keys()) out.push(new URL(r.url).pathname);
          return out.sort(); }""")
        assert cached == sorted(pwa_manifest.SHELL_ASSETS), cached
        manifest = page.evaluate("fetch('/manifest.webmanifest').then(r => r.json())")
        assert manifest["display"] == "standalone" and any(i["purpose"] == "maskable" for i in manifest["icons"])
        context.close()


def test_install_button_appears_on_beforeinstallprompt_and_prompts_once(room):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.page.evaluate("""() => { window.__prompted = 0;
          const e = new Event('beforeinstallprompt', {cancelable: true});
          e.prompt = () => { window.__prompted++; };
          e.userChoice = Promise.resolve({outcome: 'dismissed'});
          window.dispatchEvent(e); window.__defaultPrevented = e.defaultPrevented; }""")
        button = g.page.locator("#installAppButton")
        button.wait_for(state="visible", timeout=30000)
        assert button.inner_text() == "Install SmoothCast app"
        assert g.page.evaluate("window.__defaultPrevented") is True
        box = button.bounding_box()
        assert box["height"] >= 40 and box["x"] >= 0 and box["x"] + box["width"] <= 390 + 1
        button.click()
        g.page.wait_for_function("window.__prompted === 1", timeout=30000)
        button.click(force=True)                       # the saved event is spent: no second prompt
        g.page.wait_for_timeout(200)
        assert g.page.evaluate("window.__prompted") == 1
        g.assert_clean()


def test_no_install_row_when_the_browser_offers_nothing(room):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.page.wait_for_timeout(300)
        row = g.page.locator("#installApp")
        assert row.count() == 0 or not row.is_visible()
        g.assert_clean()
