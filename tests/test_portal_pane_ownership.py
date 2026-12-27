"""Strict single-pane ownership and navigation gate (#3999, Refs #3756).

Owner report: Live was spilling into other panes. This drives the real served room in
headless Chromium and asserts, at mobile / tablet / desktop widths, that exactly the
selected top-level pane is visible, that it owns every one of its own controls and none
of another pane's, and that hash routing, back/forward and resize never reveal a second
pane. Runs by default whenever Playwright + Chromium are installed (same no-opt-in rule
as ``test_live_pane_contract.py``); no receiver, no desktop display.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_portal import PortalRig
from test_portal_pane_contract import PANES, REQUIRED

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # the release runner fails closed on skips
    sync_playwright = None

VIEWPORTS = {"mobile": (390, 780), "tablet": (820, 900), "desktop": (1280, 900)}
REQUIRED_JSON = {pane: list(ids) for pane, ids in REQUIRED.items()}

# The active pane is the only visible section, owns all of its own controls and none of
# another pane's, and the page never scrolls sideways.
MEASURE = """(required) => {
  const dash = document.getElementById('dashboard');
  const sections = [...dash.children].filter(e => e.tagName === 'SECTION');
  const visible = sections.filter(s => getComputedStyle(s).display !== 'none').map(s => s.id);
  const active = dash.getAttribute('data-room-blade') || 'homePanel';
  const pane = document.getElementById(active);
  const missing = (required[active] || []).filter(id => {
    const e = document.getElementById(id); return !e || !pane.contains(e);
  });
  const foreign = [];
  for (const [owner, ids] of Object.entries(required)) {
    if (owner === active) continue;
    for (const id of ids) { const e = document.getElementById(id); if (e && pane.contains(e)) foreign.push(id); }
  }
  const doc = document.documentElement;
  return {active, visible, missing, foreign, overflow: doc.scrollWidth - doc.clientWidth};
}"""


def _assert_owns(page, pane, where):
    m = page.evaluate(MEASURE, REQUIRED_JSON)
    assert m["active"] == pane, (where, pane, m)
    assert m["visible"] == [pane], (where, pane, m)
    assert not m["missing"], (where, pane, m["missing"])
    assert not m["foreign"], (where, pane, m["foreign"])
    assert m["overflow"] <= 1, (where, pane, m)


@pytest.mark.skipif(sync_playwright is None, reason="Playwright is not installed")
def test_single_pane_ownership_across_widths_route_history_and_resize():
    room = PortalRig()
    room.server.pin_required = False
    origin = f"http://{room.host}"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        except Exception as exc:  # noqa: BLE001
            room.close()
            pytest.skip(f"Chromium is not installed: {exc}")
        page = browser.new_context(viewport={"width": 1280, "height": 900},
                                   service_workers="block").new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Owner")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()

            for label, (width, height) in VIEWPORTS.items():
                page.set_viewport_size({"width": width, "height": height})
                for pane in PANES:
                    page.locator(f'#dashboard > nav a[href="#{pane}"]').first.click()
                    page.wait_for_function(
                        f"() => document.getElementById('dashboard').getAttribute('data-room-blade') === '{pane}'")
                    _assert_owns(page, pane, label)

            # Owner #9386: the lower Live controls reflow without duplicating
            # diagnostics. The same status nodes remain reachable via Mesh.
            for width in (390, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                page.locator('#dashboard > nav a[href="#homePanel"]').click()
                page.wait_for_function(
                    "() => document.getElementById('dashboard').dataset.roomBlade === 'homePanel'")
                footer = page.locator("#homeFooter")
                cards = footer.locator(":scope > details")
                assert cards.count() == 3
                boxes = [card.bounding_box() for card in cards.all()]
                assert all(box and box["height"] <= 60 for box in boxes), boxes
                if width == 1280:
                    assert abs(boxes[0]["y"] - boxes[2]["y"]) <= 1, boxes
                else:
                    assert boxes[0]["y"] < boxes[2]["y"], boxes
                assert page.locator("#streamHealth").is_hidden()
                assert page.locator("#activityLog").is_hidden()
                page.locator("#nowMore > summary").click()
                page.locator("#liveDiagnosticsLink").click()
                page.wait_for_function(
                    "() => document.getElementById('dashboard').dataset.roomBlade === 'meshPanel'")
                _assert_owns(page, "meshPanel", f"diagnostics {width}")
                assert page.locator("#meshStreamDiagnostics").is_visible()
                page.locator("#streamHealth > summary").click()
                assert page.locator("#healthThroughput").is_visible()
                assert page.locator("#healthRecoveries").is_visible()
                page.locator("#meshPlaybackActivity > summary").click()
                assert page.locator("#meshPlaybackActivity").evaluate("el => el.open")
                assert page.locator("#activityLog").count() == 1
                page.locator("#streamHealth > summary").click()
                page.locator("#meshPlaybackActivity > summary").click()
                page.locator('#dashboard > nav a[href="#homePanel"]').click()
                if page.locator("#nowMore").evaluate("el => el.open"):
                    page.locator("#nowMore > summary").click()

            # Hash route, then browser back/forward, then an unknown hash falls back to Home.
            page.set_viewport_size({"width": 1280, "height": 900})
            page.evaluate("location.hash = '#meshPanel'")
            page.wait_for_function(
                "() => document.getElementById('dashboard').getAttribute('data-room-blade') === 'meshPanel'")
            page.go_back()
            page.wait_for_function(
                "() => document.getElementById('dashboard').getAttribute('data-room-blade') !== 'meshPanel'")
            back = page.evaluate(MEASURE, REQUIRED_JSON)
            assert back["visible"] == [back["active"]] and not back["foreign"], back
            page.go_forward()
            page.wait_for_function(
                "() => document.getElementById('dashboard').getAttribute('data-room-blade') === 'meshPanel'")
            _assert_owns(page, "meshPanel", "forward")

            page.evaluate("location.hash = '#nonsense'")
            page.wait_for_function(
                "() => !document.getElementById('dashboard').getAttribute('data-room-blade')")
            fallback = page.evaluate(MEASURE, REQUIRED_JSON)
            assert fallback["visible"] == ["homePanel"] and not fallback["foreign"], fallback

            # A resize while a non-home pane is showing keeps it the only visible pane.
            page.evaluate("location.hash = '#queuePanel'")
            page.wait_for_function(
                "() => document.getElementById('dashboard').getAttribute('data-room-blade') === 'queuePanel'")
            for width, height in ((390, 780), (1280, 900)):
                page.set_viewport_size({"width": width, "height": height})
                _assert_owns(page, "queuePanel", f"resize {width}")

            # Each pane has one visible semantic title and reload is passive.
            # Reuse the same authenticated room and browser rather than creating a new fixture.
            for label in ("mobile", "desktop"):
                width, height = VIEWPORTS[label]
                page.set_viewport_size({"width": width, "height": height})
                for pane in PANES:
                    page.locator(f'#dashboard > nav a[href="#{pane}"]').click()
                    page.reload(wait_until="domcontentloaded")
                    page.locator("#dashboard").wait_for(state="visible")
                    page.locator("#scBoot").wait_for(state="hidden")
                    page.wait_for_function(
                        "(pane) => document.getElementById('dashboard').getAttribute('data-room-blade') === pane",
                        arg=pane)
                    _assert_owns(page, pane, f"reload {label}")
                    heading = page.locator(f"#{pane}").get_attribute("aria-labelledby")
                    title = page.locator(f"#{heading}")
                    assert title.is_visible(), (label, pane)
                    assert title.inner_text().strip(), (label, pane)
                    assert title.bounding_box()["height"] > 1, (label, pane)
                    assert title.evaluate("(el) => getComputedStyle(el).outlineStyle") == "none", (label, pane)
                    assert page.evaluate("""() => {
                      const el = document.activeElement;
                      return !el || el === document.body || el === document.documentElement ||
                        (!el.matches('a,button,input,select,textarea,summary,[role="button"],[tabindex="0"]') &&
                         getComputedStyle(el).outlineStyle === 'none');
                    }"""), (label, pane, page.evaluate("document.activeElement?.outerHTML"))
                    if pane == "queuePanel":
                        assert title.inner_text() == "Queue"
                    # A deliberate keyboard interaction still has a visible focus ring.
                    page.keyboard.press("Tab")
                    nav = page.locator(f'#dashboard > nav a[href="#{pane}"]')
                    nav.focus()
                    assert nav.evaluate("(el) => el.matches(':focus-visible') && "
                                        "getComputedStyle(el).outlineStyle !== 'none'"), (label, pane)

            assert not errors, errors
        finally:
            browser.close()
    room.close()
