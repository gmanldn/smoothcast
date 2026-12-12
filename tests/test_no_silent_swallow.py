"""Ratchet: no new silent ``except: pass`` on playback paths (#207).

Each playback module keeps the handlers it has today (best-effort cleanup of
sockets, temp files and child processes). A *new* handler whose whole body is
``pass`` fails here: handle it with a catalogued code, log it, or narrow it. If
you removed one, lower the number. The counts only go down.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Allow-list: best-effort cleanup where failure is genuinely harmless.
ALLOWED = {
    "cast_session.py": 2, "cast_path.py": 1, "streamer.py": 6, "dlna.py": 4,
    "castctl.py": 0, "cast_contract.py": 1, "cast_av.py": 0, "preflight.py": 0,
    "ffmpeg_compat.py": 0,
}


def _is_silent(node: ast.ExceptHandler) -> bool:
    """Whole body is ``pass`` or a bare ``...`` (the same swallow, spelled differently)."""
    return all(isinstance(stmt, ast.Pass)
               or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                   and stmt.value.value is Ellipsis)
               for stmt in node.body)


def _is_broad(node: ast.ExceptHandler) -> bool:
    """Bare, or Exception/BaseException named alone, in a tuple, or as ``builtins.Exception``."""
    if node.type is None:
        return True
    names = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
    return any((isinstance(n, ast.Name) and n.id in ("Exception", "BaseException"))
               or (isinstance(n, ast.Attribute) and n.attr in ("Exception", "BaseException"))
               for n in names)


def silent_handlers(path: Path) -> int:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return sum(1 for node in ast.walk(tree)
               if isinstance(node, ast.ExceptHandler) and _is_silent(node))


def test_no_new_silent_exception_swallowing_on_playback_paths():
    found = {name: silent_handlers(ROOT / "src" / name) for name in ALLOWED}
    worse = {n: (found[n], limit) for n, limit in ALLOWED.items() if found[n] > limit}
    assert not worse, f"new silent `except: pass` (found, allowed): {worse}"


def test_allow_list_shrinks_with_the_code():
    found = {name: silent_handlers(ROOT / "src" / name) for name in ALLOWED}
    stale = {n: (found[n], limit) for n, limit in ALLOWED.items() if found[n] < limit}
    assert not stale, f"lower ALLOWED so the ratchet keeps tightening: {stale}"


# Whole-tree ratchet (#694): silent *broad* handlers (``except Exception: pass``,
# ``BaseException`` or bare) anywhere in src/. Route new ones through
# ``error_log.log(..., code=...)``. The number only goes down.
BROAD_SILENT_LIMIT = 45


def broad_silent_handlers() -> int:
    total = 0
    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and _is_silent(node) and _is_broad(node):
                total += 1
    return total


def test_broad_silent_handlers_across_src_only_shrink():
    found = broad_silent_handlers()
    assert found <= BROAD_SILENT_LIMIT, (
        f"new silent broad except: {found} > {BROAD_SILENT_LIMIT}; log it with a code")
    assert found >= BROAD_SILENT_LIMIT, (
        f"lower BROAD_SILENT_LIMIT to {found} so the ratchet keeps tightening")


def test_detectors_see_the_equivalent_spellings_of_a_silent_broad_handler():
    def first(src: str) -> ast.ExceptHandler:
        return next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ExceptHandler))
    for typ in ("Exception", "(OSError, Exception)", "builtins.Exception", "BaseException", ""):
        for body in ("pass", "..."):
            handler = first(f"try:\n    x\nexcept {typ}:\n    {body}\n")
            assert _is_silent(handler) and _is_broad(handler), (typ, body)
    narrow = first("try:\n    x\nexcept (OSError, ValueError):\n    pass\n")
    assert _is_silent(narrow) and not _is_broad(narrow)
    assert not _is_silent(first("try:\n    x\nexcept Exception:\n    log()\n"))
