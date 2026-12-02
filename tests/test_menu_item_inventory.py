"""Ratchet: every native app-menu item has a web control, an exemption or a declared gap (#2094).

Walks ``.append("Label", "app.action")`` and ``append_submenu("Label", ...)`` in the
GTK menu builders, so a new desktop menu item cannot ship without a web control.
"""
from __future__ import annotations

import ast
from pathlib import Path

import actions
import portal
import settings_catalog

SRC = Path(__file__).resolve().parents[1] / "src"
SOURCES = (SRC / "cast_ui.py", SRC / "bookmark_ui.py")

# label -> ("id", element id in the room page or Settings pane) | ("setting", HOST_CONTROLS key)
#          | ("action", fenced command name)
WEB = {
    "Open video…": ("id", "uploadButton"),
    "Add videos to queue…": ("id", "quickQueueUpload"),
    "Find in the house…": ("id", "findForm"),
    "Add from YouTube…": ("id", "homeYoutube"),
    "Open URL…": ("id", "linkForm"),
    "Stop stream": ("action", "stop"),
    "Chapters": ("id", "chapterJump"),
    "Loop": ("setting", "loop"),
    "Loop all": ("setting", "loop_all"),
    "Auto-shutdown after playlist": ("setting", "auto_shutdown"),
    "Auto theme by time": ("setting", "auto_theme"),
    "Earlier by 100 ms (G)": ("action", "subtitle_delay"),
    "Later by 100 ms (H)": ("action", "subtitle_delay"),
    "Sound earlier by 50 ms (Shift+G)": ("id", "audioDelayEarlier"),
    "Sound later by 50 ms (Shift+H)": ("id", "audioDelayLater"),
    "Reset delay": ("id", "audioDelayReset"),
    "Subtitle delay": ("action", "subtitle_delay"),
    "Audio delay (lip-sync)": ("id", "audioDelayRow"),
    "Speed": ("id", "hostSpeed"),
    "Custom…": ("id", "hostSpeed"),
    "Sleep timer": ("id", "hostSleep"),
    "Bookmarks": ("id", "hostBookmarkList"),
    "Add bookmark at current position…": ("id", "hostBookmarkAdd"),
    "Clear bookmarks": ("id", "hostBookmarkClear"),
    "Keyboard shortcuts": ("id", "shortcutsHelp"),
    "Save diagnostics…": ("id", "hostDiagnosticsSave"),
    "About SmoothCast": ("id", "scVersion"),
}

# Not mirrored on purpose; each states why.
EXEMPT = {
    "Play locally": "local preview of the host screen is intentionally not mirrored",
    "Toggle fullscreen": "a host window action; browsers have their own fullscreen",
    "Theater mode": "a host window layout; browsers have their own layout",
    "Preferences…": "opens the native window; the web Settings pane is the replacement",
    "Quit": "ends the host app; a guest-facing page must not offer it",
    "Playback": "submenu container", "Playlist": "submenu container",
    "Appearance": "submenu container", "Help": "submenu container",
}

# Native menu items with no web control yet. Delete the entry in the PR that closes the
# gap. Never add one: new desktop menu items must ship with a web control.
KNOWN_GAPS = {
    "Open recent": "recent-files list and clear (#2094)",
    "Clear recent files": "recent-files list and clear (#2094)",
    "Favourites": "pin/unpin and clear favourites (#2094)",
    "Pin or unpin current file": "pin/unpin and clear favourites (#2094)",
    "Clear favourites": "pin/unpin and clear favourites (#2094)",
    "Pin or unpin receiver": "receiver pinning (#2094)",
    "Clear watch history": "watch-history clear (#2094)",
    "Shuffle queue": "queue shuffle (#2094)",
    "Save playlist": "playlist save/load (#2094)",
    "Load playlist": "playlist save/load (#2094)",
    "Screenshot": "host screenshot (#2094)",
    "Benchmark playback quality…": "playback benchmark (#2094)",
    "Report a problem…": "problem report (#2094)",
}


def native_items() -> set[str]:
    labels: set[str] = set()
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"append", "append_submenu"} and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                    and len(node.args) >= 2 and (
                        node.func.attr == "append_submenu"
                        or (isinstance(node.args[1], ast.Constant)
                            and str(node.args[1].value).startswith("app.")))):
                labels.add(node.args[0].value)
    return labels


def _present(kind: str, ref: str) -> bool:
    if kind == "id":
        return f'id="{ref}"' in portal._HTML or f"{ref}" in settings_catalog.web_overview_html()
    if kind == "setting":
        return ref in settings_catalog.HOST_CONTROLS
    return ref in actions.WEB_ACTIONS


def test_inventory_finds_the_native_menu():
    items = native_items()
    assert len(items) >= 40, "menu walker stopped seeing the app menu"
    assert {"Open video…", "Sleep timer", "Bookmarks"} <= items


def test_every_menu_item_has_a_web_control_exemption_or_declared_gap():
    unaccounted = native_items() - set(WEB) - set(EXEMPT) - set(KNOWN_GAPS)
    assert not unaccounted, "native menu items with no web control or declared gap: " + ", ".join(sorted(unaccounted))


def test_mapped_web_controls_really_exist():
    missing = [f"{label} -> {kind}:{ref}" for label, (kind, ref) in WEB.items() if not _present(kind, ref)]
    assert not missing, "web controls missing: " + ", ".join(missing)


def test_menu_gaps_are_real_and_shrink_only():
    items = native_items()
    assert not set(KNOWN_GAPS) - items, "KNOWN_GAPS lists items that no longer exist"
    assert not set(KNOWN_GAPS) & set(WEB), "delete closed gaps from KNOWN_GAPS"
    assert not (set(WEB) | set(EXEMPT)) - items, "WEB/EXEMPT list items that no longer exist"
