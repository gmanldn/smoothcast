"""Every labelled native button has a web control, a reasoned exemption or a declared gap (#2156).

The #2094 ratchets cover Preferences rows and app-menu items. Buttons outside
menus were unchecked, so a control could exist only in the GTK window and be
lost when it retires (#2007). Delete a ``KNOWN_GAPS`` entry in the change that gives
it a web control. Removing or renaming a native button never fails this test:
stale entries are ignored, so the ratchet cannot block GTK retirement.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

import portal

SRC = Path(__file__).resolve().parents[1] / "src"
BUTTONS = {"Button", "ToggleButton", "CheckButton"}
# A module that moved to gi_lazy (#961) still builds native buttons, so it stays scanned.
_GI = re.compile(r"^\s*(?:import gi\b|from gi\b|from gi_lazy\b|import gi_lazy\b)", re.M)

# Native label -> text that must be present in the served room page.
WEB = {
    "Add folder…": 'id="hostLibraryAdd"', "Remove": 'id="hostLibraryList"',
    "Add media": 'id="quickQueueUpload"', "Open media": 'id="videoFile"',
    "Add multiple folders…": 'id="hostLibraryAdd"', "Add music folder": 'id="hostLibraryAdd"',
    "Choose audio files": 'id="videoFile"', "Add to Up Next": 'id="findResults"',
    "All preferences…": 'id="advancedPanel"', "CC": 'id="subtitlesOpen"',
    "Cast to TV": 'id="uploadCastNow"', "Check now": 'id="hostUpdateCheck"',
    "Choose folder…": 'id="hostStorageChoose"', "Choose…": 'id="hostSubtitleFileChoose"',
    "Reset to default": 'id="hostStorageReset"', "Copy join link": 'id="roomLinkCopy"',
    "Copy link": 'id="roomLinkCopy"', "Remove (0)": 'id="removeSelectedQueue"',
    "Check": 'id="hostFilmCheck"', "Check connection": 'id="hostReceiverCheck"', "Clear activity": 'id="hostActivityClear"',
    "Add IP": 'id="hostReceiverAdd"', "Scan again": 'id="hostReceiverScan"',
    "Remove guest": 'id="roomAccessList"', "Sign everyone out": 'id="roomAccessSignOutAll"',
    "Reset picture": 'reset.id="pictureReset"', "Run benchmark": 'id="hostBenchmarkRun"',
    "Save": 'id="hostDiagnosticsSave"', "Set up": 'id="hostLinkSetup"',
    "Lock room": 'id="roomLockToggle"',
    "Stop TV": 'data-action="stop"', "Update and restart": 'id="hostUpdateApply"',
}

EXEMPT = {
    "Play locally": "local preview of the host screen is intentionally not mirrored",
    "Cancel": "dismisses a native dialog",
    "Apply": "confirms a native dialog; the web control applies on change",
    "Checking update service…": "transient label of the native update button",
}

# Native buttons with no web control yet.
KNOWN_GAPS = {
}


def native_buttons() -> set[str]:
    labels: set[str] = set()
    for path in sorted(SRC.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not _GI.search(text):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in BUTTONS:
                for keyword in node.keywords:
                    if (keyword.arg == "label" and isinstance(keyword.value, ast.Constant)
                            and isinstance(keyword.value.value, str)):
                        labels.add(keyword.value.value)
    return labels


def test_every_native_button_is_accounted_for():
    unaccounted = native_buttons() - set(WEB) - set(EXEMPT) - set(KNOWN_GAPS)
    assert not unaccounted, ("native buttons with no web control or declared gap: "
                             + ", ".join(sorted(unaccounted)))


def test_mapped_web_controls_are_served():
    # Only buttons that still exist are checked, so deleting a native surface
    # (#2007) never fails this ratchet or forces an edit here.
    live = native_buttons()
    missing = [f"{label} -> {marker}" for label, marker in WEB.items()
               if label in live and marker not in portal._HTML]
    assert not missing, "web controls missing from the room page: " + ", ".join(missing)


def test_a_closed_gap_is_not_still_listed_as_open():
    assert not set(KNOWN_GAPS) & set(WEB), "delete closed gaps from KNOWN_GAPS"


def test_modules_on_gi_lazy_are_still_scanned():
    """Deferring GTK with gi_lazy must not hide a module's buttons from this ratchet (#961, #2156)."""
    lazy = [path.name for path in sorted(SRC.glob("*.py"))
            if path.name != "gi_lazy.py" and "from gi_lazy import" in path.read_text(encoding="utf-8")]
    assert lazy, "expected some modules to defer GTK through gi_lazy"
    unscanned = [name for name in lazy if not _GI.search((SRC / name).read_text(encoding="utf-8"))]
    assert not unscanned, unscanned
    assert "Update and restart" in native_buttons()  # update_button.py builds it through gi_lazy


def test_parity_doc_open_gaps_match_known_gaps():
    """docs/WEB_DESKTOP_PARITY.md must not name button gaps the ratchet has closed (#2156)."""
    doc = (SRC.parent / "docs" / "WEB_DESKTOP_PARITY.md").read_text(encoding="utf-8")
    if KNOWN_GAPS:
        return
    assert "Open gaps:" not in doc, "KNOWN_GAPS is empty; drop the stale 'Open gaps' list from the parity doc"
