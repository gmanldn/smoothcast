"""Real-browser pane exclusivity (#3983): the page loads, each tab shows exactly its pane and
the page never scrolls by itself. A frozen load (Guest() never reaching DOMContentLoaded) fails here."""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

STATE = """() => {
  const d = document.getElementById('dashboard');
  return {blade: d.getAttribute('data-room-blade'), y: Math.round(scrollY),
          shown: [...d.children].filter(e => e.tagName === 'SECTION' && getComputedStyle(e).display !== 'none').map(e => e.id)};
}"""


def test_each_tab_shows_only_its_pane_and_does_not_drift():
    room = Room([])
    try:
        with chromium() as browser:
            page = Guest(browser, room, "Ann", (1280, 900)).page
            panes = page.evaluate("() => [...document.querySelectorAll('#dashboard > nav a')].map(a => a.getAttribute('href').slice(1))")
            assert len(panes) == 8
            for pane in panes:
                page.locator(f'#dashboard > nav a[href="#{pane}"]').first.click()
                page.wait_for_function(f"() => document.getElementById('dashboard').getAttribute('data-room-blade') === '{pane}'")
                first = page.evaluate(STATE)
                assert first["shown"] == [pane], first
                page.wait_for_timeout(600)
                assert page.evaluate(STATE) == first, "the page moved on its own"
    finally:
        room.close()
