#!/usr/bin/env python3
"""Which tickets sit under a failing test? Pure scoping for ``promote_test.py mark --scoped``.

A red qualification must not hold back tickets whose changes no failing test
exercises. A failing test id implicates its test file plus every first-party
module that file imports (one level); a ticket is *held* when any file its
commits touched is implicated, otherwise it is *clear* and may be marked tested.
Conservative by construction: an id whose test file cannot be located
implicates everything, so unattributable red never excuses a ticket.
"""
from __future__ import annotations

import ast
from typing import Callable, Iterable, Optional

ALL = "*"  # sentinel: the failure could not be scoped, so every ticket is held
_RECORD, _BODY_END = "\x1e", "\x1f"


def test_module(test_id: str) -> Optional[str]:
    """``tests.test_x.Case::name`` / ``test_x::name`` -> ``test_x``; None if unknown. Pure."""
    for part in test_id.split("::")[0].replace("/", ".").split("."):
        if part.startswith("test_") or part.endswith("_test"):
            return part
    return None


def imported_modules(source: str, known: frozenset) -> frozenset:
    """Top-level first-party module names a source file imports. Pure."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return frozenset({ALL})
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
            names.update(a.name for a in node.names)
    return frozenset(names & known)


def implicated(test_ids: Iterable[str], read: Callable[[str], Optional[str]],
               source_dirs: tuple = ("src", "scripts", "scripts/ci"),
               known: frozenset = frozenset()) -> frozenset:
    """Repo paths a set of failing test ids implicates, or ``{ALL}``. Pure given ``read``."""
    files: set = set()
    for test_id in test_ids:
        module = test_module(test_id)
        text = read(f"tests/{module}.py") if module else None
        if text is None:
            return frozenset({ALL})
        files.add(f"tests/{module}.py")
        for name in imported_modules(text, known):
            if name == ALL:
                return frozenset({ALL})
            files.update(f"{d}/{name}.py" for d in source_dirs)
    return frozenset(files)


def parse_log(raw: str) -> list:
    """``git log --no-merges --name-only --format=%x1e%B%x1f`` -> [(message, files)]. Pure."""
    commits = []
    for record in raw.split(_RECORD)[1:]:
        message, _, names = record.partition(_BODY_END)
        commits.append((message, frozenset(n for n in names.splitlines() if n.strip())))
    return commits


def split_tickets(commits: list, tickets_of: Callable[[str], list],
                  hit: frozenset) -> tuple:
    """(clear, held) ticket numbers given implicated paths ``hit``. Pure."""
    touched: dict = {}
    for message, files in commits:
        for number in tickets_of(message):
            touched.setdefault(number, set()).update(files)
    held = sorted(n for n, files in touched.items() if ALL in hit or files & hit)
    return sorted(set(touched) - set(held)), held
