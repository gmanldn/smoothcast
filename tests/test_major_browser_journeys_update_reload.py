"""A page refresh keeps a ready update on offer and never installs it (#5107).

A refresh is not consent. With an update ready, reloading the room must show the same
"Update and restart page" offer again and the update runner must never be asked to
``apply``. Production room page over the fake runner from the update journey; nothing
is installed. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, chromium
from test_major_browser_journeys_update import READY, _room

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def test_reload_keeps_the_ready_update_on_offer_and_never_applies_it(monkeypatch):
    room, runner = _room(monkeypatch, dict(READY))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            button = ann.page.locator("#updateBtn")
            button.filter(has_text="Update and restart page").wait_for(timeout=15000)
            ann.page.reload(wait_until="domcontentloaded")
            ann.page.locator("#playbackHeading").wait_for(state="attached", timeout=15000)
            button.filter(has_text="Update and restart page").wait_for(timeout=15000)
            assert button.is_enabled() and button.get_attribute("data-update-ready") == "ready"
            ann.page.wait_for_timeout(1500)  # an automatic install would arrive here
            assert "apply" not in runner.calls, runner.calls
            assert button.is_enabled() and "Update and restart page" in button.text_content()
    finally:
        room.close()
