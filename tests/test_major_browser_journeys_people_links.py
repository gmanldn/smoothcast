"""People (Room) pane on a phone-width browser (#5914).

Ann opens Room on a 320 px screen. The page must not scroll sideways, the "Change your name in
Settings" link must land on Settings with the name field, and "Full activity" must land on the
Mesh pane's live activity. Production room page; no receiver or real media.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

BLADE = "() => document.getElementById('dashboard').getAttribute('data-room-blade')"
OVERFLOW = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"


def test_room_pane_fits_a_phone_and_its_links_reach_settings_and_activity():
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 640))
            ann.open("peoplePanel")
            page = ann.page
            page.locator("#people > *").first.wait_for(timeout=10000)
            assert page.evaluate(OVERFLOW) <= 0, "the Room pane scrolls sideways at 320 px"

            page.get_by_role("link", name="Change your name in Settings").click()
            page.wait_for_function(f"() => ({BLADE})() === 'advancedPanel'")
            assert page.locator("#displayName").is_visible()
            assert page.locator("#peoplePanel").is_hidden()

            ann.open("peoplePanel")
            page.locator("#roomRecentBox").get_by_role("link", name="Full activity").click()
            page.wait_for_function(f"() => ({BLADE})() === 'meshPanel'")
            assert page.locator("#localLivePanel").is_visible()
            assert page.evaluate(OVERFLOW) <= 0
            ann.assert_clean()
    finally:
        room.close()
