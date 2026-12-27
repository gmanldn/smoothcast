"""Guests use speed, sleep, bookmarks and shuffle from their own Settings pane (#10007)."""
import pytest

from test_portal import PortalRig

STATE = {"recents": [], "favourites": [], "bookmarks": [], "speeds": [1.0, 1.5], "speed": 1.0,
         "sleep_choices": [0, 15], "sleep_minutes_left": 0}


def test_a_guest_gets_the_shared_playback_controls_and_they_reach_the_room():
    sync_api = pytest.importorskip("playwright.sync_api")
    rig = PortalRig(queue=[])
    rig.server.pin_required = False
    rig.server.is_host_client = lambda _client: False
    inner = rig.server.dispatch
    rig.server.dispatch = lambda action, payload: (
        rig.calls.append((action, payload)) or dict(STATE) if action == "host_playback" else inner(action, payload))
    try:
        with sync_api.sync_playwright() as play:
            try:
                browser = play.chromium.launch(headless=True)
            except sync_api.Error as exc:
                pytest.skip(f"Chromium unavailable: {exc}")
            page = browser.new_page()
            page.goto(f"http://{rig.host}/")
            page.locator("#name").fill("Sam")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            page.locator('#dashboard > nav a[href="#advancedPanel"]').click()
            page.locator("#roomPlayback").wait_for()
            for shared in ("#hostSpeed", "#hostSleep", "#hostQueueShuffle", "#hostBookmarkAdd"):
                assert page.locator(f"#roomPlayback {shared}").is_visible(), shared
            assert page.locator("#hostBookmarkClear").is_hidden()
            assert page.locator("#hostRecentsClear").is_hidden()
            page.locator("#hostSleep option").nth(1).wait_for(state="attached")
            page.locator("#hostSleep").select_option("15")
            page.locator("#hostQueueShuffle").click()
            page.wait_for_function("() => document.getElementById('hostShuffleStatus').textContent === 'Queue shuffled.'")
            ops = [payload["op"] for action, payload in rig.calls if action == "host_playback"]
            assert {"state", "sleep_set", "queue_shuffle"} <= set(ops)
            browser.close()
    finally:
        rig.close()
