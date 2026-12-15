"""Served-browser cross-pane pair coverage for ticket #5914."""
from itertools import product

import pytest
from browser_journeys import OPT_IN, SKIP_REASON
from browser_navigation_matrix import (
    PANES, STATES, VIEWPORTS, covering_walk, run_walk,
)

pytest_plugins = ["browser_navigation_matrix"]

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

@pytest.mark.parametrize("viewport,state", [
    pytest.param(viewport, state, id=f"{viewport}-{state.lower()}")
    for viewport, state in product(VIEWPORTS, STATES)])
def test_every_directed_pane_pair_in_each_playback_state(browser, joined_room, viewport, state):
    room, guest = joined_room(browser, VIEWPORTS[viewport], state)
    try:
        run_walk(room, guest, covering_walk(PANES, 2), history=True)
        assert guest.page.locator("#dashboard").is_visible()
    finally:
        guest.context.close()
