"""Locate where a symbol lives in ``src/`` so source-scanning tests name the symbol, not the file.

Parity tests used to read a hard-coded file (``src/cast_portal.py``, ``src/mpris.py``...).
Every move out of a GTK module then turned them red although nothing regressed. These
finders search all of ``src/`` with the AST and return the one module that defines the
symbol; zero or several matches fail loudly so a scan can never silently read nothing.

Bounded: only ``*.py`` under the root, at most ``MAX_FILES`` files of ``MAX_BYTES`` each.
Cached per (path, mtime, size), so repeated lookups parse each file once.
"""
from __future__ import annotations

import ast
import functools
from dataclasses import dataclass
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
MAX_FILES = 2000
MAX_BYTES = 2_000_000


@dataclass(frozen=True)
class Found:
    path: Path
    source: str
    tree: ast.Module
    node: ast.AST | None = None

    def segment(self) -> str:
        """Source text of the matched node (the whole module when there is no node)."""
        return ast.get_source_segment(self.source, self.node) if self.node is not None else self.source


@functools.lru_cache(maxsize=4096)
def _parse(path: str, mtime_ns: int, size: int) -> tuple[str, ast.Module] | None:
    text = Path(path).read_text(encoding="utf-8")
    try:
        return text, ast.parse(text)
    except SyntaxError:
        return None


def _modules(root: Path):
    paths = sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    assert len(paths) <= MAX_FILES, f"{root} holds {len(paths)} modules; refusing to scan more than {MAX_FILES}"
    for path in paths:
        stat = path.stat()
        if stat.st_size > MAX_BYTES:
            continue
        parsed = _parse(str(path), stat.st_mtime_ns, stat.st_size)
        if parsed is not None:
            yield path, parsed[0], parsed[1]


def _one(kind: str, what: str, matches: list[Found], root: Path) -> Found:
    where = ", ".join(sorted(m.path.name for m in matches))
    assert matches, f"{kind} {what!r} not found in any module under {root}; it moved or was renamed"
    assert len(matches) == 1, f"{kind} {what!r} is ambiguous ({where}); narrow the lookup"
    return matches[0]


def _has_string(node: ast.AST, needle: str) -> bool:
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and needle in n.value
               for n in ast.walk(node))


def function(name: str, *, containing: str | None = None, owner: str | None = None,
             root: Path = SRC) -> Found:
    """The one function/method called ``name``. ``containing`` keeps only those whose body holds
    a string constant containing that text; ``owner`` only methods of the class of that name
    (to tell same-named functions apart)."""
    matches = []
    for path, text, tree in _modules(root):
        scopes = [tree] if owner is None else [n for n in ast.walk(tree)
                                               if isinstance(n, ast.ClassDef) and n.name == owner]
        for scope in scopes:
            matches += [Found(path, text, tree, node) for node in ast.walk(scope)
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
                        and (containing is None or _has_string(node, containing))]
    return _one("function", name, matches, root)


def assignment(name: str, *, containing: str | None = None, root: Path = SRC) -> Found:
    """The one module-level ``name = ...`` assignment; ``node`` is the Assign. ``containing``
    keeps only those whose value holds a string constant containing that text."""
    matches = [Found(path, text, tree, node)
               for path, text, tree in _modules(root)
               for node in tree.body
               if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name
                                                       for t in node.targets)
               and (containing is None or _has_string(node.value, containing))]
    return _one("assignment", name, matches, root)


def module_with_string(needle: str, *, root: Path = SRC) -> Found:
    """The one module with a string constant containing ``needle`` (e.g. a D-Bus XML fragment)."""
    matches = [Found(path, text, tree) for path, text, tree in _modules(root) if _has_string(tree, needle)]
    return _one("string", needle, matches, root)
