"""Shared visual tokens consumed by the GTK app and browser room (#708).

Colour roles are shared while their values remain platform-owned: libadwaita
on GTK and the accessible, user-accent-aware palette in ``design_tokens`` on
the web. Geometry and type scales are emitted as browser custom properties
and concrete GTK CSS values.
"""
from __future__ import annotations

import re
from html import escape

RADIUS = {"sm": 10, "md": 14, "lg": 22, "pill": 999}
# Action radius is explicit, without changing legacy GTK geometry snapping.
BUTTON_RADIUS = 12
SPACING = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 22}
TYPE = {"body": "16px", "caption": ".9em", "eyebrow": ".8em", "hero": "1.65rem"}
FONT_FAMILY = 'system-ui,-apple-system,"Segoe UI Variable Text","Segoe UI",sans-serif'
# A semantic palette bridge keeps component intent common while preserving
# each platform's contrast and user appearance controls.
COLOR = {
    "surface": {"gtk": "@card_bg_color", "web": "--card"},
    "text": {"gtk": "@card_fg_color", "web": "--text"},
    "accent": {"gtk": "@accent_color", "web": "--accent"},
    "danger": {"gtk": "@error_color", "web": "--danger"},
}
ROOM_GLANCE_FIELDS = (
    {"key": "now_playing", "label": "Now playing", "web_id": "glanceTitle",
     "initial": "Nothing playing", "gtk_slot": "hero"},
    {"key": "target", "label": "Selected target", "web_id": "glanceWhere",
     "initial": "No TV or speaker yet", "gtk_slot": "summary",
     "gtk_initial": "No screen selected"},
    {"key": "next", "label": "Up next", "web_id": "glanceQueue",
     "initial": "Nothing waiting", "gtk_slot": "summary",
     "gtk_initial": "Nothing waiting", "href": "#queuePanel",
     "aria_label": "Open Up Next queue"},
    {"key": "people", "label": "People here", "web_id": "glanceWho",
     "initial": "Just you", "gtk_slot": "summary", "gtk_initial": "Just you"},
)
# Room sections on both surfaces (#708). ``web`` is the browser panel id, ``gtk`` the
# panel key; None means the surface lacks it, which must be a stated gap.
ROOM_SECTIONS = (
    {"key": "home", "label": "Live", "icon": "go-home-symbolic", "web": "homePanel", "gtk": None, "gap": "GTK opens on the queue tab, no separate live panel"},
    {"key": "projects", "label": "Projects", "icon": "folder-music-symbolic", "web": "projectsPanel", "gtk": None, "gap": "GTK has no named mix project pane"},
    {"key": "queue", "label": "Queue", "icon": "view-list-symbolic", "web": "queuePanel", "gtk": "queue"},
    {"key": "find", "label": "Find", "icon": "system-search-symbolic", "web": "findPanel", "gtk": None, "gap": "GTK searches from the queue toolbar, no Find tab"},
    {"key": "media", "label": "Media", "icon": "folder-videos-symbolic", "web": "mediaPanel", "gtk": None, "gap": "GTK has no pooled media view; it plays from the queue and Find"},
    {"key": "audio", "label": "Audio", "icon": "audio-volume-high-symbolic", "web": "audioPanel", "gtk": None, "gap": "GTK keeps audio in Preferences and Cast Control, no Audio tab"},
    {"key": "video", "label": "Video", "icon": "video-display-symbolic", "web": "videoPanel", "gtk": None, "gap": "GTK keeps video in Preferences, no Video tab"},
    {"key": "mesh", "label": "Mesh", "icon": "network-server-symbolic", "web": "meshPanel", "gtk": "room"},
    {"key": "devices", "label": "Devices", "web_label": "Screens", "icon": "video-display-symbolic", "web": "screensPanel", "web_nav": False, "gtk": "devices"},
    {"key": "people", "label": "Room", "icon": "network-workgroup-symbolic", "web": "peoplePanel", "gtk": "room"},
    {"key": "settings", "label": "Settings", "icon": "preferences-system-symbolic", "web": "advancedPanel", "gtk": "settings"},
    {"key": "info", "label": "Info", "icon": "dialog-information-symbolic", "web": None, "gtk": "info", "gap": "browser has no Info pane"},
)
ROOM_GLANCE_LABELS = {item["key"]: item["label"] for item in ROOM_GLANCE_FIELDS}
_STEPS = sorted(v for k, v in RADIUS.items() if k != "pill")


def gtk_panel_tabs() -> tuple[tuple[str, str, str], ...]:
    """GTK panel navigation from the shared room-section model."""
    tabs = []
    seen = set()
    for item in ROOM_SECTIONS:
        key = item["gtk"]
        if key and key not in seen:
            tabs.append((key, item["label"], item["icon"]))
            seen.add(key)
    return tuple(tabs)


# Monochrome marks on a shared 24-unit grid, inheriting the text colour.
_NAV_PATHS = {
    "home": "M8 5l12 7-12 7z",
    "projects": "M3 5h7l2 2h9v12H3zM7 12h10M7 16h7",
    "queue": "M9 6h12M9 12h12M9 18h12M3 6h2M3 12h2M3 18h2",
    "people": "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8M22 21v-2a4 4 0 0 0-3-4M16 3a4 4 0 0 1 0 8",
    "find": "M21 21l-4.5-4.5M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0z",
    "media": "M3 5h18v14H3zM7 5v14M17 5v14M3 10h4M17 10h4M3 14h4M17 14h4",
    "audio": "M4 9v6M8 6v12M12 3v18M16 7v10M20 10v4",
    "video": "M3 5h13v14H3zM16 10l5-3v10l-5-3z",
    "mesh": "M12 7v4M5 17l5-4M19 17l-5-4M12 3a2 2 0 1 0 0 4 2 2 0 0 0 0-4M5 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4M19 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4M12 11a2 2 0 1 0 0 4 2 2 0 0 0 0-4",
    "devices": "M3 4h18v13H3zM12 17v4M8 21h8",
    "settings": "M4 6h16M4 12h16M4 18h16M8 4v4M15 10v4M10 16v4",
}


def _nav_icon(key: str) -> str:
    return ('<svg class="sc-nav-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false" '
            'fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
            f'stroke-linejoin="round"><path d="{_NAV_PATHS[key]}"/></svg>')


def web_room_nav_html() -> str:
    """Generate browser room navigation from the shared room-section model."""
    links = []
    # Browser order is owner-defined; leave the legacy GTK sequence intact.
    order = ("home", "queue", "find", "media", "audio", "video", "people", "mesh", "projects", "devices", "settings")
    sections = {item["key"]: item for item in ROOM_SECTIONS}
    for key in order:
        item = sections[key]
        target = item["web"]
        if not target or item.get("web_nav", True) is False:
            continue
        label = escape(item.get("web_label", item["label"]))
        link_id = ' id="meshNavLink"' if item["key"] == "mesh" else ""
        links.append(f'<a{link_id} href="#{escape(target, quote=True)}" aria-label="{label}" '
                     f'title="{label}">{_nav_icon(key)}<span class="sc-nav-label">{label}</span></a>')
    toggle = ('<button type="button" id="roomRailToggle" class="sc-rail-toggle" '
              'aria-controls="dashboard" aria-expanded="true" '
              'aria-label="Collapse navigation rail" title="Collapse navigation rail">'
              '<svg class="sc-nav-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false" '
              'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
              'stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>'
              '<span class="sc-nav-label">Collapse</span></button>')
    return '<nav aria-label="Jump to room section">' + toggle + "".join(links) + "</nav>"


def web_css() -> str:
    """Return root custom properties for shared geometry, type and colour roles."""
    values = [*( (f"--sc-radius-{name}", f"{value}px") for name, value in RADIUS.items()),
              *( (f"--sc-space-{name}", f"{value}px") for name, value in SPACING.items()),
              *( (f"--sc-type-{name}", value) for name, value in TYPE.items()),
              *( (f"--sc-color-{name}", f"var({value['web']})")
                 for name, value in COLOR.items()),
              ("--sc-radius-button", f"{BUTTON_RADIUS}px"),
              ("--sc-font-family", FONT_FAMILY)]
    return ":root{" + "".join(f"{name}:{value};" for name, value in values) + "}"


def web_glance_html() -> str:
    """Generate the browser glance tiles from the shared room layout model."""
    tiles = []
    for item in ROOM_GLANCE_FIELDS:
        label = escape(item["label"])
        element_id = escape(item["web_id"], quote=True)
        value = escape(item["initial"])
        if "href" in item:
            content = (f'<a id="{element_id}" href="{escape(item["href"], quote=True)}" '
                       f'aria-label="{escape(item["aria_label"], quote=True)}">{value}</a>')
        else:
            content = f'<strong id="{element_id}">{value}</strong>'
        tiles.append(f'<div class="glance-tile"><span class="glance-label">{label}</span>{content}</div>')
    return ('<div id="glance" class="glance" role="group" aria-label="Room at a glance">'
            + "".join(tiles) + "</div>")


def apply_gtk(css: bytes) -> bytes:
    """Apply shared colour roles and scales to matching GTK component rules."""
    for name, value in COLOR.items():
        css = css.replace(f"SC_COLOR({name})".encode(), value["gtk"].encode())
    # Keep the shared hero/card vocabulary identical on GTK and in browser CSS.
    css = css.replace(b".card {\n    padding: 18px;\n    border-radius: 16px;",
                      f".card {{\n    padding: {SPACING['xl']}px;\n    border-radius: {RADIUS['md']}px;".encode())
    css = css.replace(b"font-size: 1.65em;", f"font-size: {TYPE['hero'].replace('rem', 'em')};".encode())
    css = css.replace(b"font-size: 0.8em;", f"font-size: {TYPE['eyebrow']};".encode())
    css = css.replace(b"font-size: 0.9em;", f"font-size: {TYPE['caption']};".encode())
    return snap_gtk_spacing(snap_gtk_radii(css))


def snap(px: int) -> int:
    """Nearest token radius; 0 stays square (flush panels), 99+ is a pill."""
    if px <= 0:
        return 0
    if px >= 99:
        return RADIUS["pill"]
    return min(_STEPS, key=lambda v: (abs(v - px), v))


def snap_gtk_radii(css: bytes) -> bytes:
    """Rewrite every ``border-radius: Npx`` in a GTK stylesheet onto the scale."""
    def declaration(match: re.Match[bytes]) -> bytes:
        values = re.sub(rb"(?<![\d.])(\d+)px", lambda m: str(snap(int(m.group(1)))).encode() + b"px",
                        match.group(2))
        return match.group(1) + values
    return re.sub(rb"(border-radius:\s*)([^;{}]+)", declaration, css)


_SPACE_STEPS = sorted(SPACING.values())


def snap_space(px: int) -> int:
    """Nearest spacing token; 0 and 1-2px hairline offsets stay as written."""
    if px <= 2:
        return px
    return min(_SPACE_STEPS, key=lambda v: (abs(v - px), v))


def snap_gtk_spacing(css: bytes) -> bytes:
    """Rewrite every ``padding``/``margin`` pixel length in a GTK stylesheet onto the scale."""
    def declaration(match: re.Match[bytes]) -> bytes:
        values = re.sub(rb"(?<![\d.])(\d+)px", lambda m: str(snap_space(int(m.group(1)))).encode() + b"px",
                        match.group(2))
        return match.group(1) + values
    return re.sub(rb"((?:padding|margin)(?:-[a-z]+)?:\s*)([^;{}]+)", declaration, css)
