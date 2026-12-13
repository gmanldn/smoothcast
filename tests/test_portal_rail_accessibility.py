"""Left rail accessibility modes (#6850): forced colours and reduced motion."""
from __future__ import annotations

import portal_page_css as css


def test_rail_forced_colours_uses_system_colours_and_visible_focus():
    assert "@media(min-width:1100px) and (forced-colors:active)" in css.CSS
    assert "border-inline-end:1px solid CanvasText" in css.CSS
    assert "outline:3px solid Highlight" in css.CSS


def test_rail_reduced_motion_disables_transitions():
    assert "@media(min-width:1100px) and (prefers-reduced-motion:reduce)" in css.CSS
