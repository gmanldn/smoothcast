#!/usr/bin/env python3
"""Fail CI when architecture safety invariants lose executable regression guards.

Pure standard library: no imports from production code, GTK or network I/O.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
IDENTIFIER = re.compile(r"INV-\d{3}\Z")
REFERENCES = re.compile(r"INV-\d{3}")
MARKER = re.compile(r"<!--\s*invariant:\s*([^>]+)\s*-->")
ROW = re.compile(r"^\|\s*(INV-\d{3})\s*\|")


def _test_scopes(tree: ast.Module, node_id: str) -> list[ast.AST]:
    scopes: list[ast.AST] = [tree]
    for part in node_id.split("::"):
        selected = next((node for node in scopes[-1].body
                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                              ast.ClassDef)) and node.name == part), None)
        if selected is None:
            return []
        scopes.append(selected)
    return scopes if isinstance(scopes[-1], (ast.FunctionDef, ast.AsyncFunctionDef)) else []


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}"
    return ""


_DISABLED_MARKS = frozenset({
    "pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail",
    "unittest.skip", "unittest.skipIf", "unittest.skipUnless", "unittest.expectedFailure",
})
_DISABLED_CALLS = frozenset({"pytest.skip", "pytest.xfail", "self.skipTest"})


def _disabled_guard(scopes: list[ast.AST]) -> bool:
    for scope in scopes:
        marks = list(getattr(scope, "decorator_list", ()))
        for statement in scope.body:
            if isinstance(statement, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "pytestmark"
                    for target in statement.targets):
                marks.append(statement.value)
            elif (isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)
                  and statement.target.id == "pytestmark" and statement.value is not None):
                marks.append(statement.value)
        if any(_name(part) in _DISABLED_MARKS or _name(part).startswith("SKIP_UNLESS_")  # a shared gate
               for mark in marks for part in ast.walk(mark)):
            return True
    return any(isinstance(part, ast.Call) and _name(part.func) in _DISABLED_CALLS
               for part in ast.walk(scopes[-1]))


def _observes_value(expression: ast.AST) -> bool:
    return any(isinstance(part, (ast.Name, ast.Attribute, ast.Call, ast.Subscript))
               for part in ast.walk(expression))


def _has_observing_assertion(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Assert) and _observes_value(child.test):
            return True
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
            name = child.func.attr
            # Mock assertions inspect call history even with no arguments.
            if name.startswith("assert_"):
                return True
            if name.startswith("assert") and any(_observes_value(arg) for arg in child.args):
                return True
    return False


def validate(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    matrix_path = root / "docs" / "INVARIANTS.md"
    architecture_path = root / "docs" / "agents" / "architecture.md"
    try:
        lines = matrix_path.read_text(encoding="utf-8").splitlines()
        architecture = architecture_path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"Invariant evidence document missing: {exc}"]

    markers = []
    for raw in MARKER.findall(architecture):
        markers.extend(REFERENCES.findall(raw))
    if len(markers) != len(set(markers)):
        errors.append("Architecture repeats an invariant marker")
    rows: dict[str, tuple[str, str]] = {}
    for line in lines:
        if not ROW.match(line):
            continue
        fields = [value.strip() for value in line.strip().strip("|").split("|")]
        if len(fields) != 4:
            errors.append(f"Malformed invariant matrix row: {line[:100]}")
            continue
        identifier, description, owner, node_id = fields
        if identifier in rows:
            errors.append(f"Duplicate matrix invariant: {identifier}")
            continue
        if not IDENTIFIER.fullmatch(identifier) or not description or not owner or not node_id:
            errors.append(f"Incomplete invariant row: {identifier}")
            continue
        rows[identifier] = (owner, node_id)
        if not owner.startswith("src/") or not owner.endswith(".py") or not (root / owner).is_file():
            errors.append(f"{identifier}: missing or invalid owner {owner}")
        test_path, *node_parts = node_id.split("::")
        if (not test_path.startswith("tests/") or not test_path.endswith(".py")
                or not node_parts):
            errors.append(f"{identifier}: invalid pytest node ID {node_id}")
            continue
        target = root / test_path
        try:
            tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        except (OSError, SyntaxError) as exc:
            errors.append(f"{identifier}: guard test unavailable: {exc}")
            continue
        scopes = _test_scopes(tree, "::".join(node_parts))
        if not scopes or not scopes[-1].name.startswith("test_"):
            errors.append(f"{identifier}: named pytest guard does not exist: {node_id}")
            continue
        node = scopes[-1]
        if _disabled_guard(scopes):
            errors.append(f"{identifier}: guard has explicit skip/xfail: {node_id}")
        docstring = ast.get_docstring(node) or ""
        if identifier not in docstring:
            errors.append(f"{identifier}: guarding test docstring lacks bidirectional reference: {node_id}")
        if not _has_observing_assertion(node):
            errors.append(f"{identifier}: guard has no direct assertion observing a value: {node_id}")

    for identifier in sorted(set(markers) - set(rows)):
        errors.append(f"{identifier}: architecture marker has no matrix row")
    for identifier in sorted(set(rows) - set(markers)):
        errors.append(f"{identifier}: matrix row has no architecture marker")
    if not rows:
        errors.append("The invariant matrix contains no guard rows")
    return errors


def main() -> int:
    errors = validate(ROOT)
    if errors:
        for error in errors:
            print("INVARIANT FAIL:", error)
        return 1
    print("INVARIANTS OK: safety markers, owner modules and pytest nodes are linked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
