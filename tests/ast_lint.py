"""Small AST helpers for structural lints of GUI method source (#699).

Tests that need to guard an invariant in code the headless suite cannot execute
should assert on the *structure* (calls, keyword arguments, ordering) rather
than on exact source text, so harmless refactors (quotes, wrapping, renames of
local formatting) do not break them.
"""
from __future__ import annotations

import ast
import textwrap


def parse_method(source: str) -> ast.AST:
    return ast.parse(textwrap.dedent(source))


def dotted(node: ast.AST) -> str:
    """``self.tracker.clear`` for an attribute/name chain, else ``""``."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def calls(tree: ast.AST, name: str) -> list[ast.Call]:
    """Calls whose dotted callee equals *name* or ends with ``.name``."""
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and (dotted(n.func) == name or dotted(n.func).endswith("." + name))]


def first_line(tree: ast.AST, name: str) -> int:
    found = calls(tree, name)
    assert found, f"no call to {name}"
    return min(c.lineno for c in found)


def keyword_values(call: ast.Call, key: str) -> list[object]:
    return [k.value.value for k in call.keywords
            if k.arg == key and isinstance(k.value, ast.Constant)]


def strings(tree: ast.AST) -> list[str]:
    """Every string literal, including the literal parts of f-strings."""
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
