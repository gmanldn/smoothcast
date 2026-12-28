#!/usr/bin/env python3
"""List modules in src/ that the web product cannot reach (#9325).

    python3 scripts/ci/unreached_modules.py          # print the list
    python3 scripts/ci/unreached_modules.py --write  # rewrite docs/unreached-baseline.json

Static: every ``import`` in a reached module counts, including the ones inside functions,
and so does a string naming a src module (``-m name``, ``name.py``, ``import_module``).
That errs towards "reached", so a module listed here really has no path from the entries.

One limit: names used inside an f-string's braces are not seen. A module named only there would
be listed although it is reached; today that changes no result.

The baseline also names the issue that decides each listed module's future (wire it in,
finish it or remove it), for this list and for ``tests/unwired_modules.py``.
"""
from __future__ import annotations

import functools
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BASELINE = REPO / "docs" / "unreached-baseline.json"
ENTRIES = ("cli", "sc_core_daemon", "portal")  # the CLI, the daemon, the portal
# What installs, starts and packages the product names src modules too.
LAUNCHERS = ("sc.py", "setup/*.py", "packaging/**/*.py", "packaging/**/*.spec")


# One pass that knows comments and strings, so prose about an import is not an import. It finds
# what a walk of the syntax tree finds, in a twentieth of the processor time.
_LOADS = re.compile(
    r"""\"\"\".*?\"\"\"|\'\'\'.*?\'\'\'"""
    r"""|"([^"\\\n]*(?:\\.[^"\\\n]*)*)"|'([^'\\\n]*(?:\\.[^'\\\n]*)*)'|\#[^\n]*"""
    r"""|from(?<!\wfrom)[ \t]+([\w.]+)[ \t]+import\b|import(?<!\wimport)[ \t]+([^\n#;]+)""", re.S)


@functools.lru_cache(maxsize=4096)  # both ratchets read src/
def names(text: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(imported modules, short string literals)`` of one Python source text."""
    imported, strings = set(), set()
    for double, single, source, listed in _LOADS.findall(text):
        if source:
            imported.add(source.split(".")[0])
        elif listed:
            imported.update(part.split()[0].split(".")[0] for part in listed.split(",") if part.split())
        else:
            strings.add(double or single)
    return frozenset(imported), frozenset(strings)


def _names(path: Path) -> set[str]:
    imported, strings = names(path.read_text(encoding="utf-8"))
    return imported | {text.removesuffix(".py") for text in strings}


def unreached(src: Path, entries: tuple[str, ...] = ENTRIES) -> list[str]:
    modules = {p.stem: p for p in src.glob("*.py")}
    missing = [e for e in entries if e not in modules]
    if missing:
        raise SystemExit(f"entry module(s) not in {src}: {', '.join(missing)}")
    seen = set(entries)
    for pattern in LAUNCHERS:
        for path in src.parent.glob(pattern):
            seen |= _names(path) & modules.keys()
    todo = list(seen)
    while todo:
        new = (_names(modules[todo.pop()]) & modules.keys()) - seen
        seen |= new
        todo.extend(new)
    return sorted(set(modules) - seen - {"__init__"})


def main(argv: list[str]) -> int:
    found = unreached(REPO / "src")
    if "--write" in argv:
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        BASELINE.write_text(json.dumps({**baseline, "unreached": found}, indent=1) + "\n", encoding="utf-8")
    print("\n".join(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
