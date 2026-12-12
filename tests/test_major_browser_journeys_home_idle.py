"""Home pane idle-to-playing in a real headless browser (#6585).

Production room page against the journey host; no receiver or real media. Host state is asserted
next to the DOM, and every journey ends with the console-error guard.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = ["/private/audio/song0.mp3"]
IDLE = """() => ({
  title: document.getElementById('title').textContent.trim(),
  seekHidden: document.getElementById('seek').hidden,
  stopDisabled: document.querySelector('#homePanel [data-action="stop"]').disabled,
  playDisabled: document.querySelector('#homePanel [data-action="play_pause"]').disabled,
})"""


def test_idle_home_offers_no_playback_control_then_follows_the_host_when_playback_starts():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("homePanel")
            page = guest.page
            page.wait_for_function("() => document.getElementById('title').textContent.trim() === 'Nothing playing'")
            idle = page.evaluate(IDLE)
            assert idle["seekHidden"] and idle["stopDisabled"], idle
            assert room.app.now_playing is None
            room.app.now_playing, room.app.state = SONGS[0], "PLAYING"
            room.app._changed()
            page.wait_for_function("() => !document.querySelector('#homePanel [data-action=\"stop\"]').disabled",
                                   timeout=10000)
            assert page.evaluate(IDLE)["title"] != "Nothing playing"
            page.locator('#homePanel [data-action="stop"]').click()
            wait_until(lambda: room.app.now_playing is None, "host stops when Stop is pressed", pump=page)
            page.wait_for_function("() => document.getElementById('title').textContent.trim() === 'Nothing playing'",
                                   timeout=10000)
            assert page.evaluate(IDLE)["stopDisabled"]
            guest.assert_clean()
    finally:
        room.close()
