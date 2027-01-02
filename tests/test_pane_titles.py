"""One pane-title style (#6850): the Live room name's look on every pane header and, smaller, on the menu.

Static checks read the served page and CSS; the browser checks (SMOOTHCAST_BROWSER_SMOKE-style
Playwright, skipped when Chromium is missing) read computed styles and measure the real buttons.
"""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_page_finish_css as finish
import ui_tokens
from test_portal_live_external import ExternalRoom, sync_playwright

HTML = portal._page().decode("utf-8")   # fully assembled page, every pane module included
SRC = Path(__file__).resolve().parents[1] / "src"

# Pane panel id -> its header id. Live's header is the room name itself.
PANES = {
    "homePanel": "homeHeading", "queuePanel": "queueHeading", "mediaPanel": "mediaHeading",
    "audioPanel": "audioHeading", "videoPanel": "videoHeading", "peoplePanel": "peopleHeading",
    "findPanel": "findHeading", "meshPanel": "meshTitle", "advancedPanel": "roomSettingsHeading",
    "screensPanel": "screensPanelHeading", "projectsPanel": "projectsHeading",
}


class _Headings(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.h2: dict[str, dict] = {}
        self._open: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "h2" and a.get("id"):
            self._open = a["id"]
            self.h2[self._open] = {"class": (a.get("class") or "").split(), "text": ""}

    def handle_data(self, data):
        if self._open:
            self.h2[self._open]["text"] += data

    def handle_endtag(self, tag):
        if tag == "h2":
            self._open = None


def _headings() -> dict[str, dict]:
    parser = _Headings()
    parser.feed(HTML)
    return parser.h2


def _rule(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", finish.CSS)
    assert match, selector
    return match.group(1)


# ---------------------------------------------------------------- markup

@pytest.mark.parametrize("panel,heading", sorted(PANES.items()))
def test_every_pane_has_a_pane_title_header(panel, heading):
    found = _headings()
    assert heading in found, f"{panel} has no <h2 id={heading}>"
    assert "pane-title" in found[heading]["class"]
    assert f'id="{panel}" aria-labelledby="{heading}"' in HTML or f'id="{panel}"' in HTML
    assert found[heading]["text"].strip()


def test_every_nav_pane_is_covered_by_the_title_table():
    for item in ui_tokens.ROOM_SECTIONS:
        web = item.get("web")
        if web and item.get("web_nav", True) is not False:
            assert web in PANES, f"{web} needs a pane-title header"


def test_find_pane_is_titled_find_and_play_everywhere():
    assert _headings()["findHeading"]["text"].strip() == "Find & Play"
    for path in SRC.glob("*.py"):
        assert "Find something to play" not in path.read_text(encoding="utf-8"), path.name
    docs = SRC.parent / "docs"
    for name in ("SmoothCast_Manual.md", "LAN_PORTAL.md"):
        assert "Find something to play" not in (docs / name).read_text(encoding="utf-8"), name


def test_queue_title_is_visible_and_leads_the_pane():
    found = _headings()["queueHeading"]
    assert "sr-only" not in found["class"] and found["text"].strip() == "Queue"
    assert HTML.index('id="queueHeading"') < HTML.index('id="queueAddToolbar"')
    assert HTML.index('id="queuePanel"') < HTML.index('id="queueHeading"')


def test_room_name_keeps_its_identity_markup():
    assert '<span id="roomIdentityPrefix">In Room:</span><h2 id="homeHeading" class="pane-title"' in HTML
    assert 'id="roomRenameLink"' in HTML


def test_sub_sections_are_not_pane_titles():
    found = _headings()
    assert "pane-title" not in found["localLiveHeading"]["class"]


def test_now_playing_is_a_pane_title_and_cast_and_add_heading_is_gone():
    found = _headings()
    assert "pane-title" in found["playbackHeading"]["class"] and found["playbackHeading"]["text"].strip() == "Now Playing"
    assert "Cast &amp; add" not in HTML and 'id="quickCastHeading"' not in HTML


# ---------------------------------------------------------------- CSS

def test_one_shared_rule_defines_weight_colour_and_glow():
    rule = _rule("#dashboard h2.pane-title")
    assert int(re.search(r"font-weight:(\d+)", rule).group(1)) >= 700
    assert "color:var(--text)" in rule and "text-shadow:var(--pane-title-glow)" in rule
    assert "var(--room-glow)" in finish.CSS.split("--pane-title-glow:", 1)[1].split("}", 1)[0]


def test_menu_uses_the_same_weight_colour_glow_at_a_smaller_size():
    title = _rule("#dashboard h2.pane-title")
    menu = re.search(r"#dashboard nav a\{font-size:([\d.]+)rem;font-weight:(\d+);[^}]*\}", finish.CSS)
    assert menu, "menu rule missing"
    assert menu.group(2) == re.search(r"font-weight:(\d+)", title).group(1)
    assert "color:var(--text)" in menu.group(0) and "text-shadow:var(--pane-title-glow)" in menu.group(0)
    assert float(menu.group(1)) <= 1.1                      # a menu label, never a title-sized one
    assert "1.15rem" in title                               # title floor stays larger than any menu size


def test_selected_and_hovered_menu_labels_keep_the_title_colour():
    assert 'nav a:hover,#dashboard nav a[aria-current="page"]{color:var(--text);font-weight:850}' in finish.CSS


def _menu_title_declarations(css):
    # Identify the typography layer by its selector and title glow, not the
    # Python comment or its position relative to later unrelated CSS layers.
    rules = re.findall(r"#dashboard nav a\{([^{}]*)\}", css)
    matches = [rule for rule in rules if "text-shadow:var(--pane-title-glow)" in rule]
    assert len(matches) == 1, "expected one shared menu-title rule"
    declarations = [entry.strip().split(":", 1) for entry in matches[0].split(";")
                    if entry.strip()]
    properties = [entry[0].strip() for entry in declarations]
    assert len(properties) == len(set(properties)), "duplicate menu-title property"
    assert set(properties) == {"font-size", "font-weight", "letter-spacing", "color", "text-shadow"}, properties
    return dict(declarations)


def test_menu_geometry_rules_are_untouched_by_the_style():
    assert _menu_title_declarations(finish.CSS)["text-shadow"] == "var(--pane-title-glow)"


@pytest.mark.parametrize("declaration", ["padding:0", "min-height:0", "width:1px",
                                         "height:1px", "flex:0", "display:none"])
def test_menu_title_geometry_guard_rejects_layout_declarations(declaration):
    css = finish.CSS.replace(
        "#dashboard nav a{font-size:1.05rem;",
        "#dashboard nav a{" + declaration + ";font-size:1.05rem;", 1)
    assert css != finish.CSS
    with pytest.raises(AssertionError):
        _menu_title_declarations(css)


def test_forced_colors_and_high_contrast_drop_the_glow():
    assert "@media(forced-colors:active){#dashboard nav a{text-shadow:none;color:CanvasText}}" in finish.CSS
    assert "@media(prefers-contrast:more){#dashboard nav a{text-shadow:none}}" in finish.CSS
    # both overrides come after the rules they beat, so source order cannot undo them
    assert finish.CSS.index("@media(prefers-contrast:more){#dashboard nav a{text-shadow:none}}") > finish.CSS.index("text-shadow:var(--pane-title-glow)}\n#dashboard nav a")
    tail = finish.CSS[finish.CSS.index("#roomRenameLink:focus-visible"):]
    assert "prefers-contrast:more" in tail and "#dashboard h2.pane-title,#dashboard nav a{text-shadow:none}" in tail
    assert "text-decoration:underline" in tail


def test_title_focus_draws_no_box_and_rename_focus_still_does():
    assert _rule("#dashboard h2.pane-title:focus") == "outline:none"
    assert "outline:3px solid var(--focus)" in _rule("#dashboard #roomRenameLink:focus-visible")


def test_glow_token_exists_for_both_schemes():
    import design_tokens as dt
    for scheme in ("dark", "light"):
        assert dt.SCHEMES[scheme]["room_glow"].startswith("#")
    assert "--room-glow" in dt.css()


# ---------------------------------------------------------------- browser

# Menu buttons must keep their own size as panes (and their titles) are shown. The check is
# self-relative: absolute pixel widths depend on the host's fonts.
ORDER = ["homePanel", "queuePanel", "findPanel", "mediaPanel", "audioPanel", "videoPanel", "peoplePanel", "meshPanel", "projectsPanel", "advancedPanel"]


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

    def open_page(width=1180, scheme="dark"):
        context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
        page.locator("#name").fill("Owner")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        page.evaluate("document.fonts.ready")
        opened.append((context, errors))
        return page

    yield open_page
    for context, errors in opened:
        context.close()
        assert not errors, errors
    room.close()


LOOK = """(id) => { const n = document.getElementById(id), s = getComputedStyle(n);
  return {weight: s.fontWeight, color: s.color, shadow: s.textShadow, size: parseFloat(s.fontSize),
          transform: s.textTransform, visible: n.getClientRects().length > 0}; }"""
MENU_LOOK = """(href) => { const n = document.querySelector('#dashboard nav a[href="' + href + '"]'), s = getComputedStyle(n);
  return {weight: s.fontWeight, color: s.color, shadow: s.textShadow, size: parseFloat(s.fontSize)}; }"""


@pytest.mark.parametrize("scheme", ["dark", "light"])
@pytest.mark.parametrize("width", [390, 1180])
def test_every_pane_header_wears_the_room_name_style(room_page, width, scheme):
    page = room_page(width, scheme)
    ref = page.evaluate(LOOK, "homeHeading")
    assert ref["shadow"] != "none" and int(ref["weight"]) >= 700, ref   # the reference really glows
    tagline = page.locator("#appBar .site-tagline")
    assert tagline.count() == 1 and tagline.inner_text() == "Media, Automatically"
    tag_look = tagline.evaluate("""n => {
        const s = getComputedStyle(n), heading = getComputedStyle(document.getElementById('homeHeading'));
        return {weight:s.fontWeight, color:s.color, shadow:s.textShadow,
                size:parseFloat(s.fontSize), family:s.fontFamily, headingFamily:heading.fontFamily,
                spacing:s.letterSpacing, headingSpacing:heading.letterSpacing};
    }""")
    assert (tag_look["weight"], tag_look["color"], tag_look["shadow"]) == (ref["weight"], ref["color"], ref["shadow"])
    assert tag_look["family"] == tag_look["headingFamily"]
    # Letter spacing uses the same em value, so compare size-normalised pixels.
    assert abs(float(tag_look["spacing"].removesuffix("px")) / tag_look["size"]
               - float(tag_look["headingSpacing"].removesuffix("px")) / ref["size"]) < .01
    assert tag_look["size"] < ref["size"]
    for panel in ORDER:
        page.locator(f'#dashboard nav a[href="#{panel}"]').click()
        heading = PANES[panel]
        page.wait_for_function("id => { const n = document.getElementById(id); return n && n.getClientRects().length > 0; }", arg=heading)
        page.wait_for_function(  # the page eases weight/colour in; read the settled style
            "([id, weight]) => getComputedStyle(document.getElementById(id)).fontWeight === weight",
            arg=[heading, ref["weight"]], timeout=5000)
        look = page.evaluate(LOOK, heading)
        assert look["visible"], panel
        assert page.locator("main .site-tagline").count() == 0
        assert page.locator(f"#{panel} h2.pane-title").first.get_attribute("id") == heading
        assert tagline.is_visible(), panel
        # The title must actually appear at the pane's leading edge, not
        # below a leftover branding strip or a new first-content control.
        geometry = page.locator(f"#{panel}").evaluate("""(pane, id) => {
            const heading = document.getElementById(id);
            const first = pane.firstElementChild;
            return {firstContains: first === heading || first.contains(heading),
                    headingTop: heading.getBoundingClientRect().top,
                    paneTop: pane.getBoundingClientRect().top,
                    firstTop: first.getBoundingClientRect().top,
                    padding: parseFloat(getComputedStyle(pane).paddingTop),
                    border: parseFloat(getComputedStyle(pane).borderTopWidth)};
        }""", heading)
        assert geometry["firstContains"], (panel, geometry)
        assert geometry["headingTop"] >= geometry["paneTop"] - 1, (panel, geometry)
        assert geometry["firstTop"] - geometry["paneTop"] <= (
            geometry["padding"] + geometry["border"] + 12), (panel, geometry)
        assert (look["weight"], look["color"], look["shadow"], look["transform"]) == \
               (ref["weight"], ref["color"], ref["shadow"], ref["transform"]), (panel, look, ref)
        assert abs(look["size"] - ref["size"]) < 0.5, (panel, look, ref)


@pytest.mark.parametrize("scheme", ["dark", "light"])
@pytest.mark.parametrize("width", [390, 768, 1180])
def test_menu_labels_use_the_same_style_but_smaller(room_page, width, scheme):
    page = room_page(width, scheme)
    ref = page.evaluate(LOOK, "homeHeading")
    for panel in ORDER:
        look = page.evaluate(MENU_LOOK, f"#{panel}")
        assert (look["weight"], look["color"], look["shadow"]) == (ref["weight"], ref["color"], ref["shadow"]), (panel, look, ref)
        assert look["size"] < ref["size"], (panel, look, ref)


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_selected_menu_label_keeps_the_title_colour(room_page, scheme):
    page = room_page(1180, scheme)
    ref = page.evaluate(LOOK, "homeHeading")
    page.locator('#dashboard nav a[href="#audioPanel"]').click()
    page.wait_for_function("() => document.querySelector('#dashboard nav a[href=\"#audioPanel\"]').getAttribute('aria-current') === 'page'")
    assert page.evaluate(MENU_LOOK, "#audioPanel")["color"] == ref["color"]


MENU_BOXES = """() => [...document.querySelectorAll('#dashboard nav a')].filter(a => a.getClientRects().length)
    .map(a => { const r = a.getBoundingClientRect(); return [a.getAttribute('href').slice(1), r.width, r.height]; })"""


def _show_pane(page, panel):
    page.evaluate("id => { location.hash = id; }", panel)
    page.wait_for_function("id => document.getElementById(id).getClientRects().length > 0", arg=PANES[panel])


@pytest.mark.parametrize("width", [390, 768, 1100, 1180, 1440])
def test_menu_buttons_do_not_change_size(room_page, width):
    page = room_page(width)
    first = page.evaluate(MENU_BOXES)
    assert [b[0] for b in first] == ORDER
    if width <= 768:   # strip: 44 px tall; width follows the label only
        assert all(abs(h - 44) < 0.5 for _, _, h in first), first
    else:   # side rail: fixed 136 px column; #9984 shares the 900 px height between equal blades
        for panel, w, h in first:
            assert abs(w - 119) < 1.5 and h >= 44 and abs(h - first[0][2]) < 1.5, (panel, w, h)
        assert page.evaluate("() => { const n = document.querySelector('#dashboard > nav');"
                             " return n.scrollHeight <= n.clientHeight; }"), first  # whole rail fits
    for panel in ORDER:   # showing a pane and its title must not resize any button
        _show_pane(page, panel)
        for (name, w, h), (_, w0, h0) in zip(page.evaluate(MENU_BOXES), first):
            assert abs(w - w0) <= 1 and abs(h - h0) <= 1, (panel, name, w, h, w0, h0)


def test_mobile_queue_menu_button_keeps_its_baseline_width(room_page):
    page = room_page(390)
    before = page.locator('#dashboard nav a[href="#queuePanel"]').bounding_box()
    _show_pane(page, "queuePanel")
    after = page.locator('#dashboard nav a[href="#queuePanel"]').bounding_box()
    assert before is not None and after is not None
    assert abs(after["width"] - before["width"]) <= 1, (before, after)


@pytest.mark.parametrize("width", [390, 1180])
def test_menu_labels_never_overflow_their_buttons(room_page, width):
    page = room_page(width)
    bad = page.evaluate("""() => [...document.querySelectorAll('#dashboard nav a')].filter(a => a.getClientRects().length && a.scrollWidth > a.clientWidth + 1)
        .map(a => a.getAttribute('href'))""")
    assert bad == []


@pytest.mark.parametrize("width", [320, 390, 768, 1180])
def test_titles_fit_without_sideways_scroll(room_page, width):
    page = room_page(width)
    for panel in ORDER:
        page.locator(f'#dashboard nav a[href="#{panel}"]').click()
        page.wait_for_function("id => document.getElementById(id).getClientRects().length > 0", arg=PANES[panel])
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (panel, width)


def test_find_pane_shows_find_and_play(room_page):
    page = room_page()
    page.locator('#dashboard nav a[href="#findPanel"]').click()
    page.wait_for_function("() => document.getElementById('findHeading').getClientRects().length > 0")
    assert page.locator("#findHeading").text_content() == "Find & Play"
    assert page.locator('#dashboard nav a[href="#findPanel"]').text_content().strip() == "Find"


def test_high_contrast_and_forced_colours_drop_the_glow(browser):
    room = ExternalRoom()
    try:
        for kwargs in ({"contrast": "more"}, {"forced_colors": "active"}):
            context = browser.new_context(viewport={"width": 1180, "height": 900}, **kwargs)
            page = context.new_page()
            page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
            page.locator("#name").fill("Owner")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            assert page.evaluate(LOOK, "homeHeading")["shadow"] == "none", kwargs
            assert page.evaluate(MENU_LOOK, "#audioPanel")["shadow"] == "none", kwargs
            tagline = page.locator("#appBar .site-tagline")
            assert tagline.is_visible(), kwargs
            assert tagline.inner_text() == "Media, Automatically", kwargs
            assert tagline.evaluate("n => getComputedStyle(n).textShadow") == "none", kwargs
            context.close()
    finally:
        room.close()


@pytest.mark.parametrize("width", [390, 1180])
def test_reloading_any_pane_shows_its_heading_and_no_focus_box(room_page, width):
    """#7342/#7313: a refreshed pane is not opened with a control or its title already boxed."""
    page = room_page(width)
    boxed = """() => { const n = document.activeElement;
        if (!n || n === document.body || n === document.documentElement) return null;
        const s = getComputedStyle(n);
        return s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0 ? n.id || n.outerHTML.slice(0, 80) : null; }"""
    for panel in ORDER:
        page.locator(f'#dashboard nav a[href="#{panel}"]').focus()
        page.keyboard.press("Enter")   # the browser now draws focus as for a keyboard user
        page.wait_for_function("id => document.getElementById(id).getClientRects().length > 0", arg=PANES[panel])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("""id => { const n = document.getElementById(id);
            return !document.getElementById('dashboard').hidden && !window.scBootPending?.()
                && n.getClientRects().length > 0; }""", arg=PANES[panel])
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        shown = page.evaluate(LOOK, PANES[panel])
        assert shown["visible"] and shown["size"] > 0, (panel, shown)
        assert page.locator(f"#{PANES[panel]}").inner_text().strip(), panel
        assert page.evaluate("location.hash") in (f"#{panel}", ""), panel
        assert page.evaluate(boxed) is None, (panel, page.evaluate(boxed))
    page.keyboard.press("Tab")   # and a real key press still shows where focus went
    assert page.evaluate(boxed) is not None


def test_keyboard_focus_on_a_title_draws_no_box_but_menu_focus_does(room_page):
    page = room_page()
    page.locator('#dashboard nav a[href="#audioPanel"]').click()
    page.wait_for_function("() => document.activeElement.id === 'audioHeading'")
    assert page.evaluate("getComputedStyle(document.getElementById('audioHeading')).outlineStyle") == "none"
    page.keyboard.press("Shift+Tab")
    page.locator('#dashboard nav a[href="#audioPanel"]').focus()
    assert page.evaluate("document.activeElement.getAttribute('href')") == "#audioPanel"
    assert page.locator('#dashboard nav a[href="#audioPanel"]').evaluate(
        "link => getComputedStyle(link).outlineStyle") == "solid"


@pytest.mark.parametrize("width", [390, 1180])
def test_find_is_third_in_rendered_navigation_and_stays_there(room_page, width):
    page = room_page(width)
    nav = page.locator("#dashboard > nav a")
    expected = ["#" + panel for panel in ORDER]
    assert nav.evaluate_all("(nodes) => nodes.map(n => n.getAttribute('href'))") == expected
    page.locator('#dashboard nav a[href="#findPanel"]').click()
    page.locator("#findHeading").wait_for()
    assert page.locator('#dashboard nav a[href="#findPanel"]').get_attribute("aria-current") == "page"
    if width >= 1100:
        page.locator("#roomRailToggle").click()
        assert nav.evaluate_all("(nodes) => nodes.map(n => n.getAttribute('href'))") == expected
        page.locator("#roomRailToggle").click()
    page.reload(wait_until="domcontentloaded")
    page.locator("#dashboard").wait_for()
    assert nav.evaluate_all("(nodes) => nodes.map(n => n.getAttribute('href'))") == expected


@pytest.mark.parametrize("scheme,width", [("dark", 1180), ("light", 390)])
def test_splash_brand_category_computed_rebrand_and_accessibility(browser, scheme, width):
    # Real assembled markup and cascade; omit the runtime scripts so readiness
    # cannot hide the splash mid-assertion. The separate boot gate tests timing.
    style = HTML.split("<style>", 1)[1].split("</style>", 1)[0]
    splash = HTML.split("<body>", 1)[1].split('<script id="scBootPaint">', 1)[0]
    context = browser.new_context(viewport={"width": width, "height": 900},
                                  color_scheme=scheme, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.set_content("<style>" + style + "</style>" + splash)
        page.locator("#scBoot").evaluate("e => e.hidden = false")
        title = page.locator("#scBoot > strong")
        tagline = page.locator("#scBoot > span")
        assert title.inner_text() == "SmoothCast"
        assert tagline.inner_text() == "Media, Automatically"
        assert title.is_visible() and tagline.is_visible()
        look = """e => {const s=getComputedStyle(e);return {
            color:s.color,shadow:s.textShadow,filter:s.filter,animation:s.animationName,
            fill:s.webkitTextFillColor, rect:e.getBoundingClientRect().toJSON()}}"""
        original = title.evaluate(look)
        assert original["color"] == "rgb(111, 224, 143)"
        assert "rgb(66, 166, 255)" in original["shadow"]
        assert original["animation"] == "none"
        assert tagline.evaluate(look)["color"] == original["color"]
        assert 0 <= original["rect"]["left"] < original["rect"]["right"] <= width
        # One semantic change propagates across the entire category, without
        # touching selector geometry or the user's configurable room accent.
        page.locator("#scBoot").evaluate("""e => {
            e.style.setProperty('--scene-wordmark','#ffcc88');
            e.style.setProperty('--scene-wordmark-halo','#aa88ff');
            e.style.setProperty('--accent','#ffffff');
        }""")
        changed = title.evaluate(look)
        assert changed["color"] == "rgb(255, 204, 136)"
        assert "rgb(170, 136, 255)" in changed["shadow"]
        assert tagline.evaluate(look)["color"] == changed["color"]
        assert changed["rect"] == original["rect"]
        page.emulate_media(reduced_motion="no-preference")
        animated = title.evaluate(look)
        assert animated["animation"] == "sc-splash-sweep"
        assert "rgb(170, 136, 255)" in animated["filter"]
        page.locator("html").evaluate("e => e.setAttribute('data-sc-reduce-motion','1')")
        assert title.evaluate(look)["animation"] == "none"
        assert title.evaluate(look)["fill"] == changed["color"]
        page.emulate_media(forced_colors="active")
        accessible = title.evaluate(look)
        assert accessible["shadow"] == accessible["filter"] == accessible["animation"] == "none"
        assert accessible["fill"] == accessible["color"]
    finally:
        context.close()


def test_navigation_frames_share_blue_button_tokens_without_replacing_title_identity():
    menu = _rule("#dashboard nav a")
    active = _rule('#dashboard nav a[aria-current="page"]')
    toggle = _rule("#dashboard>nav .sc-rail-toggle")
    assert "border-radius:var(--sc-radius-button)" in menu and "border-radius:var(--sc-radius-button)" in toggle
    assert "var(--button-glow)" in menu and "var(--button-glow)" in active
    assert "border-color:var(--nav-active)" in active
    assert "inset 0 -2px var(--nav-active)" in active
    assert "background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to))" in toggle
    assert "color:var(--button-glass-text)" in toggle
    assert "outline:3px solid var(--button-focus)" in _rule("#dashboard nav a:focus-visible")
    assert "outline:3px solid var(--button-focus)" in _rule("#dashboard>nav .sc-rail-toggle:focus-visible")
    assert "#dashboard>nav .sc-rail-toggle{background:var(--button-glass-from);box-shadow:none;filter:none}" in finish.CSS
    assert _menu_title_declarations(finish.CSS)["text-shadow"] == "var(--pane-title-glow)"
    assert "prefers-reduced-transparency:reduce" in finish.CSS


def test_opening_audio_keeps_focus_that_already_moved_to_another_link(room_page):
    page = room_page()
    # Put both actions before the queued hashchange, even on a fast browser.
    page.evaluate("""() => {
        document.querySelector('#dashboard nav a[href="#audioPanel"]').click();
        document.querySelector('#dashboard nav a[href="#videoPanel"]').focus();
    }""")
    page.locator("#audioHeading").wait_for()
    assert page.evaluate("document.activeElement.getAttribute('href')") == "#videoPanel"
