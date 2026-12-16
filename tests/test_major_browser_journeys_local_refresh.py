"""Refreshing the page during Open & Play Locally never resumes or leaks (#5107).

The local player holds a blob URL for a file on the guest's own device. A refresh
destroys it, so the reloaded page must come back with no player open, no media
element playing anything, nothing sent to the room, and the room's own playback
and queue untouched. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, chromium
from test_major_browser_journeys_open_local import Journey, media  # noqa: F401 - fixture reused

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

# What a freshly loaded page posts by itself: presence, upload announce, update status,
# and the Projects pane's read-only {op: "list"} query (it is a POST but changes nothing).
BOOT_POSTS = ("/api/room/access", "/api/uploads/announce", "/api/update", "/api/mix-projects")

ANY_MEDIA_PLAYING = """() => [...document.querySelectorAll('video,audio')]
  .filter(el => !el.paused || el.currentTime > 0 || el.getAttribute('src')).length"""


@pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])
def test_refresh_during_local_playback_leaves_nothing_playing_and_the_room_untouched(viewport, media):  # noqa: F811
    with chromium() as browser:
        journey = Journey(browser, viewport)
        try:
            journey.choose(media["film"])
            journey.playing()
            journey.scrub(20)
            journey.wait("s.time >= 20.2 && !s.paused", "the film never played from the scrub point")
            journey.finish()  # nothing reached the room while the film played
            journey.sent.clear()
            journey.page.reload()
            journey.guest.open("homePanel")
            state = journey.state()
            assert not state["open"] and state["src"] == "", f"the local player survived a refresh: {state}"
            assert journey.page.evaluate(ANY_MEDIA_PLAYING) == 0, "a media element resumed after refresh"
            journey.page.wait_for_timeout(1500)  # a late resume would show up here
            assert journey.page.evaluate(ANY_MEDIA_PLAYING) == 0
            stray = [entry for entry in journey.sent
                     if not entry.split("?", 1)[0].endswith(BOOT_POSTS)]
            assert stray == [], f"a refresh sent a room command: {stray}"
            assert (journey.room.app.now_playing, journey.room.app.state, len(journey.room.app.queue)) == journey.before
        finally:
            journey.close()
