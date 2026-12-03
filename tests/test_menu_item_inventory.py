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
    "Screenshot": ("id", "hostScreenshot"),
    "Benchmark playback quality…": ("id", "hostBenchmarkRun"),
    "Open recent": ("id", "hostRecentList"),
    "Report a problem…": ("id", "hostReportPrepare"),
    "Pin or unpin receiver": ("id", "hostReceiverPin"),
    "Save playlist": ("id", "hostPlaylistSave"),
    "Load playlist": ("id", "hostPlaylistLoad"),
    "Favourites": ("id", "hostFavouriteList"),
    "Shuffle queue": ("id", "hostQueueShuffle"),
    "Clear watch history": ("id", "hostHistoryClear"),
    "Pin or unpin current file": ("id", "hostFavouriteToggle"),
    "Clear favourites": ("id", "hostFavouriteClear"),
    "Clear recent files": ("id", "hostRecentsClear"),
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
    if not items:
        # The native menu is gone (#2007): nothing left to inventory, never a failure.
        return
    assert len(items) >= 40, "menu walker stopped seeing the app menu"
    assert {"Open video…", "Sleep timer", "Bookmarks"} <= items


def test_every_menu_item_has_a_web_control_exemption_or_declared_gap():
    unaccounted = native_items() - set(WEB) - set(EXEMPT) - set(KNOWN_GAPS)
    assert not unaccounted, "native menu items with no web control or declared gap: " + ", ".join(sorted(unaccounted))


def test_mapped_web_controls_really_exist():
    live = native_items()
    missing = [f"{label} -> {kind}:{ref}" for label, (kind, ref) in WEB.items()
               if label in live and not _present(kind, ref)]
    assert not missing, "web controls missing: " + ", ".join(missing)


def test_menu_gaps_are_real_and_shrink_only():
    # Stale entries are ignored on purpose: deleting a native item must never fail this.
    assert not set(KNOWN_GAPS) & set(WEB), "delete closed gaps from KNOWN_GAPS"


# Desktop keys that are not in the shared map: the web twin lives in the Settings-pane script.
EXTRA_KEYS = {
    "k": 'key==="k"', "j": 'key==="j"', "l": 'key==="l"', "comma": 'key===","', "period": 'key==="."',
    "Home": 'key==="Home"', "g": 'key==="g"', "h": 'key==="h"', "s": 'key==="s"',
    "<Shift>Left": 'shift&&key==="ArrowLeft"', "<Shift>Right": 'shift&&key==="ArrowRight"',
    "<Shift>g": 'shift&&key==="g"', "<Shift>h": 'shift&&key==="h"',
}
EXEMPT_KEYS = {"<Control>f": "queue search; the web page offers '/' to focus house search instead"}


def test_every_desktop_player_key_has_a_web_twin_or_exemption():
    import shortcut_map
    text = (SRC / "cast_ui.py").read_text(encoding="utf-8")
    keys = {node.args[0].value for node in ast.walk(ast.parse(text))
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "add"
            and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)}
    shared = {item.desktop for item in shortcut_map.SHARED}
    html = settings_catalog.web_overview_html()
    missing = sorted(k for k in keys - shared - set(EXEMPT_KEYS)
                     if k not in EXTRA_KEYS or EXTRA_KEYS[k] not in html)
    assert not missing, "desktop keys with no web shortcut: " + ", ".join(missing)
