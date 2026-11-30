"""Reject import-time cycles of any length between flat src modules (#690)."""
from __future__ import annotations

from graphlib import TopologicalSorter

from test_core_purity import SRC, _imports


def test_source_import_time_dependencies_are_acyclic():
    modules = {path.stem: path for path in sorted(SRC.glob("*.py"))}
    graph = {name: sorted(_imports(path) & modules.keys()) for name, path in modules.items()}
    list(TopologicalSorter(graph).static_order())
