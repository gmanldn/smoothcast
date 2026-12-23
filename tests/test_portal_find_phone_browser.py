"""Find pane source cards stay readable on phones (#8393)."""

from __future__ import annotations

import pytest

from test_portal_live_external import ExternalRoom, sync_playwright


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            instance = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield instance
        instance.close()


def _open(browser, room, width):
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page()
    page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
    page.locator("#name").fill("Owner")
    page.locator("#loginForm button").click()
    page.locator("#dashboard").wait_for()
    page.locator('nav a[href="#findPanel"]').click()
    page.locator("#findInput").wait_for()
    return context, page


def test_source_cards_use_the_full_width_on_a_phone_and_sit_side_by_side_on_desktop(browser):
    room = ExternalRoom()
    try:
        widths = {}
        for viewport in (390, 1180):
            context, page = _open(browser, room, viewport)
            widths[viewport] = page.evaluate(
                "() => [...document.querySelectorAll('#findPanel .find-source')]"
                ".filter(n => n.offsetWidth).map(n => Math.round(n.getBoundingClientRect().width))"
            )
            context.close()
        assert widths[390] and min(widths[390]) > 300, widths[390]
        assert widths[1180] and max(widths[1180]) < 500, widths[1180]
    finally:
        room.close()
