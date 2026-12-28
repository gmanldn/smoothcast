"""Web remote design tokens (#447): shared brand, light and high contrast readable."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import design_tokens as dt
import portal

TEXT_PAIRS = [("text", "bg"), ("text", "card"), ("muted", "card"), ("muted", "bg"), ("dim", "card"),
              ("dim", "bg"), ("danger", "card"), ("on_accent", "accent"), ("on_secondary", "secondary"),
              ("on_vote", "vote"), ("on_nav", "nav"), ("on_nav", "nav_hover"), ("text", "input")]
UI_PAIRS = [("focus", "bg"), ("focus", "card"), ("border", "card"), ("border", "bg"), ("accent", "card")]


def test_schemes_define_the_same_tokens():
    assert set(dt.DARK) == set(dt.LIGHT)


def test_dark_values_match_smoothcast_brand():
    golden = {"bg": "#141A21", "card": "#202830", "accent": "#32CFDB", "muted": "#BEC9D3",
              "text": "#F4F7FB", "input": "#171F27", "danger": "#FFB4A9", "focus": "#FFD166"}
    assert {k: dt.DARK[k] for k in golden} == golden


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_text_pairs_meet_wcag_aa(scheme):
    colours = dt.SCHEMES[scheme]
    for fg, bg in TEXT_PAIRS:
        assert dt.contrast_ratio(colours[fg], colours[bg]) >= 4.5, (scheme, fg, bg)
    for fg, bg in UI_PAIRS:
        assert dt.contrast_ratio(colours[fg], colours[bg]) >= 3.0, (scheme, fg, bg)


def test_contrast_formula_matches_known_values():
    assert dt.contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    assert dt.contrast_ratio("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


def test_high_contrast_uses_full_text_colour():
    css = dt.css()
    assert "@media(prefers-contrast:more)" in css
    assert f"--muted:{dt.DARK['text']}" in css and f"--muted:{dt.LIGHT['text']}" in css


def test_served_page_follows_light_dark_and_contrast_preferences():
    html = portal._HTML
    assert "/*TOKENS*/" not in html
    assert "@media(prefers-color-scheme:light)" in html
    assert "@media(prefers-contrast:more)" in html
    style = html[html.index("<style>"):html.index("</style>")]
    root_end = style.index("@media(prefers-contrast:more) and (prefers-color-scheme:light)")
    rest = style[style.index("}}", root_end) + 2:]
    # CSS comments cannot apply colour, so the literal-colour rule is checked
    # against declarations only; issue references such as /* #5490 */ are not colours.
    declarations = re.sub(r"/\*.*?\*/", "", rest, flags=re.DOTALL)
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b", declarations) == [], "hard-coded colour outside the token block"
    assert "button.secondary{background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text)" in style


def test_forced_colors_maps_every_surface_to_system_colours():
    css = dt.css()
    block = css[css.index("@media(forced-colors:active)"):]
    assert "#" not in block, "forced-colors must use system colours only"
    assert "--sc-user" not in block, "a custom accent must not override the user's palette"
    assert "--bg:Canvas;" in block and "--text:CanvasText;" in block
    assert "--accent:Highlight;--on-accent:HighlightText;" in block
    # every override names a real token, and text/surface pairs stay paired
    assert set(dt.FORCED) <= set(dt.DARK)
    assert dt.FORCED["on_secondary"] == "ButtonText" and dt.FORCED["secondary"] == "ButtonFace"
    assert dt.FORCED["on_nav"] == "ButtonText" and dt.FORCED["nav_hover"] == "ButtonFace"
    assert dt.FORCED["on_accent"] == "HighlightText" and dt.FORCED["accent"] == "Highlight"


def test_both_pages_serve_forced_colors_support():
    import portal_screen_page
    assert "@media(forced-colors:active)" in portal._HTML
    assert "@media(forced-colors:active)" in portal_screen_page.screen_page().decode()


def test_dark_gtk_and_web_tokens_golden_parity():
    """#525 acceptance: golden parity test connecting dark GTK colors and web tokens."""
    import accent
    import ui_theme
    assert dt.DARK["bg"] == "#141A21"
    assert dt.DARK["card"] == "#202830"
    assert dt.DARK["text"] == "#F4F7FB"
    default_accent = accent.accent_hex(accent.DEFAULT_ID)
    assert default_accent == "#79baff"
    web_presets = dt.web_accents()
    for pid, _lbl, _hex in accent.PRESETS:
        assert pid in web_presets
        assert "dark" in web_presets[pid] and "light" in web_presets[pid]
    css_str = ui_theme.CSS.decode("utf-8")
    assert "@card_bg_color" in css_str
    assert "@card_fg_color" in css_str
    assert "@accent_bg_color" in css_str
    assert "@accent_fg_color" in css_str


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_custom_accent_presets_meet_text_contrast_on_room_surfaces(scheme):
    colours = dt.SCHEMES[scheme]
    for preset, variants in dt.web_accents().items():
        pair = variants[scheme]
        assert dt.contrast_ratio(pair["on_accent"], pair["accent"]) >= 4.5, (preset, scheme)
        for surface in ("bg", "card", "input"):
            assert dt.contrast_ratio(pair["accent"], colours[surface]) >= 4.5, (preset, scheme, surface)


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_brand_primary_and_selected_vote_contrast(scheme):
    colours = dt.SCHEMES[scheme]
    for surface in ("bg", "card", "input"):
        assert dt.contrast_ratio(colours["accent"], colours[surface]) >= 4.5
    assert dt.contrast_ratio("#ffffff", colours["vote_on"]) >= 4.5


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_cinematic_text_and_controls_meet_contrast_contract(scheme):
    colours = dt.SCHEMES[scheme]
    for fg, bg in (
        ("scene_text", "scene_bg"), ("scene_muted", "scene_card"),
        ("scene_status", "scene_bg"), ("scene_hint", "scene_bg"),
        ("scene_button_text", "scene_button"), ("scene_panel_text", "scene_panel"),
        ("scene_link", "scene_panel"),
    ):
        assert dt.contrast_ratio(colours[fg], colours[bg]) >= 4.5, (fg, bg)
    assert all(name in dt.FORCED for name in colours if name.startswith("scene_"))


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_navigation_blue_outline_is_visible_and_selected_label_readable(scheme):
    colours = dt.SCHEMES[scheme]
    for surface in ("bg", "nav", "nav_hover"):
        assert dt.contrast_ratio(colours["nav_outline"], colours[surface]) >= 3
    assert dt.contrast_ratio(colours["nav_active"], colours["nav_selected"]) >= 4.5
    assert {"nav_outline", "nav_active", "nav_selected"} <= dt.FORCED.keys()


def test_all_navigation_tabs_have_tokenised_outline():
    import portal_page_css

    css = portal_page_css.CSS
    assert re.search(r'#dashboard nav a\{[^}]*border:1px solid var\(--nav-outline\)', css)
    assert re.search(r'#dashboard nav a\[aria-current="page"\]\{[^}]*border-color:var\(--nav-active\)', css)

@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_entry_action_palette_is_legible_and_outlined(scheme):
    colours = dt.SCHEMES[scheme]
    for fill in ("entry_fill", "entry_fill_end"):
        assert dt.contrast_ratio(colours["entry_text"], colours[fill]) >= 7
    for surface in ("bg", "card", "input"):
        assert dt.contrast_ratio(colours["entry_outline"], colours[surface]) >= 3
    assert dt.FORCED["entry_fill"] == dt.FORCED["entry_fill_end"] == "ButtonFace"
    assert dt.FORCED["entry_text"] == "ButtonText"
    assert dt.FORCED["entry_outline"] == "ButtonBorder"


def test_token_registry_classifies_every_palette_token_once():
    """#7785: a new colour token must be registered with a group before it ships."""
    listed = [n for names in dt._TOKEN_GROUPS.values() for n in names]
    assert len(listed) == len(set(listed)), "token registered in two groups"
    assert set(listed) == set(dt.DARK) == set(dt.LIGHT)
    registry = dt.token_registry()
    for name, meta in registry.items():
        assert meta["values"] == {"dark": dt.DARK[name], "light": dt.LIGHT[name]}
        assert meta["group"] and meta["label"]
    assert registry["accent"]["scope"] == "user-accent"
    assert registry["muted"]["high_contrast"] == "text"


def test_named_button_style_inventory():
    assert dt.BUTTON_STYLES == {
        "Signature Sweep": (("entry_text", "entry_fill"), ("entry_text", "entry_fill_end")),
        "Electric Glass": (("button_glass_text", "button_glass_from"),
                           ("button_glass_text", "button_glass_to")),
        "Mint Pulse": (("queue_vote_text", "queue_vote"),
                       ("queue_vote_on_text", "queue_vote_on")),
        "Ember Glow": (("negative_text", "negative_fill"),
                       ("negative_text", "negative_fill_end")),
    }


@pytest.mark.parametrize("scheme", ["dark", "light"])
@pytest.mark.parametrize("style", tuple(dt.BUTTON_STYLES))
def test_collective_button_style_contrast(scheme, style):
    colours = dt.SCHEMES[scheme]
    registry = dt.token_registry()
    for foreground, background in dt.BUTTON_STYLES[style]:
        assert dt.contrast_ratio(colours[foreground], colours[background]) >= 7
        assert registry[foreground]["scope"] == registry[background]["scope"] == "fixed"
        assert foreground in dt.FORCED and background in dt.FORCED


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_signature_sweep_and_electric_glass_button_contrast(scheme):
    c = dt.SCHEMES[scheme]
    assert c["entry_fill"] == "#24E3ED" and c["entry_fill_end"] == "#50ADFF"
    assert c["entry_text"] == "#071B2D"
    assert c["button_glass_from"] == "#102D49" and c["button_glass_to"] == "#153F66"
    for endpoint in ("button_glass_from", "button_glass_to"):
        assert dt.contrast_ratio(c["button_glass_text"], c[endpoint]) >= 7
    assert c["button_disabled"] == "#285D8C"  # muted but recognisably blue
    assert dt.contrast_ratio(c["button_disabled_text"], c["button_disabled"]) >= 4.5
    for surface in ("bg", "card", "input"):
        assert dt.contrast_ratio(c["button_focus"], c[surface]) >= 3
    assert dt.FORCED["button_focus"] == "Highlight"
    assert dt.FORCED["button_disabled_text"] == "GrayText"
    assert dt.FORCED["button_glass_from"] == dt.FORCED["button_glass_to"] == "ButtonFace"
    assert dt.FORCED["button_glass_text"] == "ButtonText"


def test_shared_button_radius_and_motion_cascade():
    from portal_page_css import CSS as base_css
    from portal_page_finish_css import CSS as finish_css

    # The later generic typography rule must not reset the shared radius.
    assert "button{border-radius:var(--sc-radius-button);font-weight:680}" in base_css
    assert "button{border-radius:var(--sc-radius-sm);font-weight:680}" not in base_css
    active = "button:active:not(:disabled)"
    assert base_css.index(active + "{transform:scale(.98)}") < base_css.index(
        "@media(prefers-reduced-motion:reduce){" + active + "{transform:none}}")
    assert "html[data-sc-reduce-motion] " + active + "{transform:none}" in base_css
    assert "button:hover:not(:disabled)," + active + "{filter:none;box-shadow:none}" in base_css
    assert 'html[data-sc-reduce-motion] #dashboard :is([data-entry-action]' in finish_css
    assert 'html[data-sc-reduce-motion] #localFileRecovery [data-entry-action]:active' in finish_css
    assert "#playback .np-secondary button{min-height:44px;background:transparent" not in base_css


def test_native_file_picker_uses_shared_secondary_palette():
    from portal_page_css import CSS

    rule = re.search(r'input\[type="file"\]::file-selector-button\{([^}]+)\}', CSS)
    assert rule
    assert "border-radius:var(--sc-radius-button)" in rule.group(1)
    assert "linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to))" in rule.group(1)
    assert "color:var(--button-glass-text)" in rule.group(1)
    assert 'input[type="file"]:disabled::file-selector-button{background:var(--button-disabled);color:var(--button-disabled-text)' in CSS
    assert 'input[type="file"]::file-selector-button{background:var(--button-glass-from);filter:none}' in CSS
    assert '#queuePanel #uploadCard #videoFile::file-selector-button{display:none}' in CSS


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_queue_vote_green_palette_is_fixed_and_readable(scheme):
    colours = dt.SCHEMES[scheme]
    assert colours["queue_vote"] == "#B9F1CA"
    assert colours["queue_vote_on"] == "#6FE08F"
    for fg, bg in (("queue_vote_text", "queue_vote"),
                   ("queue_vote_on_text", "queue_vote_on")):
        assert dt.contrast_ratio(colours[fg], colours[bg]) >= 7
    assert dt.contrast_ratio(colours["queue_vote_line"], colours["queue_vote"]) >= 3
    assert dt.FORCED["queue_vote"] == "ButtonFace"
    assert dt.FORCED["queue_vote_text"] == "ButtonText"
    assert dt.FORCED["queue_vote_on"] == "Highlight"
    assert dt.FORCED["queue_vote_on_text"] == "HighlightText"


def test_queue_vote_green_is_scoped_to_queue_buttons():
    from portal_page_css import CSS

    assert re.search(r'#queuePanel \.queue-actions button\.vote\{background:var\(--queue-vote\);border:1px solid var\(--queue-vote-line\);color:var\(--queue-vote-text\)\}', CSS)
    assert re.search(r'#queuePanel \.queue-actions button\.vote\.on\{background:var\(--queue-vote-on\);color:var\(--queue-vote-on-text\)\}', CSS)
    assert ".vote{background:var(--vote);" in CSS


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_ember_glow_exact_palette_and_outline(scheme):
    colours = dt.SCHEMES[scheme]
    assert colours["negative_fill"] == "#F0A55C"
    assert colours["negative_fill_end"] == "#E39342"
    assert colours["negative_text"] == "#2B1408"
    assert colours["negative_line"] == "#7A3508"
    for fill in ("negative_fill", "negative_fill_end"):
        assert dt.contrast_ratio(colours["negative_text"], colours[fill]) >= 7
        assert dt.contrast_ratio(colours["negative_line"], colours[fill]) >= 3
        assert dt.FORCED[fill] == "ButtonFace"
    assert dt.FORCED["negative_text"] == "ButtonText"
    assert dt.FORCED["negative_line"] == "ButtonBorder"
