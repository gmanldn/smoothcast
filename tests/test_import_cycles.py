"""Reject import-time cycles of any length between flat src modules (#690)."""
from __future__ import annotations

import ast
from graphlib import CycleError, TopologicalSorter

import pytest

from test_core_purity import SRC, _imports_from_tree


def _source_graphs(root):
    """Read each file once; retain only edges, never ASTs or cross-run caches."""
    modules = {path.stem: path for path in sorted(root.glob("*.py"))}
    eager, runtime = {}, {}
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        eager[name] = _imports_from_tree(tree) & modules.keys()
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
        runtime[name] = found & modules.keys()
    return eager, runtime


@pytest.fixture(scope="module")
def source_graphs():
    return _source_graphs(SRC)


def test_source_import_time_dependencies_are_acyclic(source_graphs):
    eager, _ = source_graphs
    graph = {name: sorted(edges) for name, edges in eager.items()}
    list(TopologicalSorter(graph).static_order())


def test_cast_adapter_runtime_imports_are_one_way(source_graphs):
    # The PyChromecast adapter used to import castctl, which reaches demo_mode and
    # back into the adapter: a three-module runtime cycle. Shared types now live
    # in cast_contract so the adapter depends only downward (#690).
    _, runtime = source_graphs
    names = ("cast_contract", "castctl", "demo_mode", "pychromecast_backend")
    graph = {name: sorted(runtime[name] & set(names)) for name in names}
    assert "castctl" not in graph["pychromecast_backend"]
    list(TopologicalSorter(graph).static_order())


def test_doctor_runtime_imports_are_one_way(source_graphs):
    # doctor lazily imports its checks; the checks used to import doctor back.
    # The shared result contract breaks that cycle (#690).
    _, runtime = source_graphs
    names = ("doctor", "doctor_contract", "doctor_firewall", "doctor_ssdp",
             "doctor_storage", "doctor_vpn")
    graph = {name: sorted(runtime[name] & set(names)) for name in names}
    for check in ("doctor_firewall", "doctor_ssdp", "doctor_storage", "doctor_vpn"):
        assert "doctor" not in graph[check]
    list(TopologicalSorter(graph).static_order())


def test_portal_pane_builds_do_not_import_the_portal_owner(source_graphs):
    # pane_builds is called while portal is initializing; importing portal back
    # from its builder creates the portal -> portal_pane_builds -> portal cycle.
    _, runtime = source_graphs
    assert "portal" not in runtime["portal_pane_builds"]


def test_source_runtime_imports_including_lazy_ones_are_acyclic(source_graphs):
    # The import-time test above ignores imports inside function bodies, which is
    # where the historic ffmpeg_compat/media_tools and cast_mesh/mesh_ui cycles
    # hid. Every src module is now acyclic even counting lazy imports; keep it so
    # (#690).
    _, runtime = source_graphs
    graph = {name: sorted(edges - {name}) for name, edges in runtime.items()}
    try:
        list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise AssertionError(f"runtime import cycle: {exc.args[1]}") from exc


def test_source_graphs_preserve_eager_lazy_relative_and_cycle_detection(tmp_path):
    sources = {
        "alpha": "import beta.sub as b\nfrom . import gamma\nif True:\n    import delta\n"
                 "try:\n    from epsilon import thing\nexcept ImportError:\n    import zeta\n"
                 "else:\n    import eta\nfinally:\n    import theta\n"
                 "async def run():\n    import gamma\n    import alpha\n    import external\n",
        "gamma": "def run():\n    import alpha\n",
    }
    for name in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"):
        (tmp_path / f"{name}.py").write_text(sources.get(name, ""), encoding="utf-8")
    eager, runtime = _source_graphs(tmp_path)
    assert set(eager) == set(runtime) == {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"}
    assert eager["alpha"] == {"beta", "delta", "epsilon", "zeta", "eta"}
    assert runtime["alpha"] == eager["alpha"] | {"alpha", "gamma", "theta"}
    assert eager["gamma"] == set() and runtime["gamma"] == {"alpha"}
    list(TopologicalSorter(eager).static_order())
    with pytest.raises(CycleError):
        list(TopologicalSorter({name: edges - {name} for name, edges in runtime.items()}).static_order())


def test_source_graphs_parse_each_module_once_and_reobserve_changes(tmp_path, monkeypatch):
    for i in range(20):
        (tmp_path / f"m{i}.py").write_text("import m0\n", encoding="utf-8")
    original = ast.parse
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(ast, "parse", counted)
    eager, runtime = _source_graphs(tmp_path)
    assert len(calls) == 20 and eager == runtime
    (tmp_path / "m1.py").write_text("import m2\n", encoding="utf-8")
    assert _source_graphs(tmp_path)[1]["m1"] == {"m2"}
    assert len(calls) == 40
