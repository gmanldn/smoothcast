"""Slim reference header (#6850): desktop bar is ~55 px, narrow keeps touch layout."""
from __future__ import annotations

import re

import portal_page_finish_css as css


def _slim_block() -> str:
    m = re.search(r"@media\(min-width:761px\)\{\n( :root:has\(#appBar\)\{--bar-h:55px\}.*?)\n\}\n", css.CSS, re.S)
    assert m, "slim header block missing"
    return m.group(1)


def test_desktop_header_is_55px():
    assert ":root:has(#appBar){--bar-h:55px}" in _slim_block()


def test_slim_block_is_last_desktop_override_and_narrow_layout_kept():
    assert css.CSS.rindex("--bar-h:55px") > css.CSS.rindex("--bar-h:72px")
    assert ":root:has(#appBar){--bar-h:64px}" in css.CSS
    assert "--bar-h:112px" in css.CSS


def test_slim_mark_fits_inside_bar():
    block = _slim_block()
    assert "width:40px;height:40px" in block


def test_left_rail_is_wide_only_and_additive():
    tail = css.CSS[css.CSS.rindex("@media(min-width:1100px)", 0, css.CSS.rindex("#dashboard>nav{position:fixed")):]
    assert "#dashboard>nav{position:fixed" in tail
    assert "width:136px" in tail
    assert "main:has(#dashboard:not([hidden])){padding-inline-start:calc(136px" in tail
    # #6851 explicitly restored the approved 89px desktop blade height.
    # The 44px touch minimum and narrow horizontal strip remain separate.
    links = re.search(r"#dashboard>nav a\{([^{}]*)\}", tail)
    assert links, "wide rail link rule missing"
    declarations = dict(item.split(":", 1) for item in links.group(1).split(";") if item)
    assert declarations["flex"] == "1 0 89px"
    assert declarations["min-height"] == "44px"
    assert "#dashboard>nav .sc-rail-toggle{display:none}" in css.CSS.split(
        "@media(max-width:1099px)", 1)[1]


def test_room_nav_keeps_every_link_with_icon_and_label():
    import ui_tokens
    html = ui_tokens.web_room_nav_html()
    assert html.count("<a") >= 8 and html.count("<svg") >= html.count("<a")
