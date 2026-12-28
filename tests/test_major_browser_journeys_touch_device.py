"""An Android phone with a touchscreen can reach every room pane by tapping (#5122).

Playwright's touch and mobile emulation (``has_touch``, ``is_mobile``, a 3x pixel
ratio and an Android user agent) over the production room page. This is simulated
touch input, not Android OS or hardware validation: it proves the page's navigation
works through ``tap`` (no hover or mouse-only affordance), each pane opens, no pane
scrolls sideways and the tapped targets are finger sized. Run through
``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

import ui_tokens
from browser_journeys import OPT_IN, SKIP_REASON, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

PANES = tuple(sorted(row["web"] for row in ui_tokens.ROOM_SECTIONS
                     if row["web"] and row.get("web_nav", True)))
ANDROID = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/124.0 Mobile Safari/537.36")
SIDEWAYS = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"


def test_every_pane_opens_by_touch_on_an_android_phone_without_sideways_scroll():
    room = Room([])
    errors: list[str] = []
    try:
        with chromium() as browser:
            context = browser.new_context(
                viewport={"width": 360, "height": 740}, has_touch=True, is_mobile=True,
                device_scale_factor=3, user_agent=ANDROID, service_workers="block")
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
            page.goto(room.origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Pixel")
            page.locator("#loginForm button").tap()
            page.locator("#playbackHeading").wait_for(state="attached")
            assert page.evaluate("() => matchMedia('(pointer: coarse)').matches"), "touch emulation is off"
            opened, small = [], []
            for pane in PANES:
                link = page.locator(f'nav a[href="#{pane}"]').first
                box = link.bounding_box()
                if box and (box["width"] < 44 or box["height"] < 44):
                    small.append((pane, round(box["width"]), round(box["height"])))
                link.tap()
                page.locator(f"#{pane}").wait_for(state="visible")
                assert page.evaluate(SIDEWAYS) <= 0, f"{pane} scrolls sideways on a phone"
                opened.append(pane)
            assert opened == list(PANES) and len(PANES) >= 8, opened
            assert small == [], f"navigation targets under 44 px: {small}"
            assert errors == [], errors
    finally:
        room.close()
