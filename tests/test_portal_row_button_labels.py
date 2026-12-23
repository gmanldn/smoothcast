"""Repeated per-row buttons must name their row for screen readers (#2076)."""
from __future__ import annotations

import re

import portal_page_js

# (button text, the row variable that must appear in the accessible name)
ROW_BUTTONS = (
    ('go.textContent="Show"', "it.name"),
    ('b.textContent="Browse"', "f.label"),
    ('b.textContent="Open"', "dir.name"),
)


def _statement_after(marker: str) -> str:
    source = portal_page_js.JS
    assert source.count(marker) == 1, marker
    start = source.index(marker)
    return source[start:source.index("\n", start)] + source[start:start + 700].split("\n", 2)[1]


def test_repeated_row_buttons_carry_a_row_specific_aria_label():
    for marker, row in ROW_BUTTONS:
        text = _statement_after(marker)
        match = re.search(r'setAttribute\("aria-label",([^;]*)\)', text)
        assert match, f"{marker} has no aria-label"
        assert row in match.group(1), f"{marker} label does not name its row ({row})"
