"""#4444: lean-back D-pad navigation on the /screen page (TV browsers)."""
from __future__ import annotations

import re

import portal_screen_page


def _html() -> str:
    return portal_screen_page.screen_page().decode("utf-8")


def test_screen_page_ships_a_leanback_navigation_layer():
    html = _html()
    assert 'classList.add("sc-leanback")' in html
    assert "function navControls(" in html and "function navStep(" in html


def test_arrow_and_escape_keys_drive_the_layer():
    html = _html()
    for key in ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Escape", "Enter"):
        assert f'e.key==="{key}"' in html, key


def test_primary_screen_controls_are_natively_focusable():
    html = _html()
    # Every control the remote must reach is a real <button>/<a> so Enter activates it.
    for control in ("loginSubmit", "startButton", "fsSlate", "fsButton", "pipButton", "homeLink"):
        assert re.search(rf'<(?:button|a)[^>]*id="{control}"', html), control


def test_hidden_controls_are_skipped_so_focus_is_never_trapped():
    html = _html()
    # Elements with no layout box (hidden views) never enter the focus cycle.
    assert "getClientRects().length>0" in html
    assert "!el.hidden" in html


def test_typing_in_a_field_keeps_its_own_arrow_keys():
    html = _html()
    assert 'tag==="INPUT"' in html and 'tag==="TEXTAREA"' in html and 'tag==="SELECT"' in html


def test_focus_stays_visible_and_targets_scale_for_tv_distance():
    html = _html()
    assert "body.sc-leanback :focus{outline:3px solid var(--focus)" in html
    assert "@media(min-width:900px)" in html
    assert "outline:none" not in html and "outline:0" not in html
