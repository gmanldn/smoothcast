"""Recovery page shown by the installed app when SmoothCast is unreachable (#3932).

Structure checks always run; behaviour runs in headless Chromium when Playwright
is installed (it routes every request, so nothing reaches a real daemon).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pwa_offline  # noqa: E402

PAGE = pwa_offline.OFFLINE_HTML.decode()


def test_page_stays_static_public_and_accessible():
    # No room name, PIN, session or token can be baked into the public bytes.
    for word in ("pin", "token", "csrf", "session"):
        assert not re.search(rf"\b{word}\b", PAGE, re.I), word
    assert "innerHTML" not in PAGE and "eval(" not in PAGE
    assert 'role="status"' in PAGE and 'aria-live="polite"' in PAGE
    assert "min-height:44px" in PAGE and "prefers-reduced-motion" in PAGE
    assert "focus-visible" in PAGE and "prefers-color-scheme:light" in PAGE


def test_recovery_options_cover_phone_and_service_host():
    for text in ("Try again now", "Open direct address", "On the SmoothCast computer",
                 pwa_offline.RESTART_COMMAND, pwa_offline.STATUS_COMMAND, pwa_offline.REPAIR_COMMAND):
        assert text in PAGE, text
    # Host commands are hidden until a snapshot says a persistent service serves the room.
    assert re.search(r'<details id="hostHelp" hidden>', PAGE)
    assert f"localStorage.getItem('{pwa_offline.SNAPSHOT_KEY}')" in PAGE
    # The direct address only accepts http(s) on another origin.
    assert "p.protocol==='http:'||p.protocol==='https:'" in PAGE and "p.origin!==location.origin" in PAGE


def _browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        manager = sync_api.sync_playwright().start()
        browser = manager.chromium.launch()
    except Exception as exc:  # noqa: BLE001 - no browser installed on this host
        pytest.skip(f"headless Chromium unavailable: {type(exc).__name__}")
    return manager, browser


@pytest.fixture()
def page():
    manager, browser = _browser()
    context = browser.new_context()
    tab = context.new_page()
    state = {"up": False}

    def route(r):
        url = r.request.url
        if url.endswith("/manifest.webmanifest"):
            return r.fulfill(status=200 if state["up"] else 503, body="{}")
        return r.fulfill(status=200, content_type="text/html", body=PAGE)

    tab.route("**/*", route)
    tab.state = state
    yield tab
    context.close()
    browser.close()
    manager.stop()


def _open(tab, snapshot=None):
    tab.goto("http://smoothcast.test/")
    if snapshot is not None:
        tab.evaluate("s => localStorage.setItem('sc.recovery', s)", json.dumps(snapshot))
        tab.reload()


def test_without_snapshot_shows_generic_unreachable_and_hides_host_commands(page):
    _open(page)
    assert page.text_content("#offlineTitle") == "SmoothCast is not reachable"
    assert page.is_hidden("#hostHelp") and page.is_hidden("#offlineDirect")
    assert page.is_hidden("#factVersionRow")


def test_update_restart_snapshot_says_what_is_happening(page):
    _open(page, {"v": 1, "at": time.time() * 1000, "version": "v2.6.350", "build": "abc123",
                 "update": "restarting", "target_version": "v2.6.351", "service": True,
                 "direct_url": "http://192.168.0.200:8080/"})
    assert page.text_content("#offlineTitle") == "SmoothCast is restarting for an update"
    assert "v2.6.351" in page.text_content("#offlineLead")
    assert page.get_attribute("#offlineMain", "data-kind") == "update"
    assert page.text_content("#factVersion") == "v2.6.350 (abc123)"
    assert page.is_visible("#offlineDirect")
    assert page.get_attribute("#offlineDirect", "href") == "http://192.168.0.200:8080/"
    assert page.text_content("#factDirect") == "http://192.168.0.200:8080"
    assert page.is_visible("#hostHelp")


def test_unsafe_or_same_origin_direct_address_is_never_offered(page):
    for url in ("javascript:alert(1)", "http://smoothcast.test/"):
        _open(page, {"v": 1, "at": time.time() * 1000, "direct_url": url})
        assert page.is_hidden("#offlineDirect"), url


def test_stale_update_snapshot_is_reported_as_down_and_host_help_opens(page):
    _open(page, {"v": 1, "at": time.time() * 1000 - 120 * 1000, "update": "restarting",
                 "service": True})
    assert page.text_content("#factDown").startswith("2 min")
    assert page.get_attribute("#offlineMain", "data-kind") == "down"
    assert page.text_content("#offlineTitle") == "SmoothCast is not reachable"
    page.wait_for_function("() => document.getElementById('hostHelp').open", timeout=3000)


def test_try_again_counts_checks_and_returns_to_the_room_when_back(page):
    _open(page)
    page.click("#offlineRetry")
    page.wait_for_function("() => document.getElementById('factTries').textContent!=='0'", timeout=3000)
    # #3457's app-window journey (tests/test_pwa_browser.py) waits for this exact wording.
    page.wait_for_function("() => document.getElementById('offlineState').textContent.includes('Trying again')",
                           timeout=5000)
    page.state["up"] = True
    with page.expect_navigation(timeout=5000):
        page.click("#offlineRetry")


def test_phone_width_never_scrolls_sideways(page):
    page.set_viewport_size({"width": 320, "height": 700})
    _open(page, {"v": 1, "at": time.time() * 1000, "service": True,
                 "direct_url": "http://192.168.0.200:8080/"})
    page.click("#hostHelp summary")
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    assert page.evaluate("document.getElementById('factDirect').getBoundingClientRect().right"
                         " <= document.getElementById('offlineMain').getBoundingClientRect().right")
