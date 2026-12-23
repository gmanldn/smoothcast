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
    assert f"--sc-radius-button:{ui_tokens.BUTTON_RADIUS}px" in portal._HTML
    assert ui_tokens.BUTTON_RADIUS == 12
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


def test_room_sections_exist_on_the_web_surface():
    # The GTK panel (panel_ui.PANEL_TABS) was deleted at the cutover (#2007); the web
    # room is the only surface, so every web section must be served and modelled.
    import re
    blades = set(re.findall(r'data-room-blade="(\w+)"', portal._HTML))
    for item in ui_tokens.ROOM_SECTIONS:
        if item["web"]:
            assert item["web"] in portal._HTML, item  # some panels are built client-side
    assert blades <= {i["web"] for i in ui_tokens.ROOM_SECTIONS}, "web panel missing from the model"


def test_web_nav_orders_media_third_with_settings_last():
    nav = ui_tokens.web_room_nav_html()
    assert re.findall(r'href="#([^"]+)"', nav) == [
        "homePanel", "queuePanel", "findPanel", "mediaPanel", "audioPanel", "videoPanel", "peoplePanel",
        "meshPanel", "projectsPanel", "advancedPanel",
    ]
    assert nav in portal._HTML
    assert nav.count('class="sc-nav-icon"') == 11
    assert nav.count('aria-hidden="true" focusable="false"') == 11
    assert "ui-rounded" not in ui_tokens.FONT_FAMILY
    # Owner decision #7915 supersedes the historical test identifier: Find is third.
    labels = ("Live", "Queue", "Find", "Media", "Audio", "Video", "Room", "Mesh", "Projects", "Settings")
    positions = [nav.index(f">{label}</span>") for label in labels]
    assert positions == sorted(positions)
    assert nav.endswith(">Settings</span></a></nav>")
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


def test_screen_page_spacing_uses_shared_tokens():
    # /screen and its dashboard panel are served standalone, so their geometry
    # must also come from the shared spacing tokens (#708, "/screen not yet restyled").
    from src import portal_screen_page
    html = portal_screen_page._SCREEN_HTML + portal_screen_page._PANEL_HTML
    assert "var(--sc-space-" in html
    assert not re.search(r"(?<![\w-])(?:gap|padding|margin)(?:-[a-z]+)?:(?:[^;}]* )?(?:4|8|12|16|22)px(?=[ ;}])", html)


def test_nodes_page_uses_shared_geometry_tokens():
    # The /nodes computers page was also "not yet restyled" (#708); its geometry
    # must come from the shared spacing and radius tokens, not raw pixels.
    html = portal._NODES_HTML
    assert "var(--sc-space-" in html and "var(--sc-radius-pill)" in html
    assert not re.search(r"(?<![\w-])(?:gap|padding|margin)(?:-[a-z]+)?:(?:[^;}]* )?(?:4|8|12|16|22)px(?=[ ;}])", html)
    assert not re.search(r"border-radius:(?:8|9|1\d|2\d|99\d?)px", html)



def test_web_token_fallbacks_match_the_shared_scale():
    """A literal fallback in var(--sc-radius-x,Npx) must equal the token (#708)."""
    import pathlib

    scales = {"radius": ui_tokens.RADIUS, "space": ui_tokens.SPACING}
    drift = []
    for path in sorted(pathlib.Path(portal.__file__).parent.glob("portal*.py")):
        text = path.read_text(encoding="utf-8")
        for kind, name, px in re.findall(r"var\(--sc-(radius|space)-([a-z]+),\s*(\d+)px\)", text):
            if scales[kind].get(name) != int(px):
                drift.append(f"{path.name}: --sc-{kind}-{name} fallback {px}px != {scales[kind].get(name)}")
        for name, px in re.findall(r"var\(--r-(sm|md|lg),\s*(\d+)px\)", text):
            if ui_tokens.RADIUS[name] != int(px):
                drift.append(f"{path.name}: --r-{name} fallback {px}px != {ui_tokens.RADIUS[name]}")
    assert not drift, drift


def test_page_stylesheets_have_no_off_scale_control_radii():
    """5-9px radii are drift: use --sc-radius-*. 0-4px hairlines (tracks, marks) stay literal (#708)."""
    import pathlib

    src = pathlib.Path(portal.__file__).parent
    allowed = set(ui_tokens.RADIUS.values())
    bad = []
    for name in ("portal_page_css.py", "portal_page_live_css.py"):
        for no, line in enumerate((src / name).read_text(encoding="utf-8").splitlines(), 1):
            for px in re.findall(r"border-radius:\s*(\d+)px", line):
                if int(px) > 4 and int(px) not in allowed:
                    bad.append(f"{name}:{no} {px}px")
    assert not bad, bad


def test_gtk_snapping_leaves_fractional_lengths_alone_and_snaps_every_radius_corner():
    # "1.5px" must not have its fractional digits read as a whole "5px" and snapped to "1.4px".
    assert ui_tokens.snap_gtk_spacing(b"a{padding: 1.5px 6px; margin-left: 5.5px}") == \
        b"a{padding: 1.5px 4px; margin-left: 5.5px}".replace(b"4px", f"{ui_tokens.snap_space(6)}px".encode())
    # A multi-corner radius is snapped on every corner, not only the first.
    out = ui_tokens.snap_gtk_radii(b"a{border-radius: 5px 7px 30px 0px}")
    assert out == f"a{{border-radius: {ui_tokens.snap(5)}px {ui_tokens.snap(7)}px {ui_tokens.snap(30)}px 0px}}".encode()
