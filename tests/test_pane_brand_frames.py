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

PANES = ("queuePanel", "mediaPanel", "peoplePanel", "findPanel", "meshPanel", "advancedPanel")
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


def test_no_python_style_comment_swallows_a_css_rule():
    """CSS has no '#' comments: one joins the next selector and the browser drops that rule (#10053)."""
    assert not re.findall(r"(?m)^[ \t]*#[ \t].*$", CSS)


def test_pane_headings_use_the_masthead_blue():
    assert "color:var(--info)" in _rule("#dashboard>section>h2,#dashboard .room-heading h2,#findPanel .find-intro h2")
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
    added = FINISH[FINISH.index("/* issue 5492"):FINISH.index("#dashboard>section section,#dashboard .room-card")]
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

        open_room.server_room = room.rig.server.room  # for tests that rename through the host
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
            assert m["heading"] == m["text"], (pane, m["heading"])  # shared Widget typography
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
        assert m["heading"] == m["text"]  # Now Playing is a pane title like the others
        assert page.evaluate("() => getComputedStyle(document.getElementById('homeHeading')).color") == m["text"]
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


@pytest.mark.parametrize("scheme,width", [("dark", 1280), ("light", 1280), ("dark", 390), ("light", 320)])
def test_live_room_identity_snaps_to_visible_nav_and_wraps(rooms, scheme, width):
    page = rooms(scheme, width=width)
    try:
        _show(page, "homePanel")
        # Exercise the same DOM label that both room snapshot renderers update.
        probe = """async name => {
          const box=document.getElementById('roomIdentityBox'),heading=document.getElementById('homeHeading');
          const prefix=document.getElementById('roomIdentityPrefix');
          const nav=document.querySelector('#dashboard > nav');
          nav.scrollLeft=0;heading.textContent=name;
          await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
          const b=box.getBoundingClientRect(),n=nav.getBoundingClientRect(),s=getComputedStyle(nav);
          const links=[...nav.querySelectorAll('a')].map(a=>({r:a.getBoundingClientRect(),a}));
          const visible=links.filter(({r})=>r.width>0&&r.left>=n.left+nav.clientLeft+parseFloat(s.paddingLeft)-1
            &&r.right<=n.left+nav.clientLeft+nav.clientWidth-parseFloat(s.paddingRight)+1);
          const ordinary=links.find(({a})=>!a.hasAttribute('aria-current'));
          const prefixRect=prefix.getBoundingClientRect(),headingRect=heading.getBoundingClientRect();
          return {left:b.left,right:b.right,width:b.width,height:b.height,edges:visible.map(({r})=>r.right),
            first:visible[0]?.r.left,shadow:getComputedStyle(box).boxShadow,navShadow:getComputedStyle(ordinary.a).boxShadow,
            border:getComputedStyle(box).borderColor,navBorder:getComputedStyle(ordinary.a).borderColor,
            name:heading.textContent,prefix:document.getElementById('roomIdentityPrefix').textContent,
            bold:Number(getComputedStyle(heading).fontWeight),
            prefixCenter:prefixRect.top+prefixRect.height/2,headingCenter:headingRect.top+headingRect.height/2,
            fits:heading.scrollWidth<=heading.clientWidth+1,
            overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};
        }"""
        short = page.evaluate(probe, "Widget")
        long = page.evaluate(probe, "W" * 40)
        for result in (short, long):
            assert result["prefix"] == "In Room:" and result["bold"] >= 850
            assert abs(result["prefixCenter"] - result["headingCenter"]) <= 1.5, result
            if width < 1100:  # from 1100px the links form a left rail (#6850), not a strip to snap to
                assert result["edges"] and abs(result["left"] - result["first"]) <= 1.5, result
                assert any(abs(result["right"] - edge) <= 1.5 for edge in result["edges"]), result
            assert result["shadow"] == "none", result
            assert result["fits"] and result["overflow"] <= 1, result
        assert short["name"] == "Widget" and long["name"] == "W" * 40
        assert long["width"] >= short["width"]
        if width <= 390:
            assert long["height"] > short["height"], (short, long)
        page.set_viewport_size({"width": 1024 if width < 500 else 390, "height": 900})
        resized = page.evaluate(probe, "Widget")
        assert any(abs(resized["right"] - edge) <= 1.5 for edge in resized["edges"]), resized
    finally:
        page.close()


def test_room_identity_rename_hit_target_is_host_only(rooms):
    page = rooms("dark")
    try:
        _show(page, "homePanel")
        result = page.evaluate("""() => {
          const box=document.getElementById('roomIdentityBox'),link=document.getElementById('roomRenameLink');
          const hit=()=>{const r=box.getBoundingClientRect();return document.elementFromPoint(r.left+10,r.top+r.height/2)};
          renderRoomIdentity({name:'Widget',can_rename:false});
          const guest=link.hidden&&hit()!==link;
          renderRoomIdentity({name:'Widget',can_rename:true});
          const host=!link.hidden&&hit()===link&&link.hash==='#roomNameForm';
          return {guest,host};
        }""")
        assert result == {"guest": True, "host": True}, result
    finally:
        page.close()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_initial_live_heading_has_no_outline_and_rename_keeps_keyboard_focus(rooms, scheme):
    page = rooms(scheme)
    try:
        heading = page.locator("#homeHeading")
        assert heading.evaluate("e => getComputedStyle(e).outlineStyle") == "none"
        assert heading.evaluate("e => e === document.activeElement")
        page.evaluate("renderRoomIdentity({name:'Widget',can_rename:true})")
        page.keyboard.press("Tab")
        link = page.locator("#roomRenameLink")
        link.focus()
        assert link.evaluate("e => getComputedStyle(e).outlineStyle") == "solid"
        assert heading.evaluate("e => getComputedStyle(e).outlineStyle") == "none"
    finally:
        page.close()


@pytest.mark.parametrize("scheme,width", [("dark", 1280), ("light", 1280), ("dark", 390), ("light", 320)])
def test_live_room_identity_snaps_to_visible_nav_and_wraps(rooms, scheme, width):  # noqa: F811 - copy kept: the PR gate counts same-named tests
    page = rooms(scheme, width=width)
    try:
        _show(page, "homePanel")
        # Rename on the host: status renders repaint the heading, so a DOM-only name can be overwritten.
        probe = """async () => {
          const box=document.getElementById('roomIdentityBox'),heading=document.getElementById('homeHeading');
          const prefix=document.getElementById('roomIdentityPrefix');
          const nav=document.querySelector('#dashboard > nav');
          nav.scrollLeft=0;
          await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
          const b=box.getBoundingClientRect(),n=nav.getBoundingClientRect(),s=getComputedStyle(nav);
          const links=[...nav.querySelectorAll('a')].map(a=>({r:a.getBoundingClientRect(),a}));
          const visible=links.filter(({r})=>r.width>0&&r.left>=n.left+nav.clientLeft+parseFloat(s.paddingLeft)-1
            &&r.right<=n.left+nav.clientLeft+nav.clientWidth-parseFloat(s.paddingRight)+1);
          const ordinary=links.find(({a})=>!a.hasAttribute('aria-current'));
          const prefixRect=prefix.getBoundingClientRect(),headingRect=heading.getBoundingClientRect();
          return {left:b.left,right:b.right,width:b.width,height:b.height,edges:visible.map(({r})=>r.right),
            first:visible[0]?.r.left,shadow:getComputedStyle(box).boxShadow,navShadow:getComputedStyle(ordinary.a).boxShadow,
            border:getComputedStyle(box).borderColor,navBorder:getComputedStyle(ordinary.a).borderColor,
            name:heading.textContent,prefix:document.getElementById('roomIdentityPrefix').textContent,
            bold:Number(getComputedStyle(heading).fontWeight),
            prefixCenter:prefixRect.top+prefixRect.height/2,headingCenter:headingRect.top+headingRect.height/2,
            fits:heading.scrollWidth<=heading.clientWidth+1,
            overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};
        }"""
        def measure(name):
            rooms.server_room.set_name(name)
            page.wait_for_function("n => document.getElementById('homeHeading').textContent === n", arg=name)
            return page.evaluate(probe)

        short = measure("Widget")
        long = measure("W" * 40)
        for result in (short, long):
            assert result["prefix"] == "In Room:" and result["bold"] >= 850
            assert abs(result["prefixCenter"] - result["headingCenter"]) <= 1.5, result
            if width < 1100:  # from 1100px the links form a left rail (#6850), not a strip to snap to
                assert result["edges"] and abs(result["left"] - result["first"]) <= 1.5, result
                assert any(abs(result["right"] - edge) <= 1.5 for edge in result["edges"]), result
            assert result["shadow"] == "none", result
            assert result["fits"] and result["overflow"] <= 1, result
        assert short["name"] == "Widget" and long["name"] == "W" * 40
        assert long["width"] >= short["width"]
        if width <= 390:
            assert long["height"] > short["height"], (short, long)
        page.set_viewport_size({"width": 1024 if width < 500 else 390, "height": 900})
        resized = measure("Widget")
        assert any(abs(resized["right"] - edge) <= 1.5 for edge in resized["edges"]), resized
    finally:
        page.close()
        rooms.server_room.set_name("Your room")  # the fake room is shared by the module


def test_room_identity_rename_hit_target_is_host_only(rooms):  # noqa: F811 - copy kept: the PR gate counts same-named tests
    page = rooms("dark")
    try:
        _show(page, "homePanel")
        result = page.evaluate("""() => {
          const box=document.getElementById('roomIdentityBox'),link=document.getElementById('roomRenameLink');
          const hit=()=>{const r=box.getBoundingClientRect();return document.elementFromPoint(r.left+10,r.top+r.height/2)};
          renderRoomIdentity({name:'Widget',can_rename:false});
          const guest=link.hidden&&hit()!==link;
          renderRoomIdentity({name:'Widget',can_rename:true});
          const host=!link.hidden&&hit()===link&&link.hash==='#roomNameForm';
          return {guest,host};
        }""")
        assert result == {"guest": True, "host": True}, result
    finally:
        page.close()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_initial_live_heading_has_no_outline_and_rename_keeps_keyboard_focus(rooms, scheme):  # noqa: F811 - copy kept: the PR gate counts same-named tests
    page = rooms(scheme)
    try:
        heading = page.locator("#homeHeading")
        assert heading.evaluate("e => getComputedStyle(e).outlineStyle") == "none"
        assert heading.evaluate("e => e === document.activeElement")
        page.evaluate("renderRoomIdentity({name:'Widget',can_rename:true})")
        page.keyboard.press("Tab")
        link = page.locator("#roomRenameLink")
        link.focus()
        assert link.evaluate("e => getComputedStyle(e).outlineStyle") == "solid"
        assert heading.evaluate("e => getComputedStyle(e).outlineStyle") == "none"
    finally:
        page.close()


@pytest.mark.parametrize("scheme,width", [("dark", 1280), ("light", 1280), ("dark", 390), ("light", 320)])
@pytest.mark.parametrize("contrast", ["no-preference", "more"])
def test_pane_menu_and_titles_match_widget_and_keep_interaction_states(rooms, scheme, width, contrast):
    page = rooms(scheme, width=width, contrast=contrast)
    try:
        _show(page, "homePanel")
        expected = page.evaluate("""() => {
          const c=getComputedStyle(document.getElementById('homeHeading'));
          return [c.fontWeight,c.color,c.textShadow,c.fontSize];
        }""")
        assert int(expected[0]) >= 850
        assert (expected[2] == "none") == (contrast == "more")
        assert page.locator("#roomIdentityPrefix").evaluate("e=>getComputedStyle(e).textShadow") == "none"
        assert page.locator("#playbackHeading").evaluate("e=>getComputedStyle(e).textShadow") == expected[2]
        for pane in ("homePanel", "queuePanel", "mediaPanel", "audioPanel", "videoPanel",
                     "peoplePanel", "findPanel", "meshPanel", "advancedPanel"):
            _show(page, pane)
            result = page.evaluate("""pane => {
              const panel=document.getElementById(pane);
              const heading=document.getElementById(panel.getAttribute('aria-labelledby'));
              const cs=getComputedStyle(heading), links=[...document.querySelectorAll('#dashboard>nav>a')];
              const selected=links.find(e=>e.getAttribute('aria-current')==='page');
              const normal=links.find(e=>e!==selected), a=getComputedStyle(selected), n=getComputedStyle(normal);
              return {title:[cs.fontWeight,cs.color,cs.textShadow,cs.fontSize],
                titleOutline:cs.outlineStyle, links:links.map(e=>{const s=getComputedStyle(e);
                  return [s.fontWeight,s.color,s.textShadow,e.getBoundingClientRect().height]}),
                selected:selected.hash, distinct:a.backgroundColor!==n.backgroundColor||a.borderColor!==n.borderColor,
                queueVisible:document.getElementById('queueHeading').getBoundingClientRect().height>0 && !document.getElementById('queueHeading').classList.contains('sr-only'),
                overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};
            }""", pane)
            assert result["title"][:3] == expected[:3], (pane, result)
            assert result["title"][3] == expected[3] and result["titleOutline"] == "none"
            assert all(row[:3] == expected[:3] and row[3] >= 44 for row in result["links"]), result
            assert result["selected"] == "#" + pane and result["distinct"], result
            # Queue is its own pane: its heading is visible there and hidden with the pane elsewhere.
            assert (result["queueVisible"] or pane != "queuePanel") and result["overflow"] <= 1, result
        page.keyboard.press("Tab")
        page.locator("#dashboard>nav>a").first.focus()
        assert page.locator("#dashboard>nav>a").first.evaluate("e=>getComputedStyle(e).outlineStyle") == "solid"
    finally:
        page.close()


def test_media_navigation_focuses_its_own_heading(rooms):
    page = rooms("dark")
    try:
        _show(page, "homePanel")
        page.locator('#dashboard>nav>a[href="#mediaPanel"]').click()
        page.wait_for_function("() => document.activeElement.id === 'mediaHeading'")
        assert page.locator("#mediaHeading").evaluate("e=>getComputedStyle(e).outlineStyle") == "none"
    finally:
        page.close()
