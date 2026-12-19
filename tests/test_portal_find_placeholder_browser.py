"""Find search placeholder fits a phone-width input (#8399)."""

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


def test_search_placeholder_is_not_clipped_on_a_phone(browser):
    room = ExternalRoom()
    try:
        context, page = _open(browser, room, 390)
        clipped = page.evaluate(
            "() => { const i = document.getElementById('findInput');"
            " const c = document.createElement('canvas').getContext('2d');"
            " const s = getComputedStyle(i); c.font = s.font;"
            " const room = i.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);"
            " return c.measureText(i.placeholder).width - room; }"
        )
        context.close()
        assert clipped <= 0, clipped
    finally:
        room.close()
