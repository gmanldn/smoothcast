"""Served-browser cross-pane triple coverage for ticket #5914."""
import pytest
from browser_journeys import OPT_IN, SKIP_REASON
from browser_navigation_matrix import (
    PANES, VIEWPORTS, triple_batches, run_walk,
)

pytest_plugins = ["browser_navigation_matrix"]

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

@pytest.mark.parametrize("path", [
    pytest.param(path, id=f"triple-batch-{i:02d}")
    for i, path in enumerate(triple_batches(PANES), 1)])
def test_every_distinct_three_pane_journey_preserves_active_playback(browser, joined_room, path):
    room, guest = joined_room(browser, VIEWPORTS["desktop"], "PLAYING")
    try:
        run_walk(room, guest, path)
        assert guest.page.locator("#dashboard").is_visible()
    finally:
        guest.context.close()
