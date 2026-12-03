"""Parse SmoothCast release metadata from untrusted source text.

Kept apart from `version.py` so parser fixes never touch release metadata.
"""
from __future__ import annotations

import ast


def parse_version_text(source: str) -> str | None:
    """Extract a semantic version from untrusted source without executing code."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, UnicodeError, ValueError, TypeError, RecursionError, MemoryError):
        return None
    parts: dict[str, int] = {}
    names = {"MAJOR", "MINOR", "PATCH"}
    permitted: set[int] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.Assign):
            continue
        if len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name):
            continue
        name = statement.targets[0].id
        if name not in names:
            continue
        value = statement.value
        if (name in parts or not isinstance(value, ast.Constant)
                or type(value.value) is not int or not 0 <= value.value <= 2_147_483_647):
            return None
        parts[name] = value.value
        permitted.add(id(statement.targets[0]))
    if set(parts) != names:
        return None
    # A candidate may contain code we must never execute. Refuse ambiguous
    # rebinding rather than reporting a version that differs from runtime.
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id in names
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and id(node) not in permitted):
            return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in names:
                return None
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any((alias.asname or alias.name.split(".", 1)[0]) in names
                   for alias in node.names):
                return None
    return f"{parts['MAJOR']}.{parts['MINOR']}.{parts['PATCH']}"
