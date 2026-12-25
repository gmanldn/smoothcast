"""The floating Previous / Stop / Next bar (#9360) in a real headless browser.

Shown only while the room plays, each button reaches the (fake) receiver over the
existing control route, and the bar never sits on the masthead, the section
navigation or the Live preview. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

import room_policy
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

FILES = [f"/media/film-{n}.mp4" for n in (1, 2, 3)]
VIEWPORTS = pytest.mark.parametrize("viewport", [(320, 720), (390, 800), (800, 800), (1280, 900)],
                                    ids=["phone-320", "phone-390", "tablet", "desktop"])

OVERLAPS = r"""() => {
  const box = el => el.getBoundingClientRect();
  const shown = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const pill = box(document.querySelector('#floatBar>div'));
  const hits = ['#appBar', '#updateBtn', '#dashboard>nav', '#livePoster', '#nowArt', '#playback',
                '#dashboard>section:not([hidden]) h2', '#dashboard>section:not([hidden]) :is(button,input,select)']
    .flatMap(selector => [...document.querySelectorAll(selector)].filter(shown).map(el => [selector, box(el)]))
    .filter(([, r]) => r.width && r.left < pill.right - 1 && r.right > pill.left + 1
                       && r.top < pill.bottom - 1 && r.bottom > pill.top + 1)
    .map(([selector]) => selector);
  return {hits, top: pill.top, bottom: pill.bottom, left: pill.left, right: pill.right,
          width: document.documentElement.clientWidth,
          sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          small: [...document.querySelectorAll('#floatBar button')].map(box)
            .filter(r => r.width < 44 || r.height < 44).length};
}"""


def _join(browser, room, viewport):
    guest = Guest(browser, room, "Ann", viewport)
    guest.open("homePanel")
    return guest


def test_bar_follows_playback_and_each_button_reaches_the_receiver():
    room = Room(FILES)
    try:
        with chromium() as browser:
            ann = _join(browser, room, (390, 800))
            page, app = ann.page, room.app
            bar = page.locator("#floatBar")
            assert bar.is_hidden(), "nothing is playing"

            app._cast_path(FILES[0], 0.0)
            bar.wait_for(state="visible")
            page.locator('#floatBar [data-float="next"]:enabled').click()
            wait_until(lambda: app.now_playing == FILES[1], "Next to reach the receiver", pump=page)
            page.locator('#floatBar [data-float="previous"]:enabled').click()
            wait_until(lambda: app.now_playing == FILES[0], "Prev to reach the receiver", pump=page)

            app.state = "PAUSED"
            app._changed()
            page.wait_for_function("() => document.getElementById('state').textContent.trim() === 'Paused'")
            assert bar.is_visible(), "a paused session can still be stopped or skipped"

            # Keyboard: the bar's buttons are ordinary focusable buttons.
            page.locator('#floatBar [data-float="stop"]:enabled').focus()
            page.keyboard.press("Enter")
            wait_until(lambda: app.now_playing is None, "Stop to reach the receiver", pump=page)
            bar.wait_for(state="hidden")
            assert [a for a in app.actions if a in ("next", "previous", "stop")] == ["next", "previous", "stop"]
            ann.assert_clean()
    finally:
        room.close()


@VIEWPORTS
def test_bar_never_covers_headers_navigation_or_the_live_preview(viewport):
    room = Room(FILES)
    try:
        room.app._cast_path(FILES[0], 0.0)
        with chromium() as browser:
            ann = _join(browser, room, viewport)
            page = ann.page
            page.locator("#floatBar").wait_for(state="visible")
            panels = page.eval_on_selector_all(
                "#dashboard>nav a[href^='#']", "links => links.map(a => a.getAttribute('href').slice(1))")
            assert len(panels) > 5, panels
            for panel in panels:
                if not page.locator(f"#dashboard>nav a[href='#{panel}']").is_visible():
                    continue
                ann.open(panel)
                page.evaluate("() => window.scrollTo(0, 0)")
                at_top = page.evaluate(OVERLAPS)
                assert at_top["hits"] == [], f"{panel}: bar covers {at_top['hits']}"
                assert at_top["sideways"] == 0, f"{panel}: page scrolls sideways"
                assert at_top["small"] == 0, "buttons under 44 px"
                assert at_top["left"] >= 0 and at_top["right"] <= at_top["width"]

                page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
                scrolled = page.evaluate(OVERLAPS)
                assert 0 <= scrolled["top"] < viewport[1] / 3, f"{panel}: bar left the top ({scrolled['top']})"
                covered = [hit for hit in scrolled["hits"] if hit in ("#appBar", "#updateBtn", "#dashboard>nav")]
                assert covered == [], f"{panel}: scrolled bar covers {covered}"

            # The update button appears in the masthead and the bar moves with it.
            ann.open("homePanel")
            page.evaluate("() => { window.scrollTo(0, 0); document.getElementById('updateBtn').hidden = false }")
            updating = page.evaluate(OVERLAPS)
            assert updating["hits"] == [], f"with the update button: {updating['hits']}"
            ann.assert_clean()
    finally:
        room.close()


def test_view_only_guest_gets_no_bar(tmp_path):
    room = Room(FILES)
    try:
        room_policy.save(tmp_path / room_policy.FILE_NAME, "view_only")
        room.server.capability_policy_path = tmp_path / room_policy.FILE_NAME
        room.server.is_host_client = lambda client: False
        room.app._cast_path(FILES[0], 0.0)
        with chromium() as browser:
            ann = _join(browser, room, (390, 800))
            ann.page.wait_for_function("() => document.getElementById('state').textContent.trim() === 'Playing'")
            assert ann.page.locator("#floatBar").is_hidden()
    finally:
        room.close()
