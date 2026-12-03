"""Web and GTK share one corner-radius scale (#708)."""
from __future__ import annotations

import re

import portal
import ui_theme
import ui_tokens


def test_gtk_radii_all_on_scale():
    found = {int(n) for n in re.findall(rb"border-radius:\s*(\d+)px", ui_theme.CSS)}
    assert found <= set(ui_tokens.RADIUS.values()) | {0}


def test_web_root_declares_the_same_scale():
    for name in ("sm", "md", "lg"):
        assert f"--sc-radius-{name}:{ui_tokens.RADIUS[name]}px" in portal._HTML
    for name, value in ui_tokens.SPACING.items():
        assert f"--sc-space-{name}:{value}px" in portal._HTML
    for name, value in ui_tokens.TYPE.items():
        assert f"--sc-type-{name}:{value}" in portal._HTML


def test_gtk_and_web_share_semantic_colour_roles():
    css = ui_theme.CSS.decode() if isinstance(ui_theme.CSS, bytes) else ui_theme.CSS
    for name, values in ui_tokens.COLOR.items():
        assert values["gtk"] in css
        assert f"--sc-color-{name}:var({values['web']})" in portal._HTML


def test_gtk_and_web_consume_shared_component_tokens():
    css = ui_theme.CSS.decode() if isinstance(ui_theme.CSS, bytes) else ui_theme.CSS
    assert f".card {{\n    padding: {ui_tokens.SPACING['xl']}px;\n    border-radius: {ui_tokens.RADIUS['md']}px;" in css
    assert f"font-size: {ui_tokens.TYPE['hero'].replace('rem', 'em')};" in css
    assert f"font-size: {ui_tokens.TYPE['caption']};" in css
    assert "--font:var(--sc-font-family)" in portal._HTML
    assert "font-size:var(--sc-type-hero)" in portal._HTML
    assert f"--sc-type-caption:{ui_tokens.TYPE['caption']}" in portal._HTML


def test_gtk_and_web_room_glance_use_the_same_geometry_tokens():
    css = ui_theme.CSS.decode() if isinstance(ui_theme.CSS, bytes) else ui_theme.CSS
    assert (f".room-glance-tile {{\n    padding: {ui_tokens.SPACING['md']}px;\n    "
            f"border-radius: {ui_tokens.RADIUS['md']}px;") in css
    assert ".glance{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:var(--sc-space-sm);" in portal._HTML
    assert ".glance-tile{background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:var(--sc-space-md);" in portal._HTML


def test_snap():
    assert ui_tokens.snap(99) == 999 and ui_tokens.snap(0) == 0
    assert ui_tokens.snap(8) == 10 and ui_tokens.snap(16) == 14


def test_gtk_spacing_all_on_scale():
    allowed = set(ui_tokens.SPACING.values()) | {0, 1, 2}
    for decl in re.findall(rb"(?:padding|margin)(?:-[a-z]+)?:\s*([^;{}]+)", ui_theme.CSS):
        assert {int(n) for n in re.findall(rb"(\d+)px", decl)} <= allowed, decl


def test_snap_space():
    assert ui_tokens.snap_space(0) == 0 and ui_tokens.snap_space(2) == 2
    assert ui_tokens.snap_space(18) == 16 and ui_tokens.snap_space(5) == 4 and ui_tokens.snap_space(10) == 8
    assert ui_tokens.snap_gtk_spacing(b".a { padding: 6px 14px; margin-top: 2px; }") == \
        b".a { padding: 4px 12px; margin-top: 2px; }"


def test_room_sections_exist_on_both_surfaces_or_state_the_gap():
    import re
    import panel_ui
    tabs = {key for key, _label, _icon in panel_ui.PANEL_TABS}
    blades = set(re.findall(r'data-room-blade="(\w+)"', portal._HTML))
    for item in ui_tokens.ROOM_SECTIONS:
        if item["web"] is None or item["gtk"] is None:
            assert item.get("gap"), f"{item['key']} is on one surface only with no stated gap"
        if item["web"]:
            assert item["web"] in portal._HTML, item  # some panels are built client-side
        if item["gtk"]:
            assert item["gtk"] in tabs, item
    assert tabs <= {i["gtk"] for i in ui_tokens.ROOM_SECTIONS}, "GTK tab missing from the model"
    assert blades <= {i["web"] for i in ui_tokens.ROOM_SECTIONS}, "web panel missing from the model"
    assert set(panel_ui.PANEL_TABS) == set(ui_tokens.gtk_panel_tabs())
    assert all((item["gtk"] is None or item["web"] is None) == bool(item.get("gap"))
               for item in ui_tokens.ROOM_SECTIONS)


def test_web_nav_orders_find_third_mesh_fourth_with_settings_last():
    nav = ui_tokens.web_room_nav_html()
    assert re.findall(r'href="#([^"]+)"', nav) == [
        "homePanel", "queuePanel", "findPanel", "mediaPanel", "meshPanel", "screensPanel",
        "peoplePanel", "advancedPanel",
    ]
    assert nav in portal._HTML
    # Live and Queue remain first; Find is third and Mesh fourth.
    assert nav.index(">Live</a>") < nav.index(">Queue</a>") < nav.index(">Find</a>") < nav.index(">Mesh</a>")
    assert [key for key, _, _ in ui_tokens.gtk_panel_tabs()] == [
        "queue", "room", "devices", "settings", "info",
    ]


def test_screen_page_uses_shared_radius_tokens():
    from src import portal_screen_page
    html = portal_screen_page._SCREEN_HTML + portal_screen_page._PANEL_HTML
    assert "var(--sc-radius-pill)" in html and "var(--sc-radius-sm)" in html
    for hard in ("border-radius:999px", "border-radius:12px", "border-radius:10px"):
        assert hard not in html


def test_page_stylesheet_radii_use_shared_tokens():
    import re
    from src import portal_page_css
    css = portal_page_css.CSS
    assert css.count("var(--sc-radius-") > 50
    assert not re.search(r"border-radius:(?:8|9|1\d|2\d|99\d?)px", css)


def test_page_stylesheet_spacing_uses_shared_tokens():
    import re
    from src import portal_page_css
    css = portal_page_css.CSS
    assert css.count("var(--sc-space-") > 100
    assert not re.search(r"(?<![\w-])(?:gap|padding|margin)(?:-[a-z]+)?:(?:[^;}]* )?(?:4|8|12|16|22)px(?=[ ;}])", css)
