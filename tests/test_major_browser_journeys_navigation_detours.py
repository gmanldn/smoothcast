"""Served-browser pause, navigation and shared-queue journeys for #5914."""
from itertools import product

import pytest
from browser_journeys import OPT_IN, SKIP_REASON, Guest, shown, wait_until
from browser_navigation_matrix import VIEWPORTS, TRACKS, check_pane


pytest_plugins = ["browser_navigation_matrix"]

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

@pytest.mark.parametrize("viewport,detour", [
    pytest.param(viewport, detour, id=f"{viewport}-{detour}")
    for viewport, detour in product(VIEWPORTS, ("findPanel", "mediaPanel", "meshPanel"))])
def test_pause_detour_peer_queue_edit_and_resume(browser, joined_room, viewport, detour):
    """Two people, four features, real commands, no receiver traffic."""
    room, actor = joined_room(browser, VIEWPORTS[viewport], "PLAYING")
    peer = Guest(browser, room, "Queue editor", VIEWPORTS["desktop"])
    try:
        actor.open("homePanel")
        toggle = actor.page.locator('#playback [data-action="play_pause"]')
        toggle.filter(has_text="Pause").wait_for()
        toggle.click()
        wait_until(lambda: room.app.state == "PAUSED", "pause accepted", pump=actor.page)
        actor.page.locator("#state").filter(has_text="Paused").wait_for()
        actor.open(detour)
        check_pane(actor.page, detour)

        peer.open("queuePanel")
        peer.page.get_by_role("button", name=f"Remove {shown(TRACKS[2])} from Up Next").click()
        wait_until(lambda: room.app.queue == TRACKS[:2], "peer queue edit", pump=peer.page)
        assert room.app.now_playing == TRACKS[0] and room.app.state == "PAUSED"
        assert room.app.position == 123.0

        actor.open("queuePanel")
        actor.page.wait_for_function(
            "title => !document.querySelector('#queue').textContent.includes(title)",
            arg=shown(TRACKS[2]))
        actor.open("homePanel")
        actor.page.locator("#state").filter(has_text="Paused").wait_for()
        toggle.filter(has_text="Resume").wait_for()
        toggle.click()
        wait_until(lambda: room.app.state == "PLAYING", "resume accepted", pump=actor.page)
        peer.open("homePanel")
        peer.page.locator("#state").filter(has_text="Playing").wait_for()
        assert room.app.now_playing == TRACKS[0] and room.app.position == 123.0
        assert room.app.queue == TRACKS[:2]
        assert room.app.actions.count("play_pause") == 2
        assert room.app.scans == 0
        actor.assert_clean()
        peer.assert_clean()
    finally:
        peer.context.close()
        actor.context.close()
