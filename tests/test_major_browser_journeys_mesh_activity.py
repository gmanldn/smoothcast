"""Mesh pane recent-activity filter in a real headless browser (#6513).

Ann watches the Mesh pane while Ben joins and removes a song from Up Next. The Show filter must
narrow the log to exactly the matching events, explain an empty filter, and never log a console
error. Production room page and Up Next mixin; no receiver or real media.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = [f"/private/activity/song{i}.mp3" for i in range(2)]
LINES = "() => [...document.querySelectorAll('#activity .ev span')].map(s => s.textContent)"


def _lines(page) -> list[str]:
    return page.evaluate(LINES)


def test_activity_filter_narrows_the_log_and_explains_an_empty_filter():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (1280, 900))
            ann.open("meshPanel")
            page = ann.page
            page.locator("#activity .ev").filter(has_text="Ben joined").wait_for(timeout=10000)

            ben.open("queuePanel")
            ben.page.get_by_role("button", name=f"Remove {shown(SONGS[1])} from Up Next").click()
            page.locator("#activity .ev").filter(has_text="Ben removed").wait_for(timeout=10000)

            everything = _lines(page)
            assert any("Ben joined" in line for line in everything), everything
            assert any("Ben removed" in line for line in everything), everything

            page.select_option("#activityFilter", "queue")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#activity .ev span')].every(s => s.textContent.includes('removed'))")
            queue = _lines(page)
            assert queue and all("Ben removed" in line for line in queue), queue

            page.select_option("#activityFilter", "people")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#activity .ev span')].every(s => !s.textContent.includes('removed'))")
            people = _lines(page)
            assert people and any("Ben joined" in line for line in people), people

            page.select_option("#activityFilter", "problems")
            page.locator("#activityEmpty").wait_for(state="visible")
            assert page.locator("#activity .ev").count() == 0
            assert page.locator("#activityEmpty").inner_text().strip() == "Nothing here yet for this filter."

            page.select_option("#activityFilter", "all")
            page.locator("#activityEmpty").wait_for(state="hidden")
            assert set(everything) <= set(_lines(page))
            assert room.app.queue == SONGS[:1]
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()
