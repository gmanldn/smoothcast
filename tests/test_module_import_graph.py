"""Static source imports in src/ must remain acyclic (#690)."""
from __future__ import annotations

import ast
from pathlib import Path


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
