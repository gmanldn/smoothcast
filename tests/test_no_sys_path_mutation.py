"""Ratchet: no new ``sys.path`` mutation in ``src/`` or ``setup/`` (ARCH-02, #690).

Import wiring is a packaging concern, not a runtime one. Every remaining
mutation is frozen here with a reason and the list may only shrink. Prefer a
declared package import, or loading a module by path
(``importlib.util.spec_from_file_location``), over editing ``sys.path``.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# file -> number of ``sys.path`` mutations it still performs (today's debt).
ALLOWED = {
    "setup/fresh_start.py": 1,     # bootstrap: put src/ on the path before importing the app
    "setup/launch.py": 1,          # bootstrap: same, for the installed launcher
    "src/cast_portal_host.py": 1,  # installed updater reaches setup/ (#138); load by path next
}

_MUTATORS = frozenset({"insert", "append", "extend", "remove", "pop", "clear"})


def _is_sys_path(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "path"
            and isinstance(node.value, ast.Name) and node.value.id == "sys")


def _mutates(node: ast.AST) -> bool:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and node.func.attr in _MUTATORS and _is_sys_path(node.func.value):
        return True
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AugAssign):
        targets = [node.target]
    else:
        return False
    return any(_is_sys_path(target)
               or (isinstance(target, ast.Subscript) and _is_sys_path(target.value))
               for target in targets)


def mutations(path: Path) -> list[int]:
    """Line numbers of every ``sys.path`` mutation in one module."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return sorted(node.lineno for node in ast.walk(tree) if _mutates(node))


def found_mutations() -> dict[str, int]:
    files = sorted(ROOT.glob("src/*.py")) + sorted(ROOT.glob("setup/*.py"))
    return {str(path.relative_to(ROOT)): len(mutations(path)) for path in files
            if mutations(path)}


def test_no_new_sys_path_mutation():
    found = found_mutations()
    worse = {name: (count, ALLOWED.get(name, 0)) for name, count in found.items()
             if count > ALLOWED.get(name, 0)}
    assert not worse, (
        "mutating sys.path is a packaging concern, not runtime wiring "
        f"(found, allowed): {worse}")


def test_sys_path_mutation_debt_only_shrinks():
    found = found_mutations()
    fixed = {name: count for name, count in ALLOWED.items() if found.get(name, 0) < count}
    assert not fixed, f"remove from ALLOWED, these are fixed: {fixed}"
