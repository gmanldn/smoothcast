"""Broad-except lint (ARCH-06, #694): no untagged ``except Exception``/``BaseException``.

The debt ratchet reached zero, so this is now a plain rule: a broad catch is only
allowed with a justification tag (``# noqa: BLE001 - reason``) on its line. Either
catch the typed error or tag the handler and explain why it must be broad.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BROAD = {"Exception", "BaseException"}


def _is_broad(node: ast.ExceptHandler) -> bool:
    t = node.type
    if t is None:
        return True
    names = t.elts if isinstance(t, ast.Tuple) else [t]
    return any(isinstance(n, ast.Name) and n.id in BROAD for n in names)


def counts() -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for path in sorted((ROOT / "src").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        line_numbers = [node.lineno for node in ast.walk(tree)
                        if isinstance(node, ast.ExceptHandler) and _is_broad(node)
                        and "BLE001" not in lines[node.lineno - 1]]
        if line_numbers:
            found[path.name] = sorted(line_numbers)
    return found


def test_no_untagged_broad_except():
    found = counts()
    assert not found, (
        "untagged broad except: catch a typed error, or tag it "
        f"'# noqa: BLE001 - reason' on the same line: {found}")
