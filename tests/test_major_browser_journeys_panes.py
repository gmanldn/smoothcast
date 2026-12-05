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


@pytest.mark.parametrize("width", [320, 1280, 1920, 2560])
def test_every_pane_uses_the_same_available_workspace(width):
    from playwright.sync_api import expect

    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Width check", (width, 900))
            page = guest.page
            panes = page.locator("#dashboard > nav a").evaluate_all(
                "links => links.map(a => a.getAttribute('href').slice(1))")
            assert len(panes) == 8 and len(set(panes)) == 8
            dashboard = page.locator("#dashboard")
            main = page.locator("main").first
            # Default Live before navigation must share the same width.
            expect(page.locator("#homePanel")).to_be_visible()
            reference = main.bounding_box()["width"]
            assert abs(reference - width) <= 24, (width, reference)
            for pane in panes:
                guest.open(pane)
                expect(dashboard).to_have_attribute("data-room-blade", pane)
                box = page.locator(f"#{pane}").bounding_box()
                dash = dashboard.bounding_box()
                assert box is not None and dash is not None
                assert abs(main.bounding_box()["width"] - reference) <= 1, (width, pane)
                assert abs(box["x"] - dash["x"]) <= 1, (width, pane, box, dash)
                assert abs(box["width"] - dash["width"]) <= 1, (width, pane, box, dash)
                assert page.evaluate(STATE)["shown"] == [pane]
                assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
    finally:
        room.close()
