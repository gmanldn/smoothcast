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
