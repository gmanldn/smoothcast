"""Design tokens for the web remote (issue #447, slice 1). GTK-free.

One branded semantic palette per scheme. The light values follow
the browser's ``prefers-color-scheme``, and ``prefers-contrast: more`` pushes
secondary text and borders to full contrast. ``contrast_ratio`` is the WCAG 2.x
formula, used by tests to keep every text pair readable.
"""
from __future__ import annotations

import accent

DARK = {
    "bg": "#141A21",
    "card": "#202830",
    "text": "#F4F7FB",
    "muted": "#BEC9D3",
    "dim": "#A5B3C1",
    "accent": "#32CFDB",
    "on_accent": "#102128",
    "input": "#171F27",
    "border": "#7E8C99",
    "line": "#FFFFFF20",
    "chip_line": "#FFFFFF24",
    "header_line": "#536170",
    "secondary": "#303B45",
    "on_secondary": "#F4F7FB",
    "danger": "#FFB4A9",
    "warn": "#F5C451",
    "ok": "#7EE0A2",
    "info": "#8FC7FF",
    "focus": "#FFD166",
    "vote": "#243B45",
    "vote_line": "#32CFDB66",
    "on_vote": "#E0F3F5",
    "vote_on": "#245A6C",
    "nav": "#202830",
    "nav_outline": "#87BCE8",
    "entry_outline": "#42A6FF",
    "nav_active": "#B4DAFA",
    "nav_selected": "#24394A",
    "nav_hover": "#303B45",
    "on_nav": "#F4F7FB",
    "qr_paper": "#FFFFFF",
    "media_surface": "#141A21",
    "media_text": "#F4F7FB",
    "scrim": "#000B",
    "shadow": "#0002",
    "avatar_text": "#08101A",
    "boot_bg": "#111B25",
    "boot_glow_from": "#1E3948",
    "boot_glow_to": "#36404D",
    "boot_title": "#FFFFFF",
    "boot_text": "#D6E3EB",
}
LIGHT = {
    "bg": "#F5F7F8",
    "card": "#FFFFFF",
    "text": "#0B1220",
    "muted": "#475569",
    "dim": "#52637B",
    "accent": "#006B78",
    "on_accent": "#FFFFFF",
    "input": "#EDF1F3",
    "border": "#64748B",
    "line": "#0F172A1A",
    "chip_line": "#0F172A1F",
    "header_line": "#CBD5E1",
    "secondary": "#E1E7EB",
    "on_secondary": "#18263A",
    "danger": "#B42318",
    "warn": "#8A5A00",
    "ok": "#1B7A3A",
    "info": "#0B5CAD",
    "focus": "#9A490A",
    "vote": "#DBEAFE",
    "vote_line": "#12639766",
    "on_vote": "#153D62",
    "vote_on": "#126397",
    "nav": "#E1E7EB",
    "nav_outline": "#376B99",
    "entry_outline": "#1469BC",
    "nav_active": "#174B7A",
    "nav_selected": "#DCEBF8",
    "nav_hover": "#D4E0E4",
    "on_nav": "#18263A",
    "qr_paper": "#FFFFFF",
    "media_surface": "#0B1220",
    "media_text": "#F4F7FB",
    "scrim": "#000B",
    "shadow": "#0F172A1A",
    "avatar_text": "#08101A",
    "boot_bg": "#111B25",
    "boot_glow_from": "#1E3948",
    "boot_glow_to": "#36404D",
    "boot_title": "#FFFFFF",
    "boot_text": "#D6E3EB",
}
# Cinematic media surfaces intentionally retain their dark palette in both schemes.
# Decorative imagery is suppressed when the user requests higher contrast.
_CINEMATIC = {
    "scene_bg": "#111B25",
    "scene_card": "#17232D",
    "scene_text": "#F2F7FF",
    "scene_muted": "#D8E7F8",
    "scene_ink": "#0B141D",
    "scene_glow": "#2B758A",
    "scene_track": "#B8D8FA",
    "scene_accent": "#58D2DB",
    "scene_accent_end": "#97D4D9",
    "scene_status": "#EEF5FF",
    "scene_hint": "#B8CDE3",
    "scene_button": "#12273C",
    "scene_button_text": "#E5F0FF",
    "scene_border": "#8297A6",
    "scene_panel_border": "#91B5D5",
    "scene_panel": "#18252E",
    "scene_panel_text": "#D4E3F4",
    "scene_link": "#A7D9FB",
}
# The room masthead keeps the owner-approved emblem blues in both schemes (#5138);
# the literals live here so the served stylesheet only references tokens.
_MASTHEAD = {"brand_mark_from": "#153B65", "brand_mark_to": "#102237",
             "brand_mark_edge": "#387CBA", "brand_mark_glow": "#2764F526"}
# Inviting entry actions use a fixed brand pair, independent of user accent.
_ROOM_GLOW = {"dark": "#6FE08F", "light": "#1F9A4F"}
# The splash remains cinematic in both schemes. Rebrand these semantic roles
# independently of user accent and ordinary pane-title glow.
_CINEMATIC.update(scene_wordmark=_ROOM_GLOW["dark"], scene_wordmark_halo=DARK["entry_outline"])
# Signature Sweep / Electric Glass (owner approval #8595). The brighter
# blue endpoint preserves the existing 7:1 contrast requirement.
_ENTRY_ACTION = {"entry_fill": "#24E3ED", "entry_fill_end": "#50ADFF",
                 "entry_text": "#071B2D", "button_glass_from": "#102D49",
                 "button_glass_to": "#153F66", "button_glass_text": "#FFFFFF",
                 "button_glow": "#2685F3", "button_disabled": "#285D8C",
                 "button_disabled_text": "#F4F7FB"}
# Mint Pulse (owner approval #10084): queue voting only, not generic buttons.
_QUEUE_VOTE = {"queue_vote": "#B9F1CA", "queue_vote_on": "#6FE08F",
               "queue_vote_text": "#102D1B", "queue_vote_on_text": "#102D1B",
               "queue_vote_line": "#317746"}
# Ember Glow: explicit negative/destructive actions, not routine navigation.
_EMBER_GLOW = {"negative_fill": "#F0A55C", "negative_fill_end": "#E39342",
               "negative_text": "#2B1408", "negative_line": "#7A3508"}
for _palette in (DARK, LIGHT):
    _palette.update(_EMBER_GLOW)
    _palette.update(_QUEUE_VOTE)
    _palette.update(_ENTRY_ACTION)
    _palette["button_focus"] = "#67DFFF" if _palette is DARK else "#1469BC"
    _palette["room_glow"] = _ROOM_GLOW["dark" if _palette is DARK else "light"]
    _palette.update(_CINEMATIC)
    _palette.update(_MASTHEAD)
SCHEMES = {"dark": DARK, "light": LIGHT}
# Overrides applied on top of the active scheme for prefers-contrast: more.
HIGH_CONTRAST = {"muted": "text", "dim": "text", "border": "text", "header_line": "text",
                 "nav_outline": "text", "nav_active": "text"}
# forced-colors: active (Windows contrast themes) hands colour choice to the user's
# palette, so every surface/text pair maps to a CSS system colour pair that the OS
# guarantees readable. QR paper, scrim, shadow and avatar text stay literal.
FORCED = {
    "bg": "Canvas", "card": "Canvas", "text": "CanvasText", "muted": "CanvasText",
    "dim": "CanvasText", "accent": "Highlight", "on_accent": "HighlightText",
    "input": "Field", "border": "ButtonBorder", "line": "ButtonBorder",
    "chip_line": "ButtonBorder", "header_line": "ButtonBorder",
    "secondary": "ButtonFace", "on_secondary": "ButtonText", "danger": "CanvasText",
    "warn": "CanvasText", "ok": "CanvasText", "info": "CanvasText",
    "focus": "Highlight", "vote": "Canvas", "vote_line": "ButtonBorder",
    "on_vote": "CanvasText", "vote_on": "Highlight", "nav": "ButtonFace",
    "nav_hover": "ButtonFace", "on_nav": "ButtonText",
    "nav_outline": "ButtonText", "nav_active": "Highlight", "nav_selected": "ButtonFace",
    "media_surface": "Canvas", "media_text": "CanvasText",
    "scene_bg": "Canvas",
    "scene_card": "Canvas",
    "scene_text": "CanvasText",
    "scene_muted": "CanvasText",
    "scene_ink": "Canvas",
    "scene_glow": "Highlight",
    "scene_wordmark": "CanvasText",
    "scene_wordmark_halo": "Canvas",
    "scene_track": "ButtonBorder",
    "scene_accent": "Highlight",
    "scene_accent_end": "Highlight",
    "scene_status": "CanvasText",
    "scene_hint": "CanvasText",
    "scene_button": "ButtonFace",
    "scene_button_text": "ButtonText",
    "scene_border": "ButtonBorder",
    "scene_panel_border": "ButtonBorder",
    "scene_panel": "Canvas",
    "scene_panel_text": "CanvasText",
    "scene_link": "LinkText",
    "brand_mark_from": "Canvas", "brand_mark_to": "Canvas",
    "brand_mark_edge": "ButtonBorder", "brand_mark_glow": "Canvas",
    "entry_fill": "ButtonFace", "entry_fill_end": "ButtonFace",
    "entry_text": "ButtonText", "entry_outline": "ButtonBorder",
    "button_glass_from": "ButtonFace", "button_glass_to": "ButtonFace",
    "button_glass_text": "ButtonText", "button_glow": "Canvas",
    "button_disabled": "ButtonFace", "button_disabled_text": "GrayText",
    "button_focus": "Highlight",
    "queue_vote": "ButtonFace", "queue_vote_text": "ButtonText",
    "queue_vote_on": "Highlight", "queue_vote_on_text": "HighlightText",
    "queue_vote_line": "ButtonBorder",
    "negative_fill": "ButtonFace", "negative_fill_end": "ButtonFace",
    "negative_text": "ButtonText", "negative_line": "ButtonBorder",
}


# Machine-readable inventory of every palette token (#7785 phase 1). Group is
# explicit so a new token fails the registry test until it is classified.
_TOKEN_GROUPS = {
    "surface": ("bg", "card", "input", "secondary", "vote", "nav", "nav_selected", "nav_hover",
                "media_surface", "qr_paper", "boot_bg"),
    "text": ("text", "muted", "dim", "on_accent", "on_secondary", "on_vote", "on_nav",
             "media_text", "avatar_text", "boot_title", "boot_text"),
    "line": ("border", "line", "chip_line", "header_line", "vote_line", "nav_outline",
             "entry_outline", "nav_active", "focus"),
    "status": ("danger", "warn", "ok", "info", "accent", "vote_on"),
    "effect": ("scrim", "shadow", "room_glow", "boot_glow_from", "boot_glow_to",
               "brand_mark_from", "brand_mark_to", "brand_mark_edge", "brand_mark_glow"),
    "entry": tuple(_ENTRY_ACTION) + ("button_focus",),
    "scene": tuple(_CINEMATIC),
    "queue_vote": tuple(_QUEUE_VOTE),
    "negative": tuple(_EMBER_GLOW),
}


# Named button styles and their foreground/background contrast pairs. This
# inventory is shared by the collective regression contract; tokens remain
# the single source of truth for the actual colours.
BUTTON_STYLES = {
    "Signature Sweep": (("entry_text", "entry_fill"), ("entry_text", "entry_fill_end")),
    "Electric Glass": (("button_glass_text", "button_glass_from"),
                       ("button_glass_text", "button_glass_to")),
    "Mint Pulse": (("queue_vote_text", "queue_vote"),
                   ("queue_vote_on_text", "queue_vote_on")),
    "Ember Glow": (("negative_text", "negative_fill"),
                   ("negative_text", "negative_fill_end")),
}


def token_registry() -> dict[str, dict[str, object]]:
    """Token name -> group, display name, scheme values, overrides and scope."""
    registry: dict[str, dict[str, object]] = {}
    for group, names in _TOKEN_GROUPS.items():
        for name in names:
            registry[name] = {
                "group": group,
                "label": name.replace("_", " ").capitalize(),
                "values": {scheme: values[name] for scheme, values in SCHEMES.items()},
                "high_contrast": HIGH_CONTRAST.get(name),
                "forced_colors": FORCED.get(name),
                "scope": "user-accent" if name in {"accent", "on_accent"} else "fixed",
            }
    return registry


def _vars(values: dict[str, str], scheme: str | None) -> str:
    result = []
    for name, value in values.items():
        css_name = name.replace("_", "-")
        if scheme and name in {"accent", "on_accent"}:
            value = f"var(--sc-user-{css_name}-{scheme}, {value})"
        result.append(f"--{css_name}:{value};")
    return "".join(result)


def web_accents() -> dict[str, dict[str, dict[str, str]]]:
    """Only reviewed preset IDs and readable colours; no untrusted CSS/JS."""
    table: dict[str, dict[str, dict[str, str]]] = {}
    for preset, _label, _colour in accent.PRESETS:
        if preset == accent.DEFAULT_ID:
            table[preset] = {
                scheme: {"accent": values["accent"], "on_accent": values["on_accent"]}
                for scheme, values in SCHEMES.items()
            }
            continue
        colour = accent.accent_hex(preset)
        variants = {}
        for scheme, values in SCHEMES.items():
            # Accent is also used for normal-size links, not just controls.
            # Preserve the preset where possible, but meet AA on every surface.
            target = "#ffffff" if scheme == "dark" else "#000000"
            for fraction in range(101):
                candidate = accent.mix(colour, target, fraction / 100)
                on_accent = accent.text_on(candidate)
                if contrast_ratio(candidate, on_accent) < 4.5:
                    on_accent = max(("#000000", "#ffffff"),
                                    key=lambda text: contrast_ratio(candidate, text))
                if (contrast_ratio(candidate, on_accent) >= 4.5
                        and all(contrast_ratio(candidate, values[surface]) >= 4.5
                                for surface in ("bg", "card", "input"))):
                    break
            variants[scheme] = {"accent": candidate, "on_accent": on_accent}
        table[preset] = variants
    return table



# The portal embeds the token stylesheet before its base component rules.
# Scope the Home treatment tightly so it also works in the shared stylesheet.
_HOME_CSS = """
#dashboard #homePanel #playback {
    padding: clamp(16px, 4vw, 32px);
    border: 1px solid var(--header-line);
    border-radius: 24px;
    background-color: var(--card);
}
#dashboard #homePanel #playback #title.big {
    margin-block: 0.45em 0.2em;
    font-size: clamp(1.65rem, 4vw, 2.75rem);
    line-height: 1.08;
    letter-spacing: -0.035em;
    text-wrap: balance;
}
#dashboard #homePanel #playback .row {
    font-variant-numeric: tabular-nums;
}
#dashboard #homePanel #playback .actions button[data-action="play_pause"] {
    min-height: 48px;
    font-weight: 750;
}
#dashboard #homePanel #quickCastCard {
    padding: 16px clamp(14px, 4vw, 24px);
    border: 1px solid var(--header-line);
    border-radius: 18px;
}
#dashboard #homePanel #glance {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
}
#dashboard #homePanel #glance .glance-tile {
    border-radius: 14px;
    background: var(--input);
}
#dashboard #homePanel .home-actions .home-action {
    min-height: 48px;
    border-radius: 14px;
    background: var(--card);
}
#dashboard #homePanel .home-actions .home-action:hover {
    border-color: var(--accent);
    background: var(--input);
}
@media (max-width: 480px) {
    #dashboard #homePanel #glance {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    #dashboard #homePanel #glance .glance-tile:first-child {
        grid-column: 1 / -1;
    }
}
@media (prefers-contrast: no-preference) and (forced-colors: none) {
    #dashboard #homePanel #playback {
        background-image: radial-gradient(ellipse at 96% 0%,
            color-mix(in srgb, var(--accent) 13%, transparent), transparent 64%);
        box-shadow: 0 16px 48px var(--shadow);
    }
}
@media (prefers-contrast: more), (forced-colors: active) {
    #dashboard #homePanel #playback {
        background-image: none;
    }
}
"""


def css() -> str:
    """Shared custom properties and token-based room Home styles."""
    high_dark = {name: DARK[source] for name, source in HIGH_CONTRAST.items()}
    high_light = {name: LIGHT[source] for name, source in HIGH_CONTRAST.items()}
    return (":root{" + _vars(DARK, "dark") + "}"
            "@media(prefers-color-scheme:light){:root{" + _vars(LIGHT, "light") + "}}"
            "@media(prefers-contrast:more){:root{" + _vars(high_dark, "dark") + "}}"
            "@media(prefers-contrast:more) and (prefers-color-scheme:light){:root{" + _vars(high_light, "light") + "}}"
            + _HOME_CSS
            + "@media(forced-colors:active){:root{" + _vars(FORCED, None) + "}}")


def _channel(value: int) -> float:
    s = value / 255
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def luminance(color: str) -> float:
    c = color.lstrip("#")
    r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG 2.x contrast of two opaque ``#rrggbb`` colours (alpha digits are ignored)."""
    a, b = luminance(foreground), luminance(background)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)
