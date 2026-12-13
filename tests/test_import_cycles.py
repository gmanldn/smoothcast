"""Reject import-time cycles of any length between flat src modules (#690)."""
from __future__ import annotations

import ast
from graphlib import CycleError, TopologicalSorter

from test_core_purity import SRC, _imports


def test_source_import_time_dependencies_are_acyclic():
    modules = {path.stem: path for path in sorted(SRC.glob("*.py"))}
    graph = {name: sorted(_imports(path) & modules.keys()) for name, path in modules.items()}
    list(TopologicalSorter(graph).static_order())


def _runtime_imports(path):
    """Every ``src`` module imported anywhere, including function bodies."""
    modules = {p.stem for p in SRC.glob("*.py")}
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(name.name.split(".")[0] for name in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found & modules


def test_cast_adapter_runtime_imports_are_one_way():
    # The PyChromecast adapter used to import castctl, which reaches demo_mode and
    # back into the adapter: a three-module runtime cycle. Shared types now live
    # in cast_contract so the adapter depends only downward (#690).
    names = ("cast_contract", "castctl", "demo_mode", "pychromecast_backend")
    graph = {name: sorted(_runtime_imports(SRC / f"{name}.py") & set(names)) for name in names}
    assert "castctl" not in graph["pychromecast_backend"]
    list(TopologicalSorter(graph).static_order())


def test_doctor_runtime_imports_are_one_way():
    # doctor lazily imports its checks; the checks used to import doctor back.
    # The shared result contract breaks that cycle (#690).
    names = ("doctor", "doctor_contract", "doctor_firewall", "doctor_ssdp",
             "doctor_storage", "doctor_vpn")
    graph = {name: sorted(_runtime_imports(SRC / f"{name}.py") & set(names)) for name in names}
    for check in ("doctor_firewall", "doctor_ssdp", "doctor_storage", "doctor_vpn"):
        assert "doctor" not in graph[check]
    list(TopologicalSorter(graph).static_order())


def test_portal_pane_builds_do_not_import_the_portal_owner():
    # pane_builds is called while portal is initializing; importing portal back
    # from its builder creates the portal -> portal_pane_builds -> portal cycle.
    assert "portal" not in _runtime_imports(SRC / "portal_pane_builds.py")


def test_source_runtime_imports_including_lazy_ones_are_acyclic():
    # The import-time test above ignores imports inside function bodies, which is
    # where the historic ffmpeg_compat/media_tools and cast_mesh/mesh_ui cycles
    # hid. Every src module is now acyclic even counting lazy imports; keep it so
    # (#690).
    modules = {path.stem: path for path in sorted(SRC.glob("*.py"))}
    graph = {name: sorted(_runtime_imports(path) - {name}) for name, path in modules.items()}
    try:
        list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise AssertionError(f"runtime import cycle: {exc.args[1]}") from exc
