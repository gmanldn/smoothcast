"""Served-browser cross-pane pair coverage for ticket #5914."""
from itertools import product

import pytest
from browser_journeys import OPT_IN, SKIP_REASON
from browser_navigation_matrix import (
    PANES, STATES, VIEWPORTS, covering_walk, run_walk, check_pane, check_host, snapshot,
)

pytest_plugins = ["browser_navigation_matrix"]

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

@pytest.mark.parametrize("viewport,state", [
    pytest.param(viewport, state, id=f"{viewport}-{state.lower()}")
    for viewport, state in product(VIEWPORTS, STATES)])
def test_every_directed_pane_pair_in_each_playback_state(browser, joined_room, viewport, state):
    room, guest = joined_room(browser, VIEWPORTS[viewport], state)
    try:
        run_walk(room, guest, covering_walk(PANES, 2), history=True)
        assert guest.page.locator("#dashboard").is_visible()
    finally:
        guest.context.close()


# Trial clicks exercise Playwright's actual visibility, stability, hit target
# and enabled-state checks without submitting forms or issuing media commands.
CORE_ACTIONS = {
    "homePanel": ("#uploadCastNow", "#homeAddToggle", "#homeChooseScreen", "#liveLinkInput"),
    "queuePanel": ("#openUploadEntry", "#openFindEntry"),
    "findPanel": ("#findInput", "#findSubmit"),
    "mediaPanel": ("#mediaTabVideo", "#mediaTabMusic", "#mediaSearch"),
    "peoplePanel": ('a[href="#advancedPanel"]', "details.help > summary"),
    "meshPanel": ("#activityFilter", "#streamHealth > summary"),
    "projectsPanel": ("details.help > summary",),
    "advancedPanel": ("#settingsFilter",),
    # Audio/Video controls depend on receiver, host and local media availability.
    "audioPanel": (),
    "videoPanel": (),
}


def _trial(locator):
    locator.click(trial=True, timeout=4000)


@pytest.mark.parametrize("viewport,state,theme", [
    ((390, 844), "STOPPED", "dark"),
    ((820, 900), "PLAYING", "light"),
    ((1440, 900), "PAUSED", "dark"),
])
def test_core_controls_are_reachable_without_mutating_the_room(browser, joined_room, viewport, state, theme):
    from playwright.sync_api import expect

    room, guest = joined_room(browser, viewport, state)
    page = guest.page
    try:
        page.emulate_media(color_scheme=theme, reduced_motion="reduce")
        assert set(CORE_ACTIONS) == set(PANES)
        before, cursor = snapshot(room), len(room.app.actions)
        for pane in PANES:
            guest.open(pane)
            check_pane(page, pane)
            panel = page.locator("#" + pane)
            for selector in CORE_ACTIONS[pane]:
                # Scope to the pane: duplicate navigation links elsewhere
                # must not accidentally satisfy the actual-control probe.
                _trial(panel.locator(selector).first)
            if pane in ("audioPanel", "videoPanel"):
                candidates = panel.locator("button:visible:enabled, select:visible:enabled, summary:visible")
                for control in candidates.all()[:3]:
                    _trial(control)
            assert not page.evaluate("""pane => {
                const active = document.activeElement;
                const owner = active?.closest('#dashboard > section');
                return !!owner && owner.id !== pane;
            }""", pane), f"focus escaped into an inactive pane: {pane}"
            assert not page.locator("dialog[open]").count(), pane
            check_host(room, guest, before, cursor)

        guest.open("queuePanel")
        opener = page.locator("#openUploadEntry")
        _trial(opener)
        opener.click()
        dialog = page.locator("#queueAddDialog")
        expect(dialog).to_be_visible()
        page.locator("#queueAddCancel").click()
        expect(dialog).to_be_hidden()
        expect(opener).to_be_focused()
        opener.click()
        expect(dialog).to_be_visible()
        page.locator("#queueAddCancel").click()
        expect(dialog).to_be_hidden()
        check_host(room, guest, before, cursor)

        # Resize the same joined session rather than creating a fresh one.
        page.set_viewport_size({"width": 320 if viewport[0] > 400 else 1280, "height": 900})
        check_pane(page, "queuePanel")
        _trial(opener)
        check_host(room, guest, before, cursor)
    finally:
        guest.context.close()


def test_actionability_oracle_rejects_an_overlay_and_disabled_control(browser, joined_room):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    room, guest = joined_room(browser, (1280, 900), "STOPPED")
    page = guest.page
    try:
        guest.open("queuePanel")
        opener = page.locator("#openUploadEntry")
        _trial(opener)
        page.evaluate("""() => {
            const overlay = document.createElement('div');
            overlay.id = 'actionability-negative-control';
            overlay.style.cssText = 'position:fixed;inset:0;z-index:2147483647;pointer-events:auto';
            document.body.append(overlay);
        }""")
        try:
            with pytest.raises(PlaywrightTimeout):
                opener.click(trial=True, timeout=700)
        finally:
            page.locator("#actionability-negative-control").evaluate("el => el.remove()")
        opener.evaluate("el => el.disabled = true")
        try:
            with pytest.raises(PlaywrightTimeout):
                opener.click(trial=True, timeout=700)
        finally:
            opener.evaluate("el => el.disabled = false")
        _trial(opener)
        guest.assert_clean()
    finally:
        guest.context.close()
