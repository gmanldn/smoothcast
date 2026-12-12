"""Mesh pane with the mesh service off, in a real headless browser (#5914).

A room without a running mesh must say so plainly instead of showing a spinner or an empty map: the
pane names the missing service, still lists this computer as the one machine, says no mesh computers
are reported, and invites the user to add a screen. A guest joining and playback starting must not
break that honest state or log a console error. Production room page; no receiver or real media.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = [f"/private/mesh/song{i}.mp3" for i in range(2)]


def _text(page, element_id: str) -> str:
    return page.locator(f"#{element_id}").text_content().strip()


def test_mesh_pane_says_the_mesh_is_off_and_stays_honest_as_the_room_changes():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("meshPanel")
            page = ann.page
            page.locator("#meshAvailability").filter(has_text="Mesh isn't running").wait_for(timeout=15000)
            assert "local room activity remains live" in _text(page, "meshAvailability")
            assert "mesh service off" in _text(page, "netLiveText")
            assert _text(page, "netMachineCount") == "1 machine"
            assert _text(page, "netNodeCount") == "No mesh computers reported"
            assert "not available" in _text(page, "netNodeSummary")
            page.get_by_text("No screens yet").wait_for()

            room.app.now_playing = SONGS[0]
            room.app.state = "PLAYING"
            room.app._changed()
            ben = Guest(browser, room, "Ben", (1280, 900))
            ben.open("queuePanel")
            page.wait_for_timeout(1500)  # long enough for a poll to paint a wrong state
            assert page.locator("#meshPanel").is_visible()
            assert "Mesh isn't running" in _text(page, "meshAvailability")
            assert _text(page, "netNodeCount") == "No mesh computers reported"
            ben.assert_clean()
            ann.assert_clean()
    finally:
        room.close()
