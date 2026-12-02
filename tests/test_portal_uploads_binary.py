"""Raw upload descriptors must be opened in binary mode (#2142).

Windows opens ``os.open()`` descriptors in text mode, which rewrites each 0x0A
byte as 0x0D 0x0A and silently corrupts a raw video upload; POSIX has no such
flag. The hosted Windows bench caught ~99.6% corrupt bytes, so guard every
file (not directory) open at the source level on every platform.
"""
from __future__ import annotations

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "portal_uploads.py"


def _is_os_open(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "open" and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "os")


def _flags_for(text: str, call: ast.Call, function: ast.AST) -> str:
    """The flags expression, resolving a bare name to its nearest earlier assignment."""
    expr = call.args[1]
    if not isinstance(expr, ast.Name):
        return ast.get_source_segment(text, expr) or ""
    earlier = [node for node in ast.walk(function)
               if isinstance(node, ast.Assign) and node.lineno < call.lineno
               and any(isinstance(t, ast.Name) and t.id == expr.id for t in node.targets)]
    assert earlier, f"line {call.lineno}: cannot resolve flags name {expr.id!r}"
    return ast.get_source_segment(text, max(earlier, key=lambda n: n.lineno).value) or ""


def test_every_file_descriptor_open_requests_binary_mode():
    text = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(text)
    checked = 0
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if not _is_os_open(node):
                continue
            flags = _flags_for(text, node, function)
            if "O_DIRECTORY" in flags:
                continue  # directory fsync handle, never carries data
            checked += 1
            assert "_O_BINARY" in flags, (
                f"line {node.lineno}: os.open flags {flags!r} must include _O_BINARY")
    assert checked >= 6, "expected the temp, partial and append descriptors to be covered"
