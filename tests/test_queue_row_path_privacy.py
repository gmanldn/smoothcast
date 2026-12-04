"""GTK-free proof that a queue row never exposes its source path as a tooltip."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"


def method_in(path: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    matches = [item for cls in tree.body if isinstance(cls, ast.ClassDef)
               for item in cls.body if isinstance(item, ast.FunctionDef)
               and item.name == name]
    assert len(matches) == 1
    return matches[0]


def calls_to(method: ast.FunctionDef, name: str) -> list[ast.Call]:
    return [item for item in ast.walk(method) if isinstance(item, ast.Call)
            and isinstance(item.func, ast.Attribute) and item.func.attr == name]


def private_path_reads(method: ast.FunctionDef) -> list[ast.Call]:
    return [item for item in ast.walk(method) if isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name) and item.func.id == "getattr"
            and len(item.args) >= 2 and isinstance(item.args[1], ast.Constant)
            and item.args[1].value == "path"]


