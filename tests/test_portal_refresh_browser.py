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
                page.locator("#loginForm").wait_for(state="visible", timeout=3000)
                page.locator("#name").fill("Refresh test")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for()
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queue .queue-item").first.wait_for()
                page.wait_for_function("() => localStorage.getItem('sc.live') !== null")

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
                        splash: visible("scBoot") && document.documentElement.classList.contains("sc-boot"),
                        login: visible("login"),
                        room: visible("dashboard"),
                        route: location.hash,
                        queueReady: document.getElementById("queue")?.textContent.includes("Refresh regression clip")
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
                # Slow update reloads still show the splash after the grace period.
                page.evaluate('sessionStorage.setItem("sc_silent_roll","1")')
                page.reload(wait_until="domcontentloaded")
                page.locator("#queue .queue-item").first.wait_for(timeout=15000)
                page.locator("#scBoot").wait_for(state="hidden", timeout=15000)
                page.wait_for_function(
                    "() => window.refreshFrames.some(f => f.room && !f.splash)")
                frames = page.evaluate("window.refreshFrames.slice()")
                assert delayed, "refresh must request an initial room snapshot"
                covered = [f for f in frames if f["splash"]]
                assert covered, "refresh never painted the branded splash"
                assert all(not f["login"] and not f["room"] for f in covered)
                first_room = next(f for f in frames if f["room"] and not f["splash"])
                assert first_room["queueReady"], "Queue became visible before its first snapshot"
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
                # Long-hidden tab recovery must preserve the already rendered Queue.
                page.evaluate("""() => {
                    lastRoomStatusAt = Date.now() - 120000;
                    window.__lateSplashCalls = 0;
                    const show = window.scBootShow;
                    window.scBootShow = (...args) => {
                        window.__lateSplashCalls++;
                        return show(...args);
                    };
                    document.dispatchEvent(new Event("visibilitychange"));
                }""")
                page.wait_for_function("() => lastRoomStatusAt > Date.now() - 10000")
                assert page.evaluate("window.__lateSplashCalls") == 0
                assert page.locator("#queuePanel").is_visible()
                assert not page.locator("#scBoot").is_visible()
                assert not errors, errors
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()


def test_mobile_route_scroll_failure_releases_splash_without_bypassing_pin():
    """Optional navigation failure must not strand an authenticated mobile room (#4798)."""
    from playwright.sync_api import expect, sync_playwright

    rig = PortalRig()
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, args=["--disable-background-networking"])
            context = browser.new_context(
                viewport={"width": 390, "height": 800}, is_mobile=True,
                device_scale_factor=1, service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("""(() => {
              let route;
              window.__routeFailures = 0;
              Object.defineProperty(window, "scBootRoute", {
                configurable: true,
                get: () => route,
                set: () => { route = () => {
                  window.__routeFailures += 1;
                  throw new TypeError("Unsupported mobile route API");
                }; }
              });
            })()""")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                expect(page.locator("#loginForm")).to_be_visible()
                expect(page.locator("#dashboard")).to_be_hidden()

                page.locator("#name").fill("Mobile recovery test")
                page.locator("#pin").fill("234567")
                page.locator("#loginForm button").click()
                expect(page.locator("#dashboard")).to_be_visible(timeout=5000)

                # A saved authenticated session restores the route during boot.
                # The forced mobile API error must not re-cover or strand it.
                page.goto(origin + "/#queuePanel", wait_until="domcontentloaded")
                expect(page.locator("#dashboard")).to_be_visible(timeout=5000)
                expect(page.locator("#scBoot")).to_be_hidden(timeout=3000)
                assert page.evaluate("window.__routeFailures") == 1
                assert page.evaluate("window.scBootPending()") is False
                assert not page.evaluate(
                    "document.documentElement.classList.contains('sc-boot')")
                assert not errors, errors
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()


@pytest.mark.parametrize("autojoin", [False, True], ids=["manual", "saved-name"])
def test_stalled_login_returns_to_usable_join_form(autojoin):
    from playwright.sync_api import expect, sync_playwright

    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, args=["--disable-background-networking"])
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            if autojoin:
                page.add_init_script("localStorage.setItem('sc_name', 'Slow join')")
            login_attempts = []

            def stall_first_login(route):
                login_attempts.append(route)
                if len(login_attempts) > 1:
                    route.continue_()

            page.route("**/api/login", stall_first_login)
            page.goto(origin + "/", wait_until="domcontentloaded", timeout=3000)
            form = page.locator("#loginForm")
            button = form.get_by_role("button")
            if not autojoin:
                form.locator("#name").fill("Slow join")
                button.click()
            if autojoin:
                # A saved-name join re-probes and retries a stalled login by itself
                # (lost responses are retried, #2279); the retry gets through.
                expect(page.locator("#dashboard")).to_be_visible(timeout=20000)
                assert len(login_attempts) == 2
                context.close()
                browser.close()
                return
            expect(page.locator("#error")).to_contain_text("timed out", timeout=15000)  # product aborts at 5 s; allow a loaded runner
            expect(form).to_be_visible()
            expect(button).to_be_enabled()
            expect(page.locator("#dashboard")).to_be_hidden()
            assert len(login_attempts) == 1
            form.locator("#name").fill("Slow join")
            button.click()
            expect(page.locator("#dashboard")).to_be_visible(timeout=3000)
            assert len(login_attempts) == 2
            context.close()
            browser.close()
    finally:
        rig.close()


def test_confirmed_host_version_advances_in_place_without_reload(monkeypatch):
    """Drive actual page code with controlled update API responses, not real hardware."""
    from playwright.sync_api import expect, sync_playwright

    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    import portal
    from portal import CLIENT_SCHEMA
    identity = {"version": "2.6.511", "revision": "a" * 40,
                "label": "v2.6.511", "applied": False}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())

            def update(route):
                route.fulfill(json={"ok": True, "state": "current", "can_start": False,
                                    "build": portal.page_build(), "client_schema": CLIENT_SCHEMA,
                                    "display_identity": dict(identity)})

            page.route("**/api/update", update)
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Version regression")
            page.locator("#loginForm button").click()
            expect(page.locator("#dashboard")).to_be_visible()
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(page.locator("#updateBtn")).to_have_attribute("data-build", "v2.6.511", timeout=20000)
            page.evaluate("window.__versionRegressionDocument = 'same document'")
            identity.update(version="2.6.529", revision="b" * 40,
                            label="v2.6.529", applied=True)
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(page.locator("#updateBtn")).to_have_attribute("data-build", "v2.6.529", timeout=20000)
            assert page.evaluate("window.__versionRegressionDocument") == "same document"
            # Actual server build prefix changes, not just the display identity.
            suffix = portal.page_build().rsplit("-", 1)[1]
            next_build = "99.0.1-" + suffix
            monkeypatch.setattr(portal, "page_build", lambda: next_build)
            identity.update(version="99.0.1", revision="c" * 40, label="v99.0.1", applied=True)
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(page.locator("#updateBtn")).to_have_attribute("data-build", "v99.0.1", timeout=20000)
            assert page.evaluate("window.__versionRegressionDocument") == "same document"
            assert page.evaluate("matchingBuild({build:'" + next_build + "',client_schema:CLIENT_SCHEMA})")
            expect(page.locator("#scBoot")).to_be_hidden()
            expect(page.locator("#updateNotice")).to_be_hidden()
            assert not errors, errors
            context.close()
            browser.close()
    finally:
        rig.close()


def test_relaunch_refreshes_existing_tab_without_opening_another(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    import browser_single_open as lease

    marker = tmp_path / "browser-open.json"
    monkeypatch.setattr(lease, "marker_path", lambda: marker)
    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(service_workers="block")
            opened = []
            def open_tab(url):
                page = context.new_page()
                opened.append(page)
                page.goto(url, wait_until="domcontentloaded")
                return True
            guard = lease.single_open(open_tab, marker=marker, env={})
            assert guard(origin + "/")
            page = opened[0]
            page.wait_for_function("() => !!sessionStorage.getItem('sc_launcher_tab')")
            page.evaluate("window.scLauncherTestSentinel = true")
            page.add_init_script("""window.__launcherQuietAtNavigation =
                sessionStorage.getItem("sc_silent_roll") === "1";""")
            assert guard(origin + "/")
            page.wait_for_function("() => !window.scLauncherTestSentinel", timeout=20000)
            assert page.evaluate("window.__launcherQuietAtNavigation") is True
            assert len(context.pages) == 1 and len(opened) == 1
            page.wait_for_function("() => !!sessionStorage.getItem('sc_launcher_refresh')")
            browser.close()
    finally:
        rig.close()


def test_launcher_heartbeat_recovers_after_missing_config_field(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    import browser_single_open as lease

    marker = tmp_path / "browser-open.json"
    monkeypatch.setattr(lease, "marker_path", lambda: marker)
    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            missed = []
            def config(route):
                if (route.request.headers.get("x-smoothcast-launch-tab") and not missed):
                    response = route.fetch()
                    body = response.json()
                    body.pop("launch_refresh", None)
                    missed.append(True)
                    route.fulfill(response=response, json=body)
                else:
                    route.continue_()

            page.route("**/api/config", config)
            opened = []
            def open_tab(url):
                opened.append(url)
                page.goto(url, wait_until="domcontentloaded")
                return True

            guard = lease.single_open(open_tab, marker=marker, env={})
            with page.expect_response(lambda response: response.url.endswith("/api/config")
                                      and bool(response.request.headers.get("x-smoothcast-launch-tab"))):
                assert guard(origin + "/")
            page.wait_for_function("() => !!sessionStorage.getItem('sc_launcher_tab')")
            assert missed
            page.evaluate("window.scLauncherRecoverySentinel = true")
            assert guard(origin + "/")
            page.wait_for_function("() => !window.scLauncherRecoverySentinel", timeout=20000)
            assert len(opened) == 1 and len(context.pages) == 1
            browser.close()
    finally:
        rig.close()
