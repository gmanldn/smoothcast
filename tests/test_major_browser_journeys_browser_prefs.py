"""Settings "This browser only" toggles in a real headless browser (#5914).

Ann turns Reduce motion, Keep screen on and Lock-screen controls away from their defaults and
reloads: each choice must survive in that browser, Reduce motion must calm the page before
paint, a second browser must stay untouched, and a refused wake lock must explain itself once.
Production room page; the preferences are client-side only so the host must see no request.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

BOXES = ("lockControls", "keepScreenOn", "reduceMotion")
CHECKED = "() => Object.fromEntries(%s.map(id => [id, document.getElementById(id).checked]))" % list(BOXES)
STORED = "() => ['sc_lockscreen', 'sc_keep_screen_on', 'sc_reduce_motion'].map(k => localStorage.getItem(k))"
REFUSE_WAKE_LOCK = ("Object.defineProperty(navigator, 'wakeLock', {configurable: true, "
                    "value: {request: () => Promise.reject(new Error('refused'))}});")


def _reduced(page) -> bool:
    return page.evaluate("document.documentElement.hasAttribute('data-sc-reduce-motion')")


def test_browser_only_choices_persist_per_browser_and_calm_the_page_before_paint():
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.context.add_init_script(REFUSE_WAKE_LOCK)
            page = ann.page
            ann.open("advancedPanel")
            assert page.evaluate(CHECKED) == {"lockControls": True, "keepScreenOn": False, "reduceMotion": False}
            assert not _reduced(page)

            page.locator("#reduceMotion").check()
            page.locator("#lockControls").uncheck()
            page.locator("#keepScreenOn").check()
            assert _reduced(page)
            page.locator("#remoteDimHint").wait_for(state="visible", timeout=8000)
            assert page.evaluate(STORED) == ["0", "1", "1"]

            page.reload(wait_until="domcontentloaded")
            # Applied by the boot script before the page paints, so a reduced-motion user is
            # never shown the animated splash first.
            assert _reduced(page)
            ann.open("advancedPanel")
            assert page.evaluate(CHECKED) == {"lockControls": False, "keepScreenOn": True, "reduceMotion": True}
            assert page.evaluate("getComputedStyle(document.querySelector('#scBoot .sc-boot-track i')).animationName") == "none"

            page.locator("#keepScreenOn").uncheck()
            page.locator("#remoteDimHint").wait_for(state="hidden", timeout=8000)
            page.locator("#reduceMotion").uncheck()
            page.locator("#lockControls").check()
            assert not _reduced(page)
            assert page.evaluate(STORED) == ["1", "0", "0"]

            ben = Guest(browser, room, "Ben", (390, 844))
            ben.open("advancedPanel")
            assert ben.page.evaluate(CHECKED) == {"lockControls": True, "keepScreenOn": False, "reduceMotion": False}
            ben.page.locator("#reduceMotion").check()
            page.reload(wait_until="domcontentloaded")
            assert not _reduced(page), "another browser's choice must not leak into this one"
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()
