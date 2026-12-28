"""Video pane in a real browser (#6411): the host edits mirrored picture settings, a guest cannot.

Loopback room, no receiver. The page's own Settings save path writes to ``RoomHost.settings``,
so each journey asserts what the host stored, not only what the DOM shows.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

PICTURE = ("picture_brightness", "picture_contrast", "picture_saturation", "picture_hue")
SETTLED = """() => { const c = document.getElementById('hostSettingsControls');
  return c && !c.hidden && !c.querySelector('[id^=hostSetting-]:disabled'); }"""


def _join(browser, room, *, host, width=1280):
    room.server.is_host_client = lambda client: host
    guest = Guest(browser, room, "Host" if host else "Guest", (width, 900))
    if host:  # the mirrored host controls load while Settings is open
        guest.open("advancedPanel")
        guest.page.wait_for_function(SETTLED, timeout=20000)
    guest.open("videoPanel")
    return guest


def test_host_edits_a_picture_value_and_reset_restores_neutral_in_the_host_store():
    room = Room([])
    try:
        with chromium() as browser:
            guest = _join(browser, room, host=True)
            page = guest.page
            neutral = {key: room.app.settings[key] for key in PICTURE}
            number = page.locator("#videoNumber-picture_brightness")
            page.wait_for_function("() => !document.getElementById('videoNumber-picture_brightness').disabled")
            assert page.locator("#videoReset").is_enabled()
            number.fill("0.2")
            number.press("Tab")
            page.wait_for_function("() => /Saved on this computer/.test(document.getElementById('videoSettingsStatus').textContent)")
            assert room.app.settings["picture_brightness"] == pytest.approx(0.2)
            assert page.locator("#videoValue-picture_brightness").text_content() == "0.2"
            slider = page.locator("#videoRange-picture_contrast")
            slider.focus()
            page.keyboard.press("ArrowRight")
            page.wait_for_function("() => document.getElementById('videoNumber-picture_contrast').value !== '1'")
            page.locator("#videoSetting-auto_crop").check()
            page.wait_for_function("() => document.getElementById('hostSetting-auto_crop').checked")
            assert room.app.settings["auto_crop"] is True
            assert room.app.settings["picture_contrast"] != neutral["picture_contrast"]
            page.locator("#videoReset").click()
            page.wait_for_function(
                "() => !document.getElementById('videoReset').disabled && "
                "document.getElementById('videoNumber-picture_brightness').value === '0'")
            assert {key: room.app.settings[key] for key in PICTURE} == neutral
            assert room.app.settings["auto_crop"] is True  # Reset picture touches only the four values
            guest.assert_clean()
    finally:
        room.close()


def test_failed_picture_reset_is_reported_and_the_controls_stay_usable():
    room = Room([])
    try:
        with chromium() as browser:
            guest = _join(browser, room, host=True)
            page = guest.page
            number = page.locator("#videoNumber-picture_hue")
            number.fill("30")
            number.press("Tab")
            page.wait_for_function("() => /Saved on this computer/.test(document.getElementById('videoSettingsStatus').textContent)")
            assert room.app.settings["picture_hue"] == 30
            page.route("**/api/settings", lambda route: route.fulfill(
                status=500, content_type="application/json", body='{"error":"Settings disk is full (test)"}'))
            page.locator("#videoReset").click()
            page.wait_for_function("() => /Picture reset incomplete/.test(document.getElementById('videoSettingsStatus').textContent)")
            assert room.app.settings["picture_hue"] == 30, "a refused save must not change the host"
            assert page.locator("#videoReset").is_enabled() and number.is_enabled()
            assert guest.http_errors == ["POST /api/settings -> 500"]  # the one declared failure
            assert guest.errors == [] and guest.console_errors == []
    finally:
        room.close()


def test_guest_sees_every_video_control_disabled_with_a_plain_reason():
    room = Room([])
    try:
        with chromium() as browser:
            guest = _join(browser, room, host=False)
            page = guest.page
            page.wait_for_function(
                "() => /Open this page on the SmoothCast computer/.test(document.getElementById('videoSettingsStatus').textContent)")
            enabled = page.evaluate(
                # The group jump/fold buttons and the control filter only move around the page.
                "() => [...document.querySelectorAll('#videoPanel input:not(#videoFilter),#videoPanel select,'"
                "+ '#videoPanel button:not([data-video-look],[data-video-jump],[data-video-fold])')]"
                ".filter(e => !e.disabled && !e.closest('details')).map(e => e.id)")
            assert enabled == [], enabled
            assert "Start Play Locally" in page.locator("#videoLocalStats").text_content()
            assert all(page.locator(f'[data-video-look="{look}"]').is_disabled()
                       for look in ("neutral", "cinema", "vivid", "night", "mono"))
            assert room.app.settings["picture_brightness"] == 0
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 768])
def test_video_pane_fits_the_screen_and_every_control_has_a_name(width):
    room = Room([])
    try:
        with chromium() as browser:
            guest = _join(browser, room, host=True, width=width)
            page = guest.page
            seen = page.evaluate("""() => {
              const panel = document.getElementById('videoPanel'), unnamed = [], small = [];
              for (const el of panel.querySelectorAll('input,select,button')) {
                const r = el.getBoundingClientRect();
                if (!r.width || !r.height) continue;
                const name = (el.getAttribute('aria-label') || (el.labels && el.labels[0] && el.labels[0].textContent)
                  || el.textContent || el.title || '').trim();
                if (!name) unnamed.push(el.id);
                if (el.type !== 'checkbox' && r.height < 43.5) small.push(el.id || name);
              }
              return {sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth, unnamed, small};
            }""")
            assert seen["sideways"] <= 0 and not seen["unnamed"] and not seen["small"], seen
            guest.assert_clean()
    finally:
        room.close()
