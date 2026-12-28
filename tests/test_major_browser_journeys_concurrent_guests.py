"""#5914 multi-guest journey: two guests act at the same moment from different panes.

Ann removes a waiting song from the Queue pane while Ben, on Home, skips to the next song from
a view that still lists the removed one. Whatever order the host applies them in, the room ends
in one state every client agrees on, and neither guest's action is silently lost.
Production room page, command fence and Up Next mixin; no receiver or real media.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = [f"/private/concurrent/song{i}.mp3" for i in range(3)]


def test_a_removal_and_a_skip_made_at_once_from_two_panes_leave_one_agreed_room():
    room = Room(SONGS)
    room.app._cast_path(SONGS[0], 30.0)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ben = Guest(browser, room, "Ben", (1280, 900))
            ann.open("queuePanel")
            for song in SONGS:
                ann.page.locator("#queue .queue-item").filter(has_text=shown(song)).wait_for(timeout=10000)

            # Both actions are issued before either page has seen the other's result.
            ann.page.get_by_role("button", name=f"Remove {shown(SONGS[2])} from Up Next").click()
            ben.page.get_by_role("button", name="Next", exact=True).click()
            wait_until(lambda: room.app.now_playing == SONGS[1] and SONGS[2] not in room.app.queue,
                       "both guests' actions to land", pump=ben.page)

            assert room.app.queue == SONGS[:2], "the removal must not take the skipped-to song with it"
            assert room.app.state == "PLAYING"
            for guest in (ann, ben):
                guest.page.locator("#title").filter(has_text="song1.mp3").wait_for(
                    state="attached", timeout=8000)
            ann.page.locator("#queue .queue-item").filter(has_text=shown(SONGS[1])).locator(
                ".chip", has_text="Playing now").wait_for(timeout=10000)
            ann.page.locator("#queue .queue-item").filter(has_text=shown(SONGS[2])).wait_for(
                state="detached", timeout=10000)
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()
