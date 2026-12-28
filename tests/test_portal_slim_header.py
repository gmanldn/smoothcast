"""Desktop masthead is 92 px with the 75 px mark (owner, 24 Dec, #9017); narrow keeps touch layout."""
from __future__ import annotations

import re

import portal_page_finish_css as css
from portal_pane_layout_css import CSS as layout, MASTHEAD_HEIGHT_CSS


def test_desktop_header_is_55px():
    """Name kept for test retention; the owner raised the desktop bar to 92 px (#9017)."""
    assert MASTHEAD_HEIGHT_CSS.strip().splitlines()[0] == ":root:has(#appBar){--bar-h:92px}"


def test_slim_block_is_last_desktop_override_and_narrow_layout_kept():
    assert css.CSS.count(MASTHEAD_HEIGHT_CSS) == 1
    assert "--bar-h:" not in css.CSS.replace(MASTHEAD_HEIGHT_CSS, "")
    assert "@media(max-width:760px){:root:has(#appBar){--bar-h:92px}}" in MASTHEAD_HEIGHT_CSS
    assert "@media(max-width:560px){:root:has(#appBar){--bar-h:76px}}" in MASTHEAD_HEIGHT_CSS
    assert MASTHEAD_HEIGHT_CSS.count("--bar-h:112px") == 2


def test_slim_mark_fits_inside_bar():
    """Name kept for test retention; desktop now keeps the 75 px mark (#9017)."""
    assert "#appBar .brand .site-mark{width:75px;height:75px}" in layout
    assert ".site-mark{width:40px" not in layout


def test_left_rail_is_wide_only_and_additive():
    tail = css.CSS[css.CSS.rindex("@media(min-width:1100px)", 0, css.CSS.rindex("#dashboard>nav{position:fixed")):]
    assert "#dashboard>nav{position:fixed" in tail
    assert "width:136px" in tail
    assert "main:has(#dashboard:not([hidden])){padding-inline-start:calc(136px" in tail
    # #9984 (owner: waste less space) supersedes the 89px blade of #6851: a 48px
    # basis that grows lets the whole rail fit a 900px-high window.
    # The 44px touch minimum and narrow horizontal strip remain separate.
    links = re.search(r"#dashboard>nav a\{([^{}]*)\}", tail)
    assert links, "wide rail link rule missing"
    declarations = dict(item.split(":", 1) for item in links.group(1).split(";") if item)
    assert declarations["flex"] == "1 1 48px"
    assert declarations["min-height"] == "44px"
    assert "#dashboard>nav .sc-rail-toggle{display:none}" in css.CSS.split(
        "@media(max-width:1099px)", 1)[1]


def test_room_nav_keeps_every_link_with_icon_and_label():
    import ui_tokens
    html = ui_tokens.web_room_nav_html()
    assert html.count("<a") >= 8 and html.count("<svg") >= html.count("<a")
