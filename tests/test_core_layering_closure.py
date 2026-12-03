"""Core closure guard (#690): every src module a CORE module imports must itself be CORE.

Catches the case where a core module gains a dependency on a new sibling that was never
registered, so the purity ratchet silently stops covering the real import closure.
"""
from __future__ import annotations

from test_core_purity import CORE, SRC, _imports


def test_core_entries_exist_and_are_unique():
    assert len(CORE) == len(set(CORE)), "duplicate CORE entries"
    missing = [n for n in CORE if not (SRC / f"{n}.py").is_file()]
    assert not missing, f"CORE lists modules that do not exist: {missing}"


def test_core_closure_is_core():
    src = {p.stem for p in SRC.glob("*.py")}
    core = set(CORE)
    leaks = {n: sorted(m for m in _imports(SRC / f"{n}.py") if m in src and m != n and m not in core)
             for n in CORE}
    leaks = {n: m for n, m in leaks.items() if m}
    assert not leaks, f"core modules import unregistered siblings: {leaks}"
