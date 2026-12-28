"""Left rail and slim header measured in a real browser (#6850).

Loopback room with synthetic state, no receiver. Wide widths show a ~136 px
rail under the 92 px header; narrow widths keep the strip with no sideways scroll.
"""
from __future__ import annotations

import pytest

from test_portal_live_external import ExternalRoom, sync_playwright

MEASURE = """() => {
  const nav = document.querySelector('#dashboard>nav'), bar = document.getElementById('appBar');
  const n = nav.getBoundingClientRect(), b = bar.getBoundingClientRect();
  const pane = document.getElementById('homePanel').getBoundingClientRect();
  const links = [...nav.querySelectorAll('a')].map(a => a.getBoundingClientRect());
  return {nav: n.toJSON(), bar: b.toJSON(), pane: pane.toJSON(), position: getComputedStyle(nav).position,
          links: links.length, hidden: links.filter(r => !r.width || !r.height).length,
          sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth};
}"""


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


@pytest.fixture()
def room_page(browser):
    room = ExternalRoom()
    opened = []

    def open_page(width, height):
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
        page.locator("#name").fill("Owner")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        opened.append(context)
        return page

    yield open_page
    for context in opened:
        context.close()
    room.close()


@pytest.mark.parametrize("width,height", [(1672, 941), (1280, 720)])
def test_wide_rail_is_136px_column_beside_the_pane(room_page, width, height):
    page = room_page(width, height)
    seen = page.evaluate(MEASURE)
    nav, bar, pane = seen["nav"], seen["bar"], seen["pane"]
    assert seen["position"] == "fixed" and abs(nav["width"] - 136) <= 1, seen
    assert abs(bar["height"] - 92) <= 2, seen
    assert nav["left"] <= 0.5 and nav["top"] >= bar["bottom"] - 1, seen
    assert pane["left"] >= nav["right"] - 1, seen
    assert seen["links"] >= 8 and seen["hidden"] == 0 and seen["sideways"] <= 0, seen
    assert page.locator("#projectHeaderControl").is_visible()
    # The fixture has no projects; a blank selector must not consume masthead space.
    assert page.locator("#projectHeaderSelect").is_hidden()
    assert page.locator("#projectHeaderEdit").is_visible()
    assert page.locator("#projectHeaderStatus").bounding_box()["width"] <= 1
    assert page.locator("#appBar .brand h1").evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 35
    assert page.locator("#projectHeaderEdit .project-header-edit-full").is_visible()

    toggle = page.locator("#roomRailToggle")
    assert toggle.get_attribute("aria-expanded") == "true"
    toggle.click()
    collapsed = page.evaluate(MEASURE)
    assert collapsed["position"] == "fixed" and abs(collapsed["nav"]["width"] - 56) <= 1, collapsed
    assert collapsed["pane"]["left"] >= collapsed["nav"]["right"] - 1, collapsed
    assert collapsed["links"] == seen["links"] and collapsed["hidden"] == 0, collapsed
    assert collapsed["sideways"] <= 0, collapsed
    assert toggle.get_attribute("aria-expanded") == "false"
    assert toggle.get_attribute("aria-label") == "Expand navigation rail"

    toggle.click()
    restored = page.evaluate(MEASURE)
    assert abs(restored["nav"]["width"] - 136) <= 1, restored
    assert toggle.get_attribute("aria-expanded") == "true"


@pytest.mark.parametrize("width,height", [(768, 1024), (320, 640)])
def test_narrow_widths_keep_every_link_without_sideways_scroll(room_page, width, height):
    page = room_page(width, height)
    seen = page.evaluate(MEASURE)
    assert seen["position"] != "fixed" and seen["sideways"] <= 0, seen
    assert seen["links"] >= 8 and seen["hidden"] == 0, seen
    assert page.locator("#roomRailToggle").is_hidden()
    assert page.locator("#projectHeaderControl").is_visible()
    assert page.locator("#projectHeaderSelect").is_hidden()
    assert page.locator("#projectHeaderEdit").is_visible()
    assert page.locator("#projectHeaderEdit .project-header-edit-full").is_hidden()
    assert page.locator("#projectHeaderEdit .project-header-edit-compact").is_visible()

@pytest.mark.parametrize("scheme,forced", [("light", "none"), ("dark", "none"), ("dark", "active")])
def test_desktop_masthead_height_is_independent_of_status_and_project_state(room_page, scheme, forced):
    page = room_page(1440, 900)
    page.emulate_media(color_scheme=scheme, forced_colors=forced, reduced_motion="reduce")
    page.locator("#projectHeaderControl").wait_for(state="visible")
    for width in (961, 1024, 1025, 1100, 1280, 1440, 1920, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        for state in range(8):
            # Actual served page, explicit synthetic status combinations;
            # no external receiver or updater operation is sent.
            measured = page.evaluate("""state => {
                const bar=document.getElementById('appBar');
                const update=document.getElementById('updateBtn');
                const transfers=document.getElementById('barTransfers');
                const now=document.getElementById('barNow');
                const project=document.getElementById('projectHeaderControl');
                const select=document.getElementById('projectHeaderSelect');
                document.getElementById('dashboard').dataset.roomBlade='queuePanel';
                update.hidden=!(state&1);transfers.hidden=!(state&2);now.hidden=!(state&4);
                update.textContent='Update available';
                document.getElementById('barTransferCount').textContent='2 transfers';
                document.getElementById('barTransferProgress').textContent='12 MB/s';
                document.getElementById('barNowTitle').textContent='Long media name to exercise the header';
                project.hidden=false;
                select.hidden=false;
                select.replaceChildren(new Option('A long saved project name', 'project'));
                const b=bar.getBoundingClientRect();
                const nav=document.querySelector('#dashboard>nav');
                return {height:b.height, token:parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--bar-h')),
                        navTop:parseFloat(getComputedStyle(nav).top), barBottom:b.bottom,
                        fixed:getComputedStyle(nav).position==='fixed'};
            }""", state)
            assert measured["height"] == pytest.approx(92, abs=1), (scheme, forced, width, state, measured)
            assert measured["token"] == 92
            if measured["fixed"]:
                assert measured["navTop"] == pytest.approx(92, abs=1)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_blue_masthead_actions_share_exact_height(room_page, scheme):
    page = room_page(1440, 900)
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    for width in (390, 768, 961, 1024, 1280, 1440, 1920):
        page.set_viewport_size({"width": width, "height": 900})
        for status in ("Up to date", "Update ready", "Restarting…"):
            measured = page.evaluate("""status => {
                const bar = document.getElementById('appBar');
                const update = document.getElementById('updateBtn');
                const project = document.getElementById('projectHeaderControl');
                const select = document.getElementById('projectHeaderSelect');
                project.hidden = false;
                select.hidden = false;
                select.replaceChildren(new Option('Long saved project name', 'fixture'));
                update.hidden = false;
                update.textContent = status;
                update.dataset.build = '2.9.0 fixture';
                update.dataset.statusDetail = 'A long status description';
                update.disabled = status === 'Restarting…';
                const boxes = [...bar.querySelectorAll(
                    '#homeButton,#projectHeaderEdit,#projectHeaderSelect,#updateBtn')]
                    .filter(n => n.getClientRects().length)
                    .map(n => ({id:n.id,...n.getBoundingClientRect().toJSON()}));
                const rect = bar.getBoundingClientRect();
                return {boxes, bar:rect.toJSON(), sideways:document.documentElement.scrollWidth
                         - document.documentElement.clientWidth};
            }""", status)
            case = (scheme, width, status, measured)
            assert {b["id"] for b in measured["boxes"]} >= {
                "homeButton", "projectHeaderEdit", "updateBtn"}, case
            for box in measured["boxes"]:
                assert box["height"] == pytest.approx(48, abs=0.5), case
                assert box["top"] >= measured["bar"]["top"] - 1, case
                assert box["bottom"] <= measured["bar"]["bottom"] + 1, case
            assert measured["sideways"] <= 1, case
