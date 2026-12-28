"""#9449 draft continuity: unsent Live Add, link and Find text survive a joined session.

Every pane, phone/tablet/desktop, dark/light and idle/playing/paused, then the queue
add dialog cancelled and reopened. Nothing is submitted, nothing leaves the room, and
receiver, queue and position never move. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Room
from browser_navigation_matrix import PANES, READ_ONLY, TRACKS

pytest_plugins = ["browser_navigation_matrix"]
pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

DRAFTS = {"liveLinkInput": "https://youtu.be/dQw4w9WgXcQ",
          "linkInput": "magnet:?xt=urn:btih:" + "a" * 40,
          "findInput": "unsent search words"}
# (viewport, colour scheme, host playback state): one joined page is carried through all of them.
PHASES = (((390, 844), "dark", "STOPPED"), ((820, 1180), "light", "PLAYING"),
          ((1280, 900), "dark", "PAUSED"), ((390, 844), "light", "STOPPED"))


def _values(page):
    return {ident: page.locator("#" + ident).input_value() for ident in DRAFTS}


def _host(room: Room, state: str) -> None:
    room.app.now_playing = None if state == "STOPPED" else TRACKS[0]
    room.app.state, room.app.position = state, 0.0 if state == "STOPPED" else 123.0
    room.app._changed()


def _snapshot(room: Room):
    return room.app.receiver, list(room.app.queue), room.app.now_playing, room.app.state, room.app.position


def _assert_live_add_keyboard(page):
    """Live Add takes focus, Tab reaches Go, and both are really clickable (no overlay, enabled)."""
    from playwright.sync_api import expect

    field, go = page.locator("#liveLinkInput"), page.locator("#liveLinkGo")
    field.focus()
    expect(field).to_be_focused()
    field.press("Tab")
    expect(go).to_be_focused()
    for control in (field, go):
        control.click(trial=True, timeout=3000)


def test_unsent_drafts_and_live_add_focus_survive_navigation_resize_theme_and_playback(browser, joined_room):
    from playwright.sync_api import expect

    room, guest = joined_room(browser, PHASES[0][0], "STOPPED")
    page = guest.page
    guest.open("homePanel")
    page.locator("#liveLinkInput").fill(DRAFTS["liveLinkInput"])
    guest.open("findPanel")
    page.locator("#findInput").fill(DRAFTS["findInput"])
    guest.open("queuePanel")
    page.locator("#openUploadEntry").click()
    page.locator("#openLinkAcquisition").click()
    page.locator("#linkInput").fill(DRAFTS["linkInput"])

    canvases = {}
    for viewport, scheme, state in PHASES:
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        page.emulate_media(color_scheme=scheme)
        _host(room, state)
        expect(page.locator("#state")).to_contain_text(state.title())
        before = _snapshot(room)
        for pane in PANES:
            page.evaluate("id => { location.hash = id }", "#" + pane)
            expect(page.locator("#" + pane)).to_be_visible()
            assert _values(page) == DRAFTS, (viewport, scheme, state, pane)
            if pane != "homePanel":  # a hidden pane's field must not take focus
                assert page.evaluate("""() => { const el = document.getElementById('liveLinkInput');
                    el.focus(); return document.activeElement !== el; }"""), pane
        guest.open("homePanel")
        _assert_live_add_keyboard(page)
        canvases[scheme] = page.evaluate("getComputedStyle(document.body).backgroundColor")

        guest.open("queuePanel")
        opener, dialog = page.locator("#openUploadEntry"), page.locator("#queueAddDialog")
        for cancel in (lambda: page.keyboard.press("Escape"), lambda: page.locator("#queueAddCancel").click()):
            opener.press("Enter")
            expect(dialog).to_be_visible()
            cancel()
            expect(dialog).to_be_hidden()
            expect(opener).to_be_focused()
        assert _values(page) == DRAFTS, (viewport, scheme, state, "dialog")
        # Queue's Find Media entry must reveal the destination before focusing
        # its search field. Exercise both keyboard and pointer navigation.
        for activate in ("keyboard", "pointer"):
            guest.open("queuePanel")
            entry = page.locator("#openFindEntry")
            if activate == "keyboard":
                entry.press("Enter")
            else:
                entry.click()
            expect(page.locator("#findPanel")).to_be_visible()
            expect(page.locator("#findInput")).to_be_focused()
            assert _values(page) == DRAFTS, (viewport, scheme, state, activate)
        assert _snapshot(room) == before, (viewport, scheme, state)

    assert canvases["dark"] != canvases["light"], "the theme change must actually repaint"
    assert set(room.app.actions) <= READ_ONLY, room.app.actions
    guest.assert_clean()


@pytest.mark.parametrize("planted", [
    """() => { const veil = document.createElement('div');
        veil.style.cssText = 'position:fixed;inset:0;z-index:2147483647'; document.body.append(veil); }""",
    "() => { document.getElementById('liveLinkGo').disabled = true; }",
], ids=["overlay", "disabled"])
def test_the_live_add_oracle_rejects_a_planted_blocker(browser, joined_room, planted):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    _room, guest = joined_room(browser, (390, 844), "STOPPED")
    guest.open("homePanel")
    _assert_live_add_keyboard(guest.page)
    guest.page.evaluate(planted)
    with pytest.raises((PlaywrightTimeout, AssertionError), match="(?i)timeout|focus"):
        _assert_live_add_keyboard(guest.page)
    guest.assert_clean()
