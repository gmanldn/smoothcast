"""The masthead blue frames every pane and marks its sections (#5492)."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import design_tokens as dt  # noqa: E402
from portal_page_css import CSS  # noqa: E402
from portal_page_finish_css import CSS as FINISH  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional browser dependency
    sync_playwright = None

PANES = ("queuePanel", "mediaPanel", "peoplePanel", "findPanel", "meshPanel", "screensPanel", "advancedPanel")
FRAME = "#dashboard>section:not(#homePanel)"


def _rule(selector: str) -> str:
    found = re.findall(r"(?:^|\n)" + re.escape(selector) + r"\{([^}]*)\}", FINISH)
    assert found, selector
    return found[0]


def test_frame_tones_derive_from_existing_blue_tokens_only():
    root = _rule(":root")
    assert root == ("--pane-edge:color-mix(in srgb,var(--nav-outline) 58%,var(--line));"
                    "--pane-rule:color-mix(in srgb,var(--info) 22%,var(--line));"
                    "--pane-tint:color-mix(in srgb,var(--info) 6%,var(--card))")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", root)  # no new colour: both schemes follow the tokens


def test_every_pane_but_live_is_framed_tinted_and_capped_in_blue():
    frame = _rule(FRAME)
    assert "border-color:var(--pane-edge)" in frame
    assert "box-shadow:inset 0 2px var(--nav-outline)" in frame
    assert "background:linear-gradient(180deg,var(--pane-tint),var(--card) 9rem)" in frame


def test_live_frames_its_player_card_because_the_pane_itself_is_frameless():
    # The player stays flat (no shadow, an existing Live guard), so its blue cap is a border.
    assert _rule("#dashboard #homePanel #playback") == "border-color:var(--pane-edge);border-top:2px solid var(--nav-outline)"
    for part in ("#glance", ".invite", "#companionOffer", "details.help:not(.np-fine,.np-more)"):
        assert f"#dashboard #homePanel {part}" in FINISH.split("{border-color:var(--pane-rule)}")[1]


def test_pane_headings_use_the_masthead_blue():
    assert "color:var(--info)" in _rule("#dashboard>section>h2,#dashboard .room-heading h2,#findPanel .find-intro h2")
    assert "color:var(--info)" in _rule("#dashboard #homePanel #playback .room-heading h2")
    assert _rule("#dashboard>section>.row>h2") == "color:var(--info)"
    masthead = re.findall(r"#appBar \.brand h1\{([^}]*)\}", FINISH)
    assert any("color:var(--info)" in rule for rule in masthead)  # the same blue as the SmoothCast wordmark


def test_sub_sections_get_a_blue_rule_and_a_heading_marker():
    cards = re.search(r"\n(#dashboard>section:not\(#homePanel\) section,[^{]*)\{border-color:var\(--pane-rule\)\}", FINISH).group(1)
    for part in ("#queuePanel .contribute", "#findPanel .find-source", ".preference-map", "#advancedPanel .settings-scope-list"):
        assert part in cards.split(",")
    marker = _rule("#dashboard>section:not(#homePanel) section>h3:first-child")
    assert marker == "padding-left:var(--sc-space-sm);border-left:3px solid var(--nav-outline)"
    assert "color-mix(in srgb,var(--nav-outline) 45%,var(--border))" in _rule("#dashboard .empty")


def test_actions_and_selection_keep_the_room_accent():
    added = FINISH[FINISH.index("/* #5492"):FINISH.index("#dashboard>section section,#dashboard .room-card")]
    added += FINISH[FINISH.index("#dashboard>section>.row>h2"):FINISH.index("#dashboard details.help>summary:hover")]
    assert "--accent" not in added.replace("--accent stays", "")


def test_high_contrast_and_forced_colours_drop_tint_and_glow():
    block = re.search(r"@media\(prefers-contrast:more\),\(forced-colors:active\)\{\n #appBar>\.sc-cityscape.*?\n\}", FINISH, re.S).group(0)
    assert (" #dashboard>section:not(#homePanel),#dashboard #homePanel #playback"
            "{background:var(--card);border-color:var(--text);box-shadow:none}") in block
    assert " #dashboard>section:not(#homePanel) section>h3:first-child{border-left-color:var(--text)}" in block


def test_frames_stay_in_the_served_sheet_after_the_generic_card_rules():
    assert CSS.endswith(FINISH)
    assert CSS.index("#dashboard>section,#login,.invite{border:var(--hair)") < CSS.index(FRAME + "{background:linear-gradient")


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_blue_frame_and_heading_are_legible_on_their_surfaces(scheme):
    colours = dt.SCHEMES[scheme]
    assert dt.contrast_ratio(colours["info"], colours["card"]) >= 4.5  # pane headings are text
    assert dt.contrast_ratio(colours["info"], colours["bg"]) >= 4.5  # Live's "Your room" sits on the page
    assert dt.contrast_ratio(colours["nav_outline"], colours["card"]) >= 3.0  # frame cap and markers are UI


@pytest.fixture(scope="module")
def rooms():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    from test_portal_live_external import ExternalRoom  # loopback fake room; no receiver is contacted
    room = ExternalRoom()
    origin = f"http://{room.rig.host}"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        except Exception as exc:  # noqa: BLE001
            room.close()
            pytest.skip(f"Chromium is not installed: {exc}")

        def open_room(scheme: str, width: int = 1280, **context):
            page = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme,
                                       service_workers="block", **context).new_page()
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Ext")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            return page

        yield open_room
        browser.close()
    room.close()


PROBE = """(pane) => {
  const probe = document.createElement('i'); document.body.append(probe);
  const tone = (v) => { probe.style.color = v; return getComputedStyle(probe).color; };
  const el = document.getElementById(pane), cs = getComputedStyle(el);
  const h2 = el.querySelector('h2'), out = {
    edge: tone('var(--pane-edge)'), info: tone('var(--info)'), cap: tone('var(--nav-outline)'), line: tone('var(--line)'),
    text: tone('var(--text)'), border: cs.borderTopColor, borderWidth: cs.borderTopWidth, shadow: cs.boxShadow,
    image: cs.backgroundImage, visible: el.getClientRects().length > 0, heading: h2 ? getComputedStyle(h2).color : null,
    overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth};
  probe.remove(); return out;
}"""


def _show(page, pane: str) -> dict:
    page.evaluate("(p) => { location.hash = '#' + p }", pane)
    page.wait_for_function("(p) => document.getElementById(p).getClientRects().length > 0", arg=pane)
    return page.evaluate(PROBE, pane)


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_each_pane_renders_the_blue_frame_cap_and_heading(rooms, scheme):
    page = rooms(scheme)
    try:
        for pane in PANES:
            m = _show(page, pane)
            assert m["visible"], pane
            assert m["border"] == m["edge"] != m["line"], (pane, m)  # blue edge, not the grey hairline
            assert m["borderWidth"] == "1px", pane
            assert m["shadow"].startswith(m["cap"]) and "2px" in m["shadow"] and "inset" in m["shadow"], (pane, m["shadow"])
            assert m["image"].startswith("linear-gradient("), (pane, m["image"])
            assert m["heading"] == m["info"], (pane, m["heading"])
            assert not m["overflow"], pane
    finally:
        page.close()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_live_player_card_carries_the_frame_and_blue_headings(rooms, scheme):
    page = rooms(scheme)
    try:
        m = _show(page, "playback")
        assert m["border"] == m["cap"] and m["borderWidth"] == "2px" and m["shadow"] == "none"
        sides = page.evaluate("() => { const c = getComputedStyle(document.getElementById('playback'));"
                              " return [c.borderLeftColor, c.borderBottomColor, c.borderLeftWidth] }")
        assert sides == [m["edge"], m["edge"], "1px"] and m["edge"] != m["line"]
        assert m["heading"] == m["info"]
        assert page.evaluate("() => getComputedStyle(document.getElementById('homeHeading')).color") == m["info"]
        home = page.evaluate("() => { const c = getComputedStyle(document.getElementById('homePanel'));"
                             " return [c.borderTopWidth, c.boxShadow, c.backgroundImage] }")
        assert home == ["0px", "none", "none"]  # the Live pane itself stays frameless
    finally:
        page.close()


def test_phone_width_keeps_every_framed_pane_inside_the_viewport(rooms):
    page = rooms("dark", width=390)
    try:
        for pane in PANES:
            m = _show(page, pane)
            assert m["border"] == m["edge"] and not m["overflow"], pane
    finally:
        page.close()


def test_more_contrast_swaps_the_tint_and_cap_for_a_plain_strong_border(rooms):
    page = rooms("dark", contrast="more")
    try:
        for pane in (*PANES, "playback"):
            m = _show(page, pane)
            assert m["border"] == m["text"] and m["shadow"] == "none" and m["image"] == "none", (pane, m)
    finally:
        page.close()
