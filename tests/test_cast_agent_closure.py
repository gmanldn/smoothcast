"""Cast agent import-closure ratchet (#3989 slice 1, docs/CAST_AGENT.md sections 1 and 5).

The isolated cast agent may import only engine modules and their closure; it must
never pull in UI, portal, room, mesh, GTK or the in-process cast session. The walk
uses ``ast.walk`` so function-local imports count too. Slice 8 reuses this closure
for the ``restart_scope`` ``agent`` verdict.

Ratchet reading: banned names are pinned, the exact closure is not, so ordinary
engine refactors elsewhere do not break this test; a banned edge does.
"""
from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path

from import_purity import modules_loaded_by_import

SRC = Path(__file__).resolve().parents[1] / "src"

# Grow-only. docs/CAST_AGENT.md section 1 "The agent imports only engine modules", plus
# the shared protocol leaf.
AGENT_ROOTS = (
    "streamer", "server", "dlna", "castctl", "cast_receiver_port", "dlna_receiver_port",
    "receiver_watch", "startup_cleanup", "process_identity", "local_api_transport",
    "ipc_platform", "paths", "task_runtime", "cast_agent_protocol",
    "media_worker_reservation",
    "cast_agent",  # slice 2: the agent process itself (fakes only, #4038)
)
# Doc ban list (portal*, room_*, mesh_*, cast_host, cast_session, gi) plus the UI
# surfaces (ui_*, mpris*) and GTK spellings.
BANNED_PREFIXES = ("portal", "room_", "mesh_", "ui_", "mpris")
BANNED_NAMES = frozenset({"cast_host", "cast_session", "gi", "Gtk", "Adw", "gtk"})


@lru_cache(maxsize=None)
def _imports(name: str) -> frozenset[str]:
    tree = ast.parse((SRC / f"{name}.py").read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".", 1)[0])
    return frozenset(found)


def _src_modules() -> set[str]:
    return {path.stem for path in SRC.glob("*.py")}


def _closure(roots) -> tuple[set[str], set[str], dict[str, str]]:
    """(src modules reached, external top-level names, child -> parent)."""
    src = _src_modules()
    seen: set[str] = set()
    external: set[str] = set()
    parent: dict[str, str] = {}
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for target in _imports(name):
            if target in src:
                if target not in seen:
                    parent.setdefault(target, name)
                    pending.append(target)
            else:
                external.add(target)
    return seen, external, parent


def _banned(names) -> set[str]:
    return {n for n in names if n in BANNED_NAMES or n.startswith(BANNED_PREFIXES)}


def _chain(name: str, parent: dict[str, str]) -> str:
    chain = [name]
    while chain[-1] in parent:
        chain.append(parent[chain[-1]])
    return " <- ".join(chain)


def test_agent_roots_exist():
    missing = [n for n in AGENT_ROOTS if not (SRC / f"{n}.py").is_file()]
    assert not missing, f"agent roots missing from src: {missing}"


def test_agent_closure_never_imports_ui_portal_or_gtk():
    seen, external, parent = _closure(AGENT_ROOTS)
    leaks = sorted(_banned(seen))
    assert not leaks, "cast agent closure imports banned modules:\n" + "\n".join(
        _chain(n, parent) for n in leaks)
    assert not _banned(external), f"cast agent closure imports GTK: {sorted(_banned(external))}"


def test_detector_trips_on_transitive_and_function_local_imports():
    """Negative control: the walk really reaches banned modules through other modules."""
    src = _src_modules()
    importers = sorted(n for n in src if not _banned([n])
                       and any(_banned([t]) and t in src for t in _imports(n)))
    assert importers, "no non-banned module imports a banned one; control is vacuous"
    seen, _, _ = _closure([importers[0]])
    assert _banned(seen - {importers[0]}), importers[0]
    # Function-local imports count: receiver_ports imports its port modules lazily.
    seen, _, _ = _closure(["receiver_ports"])
    assert {"cast_receiver_port", "dlna_receiver_port"} <= seen


def test_protocol_is_a_stdlib_only_leaf():
    assert not (_imports("cast_agent_protocol") & _src_modules())
    loaded = modules_loaded_by_import("cast_agent_protocol")
    assert not (loaded - {"cast_agent_protocol"}) & _src_modules(), loaded


def test_external_art_policy_is_a_stdlib_only_leaf():
    assert not (_imports("external_art_policy") & _src_modules())
    assert "external_art_policy" in _imports("pychromecast_backend")
    assert "portal_cover_external" not in _imports("pychromecast_backend")
