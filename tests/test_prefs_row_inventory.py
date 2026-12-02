"""Row-level parity ratchet for the native "All preferences…" window (#2094).

``test_every_desktop_preference_is_covered_by_the_web_catalogue`` only matches
config-key literals, so it cannot see action rows (diagnostics, link isolation,
picture reset, folder pickers) and it counts a read-only listing as parity. This
test walks the row builders themselves. Every native row must be a writable web
control (same title in ``settings_catalog.HOST_CONTROLS``), have a reasoned
exemption, or sit in ``KNOWN_GAPS``. Each parity PR deletes its entries; an
entry whose row is now writable, or whose row no longer exists, fails the test.
"""
from __future__ import annotations

import ast
from pathlib import Path

import settings_catalog

ROOT = Path(__file__).resolve().parents[1]
ROW_CALLS = {"ActionRow", "ComboRow", "EntryRow", "ExpanderRow", "SwitchRow", "SpinRow"}
BUILDERS = {"_choice", "_switch", "add_switch"}
SOURCES = (
    sorted((ROOT / "src").glob("*preferences*ui.py"))
    + [ROOT / "src/join_slate_ui.py", ROOT / "src/library_folders_ui.py"]
)

# Rows that are not a HOST_CONTROLS entry because a dedicated web control exists.
EXEMPT = {
    "Room name": "host-only rename form (roomNameForm, gated on can_rename)",
    # Dynamic or placeholder rows, not settings.
    "No library folders yet": "empty-state label of the library folder list",
    "No extra folders": "empty-state label of the subtitle search folder list",
}

# Action rows (buttons, lists) served by the web Settings pane: native title -> element id.
WEB_ACTIONS = {
    "Save diagnostics bundle": "hostDiagnosticsSave",
    "What's new": "hostReleaseNotesList",
    "Current version": "hostUpdateCheck",
    "Name": "hostLibraryList",
    "Contains": "hostLibraryList",
    "Stop indexing this folder": "hostLibraryList",
    "Search other folders": "hostSubtitleAdd",
    "External subtitle file": "hostSubtitleFileChoose",
    "Buffering & upload storage": "hostStorageChoose",
    "Set up link isolation": "hostLinkSetup",
    "Restore original colours": "pictureReset",
}

# Per-film rows served by the web player (needs a playing film): native title -> element id in the page.
PLAYER_ACTIONS = {
    "Film audio track": "audioTrackJump",
    "Embedded subtitle track": "subtitleTrackJump",
}

# Native rows with no writable web control yet. Delete the entry in the PR that
# closes the gap. Never add one: new desktop rows must ship with a web control.
KNOWN_GAPS = {
    "Look up external video duration": "read-only listing only (#2094)",
}


def native_rows() -> set[str]:
    titles: set[str] = set()
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in ROW_CALLS:
                titles.update(k.value.value for k in node.keywords
                              if k.arg == "title" and isinstance(k.value, ast.Constant)
                              and isinstance(k.value.value, str))
            elif name in BUILDERS:
                for arg in node.args:
                    if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                            and " " in arg.value and arg.value[:1].isupper()):
                        titles.add(arg.value)
                        break
    return titles


def writable_web_titles() -> set[str]:
    html = settings_catalog.web_overview_html()
    import portal
    page = portal._HTML
    actions = {title for title, ident in WEB_ACTIONS.items() if ident in html}
    actions |= {title for title, ident in PLAYER_ACTIONS.items() if f'id="{ident}"' in page}
    return actions | {control["title"] for control in settings_catalog.HOST_CONTROLS.values()}


def test_inventory_finds_the_native_rows():
    rows = native_rows()
    assert len(rows) >= 50, "row walker stopped seeing the Preferences window"
    assert {"Video quality", "Save diagnostics bundle", "Current version"} <= rows


def test_every_native_row_is_writable_on_the_web_or_a_declared_gap():
    unaccounted = native_rows() - writable_web_titles() - set(EXEMPT) - set(KNOWN_GAPS)
    assert not unaccounted, (
        "native Preferences rows with no writable web control or declared gap: "
        + ", ".join(sorted(unaccounted)))


def test_known_gaps_are_real_and_shrink_only():
    rows = native_rows()
    stale = set(KNOWN_GAPS) - rows
    assert not stale, "KNOWN_GAPS lists rows that no longer exist: " + ", ".join(sorted(stale))
    closed = set(KNOWN_GAPS) & writable_web_titles()
    assert not closed, "delete closed gaps from KNOWN_GAPS: " + ", ".join(sorted(closed))
    assert not set(EXEMPT) - rows, "EXEMPT lists rows that no longer exist"


def test_settings_search_is_served_with_the_pane():
    html = settings_catalog.web_overview_html()
    assert "hostSettingsSearch" in html and "No settings match that search." in html


def test_web_actions_are_rendered_in_the_settings_pane():
    html = settings_catalog.web_overview_html()
    for title, ident in WEB_ACTIONS.items():
        assert ident in html, f"{title}: #{ident} missing from the web Settings pane"


def test_settings_panel_scripts_are_valid_javascript(tmp_path):
    import re
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("node unavailable")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", settings_catalog.web_overview_html(), re.S)
    assert len(scripts) >= 2, "folder and maintenance panels each ship a script"
    for index, script in enumerate(scripts):
        path = tmp_path / f"panel{index}.js"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
