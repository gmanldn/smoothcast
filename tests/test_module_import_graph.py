"""Static source imports in src/ must remain acyclic (#690), and reach every new module (#10028)."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import unwired_modules


ROOT = Path(__file__).resolve().parents[1]


def _source_imports() -> dict[str, set[str]]:
    paths = sorted((ROOT / "src").glob("*.py"))
    modules = {path.stem: path for path in paths}
    graph = {name: set() for name in modules}
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                graph[name].update(
                    alias.name.split(".", 1)[0]
                    for alias in node.names
                    if alias.name.split(".", 1)[0] in modules
                )
            elif (isinstance(node, ast.ImportFrom) and node.level == 0
                  and node.module and node.module.split(".", 1)[0] in modules):
                graph[name].add(node.module.split(".", 1)[0])
    return graph


def _cycles(graph: dict[str, set[str]]) -> list[str]:
    state: dict[str, int] = {}
    stack: list[str] = []
    found: set[tuple[str, ...]] = set()

    def visit(module: str) -> None:
        state[module] = 1
        stack.append(module)
        for imported in sorted(graph[module]):
            if state.get(imported, 0) == 0:
                visit(imported)
            elif state[imported] == 1:
                start = stack.index(imported)
                found.add(tuple(stack[start:] + [imported]))
        stack.pop()
        state[module] = 2

    for module in sorted(graph):
        if state.get(module, 0) == 0:
            visit(module)
    return [" -> ".join(cycle) for cycle in sorted(found)]


def test_src_import_graph_has_no_cycles():
    cycles = _cycles(_source_imports())
    assert not cycles, "source import cycles found:\n" + "\n".join(cycles)


# #10028: a src module that nothing the product starts can reach may not be added.
def _unwired_allowed() -> set[str]:
    return set(json.loads(unwired_modules.BASELINE.read_text(encoding="utf-8"))["modules"])


def test_no_new_src_module_is_left_unwired():
    new = unwired_modules.unwired() - _unwired_allowed()
    assert not new, ("nothing the product starts imports these modules; wire them in, or do not "
                     f"ship them yet: {sorted(new)}")


def test_wired_modules_left_in_the_baseline_are_reported_not_failed(recwarn):
    """A PR that wires a module in may merge beside one that froze the list: never redden develop."""
    import warnings
    stale = _unwired_allowed() - unwired_modules.unwired()
    if stale:
        warnings.warn(f"wired in or deleted; run python3 tests/unwired_modules.py --write: {sorted(stale)}",
                      stacklevel=1)
    assert unwired_modules.shrunk(_unwired_allowed() | {"zz_never_existed"}, frozenset({"a"})) == []
    assert unwired_modules.shrunk({"a", "b"}, frozenset({"a", "c"})) == ["a"]  # never grows


def test_unwired_reachability_follows_lazy_imports_and_refuses_islands(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\n\n[project.scripts]\napp = "cli:main"\n\n[tool.x]\n', encoding="utf-8")
    sources = {
        "cli": "def main():\n    import engine\n",
        "engine": 'import importlib\nTABLE = {"late": "lazy_part"}\n',
        "lazy_part": "",
        "tool_only": "",
        "island_a": "import island_b\n",
        "island_b": "import island_a\n",
        "lonely": 'if __name__ == "__main__":\n    pass\n',
    }
    for name, text in sources.items():
        (tmp_path / "src" / f"{name}.py").write_text(text, encoding="utf-8")
    (tmp_path / "scripts" / "run.py").write_text("import tool_only\n", encoding="utf-8")
    # Two modules that import only each other are still unwired, and so is a tested-only one.
    assert unwired_modules.unwired(tmp_path) == {"island_a", "island_b", "lonely"}
