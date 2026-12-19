"""Build-identity modules an installed-copy fixture must carry (#2995).

A real install carries all of ``src``. Fixtures that fake one with only the identity
modules follow ``version.py``'s actual top-level ``src`` import closure, so splitting a
module (as ``version_parse`` was) cannot silently break them.
"""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def local_imports(name: str, seen: set[str] | None = None) -> set[str]:
    """``name`` plus every ``src`` module it imports at top level, transitively."""
    seen = set() if seen is None else seen
    if name in seen:
        return seen
    seen.add(name)
    tree = ast.parse((SRC / f"{name}.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules = [node.module]
        else:
            modules = []
        for module in modules:
            if (SRC / f"{module}.py").is_file():
                local_imports(module, seen)
    return seen


def identity_modules() -> list[str]:
    """File names of the modules ``import version`` needs, sorted."""
    return sorted(f"{name}.py" for name in local_imports("version"))
