"""#9449: every control on offer in every pane can really be used.

One joined page is carried through phone, tablet and desktop, light and dark, idle, playing
and paused. In each pane every enabled control must be the thing a click at its place would
hit; the named core controls must also be there, enabled and accepted by Playwright. Nothing
is pressed, so the receiver, queue and position must not move.
Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Room
from browser_navigation_matrix import PANES, READ_ONLY, TRACKS, check_pane

pytest_plugins = ["browser_navigation_matrix"]
pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

CORE = {
    "homePanel": ("#liveLinkInput", "#liveLinkGo"),
    "queuePanel": ("#linkInput", "#openUploadEntry", "#openFindEntry"),
    "findPanel": ("#findInput", "#findSubmit"),
    "projectsPanel": ("#projectCreateName", "#projectCreateButton"),
    "advancedPanel": ("#settingsFilter",),
}
# These need something to be playing; when nothing is, they may be off.
PLAYING = {"homePanel": ("#seekBackTen", "#seekForwardTen")}
PHASES = (((390, 844), "dark", "STOPPED"), ((820, 1180), "light", "PLAYING"),
          ((1280, 900), "dark", "PAUSED"), ((390, 844), "light", "PLAYING"),
          ((1280, 900), "light", "STOPPED"), ((820, 1180), "dark", "PAUSED"))

# Every enabled control that is shown, and which of them something else covers.
CONTROLS = """root => {
  const shown = e => e.checkVisibility({checkVisibilityCSS: true}) && e.getClientRects().length;
  const name = e => e.id ? '#' + e.id : e.tagName + ':' + (e.getAttribute('aria-label') || e.textContent).trim().slice(0, 40);
  const out = {checked: [], blocked: []};
  for (const e of document.querySelectorAll(`${root} :is(button,a[href],input,select,textarea,summary)`)) {
    if (!shown(e) || e.matches(':disabled,[aria-disabled=true]') || e.closest('[inert]')) continue;
    const label = [...(e.labels || [])].find(shown);
    let at = e.getClientRects()[0];
    const target = (at.width < 8 || at.height < 8 || getComputedStyle(e).opacity === '0') && label ? label : e;
    target.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    at = target.getClientRects()[0];
    const x = at.left + at.width / 2, y = at.top + at.height / 2;
    const hit = document.elementFromPoint(x, y);
    out.checked.push(name(e));
    if (!hit || !(e.contains(hit) || hit.contains(e) && hit.matches('label,summary,a,button') || label?.contains(hit)))
      out.blocked.push(`${name(e)} at ${Math.round(x)},${Math.round(y)} is under ${hit ? name(hit) : 'nothing'}`);
  }
  return out;
}"""
# Chromium lets a script focus a media element that is not displayed; the Tab test covers those.
HIDDEN_FOCUS = """pane => [...document.querySelectorAll('#dashboard > section')]
  .filter(section => section.id !== pane)
  .flatMap(section => [...section.querySelectorAll('button,a[href],input,select,textarea,summary,[tabindex]:not(video,audio)')])
  .filter(e => { e.focus(); return document.activeElement === e; }).map(e => e.id || e.outerHTML.slice(0, 80))"""


def _host(room: Room, state: str) -> None:
    room.app.now_playing = None if state == "STOPPED" else TRACKS[0]
    room.app.state, room.app.position = state, 0.0 if state == "STOPPED" else 123.0
    room.app._changed()


def _snapshot(room: Room):
    return room.app.receiver, list(room.app.queue), room.app.now_playing, room.app.state, room.app.position


def _assert_usable(page, pane: str, state: str) -> int:
    """Every offered control in *pane* and the menu is reachable, and the core ones are offered."""
    seen = 0
    for root in ("#" + pane, "#dashboard > nav"):
        found = page.evaluate(CONTROLS, root)
        assert not found["blocked"], (pane, state, found["blocked"])
        seen += len(found["checked"])
    core = CORE.get(pane, ()) + (PLAYING.get(pane, ()) if state != "STOPPED" else ())
    for control in core:
        assert page.locator(control).is_enabled(), (pane, state, control)
        page.locator(control).click(trial=True, timeout=15_000)
    return seen


def test_every_offered_control_is_usable_in_every_pane_size_theme_and_playback_state(browser, joined_room):
    from playwright.sync_api import expect

    room, guest = joined_room(browser, PHASES[0][0], "STOPPED")
    page = guest.page
    for viewport, scheme, state in PHASES:
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        _host(room, state)
        expect(page.locator("#state")).to_contain_text(state.title())
        before = _snapshot(room)
        for pane in PANES:
            guest.open(pane)
            check_pane(page, pane)
            assert page.locator("dialog[open]").count() == 0, (viewport, state, pane, "a dialog was left open")
            assert _assert_usable(page, pane, state) > 0, (viewport, state, pane)
            assert page.evaluate(HIDDEN_FOCUS, pane) == [], (viewport, state, pane, "a hidden pane took focus")
        assert _snapshot(room) == before, (viewport, scheme, state)
    assert set(room.app.actions) <= READ_ONLY, room.app.actions
    guest.assert_clean()


@pytest.mark.parametrize("viewport", [(390, 844), (1280, 900)], ids=["phone", "desktop"])
def test_tab_never_lands_on_something_a_person_cannot_see(browser, joined_room, viewport):
    room, guest = joined_room(browser, viewport, "PLAYING")
    page, before = guest.page, _snapshot(room)
    for pane in PANES:
        guest.open(pane)
        check_pane(page, pane)
        reached = set()
        for _ in range(30):
            page.keyboard.press("Tab")
            spot = page.evaluate("""() => { const e = document.activeElement;
                return e === document.body ? null : {name: e.id || e.outerHTML.slice(0, 80),
                  shown: e.checkVisibility({checkVisibilityCSS: true}), pane: e.closest('#dashboard > section')?.id || ''}; }""")
            if spot:
                assert spot["shown"] and spot["pane"] in ("", pane), (pane, spot)
                reached.add(spot["name"])
        assert len(reached) > 1, (pane, reached)
    assert _snapshot(room) == before
    guest.assert_clean()


def test_an_add_problem_shown_during_navigation_leaves_nothing_covering_the_next_pane(browser, joined_room):
    from playwright.sync_api import expect

    room, guest = joined_room(browser, (390, 844), "PLAYING")
    page, before = guest.page, _snapshot(room)
    for leave in ("back", "address"):
        guest.open("findPanel")
        guest.open("queuePanel")
        page.evaluate("pasteNotice('That link could not be added.', true)")
        expect(page.locator("#pasteNotice")).to_be_visible()
        if leave == "back":
            page.go_back(wait_until="domcontentloaded")
        else:
            page.evaluate("location.hash = '#findPanel'")
        expect(page.locator("#findPanel")).to_be_visible()
        expect(page.locator("#pasteNotice")).to_be_hidden()
        _assert_usable(page, "findPanel", "PLAYING")
    assert _snapshot(room) == before
    guest.assert_clean()


@pytest.mark.parametrize("planted", [
    """() => { const veil = document.createElement('div');
        veil.style.cssText = 'position:fixed;inset:0;z-index:2147483647'; document.body.append(veil); }""",
    """() => { const cover = document.createElement('i'), box = document.getElementById('findSubmit');
        box.parentElement.style.position = 'relative';
        cover.style.cssText = `position:absolute;z-index:9;left:${box.offsetLeft}px;top:${box.offsetTop}px;` +
          `width:${box.offsetWidth}px;height:${box.offsetHeight}px`; box.parentElement.append(cover); }""",
    "() => { document.getElementById('findSubmit').disabled = true; }",
], ids=["page-overlay", "one-control-covered", "disabled"])
def test_the_check_rejects_a_planted_blocker(browser, joined_room, planted):
    _room, guest = joined_room(browser, (390, 844), "STOPPED")
    guest.open("findPanel")
    _assert_usable(guest.page, "findPanel", "STOPPED")
    guest.page.evaluate(planted)
    with pytest.raises(AssertionError, match="findSubmit"):
        _assert_usable(guest.page, "findPanel", "STOPPED")
    guest.assert_clean()
