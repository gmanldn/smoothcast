"""Layering contract (ARCH-02, #690): non-UI modules never import a GTK module.

The UI layer is every ``src`` module that imports ``gi`` directly (``gi_lazy`` is the
shared lazy-load helper, not a widget module). Core, platform and service modules
sit below it, so importing a UI module from one is an upward import, including a
lazy import inside a function. Today's violations are frozen in ``KNOWN`` and may
only shrink.
"""
from __future__ import annotations

import ast

from test_core_purity import SRC

HELPERS = frozenset({"gi_lazy"})

# module -> UI modules it imports although it is itself not UI (today's debt).
KNOWN: dict[str, set[str]] = {
    "cast_portal_host": {"mesh_ui", "peer_discovery_ui"},
    "cast_portal_queue": {"cast_widgets"},
    "cast_queue": {"queue_row_ui"},
    "cast_remote_url": {"gui_link_add"},
    "cast_session_controls": {"cast_widgets"},
    "frozen_entry": {"cli"},
    "portal_host_folders": {"cast_widgets"},
    "portal_host_playback": {"cast_widgets"},
    "preferences_update_ui": {"cast_widgets"},
    "room_checkpoint_ui": {"cast_widgets"},
}


def _imports(path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def violations() -> dict[str, set[str]]:
    imports = {p.stem: _imports(p) for p in sorted(SRC.glob("*.py"))}
    ui = {n for n, i in imports.items() if "gi" in i} - HELPERS
    return {n: bad for n, i in imports.items()
            if n not in ui and n not in HELPERS and (bad := (i & ui) - {n})}


def test_non_ui_modules_do_not_import_ui_modules():
    found = violations()
    worse = {n: sorted(b - KNOWN.get(n, set())) for n, b in found.items() if b - KNOWN.get(n, set())}
    assert not worse, f"non-UI module imports a GTK module (upward import): {worse}"


def test_ui_layer_debt_only_shrinks():
    found = violations()
    fixed = {n: sorted(b - found.get(n, set())) for n, b in KNOWN.items() if b - found.get(n, set())}
    assert not fixed, f"remove from KNOWN, these are fixed: {fixed}"
