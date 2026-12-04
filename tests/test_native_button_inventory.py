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
BUTTON_HELPER_LABELS = {"_text_button": "label", "_icon_button": "tooltip"}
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
    "Mark A": 'markA.id="abMarkA"', "Mark B": 'markB.id="abMarkB"',
    "Clear A–B": 'clear.id="abClear"',  # A–B loop shipped in #3060
    "Stop TV": 'data-action="stop"', "Update and restart": 'id="hostUpdateApply"',
    "icon: Back to start (Home)": 'key==="Home")seekBy(0,0)',
    "icon: Previous in queue (P)": 'data-action="previous"',
    "icon: Next in queue (N)": 'data-action="next"',
    "icon: Stop (S)": 'data-action="stop"',
    "icon: Scan the network for receivers": 'id="hostReceiverScan"',
    "icon: Clear queue": 'id="clearQueue"',
    "icon: Move up": 'case "move-earlier":return act("queue_move"',
    "icon: Move down": 'case "move-later":return act("queue_move"',
    "icon: Remove": 'case "remove":return act("queue_remove"',
    "−10": 'id="seekBackTen"',
    "+10": 'id="seekForwardTen"',
    "−30": 'back.before(make("seekBackThirty"',
    "+30": 'forward.after(make("seekForwardThirty"',
}

EXEMPT = {
    "Play locally": "local preview of the host screen is intentionally not mirrored",
    "Cancel": "dismisses a native dialog",
    "Apply": "confirms a native dialog; the web control applies on change",
    "Checking update service…": "transient label of the native update button",
}

# Directly labelled native buttons with no web control yet.
KNOWN_GAPS = {}

# Newly inventoried helper buttons track their feature tickets separately.
HELPER_GAPS = {
    "icon: Copy stream URL": "#3058",
}


def helper_label(node: ast.Call, parameter: str) -> ast.expr | None:
    for keyword in node.keywords:
        if keyword.arg == parameter:
            return keyword.value
    position = 0 if parameter == "label" else 1
    return node.args[position] if len(node.args) > position else None


def native_buttons() -> set[str]:
    labels: set[str] = set()
    for path in sorted(SRC.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not _GI.search(text):
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", "")
            if name in BUTTON_HELPER_LABELS:
                label = helper_label(node, BUTTON_HELPER_LABELS[name])
                assert isinstance(label, ast.Constant) and isinstance(label.value, str), (
                    f"{path.name}:{node.lineno}: {name} control needs a literal inventory label")
                labels.add(f"icon: {label.value}" if name == "_icon_button" else label.value)
            if name in BUTTONS:
                for keyword in node.keywords:
                    if (keyword.arg == "label" and isinstance(keyword.value, ast.Constant)
                            and isinstance(keyword.value.value, str)):
                        labels.add(keyword.value.value)
    return labels


def test_every_native_button_is_accounted_for():
    unaccounted = native_buttons() - set(WEB) - set(EXEMPT) - set(KNOWN_GAPS) - set(HELPER_GAPS)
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
    assert not (KNOWN_GAPS.keys() | HELPER_GAPS.keys()) & WEB.keys(), "delete closed gaps"


def test_native_button_helpers_are_scanned(tmp_path, monkeypatch):
    source = tmp_path / "native.py"
    source.write_text(
        'from gi_lazy import Gtk\n'
        'self._text_button("−10", "Seek back", self.seek)\n'
        'self._icon_button("up", "Move up", "flat", self.move)\n'
        'self._icon_button("close", tooltip="Remove", style_class="flat", callback=self.remove)\n',
        encoding="utf-8",
    )
    monkeypatch.setitem(globals(), "SRC", tmp_path)
    assert native_buttons() == {"−10", "icon: Move up", "icon: Remove"}


def test_modules_on_gi_lazy_are_still_scanned():
    """Deferring GTK with gi_lazy must not hide a module's buttons from this ratchet (#961, #2156)."""
    lazy = [path.name for path in sorted(SRC.glob("*.py"))
            if path.name != "gi_lazy.py" and "from gi_lazy import" in path.read_text(encoding="utf-8")]
    assert lazy, "expected some modules to defer GTK through gi_lazy"
    unscanned = [name for name in lazy if not _GI.search((SRC / name).read_text(encoding="utf-8"))]
    assert not unscanned, unscanned
    assert "Run benchmark" in native_buttons()  # cast_av.py builds it through gi_lazy (update_button.py went at #2007)


def test_parity_doc_open_gaps_match_known_gaps():
    """docs/WEB_DESKTOP_PARITY.md must not name button gaps the ratchet has closed (#2156)."""
    doc = (SRC.parent / "docs" / "WEB_DESKTOP_PARITY.md").read_text(encoding="utf-8")
    if KNOWN_GAPS:
        return
    assert "Open gaps:" not in doc, "KNOWN_GAPS is empty; drop the stale 'Open gaps' list from the parity doc"
