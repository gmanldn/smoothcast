"""Owner request (Refs #4469): every room pane uses the whole window width.

Two guards so the full-width room cannot silently regress to a centred,
width-capped column:

* a GTK-free CSS contract that always runs, and
* a real headless-Chromium measurement that runs whenever Playwright + Chromium
  are installed (same no-opt-in rule as ``test_live_pane_contract.py``).
"""
from __future__ import annotations

import re
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_page_css
from test_portal import PortalRig

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:  # the release runner fails closed on skips
    sync_playwright = None
    PlaywrightError = RuntimeError

# The pane ids in the room's own nav order (ui_tokens.web_room_nav_html).
PANES = ("homePanel", "queuePanel", "mediaPanel", "peoplePanel",
         "findPanel", "meshPanel", "advancedPanel")
# The centred cap the owner asked us to remove: at a wide window a pane narrower
# than this means the capped column came back.
RETIRED_CAP = 1120
WIDE = {"width": 1600, "height": 900}

MEASURE = """() => {
  const main = document.querySelector('main');
  const cs = getComputedStyle(main);
  const padL = parseFloat(cs.paddingLeft) || 0, padR = parseFloat(cs.paddingRight) || 0;
  const doc = document.documentElement;
  const content = doc.clientWidth - padL - padR;
  const pane = [...document.querySelectorAll('#dashboard > section')]
      .find(s => getComputedStyle(s).display !== 'none');
  const r = pane.getBoundingClientRect();
  return {pane: pane.id, width: r.width, left: r.left, content,
          client: doc.clientWidth, inner: innerWidth,
          overflow: doc.scrollWidth - doc.clientWidth};
}"""


def _plain_main_max_width(css: str) -> str | None:
    """The max-width the cascade leaves on a plain ``main{...}`` rule (the last one declared).

    ``main:has(...)`` rules are deliberately excluded: they only target the Live/home
    blade, so a ``none`` there must never mask a pixel cap on every other pane.
    """
    widths = re.findall(r"(?<![\w:-])main\{[^}]*?max-width:\s*([^;}]+)", css)
    return widths[-1].strip() if widths else None


def test_room_content_is_not_width_capped():
    """The room must not sit in a centred, width-capped column."""
    css = portal_page_css.CSS
    assert _plain_main_max_width(css) == "none", css[-400:]
    # The Live/home override must not re-introduce a pixel cap either.
    assert not re.search(r"main:has\([^{]*\{[^}]*max-width:\s*\d", css)


def test_every_pane_is_a_full_width_grid_item():
    """Each pane spans the whole dashboard grid, never a half column."""
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", portal_page_css.CSS)
    for pane in PANES:
        assert any(f"#{pane}" in selector and "grid-column:1/-1" in body
                   for selector, body in rules), pane


@pytest.mark.skipif(sync_playwright is None, reason="Playwright is not installed")
def test_each_pane_uses_the_whole_window_width():
    room = PortalRig()
    room.server.pin_required = False
    origin = f"http://{room.host}"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        except PlaywrightError as exc:
            room.close()
            pytest.skip(f"Chromium is not installed: {exc}")
        page = browser.new_context(viewport=WIDE, service_workers="block").new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Width")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            for pane in PANES:
                page.locator(f'#dashboard > nav a[href="#{pane}"]').first.click()
                page.wait_for_function(
                    f"() => document.getElementById('dashboard').getAttribute('data-room-blade') === '{pane}'")
                m = page.evaluate(MEASURE)
                assert m["pane"] == pane, m
                # The pane fills the page's content box exactly: no half column, no cap.
                assert abs(m["width"] - m["content"]) <= 2, m
                # And it is wider than the retired centred cap at a wide window.
                assert m["width"] > RETIRED_CAP, m
                assert m["overflow"] <= 1, m  # nothing spills sideways
            assert not errors, errors
        finally:
            browser.close()
    room.close()


@pytest.mark.skipif(sync_playwright is None, reason="Playwright is not installed")
def test_reviewed_all_pane_visual_contract(tmp_path):
    """One real capture matrix in the existing browser gate; no additional runner."""
    import json
    import os
    from scripts import visual_gallery as gallery

    # Normal portable runs must not launch an expensive gallery accidentally.
    if os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1":
        pytest.skip("explicit opt-in: all-pane visual gallery in browser gate")
    out = Path(os.environ.get("SMOOTHCAST_VISUAL_OUT", str(tmp_path / "gallery")))
    gallery.render_web(out)
    assert {p.stem for p in out.glob("*.png")} == set(gallery.room_names())
    # Committed geometry/colour contract is mandatory from day one. PNG review
    # bootstrap is explicit, never a claimed comparison pass. Once even one
    # approved PNG is present the entire set is mandatory and no auto-update.
    gallery.verify_reviewed_baselines()
    required = gallery.pixel_review_required(gallery.BASELINES, gallery.contract())
    ok, lines = gallery.check_dir(gallery.BASELINES, out, out / "diffs") if required else (False, [])
    status = {"sha": os.environ.get("GITHUB_SHA", "local-unverified"),
              "scenario_count": len(gallery.room_names()),
              "geometry": "passed", "pixel_comparison": "passed" if ok else "failed" if required else "pending_review",
              "differences": lines}
    (out / "visual-status.json").write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    if required:
        assert ok, "\n".join(lines)
    else:
        print("PIXEL BASELINES UNVERIFIED: capture candidates require owner review")


@pytest.mark.e2e
@pytest.mark.skipif(sync_playwright is None, reason="Playwright is not installed")
@pytest.mark.parametrize("width,height", [(1672, 941), (820, 900), (390, 844)])
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_audio_reference_console_rendered_geometry(width, height, theme):
    """Render the production Audio markup and styles with deterministic host visibility.

    Permission and live DSP are exercised separately. No real receiver or network,
    and no screenshot of the already-regressed page serves as the oracle.
    """
    import design_tokens
    import portal_audio_panel
    import ui_tokens

    css = portal_page_css.CSS.replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
    # Exclude scripts: this is an isolated, deterministic CSS/markup contract.
    panel = re.sub(r"<script\b[^>]*>.*?</script>", "", portal_audio_panel.panel_html(), flags=re.S | re.I)
    for ident in ("audioShaping", "audioShapingRest"):
        panel = panel.replace(f'id="{ident}" hidden', f'id="{ident}"')
    panel = panel.replace('id="audioShapingGuest"', 'id="audioShapingGuest" hidden')
    markup = ('<!doctype html><html data-sc-room data-sc-pane="audioPanel"><meta name="viewport" content="width=device-width, initial-scale=1">'
              f'<style>{css}</style><main><div id="dashboard" data-room-blade="audioPanel">'
              f'{panel}</div></main>')
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        except PlaywrightError as exc:
            pytest.skip(f"Chromium is not installed: {exc}")
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, color_scheme=theme)
            page.route("**/*", lambda route: route.abort())
            page.set_content(markup)
            measured = page.evaluate("""() => {
              const selectors = ['[aria-labelledby=audioToneHeading]',
                '[aria-labelledby=audioVoiceHeading]', '.audio-console', '.audio-settings'];
              const box = sel => {
                const el = document.querySelector('#audioPanel ' + sel);
                const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,w:r.width,h:r.height,
                  border:s.borderTopColor,shadow:s.boxShadow,background:s.backgroundImage};
              };
              const expected = document.createElement('span');
              expected.style.color = 'var(--entry-outline)';
              document.querySelector('#audioPanel').append(expected);
              const accent = getComputedStyle(expected).color;
              expected.remove();
              return {boxes:selectors.map(box),accent,
                overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};
            }""")
            tone, voice, master, settings = measured["boxes"]
            for card in (tone, voice, master):
                assert card["w"] > 0 and card["h"] > 0, measured
                assert card["border"] == measured["accent"], measured
                assert card["shadow"] != "none" and "gradient" in card["background"], measured
            assert measured["overflow"] <= 2, measured
            assert voice["y"] >= tone["bottom"] - 2, measured
            if width > 760:
                assert abs(tone["x"] - voice["x"]) <= 2, measured
                assert abs(tone["right"] - voice["right"]) <= 2, measured
                assert master["x"] >= tone["right"] - 2, measured
                # Master is a sticky sidebar (top = bar height + space-md, #8362): it
                # starts level with the Tone card or is pinned up to 16px below it.
                assert -2 <= master["y"] - tone["y"] <= 16, measured
                assert master["bottom"] <= settings["bottom"] + 2, measured
                assert abs(settings["x"] - tone["x"]) <= 2, measured
                assert abs(settings["right"] - tone["right"]) <= 2, measured
                assert settings["y"] >= voice["bottom"] - 2, measured
            else:
                assert master["y"] >= voice["bottom"] - 2, measured
                assert settings["y"] >= master["bottom"] - 2, measured
        finally:
            browser.close()
