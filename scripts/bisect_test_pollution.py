#!/usr/bin/env python3
"""Find the earlier test that makes a victim test fail (solo-pass, suite-fail).

Usage: python3 scripts/bisect_test_pollution.py VICTIM_NODEID [--collect-from PATH ...]

Collects the tests that run before VICTIM in suite order, then narrows the
set whose presence makes VICTIM fail until one polluter remains. It never
retries a failing test: each probe is one pytest run of (subset + victim).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable, Sequence


def narrow_polluter(candidates: Sequence[str], fails_with: Callable[[Sequence[str]], bool]) -> str | None:
    """Return the single candidate that must be present for the victim to fail.

    ``fails_with(subset)`` runs the victim after ``subset`` and reports failure.
    Returns None when the full set does not fail (not order dependent) or when
    no single candidate suffices (needs several together).
    """
    current = list(candidates)
    if not current or not fails_with(current):
        return None
    while len(current) > 1:
        half = len(current) // 2
        first, second = current[:half], current[half:]
        if fails_with(first):
            current = first
        elif fails_with(second):
            current = second
        else:
            return None
    return current[0] if fails_with(current) else None


def _pytest(args: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
                          capture_output=True, text=True, check=False)


def collect_before(victim: str, paths: Sequence[str]) -> list[str]:
    out = _pytest(["--collect-only", "-q", *paths]).stdout.splitlines()
    ids = [line.strip() for line in out if "::" in line]
    return ids[:ids.index(victim)] if victim in ids else []


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("victim")
    ap.add_argument("--collect-from", nargs="*", default=["tests"])
    ns = ap.parse_args(argv)
    before = collect_before(ns.victim, ns.collect_from)
    if not before:
        print("victim not found in collection order")
        return 2
    found = narrow_polluter(before, lambda subset: _pytest([*subset, ns.victim]).returncode != 0)
    print(found or "no single polluter found (not order dependent, or needs several tests)")
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
