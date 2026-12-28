"""Find pane header stays compact and usable on phones and desktop (#8393, #10131)."""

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


HEADER = """() => {
  const box = n => { const r = n.getBoundingClientRect(); return {w: Math.round(r.width), h: Math.round(r.height), top: Math.round(r.top), right: Math.round(r.right)}; };
  const shown = [...document.querySelectorAll('#findPanel .find-field button, #findPanel .find-pills button')].filter(n => n.offsetWidth);
  return {
    field: box(document.querySelector('#findPanel .find-field')),
    input: box(document.querySelector('#findInput')),
    submit: box(document.querySelector('#findSubmit')),
    pills: [...document.querySelectorAll('#findSourcePills button')].map(box),
    clipped: (() => { const i = document.getElementById('findInput'), s = getComputedStyle(i), c = document.createElement('canvas').getContext('2d'); c.font = s.font; return c.measureText(i.placeholder).width - (i.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight)); })(),
    small: shown.filter(n => n.offsetWidth < 44 || n.offsetHeight < 44).map(n => n.id || n.textContent),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    panel: Math.round(document.querySelector('#findPanel').getBoundingClientRect().right),
  };
}"""


def test_source_cards_use_the_full_width_on_a_phone_and_sit_side_by_side_on_desktop(browser):
    """The source cards became compact pills (#10131, owner 27 Dec 2026).

    The readability intent of #8393 is kept: both sources stay visible, side by
    side, touch sized and inside the pane at phone and desktop widths.
    """
    room = ExternalRoom()
    try:
        for viewport in (390, 1180):
            context, page = _open(browser, room, viewport)
            got = page.evaluate(HEADER)
            cards = page.locator("#findPanel .find-source").count()
            context.close()
            assert cards == 0, cards
            assert len(got["pills"]) == 2, got["pills"]
            assert got["pills"][0]["top"] == got["pills"][1]["top"], (viewport, got["pills"])
            assert all(44 <= pill["w"] < 500 and pill["h"] >= 44 for pill in got["pills"]), (viewport, got["pills"])
            assert max(pill["right"] for pill in got["pills"]) <= got["panel"], (viewport, got)
    finally:
        room.close()


def test_header_is_one_row_with_touch_sized_controls_and_no_overflow(browser):
    room = ExternalRoom()
    try:
        for viewport in (320, 360, 390, 1180):
            context, page = _open(browser, room, viewport)
            got = page.evaluate(HEADER)
            context.close()
            assert got["small"] == [], (viewport, got["small"])
            assert got["overflow"] <= 0, (viewport, got)
            # At 320px SmartFind drops to its own full-width row under the input.
            assert got["field"]["h"] <= (120 if viewport == 320 else 64), (viewport, got["field"])
            assert (got["submit"]["top"] >= got["input"]["top"] + got["input"]["h"]) == (viewport == 320), (viewport, got)
            assert got["clipped"] <= 0, (viewport, got["clipped"])
            assert got["submit"]["right"] <= got["panel"], (viewport, got)
            assert len(got["pills"]) == 2 and got["pills"][0]["top"] == got["pills"][1]["top"], (viewport, got["pills"])
    finally:
        room.close()


def test_clear_appears_only_when_needed_and_escape_clears_query_and_filters(browser):
    room = ExternalRoom()
    try:
        context, page = _open(browser, room, 1180)
        clear = page.locator("#findClear")
        assert clear.is_hidden()
        page.locator("#findInput").fill("zzqx")
        clear.wait_for(state="visible")
        clear.click()
        assert page.locator("#findInput").input_value() == "" and clear.is_hidden()
        chip = page.locator('#findChips button[data-kind="film"]')
        chip.click()
        clear.wait_for(state="visible")
        page.locator("#findInput").fill("zzqx")
        page.locator("#findInput").press("Escape")
        page.locator("#findInput").press("Escape")
        assert page.locator("#findInput").input_value() == ""
        assert chip.get_attribute("aria-pressed") == "false" and clear.is_hidden()
        context.close()
    finally:
        room.close()


def test_info_popover_toggles_and_keeps_the_query(browser):
    room = ExternalRoom()
    try:
        context, page = _open(browser, room, 390)
        info, hint = page.locator("#findInfo"), page.locator("#smartFindHint")
        assert hint.is_hidden() and info.get_attribute("aria-expanded") == "false"
        page.locator("#findInput").fill("zzqx")
        info.click()
        hint.wait_for(state="visible")
        assert info.get_attribute("aria-expanded") == "true"
        inside = page.evaluate("() => { const r = document.querySelector('#smartFindHint').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; }")
        assert inside
        page.keyboard.press("Escape")
        assert hint.is_hidden() and info.get_attribute("aria-expanded") == "false"
        assert page.locator("#findInput").input_value() == "zzqx"
        info.click()
        page.locator("#findHeading").click()
        assert hint.is_hidden()
        context.close()
    finally:
        room.close()
