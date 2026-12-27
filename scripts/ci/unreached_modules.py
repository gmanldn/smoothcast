#!/usr/bin/env python3
"""List modules in src/ that the web product cannot reach (#9325).

    python3 scripts/ci/unreached_modules.py          # print the list
    python3 scripts/ci/unreached_modules.py --write  # rewrite docs/unreached-baseline.json

Static: every ``import`` in a reached module counts, including the ones inside functions,
and so does a string naming a src module (``-m name``, ``name.py``, ``import_module``).
That errs towards "reached", so a module listed here really has no path from the entries.
"""
from __future__ import annotations

import ast
import gc
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BASELINE = REPO / "docs" / "unreached-baseline.json"
ENTRIES = ("cli", "sc_core_daemon", "portal")  # the CLI, the daemon, the portal
# What installs, starts and packages the product names src modules too.
LAUNCHERS = ("sc.py", "setup/*.py", "packaging/**/*.py", "packaging/**/*.spec")


def _names(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module.split(".")[0]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value.removesuffix(".py")


def unreached(src: Path, entries: tuple[str, ...] = ENTRIES) -> list[str]:
    modules = {p.stem: p for p in src.glob("*.py")}
    missing = [e for e in entries if e not in modules]
    if missing:
        raise SystemExit(f"entry module(s) not in {src}: {', '.join(missing)}")
    seen = set(entries)
    collecting = gc.isenabled()
    gc.disable()  # hundreds of syntax trees: collecting them doubles the run time
    try:
        for pattern in LAUNCHERS:
            for path in sorted(src.parent.glob(pattern)):
                seen.update(n for n in _names(ast.parse(path.read_bytes())) if n in modules)
        todo = list(seen)
        while todo:
            tree = ast.parse(modules[todo.pop()].read_bytes())
            for name in _names(tree):
                if name in modules and name not in seen:
                    seen.add(name)
                    todo.append(name)
    finally:
        if collecting:
            gc.enable()
    return sorted(set(modules) - seen - {"__init__"})


def main(argv: list[str]) -> int:
    found = unreached(REPO / "src")
    if "--write" in argv:
        BASELINE.write_text(json.dumps({"unreached": found}, indent=1) + "\n", encoding="utf-8")
    print("\n".join(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
