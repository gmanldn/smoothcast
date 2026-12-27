"""Which ``src`` modules the product never loads (#10028); ratchet in test_module_import_graph.

A module with passing tests that nothing imports is not a feature: the product cannot run
it. ``room_journal`` (a durable queue journal) sat that way while the live queue had no
journal. Modules already in that state are frozen in ``unwired_modules_baseline.json``;
the list may only shrink, by wiring the module in or deleting it
(``python3 tests/unwired_modules.py --write`` drops the ones no longer unwired).

"Loaded" means reachable by imports from something the product starts: a console entry
point, or a module that a script, the setup tree, packaging, the fake receiver, a workflow
or a shell launcher names. Imports inside functions count. A string equal to a module name
inside a loaded module counts too, so lazy import tables are not misreported.
"""
from __future__ import annotations

import ast
import functools
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BASELINE = Path(__file__).with_name("unwired_modules_baseline.json")
PYTHON_STARTERS = ("scripts", "setup", "packaging", "fakecast")
TEXT_STARTERS = (".github", "packaging", "setup", "install.sh", "smoothcast", "SmoothCast.bat")
_ENTRY = re.compile(r'^[\w-]+\s*=\s*"([a-z_0-9]+):', re.M)


def _names(tree: ast.AST, known: frozenset[str]) -> set[str]:
    """Modules a parsed file can load: imports anywhere, plus string literals naming one."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in known:
            found.add(node.value)
    return found & known


def _parse(path: Path) -> ast.AST | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return None


def starters(known: frozenset[str], root: Path = ROOT) -> set[str]:
    """Modules something outside ``src`` starts or imports."""
    found = set()
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    for section in re.findall(r"^\[project\.(?:gui-)?scripts\]\n(.*?)(?=^\[)", project, re.M | re.S):
        found.update(_ENTRY.findall(section))
    python = [path for name in PYTHON_STARTERS for path in (root / name).rglob("*.py")]
    python += list(root.glob("*.py"))
    for path in python:
        tree = _parse(path)
        if tree is not None:
            found |= _names(tree, known)
    for name in TEXT_STARTERS:
        base = root / name
        files = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file()] if base.is_dir() else []
        for path in files:
            if path.suffix == ".py" or path.stat().st_size > 1_000_000:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            found.update(re.findall(r"(?:src[/\\]|-m\s+)([a-z_0-9]+)(?:\.py)?\b", text))
            found.update(re.findall(r"\b([a-z_0-9]+)\.py\b", text))
    return found & known


@functools.lru_cache(maxsize=2)
def unwired(root: Path = ROOT) -> frozenset[str]:
    """``src`` modules that nothing the product starts can reach (one scan per run)."""
    files = {path.stem: path for path in (root / "src").glob("*.py")}
    known = frozenset(files)
    loads = {}
    for name, path in files.items():
        tree = _parse(path)
        loads[name] = _names(tree, known) - {name} if tree is not None else set()
    reached, todo = set(), sorted(starters(known, root))
    while todo:
        name = todo.pop()
        if name not in reached:
            reached.add(name)
            todo.extend(loads[name] - reached)
    return known - reached


def shrunk(allowed: set[str], now: frozenset[str]) -> list[str]:
    """The baseline with wired or deleted modules dropped; it never gains a name."""
    return sorted(set(allowed) & set(now))


if __name__ == "__main__":  # python3 tests/unwired_modules.py --write
    import json
    import sys

    kept = shrunk(set(json.loads(BASELINE.read_text(encoding="utf-8"))["modules"]), unwired())
    if "--write" in sys.argv[1:]:
        BASELINE.write_text(json.dumps({"modules": kept}, indent=1) + "\n", encoding="utf-8")
    print(f"{len(kept)} unwired modules in the baseline")
