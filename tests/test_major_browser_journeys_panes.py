"""Real-browser pane exclusivity (#3983): the page loads, each tab shows exactly its pane and
the page never scrolls by itself. A frozen load (Guest() never reaching DOMContentLoaded) fails here."""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

STATE = """() => {
  const d = document.getElementById('dashboard');
  return {blade: d.getAttribute('data-room-blade'), y: Math.round(scrollY),
          shown: [...d.children].filter(e => e.tagName === 'SECTION' && getComputedStyle(e).display !== 'none').map(e => e.id)};
}"""

PANE_IDS = (
    "homePanel", "queuePanel", "findPanel", "mediaPanel", "audioPanel", "videoPanel",
    "peoplePanel", "meshPanel", "projectsPanel", "advancedPanel",
)


def test_each_tab_shows_only_its_pane_and_does_not_drift():
    room = Room([])
    try:
        with chromium() as browser:
            page = Guest(browser, room, "Ann", (1280, 900)).page
            panes = page.evaluate("() => [...document.querySelectorAll('#dashboard > nav a')].map(a => a.getAttribute('href').slice(1))")
            assert panes == list(PANE_IDS)
            for pane in panes:
                page.locator(f'#dashboard > nav a[href="#{pane}"]').first.click()
                page.wait_for_function(f"() => document.getElementById('dashboard').getAttribute('data-room-blade') === '{pane}'")
                first = page.evaluate(STATE)
                assert first["shown"] == [pane], first
                page.wait_for_timeout(600)
                assert page.evaluate(STATE) == first, "the page moved on its own"
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1280, 1920, 2560])
def test_every_pane_uses_the_same_available_workspace(width):
    from playwright.sync_api import expect

    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Width check", (width, 900))
            page = guest.page
            panes = page.locator("#dashboard > nav a").evaluate_all(
                "links => links.map(a => a.getAttribute('href').slice(1))")
            assert panes == list(PANE_IDS)
            dashboard = page.locator("#dashboard")
            main = page.locator("main").first
            # Default Live before navigation must share the same width.
            expect(page.locator("#homePanel")).to_be_visible()
            reference = main.bounding_box()["width"]
            assert abs(reference - width) <= 24, (width, reference)
            for pane in panes:
                guest.open(pane)
                expect(dashboard).to_have_attribute("data-room-blade", pane)
                box = page.locator(f"#{pane}").bounding_box()
                dash = dashboard.bounding_box()
                assert box is not None and dash is not None
                assert abs(main.bounding_box()["width"] - reference) <= 1, (width, pane)
                assert abs(box["x"] - dash["x"]) <= 1, (width, pane, box, dash)
                assert abs(box["width"] - dash["width"]) <= 1, (width, pane, box, dash)
                assert page.evaluate(STATE)["shown"] == [pane]
                assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_brand_glow_and_live_description_preserve_accessible_layout(width):
    from playwright.sync_api import expect

    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Brand check", (width, 900))
            page = guest.page
            page.emulate_media(color_scheme="dark", reduced_motion="reduce")
            links = page.locator("#dashboard > nav a")
            expect(links).to_have_count(len(PANE_IDS))
            guest.open("homePanel")
            description = page.locator("#playback .np-description")
            expect(description).to_be_visible()
            # The branded identity surface lives on the Live poster (#8488); the description
            # beside it is a plain transparent block, so it carries no frame or duplicate scene.
            expect(description.locator(".np-brand")).to_be_hidden()
            assert description.evaluate("e => getComputedStyle(e).borderTopWidth") == "0px"
            assert description.evaluate("e => getComputedStyle(e).backgroundImage") == "none"
            poster = page.locator("#livePoster")
            expect(poster).to_be_visible()
            if width > 640:
                # Placement beside or below the poster follows the live state (#8488); it must stay on screen.
                d = description.bounding_box()
                assert d["x"] >= -1 and d["x"] + d["width"] <= width + 1 and d["height"] > 0
            shadows = links.evaluate_all("els => els.map(e => getComputedStyle(e).boxShadow)")
            assert all(shadow != "none" for shadow in shadows)
            assert shadows[0] != shadows[1], "selected pane must have a distinct highlight"
            for target in links.evaluate_all("els => els.map(e => e.hash.slice(1))"):
                guest.open(target)
                expect(page.locator(f'#dashboard > nav a[href="#{target}"]')).to_have_attribute("aria-current", "page")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.emulate_media(forced_colors="active")
            assert all(shadow == "none" for shadow in links.evaluate_all(
                "els => els.map(e => getComputedStyle(e).boxShadow)"))
            guest.open("homePanel")
            expect(description.locator(".np-brand")).to_be_hidden()
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_signature_sweep_entry_actions_across_room_panes(width, scheme):
    """Computed style, not a screenshot assumption; no live media or receiver."""
    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Button theme", (width, 900))
            page = guest.page
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            checked = 0
            for pane in PANE_IDS:
                guest.open(pane)
                controls = page.locator(f"#{pane} [data-entry-action]:visible")
                for control in controls.all():
                    state = control.evaluate("""e => {
                      const s = getComputedStyle(e);
                      return {disabled:e.matches(':disabled,[aria-disabled=true]'),
                              transport:!!e.closest('.np-transport'), action:e.dataset.action,
                              persistent:e.dataset.entryPaint,
                              bg:s.backgroundImage, ink:s.color, fill:s.backgroundColor,
                              radius:s.borderTopLeftRadius, shadow:s.boxShadow,
                              size:parseFloat(s.fontSize), weight:s.fontWeight,
                              family:s.fontFamily, inherited:getComputedStyle(e.parentElement).fontFamily,
                              rootSize:parseFloat(getComputedStyle(document.documentElement).fontSize),
                              quiet:!!e.closest('#quickCastCard .actions, #queueAddToolbar .queue-add-links'),
                              compact:matchMedia('(max-width:480px)').matches ||
                                      !!e.closest('#quickCastCard .actions')};
                    }""")
                    assert state["radius"] == "12px", (pane, state)
                    assert state["weight"] == "800", (pane, state)
                    assert state["family"] == state["inherited"], (pane, state)
                    assert state["size"] == pytest.approx(
                        state["rootSize"] * (1 if state["compact"] else 1.0625), abs=0.02), (pane, state)
                    persistent = pane == "homePanel" and state["transport"] and state["action"] in (
                        "previous", "play_pause", "next", "stop")
                    assert (state.get("persistent") == "persistent") == persistent, (pane, state)
                    # Queue's Add stays bright while its paste box is empty (#10652).
                    persistent = persistent or control.get_attribute("id") == "linkSubmit"
                    if state["quiet"] and not state["disabled"]:
                        # Owner, 1 January 2027 (#10652): quiet beside the paste box's bright Add.
                        assert state["bg"] == "none" and state["shadow"] == "none", (pane, state)
                        assert state["fill"] not in ("rgba(0, 0, 0, 0)", "rgb(40, 93, 140)"), (pane, state)
                    elif state["disabled"] and not persistent:
                        assert state["bg"] == "none", (pane, state)
                        # Greyed-out buttons keep a soft blue glow (#9978), smaller than an enabled one.
                        assert "0px 0px 9px" in state["shadow"], (pane, state)
                        assert state["fill"] == "rgb(40, 93, 140)", (pane, state)
                    else:
                        assert "linear-gradient(135deg" in state["bg"], (pane, state)
                        assert "rgb(36, 227, 237)" in state["bg"], (pane, state)
                        assert "rgb(80, 173, 255)" in state["bg"], (pane, state)
                        assert state["ink"] == "rgb(7, 27, 45)", (pane, state)
                    checked += 1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert checked >= 5
            guest.open("findPanel")
            primary = page.locator("#findSubmit")
            secondary = page.locator("#youtubeSearch")
            assert "rgb(16, 45, 73)" in secondary.evaluate("e => getComputedStyle(e).backgroundImage")
            assert secondary.evaluate("e => getComputedStyle(e).color") == "rgb(255, 255, 255)"
            page.keyboard.press("Tab")
            primary.focus()
            assert primary.evaluate("e => e.matches(':focus-visible') && getComputedStyle(e).outlineWidth === '3px'")
            primary.hover()
            page.mouse.down()
            try:
                assert primary.evaluate("e => getComputedStyle(e).transform") == "none"
            finally:
                # Move off before releasing so the test does not submit a real search.
                page.mouse.move(0, 0)
                page.mouse.up()
            page.emulate_media(contrast="more", reduced_motion="reduce")
            primary.hover()
            assert primary.evaluate("e => getComputedStyle(e).boxShadow") == "none"
            assert primary.evaluate("e => getComputedStyle(e).backgroundImage") == "none"
            page.emulate_media(forced_colors="active", reduced_motion="reduce")
            assert primary.evaluate("e => getComputedStyle(e).backgroundImage") == "none"
            assert primary.evaluate("e => getComputedStyle(e).boxShadow") == "none"
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_navigation_blue_frames_preserve_selected_and_collapsed_state(width, scheme):
    from playwright.sync_api import expect

    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Navigation theme", (width, 900))
            page = guest.page
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            links = page.locator("#dashboard > nav a")
            toggle = page.locator("#dashboard > nav .sc-rail-toggle")
            expect(links).to_have_count(len(PANE_IDS))
            for target in PANE_IDS:
                guest.open(target)
                selected = page.locator('#dashboard > nav a[aria-current="page"]')
                expect(selected).to_have_count(1)
                expect(selected).to_have_attribute("href", "#" + target)
                assert links.evaluate_all("els => els.every(e => getComputedStyle(e).borderTopLeftRadius === '12px')")
                assert page.evaluate("""() => {
                    const selected=document.querySelector('#dashboard > nav a[aria-current="page"]');
                    const other=document.querySelector('#dashboard > nav a:not([aria-current="page"])');
                    return getComputedStyle(selected).boxShadow !== getComputedStyle(other).boxShadow;
                }""")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if width >= 1100:
                expect(toggle).to_be_visible()
                assert "rgb(16, 45, 73)" in toggle.evaluate("e => getComputedStyle(e).backgroundImage")
                assert toggle.evaluate("e => getComputedStyle(e).color") == "rgb(255, 255, 255)"
                assert toggle.evaluate("e => getComputedStyle(e).borderTopLeftRadius") == "12px"
                assert toggle.bounding_box()["height"] >= 44
                toggle.click()
                expect(page.locator("#dashboard")).to_have_attribute("data-room-rail-collapsed", "true")
                assert page.locator("#dashboard > nav").bounding_box()["width"] == 56
                expect(links).to_have_count(len(PANE_IDS))
                toggle.click()
                assert page.locator("#dashboard > nav").bounding_box()["width"] == 136
            else:
                expect(toggle).to_be_hidden()
            page.emulate_media(contrast="more")
            assert links.evaluate_all("els => els.every(e => getComputedStyle(e).boxShadow === 'none')")
            page.emulate_media(forced_colors="active")
            assert links.evaluate_all("els => els.every(e => getComputedStyle(e).boxShadow === 'none')")
            if width >= 1100:
                assert toggle.evaluate("e => getComputedStyle(e).backgroundImage") == "none"
            guest.assert_clean()
    finally:
        room.close()
