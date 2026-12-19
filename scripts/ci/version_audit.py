#!/usr/bin/env python3
"""Read-only, gap-aware audit of the first-parent release sequence (#2313).

Complements (never replaces) check_version_history.py: that guard rejects
invalid transitions; this report also shows drift it tolerates, so a single
writer (integration queue) or reviewer can see it cheaply:

    python3 scripts/ci/version_audit.py --rev origin/develop --limit 200

Findings per first-parent step: ``regression`` (version went down),
``gap`` (PATCH skipped numbers, or MINOR/MAJOR did not reset lower parts),
``unstamped`` (integration with no version change). Exit 1 on regression or
gap; unstamped integrations are informational. Never writes anything.
"""
from __future__ import annotations

import argparse
import subprocess
import sys

from check_version_history import VERSION_FILE, VersionHistoryError, parse_version

Version = tuple[int, int, int]


def classify(before: Version, after: Version) -> str | None:
    """Return None for a clean +1 step, else the finding kind."""
    if after == before:
        return "unstamped"
    if after < before:
        return "regression"
    if after in ((before[0], before[1], before[2] + 1),
                 (before[0], before[1] + 1, 0), (before[0] + 1, 0, 0)):
        return None
    return "gap"


def audit(steps: list[tuple[str, Version]]) -> list[tuple[str, str, Version, Version]]:
    """steps: oldest-first (sha, version). Returns (kind, sha, before, after)."""
    found = []
    for (_, before), (sha, after) in zip(steps, steps[1:]):
        kind = classify(before, after)
        if kind:
            found.append((kind, sha, before, after))
    return found


def first_parent_versions(rev: str, limit: int) -> list[tuple[str, Version]]:
    def git(*a: str) -> str:
        proc = subprocess.run(["git", *a], capture_output=True, text=True)
        if proc.returncode:
            raise VersionHistoryError(f"git {a[0]} failed: {proc.stderr.strip()[:200]}")
        return proc.stdout
    shas = git("rev-list", "--first-parent", f"--max-count={limit + 1}", rev).split()
    steps = [(s, parse_version(git("show", f"{s}:{VERSION_FILE}"))) for s in reversed(shas)]
    return steps


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--rev", default="origin/develop")
    p.add_argument("--limit", type=int, default=200)
    a = p.parse_args(argv)
    try:
        findings = audit(first_parent_versions(a.rev, a.limit))
    except VersionHistoryError as exc:
        print(f"VERSION AUDIT FAILED: {exc}", file=sys.stderr)
        return 2
    fmt = lambda v: ".".join(map(str, v))  # noqa: E731
    for kind, sha, before, after in findings:
        print(f"{kind:10} {sha[:12]} {fmt(before)} -> {fmt(after)}")
    bad = [f for f in findings if f[0] != "unstamped"]
    print(f"{len(findings)} finding(s), {len(bad)} blocking")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
