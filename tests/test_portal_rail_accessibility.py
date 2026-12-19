"""Left rail accessibility modes (#6850): forced colours and reduced motion."""
from __future__ import annotations

import portal_page_css as css
import portal_page_js as page_js
import ui_tokens


def test_rail_forced_colours_uses_system_colours_and_visible_focus():
    assert "@media(min-width:1100px) and (forced-colors:active)" in css.CSS
    assert "border-inline-end:1px solid CanvasText" in css.CSS
    assert "outline:3px solid Highlight" in css.CSS


def test_rail_reduced_motion_disables_transitions():
    assert "@media(min-width:1100px) and (prefers-reduced-motion:reduce)" in css.CSS


def test_collapsible_rail_keeps_link_names_and_restores_at_narrow_widths():
    nav = ui_tokens.web_room_nav_html()
    assert 'id="roomRailToggle"' in nav
    assert 'aria-controls="dashboard"' in nav and 'aria-expanded="true"' in nav
    assert nav.count('class="sc-nav-label"') == nav.count('<a') + 1
    assert 'aria-label="Collapse navigation rail"' in nav
    assert 'data-room-rail-collapsed="true"' in css.CSS
    assert 'window.matchMedia("(min-width: 1100px)")' in page_js.JS
