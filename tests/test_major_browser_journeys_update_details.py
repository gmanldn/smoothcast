"""Header update details popup in a real headless browser (#5894, #5914).

The popup is on demand only: hover or keyboard focus opens it, Escape closes it, and a status
change never opens it by itself. Production room page over a fake update runner; nothing installs.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, chromium
from test_major_browser_journeys_update import READY, _room

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

PANEL = "#updateDetails"


def test_details_open_on_hover_and_focus_close_on_escape_and_never_open_by_themselves(monkeypatch):
    room, runner = _room(monkeypatch, dict(READY))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            btn = page.locator("#updateBtn")
            btn.filter(has_text="Update and restart page").wait_for(timeout=15000)
            panel = page.locator(PANEL)
            page.wait_for_timeout(500)
            assert panel.is_hidden(), "a ready update must not pop the details open unasked"
            btn.hover()
            panel.wait_for(state="visible", timeout=5000)
            text = panel.inner_text()
            assert "9.9.9" in text and "Installed" in text and "Status read at" in text, text
            assert page.evaluate("() => document.getElementById('updateBtn').getAttribute('aria-describedby')"
                                 ) == "updateDetails"
            box, bar = panel.bounding_box(), btn.bounding_box()
            assert box["y"] >= bar["y"] + bar["height"] - 1 and box["x"] >= 0 and box["x"] + box["width"] <= 1280
            page.keyboard.press("Escape")
            panel.wait_for(state="hidden", timeout=5000)
            page.mouse.move(5, 600)
            btn.evaluate("b => b.blur()")
            panel.wait_for(state="hidden", timeout=5000)
            # A new snapshot repaints the popup under a resting pointer rather than closing it.
            btn.hover()
            panel.wait_for(state="visible", timeout=5000)
            runner.snap = {"state": "updating", "message": "Installing", "target_version": "9.9.9"}
            btn.filter(has_text="Updating").wait_for(timeout=15000)
            page.wait_for_function("() => document.getElementById('updateDetails').textContent.includes('Installing')",
                                   timeout=15000)
            assert panel.is_visible()
            page.mouse.move(5, 600)
            panel.wait_for(state="hidden", timeout=5000)
            # Routine state has no popup at all, even while hovered.
            runner.snap = {"state": "current", "can_update": False, "message": "SmoothCast is up to date"}
            btn.filter(has_text="Up to date").wait_for(timeout=15000)
            btn.hover()
            page.wait_for_timeout(400)
            assert panel.is_hidden(), "an up-to-date room has nothing to explain"
            assert not runner.calls
            ann.assert_clean()
    finally:
        room.close()


def test_details_fit_a_phone_and_stay_text_only(monkeypatch):
    room, runner = _room(monkeypatch, dict(READY))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (360, 740))
            btn = ann.page.locator("#updateBtn")
            btn.filter(has_text="Update and restart page").wait_for(timeout=15000)
            btn.focus()
            panel = ann.page.locator(PANEL)
            panel.wait_for(state="visible", timeout=5000)
            box = panel.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= 360 and box["y"] + box["height"] <= 740, box  # layout-limit: 360x740 phone viewport this test runs at
            assert panel.locator("button, a, input").count() == 0, "the button stays the single update action"
            ann.assert_clean()
    finally:
        room.close()
