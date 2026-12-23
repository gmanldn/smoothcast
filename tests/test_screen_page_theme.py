"""Screen and dashboard colours share the web room's semantic token system (#525)."""
from __future__ import annotations

from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import design_tokens
import portal_screen_page


def test_screen_page_serves_shared_dark_light_and_high_contrast_tokens():
    html = portal_screen_page.screen_page().decode("utf-8")
    assert "/*TOKENS*/" not in html
    assert 'content="dark light"' in html
    assert "@media(prefers-color-scheme:light)" in html
    assert "@media(prefers-contrast:more)" in html
    for scheme in ("dark", "light"):
        colors = design_tokens.SCHEMES[scheme]
        assert f"--bg:{colors['bg']}" in html
        assert f"--card:{colors['card']}" in html
        assert f"--text:{colors['text']}" in html
        assert f"--accent:var(--sc-user-accent-{scheme}, {colors['accent']})" in html
        assert f"--on-accent:var(--sc-user-on-accent-{scheme}, {colors['on_accent']})" in html
        assert design_tokens.contrast_ratio(colors["text"], colors["bg"]) >= 4.5
        assert design_tokens.contrast_ratio(colors["on_accent"], colors["accent"]) >= 4.5


def _literal_css_colours(css: str) -> list[str]:
    """Inspect declaration values, not selector IDs or issue-number comments.

    This generated stylesheet has ordinary flat declaration blocks nested in
    @media rules. Search all values, including shorthand and gradient stops.
    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    values = (
        declaration.partition(":")[2]
        for block in re.findall(r"\{([^{}]*)\}", css)
        for declaration in block.split(";")
        if ":" in declaration
    )
    return [
        match
        for value in values
        for match in re.findall(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{4}|[0-9a-fA-F]{3})\b", value)
    ]


def test_screen_css_has_no_independent_literal_palette():
    html = portal_screen_page.screen_page().decode("utf-8")
    css = html.split("<style>", 1)[1].split("</style>", 1)[0]
    assert ":root{--bg:" in css
    # The only literal colour values are inside design_tokens.css().
    token_end = css.index("@media(prefers-contrast:more) and (prefers-color-scheme:light)")
    body = css[css.index("}}", token_end) + 2:]
    assert not _literal_css_colours(body), "Use shared semantic colour tokens"
    assert "var(--accent)" in body and "var(--text)" in body
    assert "var(--qr-paper)" in body
    assert "--qr-paper:#ffffff" in css.lower()  # tokens are emitted as uppercase hex
    assert "--ink:" not in body and "--mut:" not in body


def test_screen_dashboard_panel_reuses_host_room_tokens():
    panel = portal_screen_page.panel_html()
    assert "background:var(--input)" in panel
    assert "border:1px solid var(--border)" in panel
    assert "color:var(--danger)" in panel
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", panel.split("</style>", 1)[0])


def test_screen_palette_has_no_credential_or_network_side_effects():
    # GTK-free generation; private state is never inserted into the page markup.
    html = portal_screen_page.screen_page()
    assert b"<script>" in html and b"__MIMES__" not in html
    assert b"localStorage.getItem" in html
    assert b"sc_portal_session=" not in html

def test_theme_colour_audit_distinguishes_numeric_ids_from_literal_values():
    assert not _literal_css_colours("#420{display:block}")
    assert not _literal_css_colours("#fff{background:var(--card)}")
    assert not _literal_css_colours("/* Issue #420 */ .screen{color:var(--text)}")
    assert _literal_css_colours(".screen{background: #123abc;}") == ["#123abc"]
    assert _literal_css_colours(".screen{border:1px solid #fff;}") == ["#fff"]
    assert _literal_css_colours(".screen{background:linear-gradient(#1234,#12345678)}") == [
        "#1234", "#12345678",
    ]
    assert _literal_css_colours("@media(prefers-color-scheme:light){.screen{color:#abc}}") == ["#abc"]


def test_video_overlay_has_theme_independent_readable_colours():
    for scheme in design_tokens.SCHEMES.values():
        assert design_tokens.contrast_ratio(scheme["media_text"], scheme["media_surface"]) >= 4.5
    assert design_tokens.FORCED["media_text"] == "CanvasText"
    assert design_tokens.FORCED["media_surface"] == "Canvas"
    html = portal_screen_page.screen_page().decode("utf-8")
    for selector in ("#hud", "#banner"):
        rule = re.search(re.escape(selector) + r"\{([^}]+)\}", html).group(1)
        assert "background:var(--media-surface)" in rule
        assert "color:var(--media-text)" in rule
    declarations = re.search(r"#hud \.meta\{([^}]+)\}", html).group(1)
    properties = dict(item.split(":", 1) for item in declarations.split(";") if item)
    assert properties["display"] == "flex"
    assert properties["justify-content"] == "space-between"
    assert properties["gap"] == "var(--sc-space-md)"
    assert properties["color"] == "var(--media-text)"
    assert "--sc-space-md:12px;" in html


def test_screen_controls_remain_reachable_on_short_or_narrow_viewports():
    html = portal_screen_page.screen_page().decode("utf-8")
    assert "align-items:safe center;overflow:auto" in html
    assert "#tools.hide:focus-within{opacity:1;pointer-events:auto}" in html
    assert "@media(max-width:600px)" in html
    assert "@media(prefers-reduced-motion:reduce){#hud,#tools,.home-link,.screen-version{transition:none}}" in html


def test_screen_page_uses_shared_web_tokens():
    import portal_screen_page
    html = portal_screen_page.screen_page().decode()
    assert "--sc-radius-lg:" in html and "--sc-font-family:" in html
    assert "var(--sc-radius-lg)" in html and "var(--sc-radius-md)" in html
    assert "/*TOKENS*/" not in html


def test_screen_honours_persisted_reduce_motion_before_paint_and_across_tabs():
    import shutil
    import subprocess

    import pytest
    import portal_reduce_motion as motion

    html = portal_screen_page.screen_page().decode()
    marker = '<script id="scScreenMotion">'
    assert marker in html and html.index(marker) < html.index("<style>")
    assert f"html[{motion.ATTRIBUTE}] .bars i,html[{motion.ATTRIBUTE}] .dot{{animation:none}}" in html
    assert (f"html[{motion.ATTRIBUTE}] #hud,html[{motion.ATTRIBUTE}] #tools,"
            f"html[{motion.ATTRIBUTE}] .home-link,html[{motion.ATTRIBUTE}] .screen-version"
            "{transition:none}") in html
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    script = html.split(marker, 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let preference="1",denied=false,reads=0;
const attrs=new Set(),handlers={};
const localStorage={getItem(key){assert.equal(key,"__KEY__");reads++;
  if(denied)throw Error("denied");return preference}};
const document={documentElement:{setAttribute(key,value){attrs.add(key)},
  removeAttribute(key){attrs.delete(key)}}};
const window={addEventListener(name,fn){handlers[name]=fn}};
const attr="__ATTR__";
const update=(key,area=localStorage)=>handlers.storage({key,storageArea:area});
""".replace("__KEY__", motion.PREFERENCE_KEY).replace("__ATTR__", motion.ATTRIBUTE)
    checks = r"""
assert.equal(attrs.has(attr),true);
preference="0";update("__KEY__");assert.equal(attrs.has(attr),false);
preference="1";update("other");assert.equal(attrs.has(attr),false);
update("__KEY__",{});assert.equal(attrs.has(attr),false);
update("__KEY__");assert.equal(attrs.has(attr),true);
denied=true;update("__KEY__");assert.equal(attrs.has(attr),true);
denied=false;preference="invalid";update("__KEY__");assert.equal(attrs.has(attr),false);
preference="1";update("__KEY__");assert.equal(attrs.has(attr),true);
preference=null;update(null);assert.equal(attrs.has(attr),false);
assert.equal(reads,7);
""".replace("__KEY__", motion.PREFERENCE_KEY)
    subprocess.run(["node", "-"], input=harness + script + checks, text=True, check=True, timeout=10)
    # An unavailable storage API must not stop the standalone page boot.
    denied = harness.replace('denied=false', 'denied=true')
    subprocess.run(["node", "-"], input=denied + script + "\nassert.equal(attrs.size,0);",
                   text=True, check=True, timeout=10)


def test_standalone_buttons_reuse_one_canonical_role_stylesheet():
    import portal
    import ui_tokens

    css = portal_screen_page.STANDALONE_BUTTON_CSS
    html = portal_screen_page.screen_page().decode()
    assert css in html and "/*STANDALONE_BUTTONS*/" not in html
    assert "/*STANDALONE_BUTTONS*/" in portal._NODES_HTML
    assert '.replace("/*STANDALONE_BUTTONS*/", portal_screen_page.STANDALONE_BUTTON_CSS)' in Path(portal.__file__).read_text()
    assert not _literal_css_colours(css)
    assert "linear-gradient(135deg,var(--entry-fill),var(--entry-fill-end))" in css
    assert "linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to))" in css
    assert ":is(button.ghost,.home-link,.home-btn,.update-btn)" in css
    assert "border-radius:var(--sc-radius-button)" in css
    assert ui_tokens.BUTTON_RADIUS == 12
    assert "outline:3px solid var(--button-focus)" in css
    assert "background:var(--button-disabled);color:var(--button-disabled-text)" in css
    assert "forced-colors:active" in css and "prefers-reduced-motion:reduce" in css
    assert "html[data-sc-reduce-motion]" in css
    assert not re.search(r"(?:display|visibility|pointer-events)\s*:", css)
    for scheme in design_tokens.SCHEMES.values():
        assert design_tokens.contrast_ratio(scheme["entry_text"], scheme["entry_fill_end"]) >= 7
        assert design_tokens.contrast_ratio(scheme["button_glass_text"], scheme["button_glass_to"]) >= 7
