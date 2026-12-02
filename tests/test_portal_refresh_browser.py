"""Real browser refresh regression (#1996); private loopback, no receivers."""
from __future__ import annotations

import os
import time

import pytest

from test_portal import PortalRig

pytestmark = pytest.mark.skipif(
    os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
    reason="explicit opt-in: installed Playwright Chromium",
)


def test_refresh_reveals_hydrated_queue_once_and_keeps_route():
    from playwright.sync_api import sync_playwright

    rig = PortalRig(queue=[{"id": "q1", "title": "Refresh regression clip",
                            "name": "clip.mp4"}])
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, args=["--disable-background-networking"])
            context = browser.new_context(
                viewport={"width": 390, "height": 800}, service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                assert not page.locator("#scBoot").is_visible()
                page.locator("#name").fill("Refresh test")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for()
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queue .queue-item").first.wait_for()

                # Start a fresh document with a deterministic slow first snapshot.
                # Observe actual computed visibility on every animation frame,
                # including before the application attaches its event handlers.
                page.add_init_script("""(() => {
                  window.refreshFrames = [];
                  function sample() {
                    const visible = id => {
                      const node = document.getElementById(id);
                      if (!node) return false;
                      const style = getComputedStyle(node);
                      return !node.hidden && style.visibility === "visible" &&
                        style.display !== "none" && node.getClientRects().length > 0;
                    };
                    if (document.getElementById("scBoot")) {
                      window.refreshFrames.push({
                        splash: visible("scBoot"), login: visible("login"),
                        room: visible("dashboard"),
                        route: location.hash, at: performance.now()
                      });
                    }
                    requestAnimationFrame(sample);
                  }
                  requestAnimationFrame(sample);
                })()""")
                delayed = False

                def delay_first_status(route):
                    nonlocal delayed
                    if not delayed:
                        delayed = True
                        # Keep the browser's own event loop running during delay.
                        time.sleep(1.3)
                    route.continue_()

                page.route("**/api/status", delay_first_status)
                page.reload(wait_until="domcontentloaded")
                page.locator("#queue .queue-item").first.wait_for(timeout=15000)
                page.locator("#scBoot").wait_for(state="hidden", timeout=15000)
                page.wait_for_function(
                    "window.refreshFrames.some(f => f.room && !f.splash)")
                frames = page.evaluate("window.refreshFrames.slice()")
                assert delayed, "refresh must request an initial room snapshot"
                covered = [f for f in frames if f["splash"]]
                assert covered, "refresh never painted the branded splash"
                assert all(not f["login"] and not f["room"] for f in covered)
                first_room = next(f for f in frames if f["room"] and not f["splash"])
                assert first_room["at"] >= 950
                assert first_room["route"] == "#queuePanel"
                assert not any(f["login"] for f in frames)
                first_reveal = next(i for i, f in enumerate(frames)
                                    if f["room"] and not f["splash"])
                assert not any(f["splash"] for f in frames[first_reveal:])
                assert page.locator("#queuePanel").is_visible()
                assert "Refresh regression clip" in page.locator("#queue").inner_text()

                # Hash navigation stays in the same document and never replays.
                page.locator('nav a[href="#homePanel"]').click()
                page.locator("#homePanel").wait_for()
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queuePanel").wait_for()
                assert not page.locator("#scBoot").is_visible()
                assert not errors, errors
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()
