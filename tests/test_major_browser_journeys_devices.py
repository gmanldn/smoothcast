"""Host Receivers panel (Devices) journeys in a real headless browser (#5111).

Production Settings page against the journey host; no real receiver is scanned or switched, and
no config is written (only refused or no-op operations are driven). Every journey ends with the
console-error guard.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = ["/private/devices/song0.mp3"]


def _open_receivers(guest) -> None:
    guest.open("advancedPanel")
    link = guest.page.locator('#settingsJump a[href="#roomAccessPanel"]')
    link.wait_for(state="attached")
    guest.page.wait_for_function(
        "() => !Array.from(document.querySelectorAll('#settingsJump a')).find(a => a.hash === '#roomAccessPanel').hidden",
        timeout=20000)
    picker = guest.page.locator("#settingsGroupSelect")
    if picker.is_visible():
        picker.select_option("roomAccessPanel")
    else:
        link.click()
    guest.page.locator("#hostReceiversPanel").wait_for(state="visible", timeout=10000)


def _host(browser, room, viewport=(1280, 900)):
    room.server.is_host_client = lambda client: True  # the role is fixed at login
    host = Guest(browser, room, "Host", viewport)
    room.server.is_host_client = lambda client: False
    return host


def test_scan_again_reaches_the_host_once_and_the_button_rests_while_it_runs():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            host = _host(browser, room)
            _open_receivers(host)
            page = host.page
            page.locator("#hostReceiverList button").filter(has_text="Living room TV (test) (in use)").wait_for(timeout=10000)
            assert page.locator("#hostReceiverList button").first.is_disabled()  # the in-use receiver
            page.get_by_role("button", name="Scan again").click()
            page.locator("#hostReceiverStatus").filter(has_text="Scanning for receivers").wait_for()
            assert page.locator("#hostReceiverScan").is_disabled()  # no scan storm from repeated clicks
            wait_until(lambda: room.app.scans == 1, "the host scan", pump=page)
            page.wait_for_function("() => !document.getElementById('hostReceiverScan').disabled", timeout=8000)
            assert room.app.scans == 1
            host.assert_clean()
    finally:
        room.close()


def test_invalid_address_is_refused_with_a_message_and_input_is_kept():
    room = Room(SONGS)
    room.app.cfg = {}
    try:
        with chromium() as browser:
            host = _host(browser, room)
            _open_receivers(host)
            page = host.page
            page.locator("#hostReceiverAddress").fill("8.8.8.8")  # public, not a private receiver
            page.get_by_role("button", name="Add receiver").click()
            page.locator("#hostReceiverStatus").filter(
                has_text="Enter a valid private IPv4 address for a Google Cast receiver.").wait_for()
            assert page.locator("#hostReceiverAddress").input_value() == "8.8.8.8"  # not cleared on failure
            assert page.locator("#hostReceiverAdd").is_enabled()
            assert room.app.cfg == {}, "a refused address must not be saved"
            assert host.http_errors == ["POST /api/receivers -> 400"], host.http_errors
            host.http_errors.clear()
            host.assert_clean()
    finally:
        room.close()


def test_add_is_refused_while_a_cast_is_active():
    room = Room(SONGS)
    room.app.cfg = {}
    room.app.session = object()  # SmoothCast owns a cast
    try:
        with chromium() as browser:
            host = _host(browser, room)
            _open_receivers(host)
            page = host.page
            page.locator("#hostReceiverAddress").fill("192.168.1.55")
            page.get_by_role("button", name="Add receiver").click()
            page.locator("#hostReceiverStatus").filter(has_text="Stop this cast before switching receivers.").wait_for()
            assert room.app.cfg == {}
            assert host.http_errors == ["POST /api/receivers -> 409"], host.http_errors
            host.http_errors.clear()
            host.assert_clean()
    finally:
        room.close()


def test_guest_never_sees_the_receivers_panel_or_polls_it():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: False
            guest = Guest(browser, room, "Ben", (390, 844))
            _open_receivers(guest)
            page = guest.page
            page.locator("#hostReceiverList button").first.wait_for()
            for control in ("hostReceiverAddress", "hostReceiverAdd", "hostReceiverCheck", "hostActivityClear", "hostFilmCheck"):
                assert page.locator("#" + control).is_hidden()
            page.locator("#hostReceiverScan").click()
            wait_until(lambda: room.app.scans == 1, "guest scan", pump=page)
            assert page.locator("#hostReceiverList").is_visible()
            guest.assert_clean()
    finally:
        room.close()
