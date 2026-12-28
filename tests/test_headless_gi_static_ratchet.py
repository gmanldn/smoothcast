"""Headless ratchet (#2937, #2007): nothing the web path can reach references ``gi``.

``test_headless_portal_gi_free`` proves the web path *imports* without PyGObject,
but a deferred import (``from gi_lazy import Gtk`` or ``import gi`` inside a
function) passes that probe and still needs GTK the first time it runs. This
test walks the static import graph from the headless entry modules, counting
every import statement at any depth plus ``importlib.import_module("x")``
literals, and fails if a reachable module references ``gi`` or ``gi_lazy``.

``ALLOWED_GI_REFERENCES`` is shrink-only: a new offender fails, and an entry that
no longer offends must be deleted. It is empty today; keep it that way.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

# What the browser and the windowless daemon run: portal HTTP + dispatch, the
# ``sc.py --core`` daemon (launched by setup/launch.py), its owner and the
# default-launch decision, plus workers spawned by path (castctl's demo helper).
ENTRIES = (
    "core_liveness", "demo_cast_helper", "headless_owner", "portal", "portal_dispatch",
    "portal_host_ops", "portal_host_receivers", "portal_picture", "portal_service",
    "portal_status", "portal_target_picker", "portal_upload_recovery", "sc_core",
    "sc_core_daemon", "server", "web_launch", "web_scrub_preview",
)
GI_NAMES = frozenset({"gi", "gi_lazy"})
ALLOWED_GI_REFERENCES: frozenset[str] = frozenset()


def _imported_roots(tree: ast.AST) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
        elif (isinstance(node, ast.Call) and node.args
              and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
              and ((isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                   or (isinstance(node.func, ast.Name) and node.func.id == "__import__"))):
            roots.add(node.args[0].value.split(".")[0])
    return roots


def gi_offenders(src: Path, entries) -> dict[str, list[str]]:
    """Map each reachable module that references gi to its import chain from an entry."""
    local = {path.stem for path in src.glob("*.py")}
    chains: dict[str, list[str]] = {name: [name] for name in entries}
    queue = list(entries)
    offenders: dict[str, list[str]] = {}
    while queue:
        name = queue.pop(0)
        roots = _imported_roots(ast.parse((src / f"{name}.py").read_text("utf-8"), name))
        if roots & GI_NAMES:
            offenders[name] = chains[name]
        for dep in sorted(roots & local - GI_NAMES):
            if dep not in chains:
                chains[dep] = chains[name] + [dep]
                queue.append(dep)
    return offenders


def test_entries_exist():
    missing = [name for name in ENTRIES if not (SRC / f"{name}.py").is_file()]
    assert not missing, f"headless entry modules renamed or removed: {missing}"


def test_scanner_sees_deferred_gi_use(tmp_path):
    (tmp_path / "entry.py").write_text("import helper\n", "utf-8")
    (tmp_path / "helper.py").write_text(
        "import importlib\n\ndef later():\n    importlib.import_module('dialogs')\n", "utf-8")
    (tmp_path / "dialogs.py").write_text("def show():\n    from gi_lazy import Gtk\n", "utf-8")
    (tmp_path / "gi_lazy.py").write_text("", "utf-8")
    assert gi_offenders(tmp_path, ["entry"]) == {"dialogs": ["entry", "helper", "dialogs"]}


def test_headless_web_path_never_references_gi():
    offenders = gi_offenders(SRC, ENTRIES)
    new = {name: " -> ".join(chain) for name, chain in offenders.items()
           if name not in ALLOWED_GI_REFERENCES}
    assert not new, ("headless web path reaches GTK; move the GTK use behind the "
                     f"desktop owner instead of deferring it: {new}")
    stale = sorted(ALLOWED_GI_REFERENCES - set(offenders))
    assert not stale, f"no longer reach gi; delete from ALLOWED_GI_REFERENCES: {stale}"
