#!/usr/bin/env python3
"""Refuse unresolved merge-conflict markers (#700).

    python3 scripts/ci/conflict_markers.py [FILE ...]      # default: files changed vs origin/develop

A marker block is a ``<<<<<<< `` line, a later ``=======`` line and a later
``>>>>>>> `` line, all at column 0. Requiring the full ordered triplet keeps
RST/Markdown underlines and prose from false-positiving. Cheap, takes no
permit, and ``agent.py ship`` runs it even under --skip-checks.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 2_000_000


def find_markers(text: str) -> int | None:
    """1-based line of the first complete marker block, or None."""
    start = mid = None
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("<<<<<<< ") or line == "<<<<<<<":
            start, mid = n, None
        elif start and mid is None and line.rstrip() == "=======":
            mid = n
        elif start and mid and (line.startswith(">>>>>>> ") or line == ">>>>>>>"):
            return start
    return None


def scan(paths: list[str], root: Path = ROOT) -> list[tuple[str, int]]:
    hits = []
    for rel in paths:
        path = root / rel
        try:
            if not path.is_file() or path.stat().st_size > MAX_BYTES:
                continue
            line = find_markers(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if line:
            hits.append((rel, line))
    return hits


def changed_files(root: Path = ROOT, base: str = "origin/develop") -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=d", f"{base}...HEAD"], cwd=root,
                         capture_output=True, text=True, timeout=60, check=True).stdout
    return [f for f in out.splitlines() if f]


def main(argv: list[str] | None = None) -> int:
    files = list(sys.argv[1:] if argv is None else argv) or changed_files()
    hits = scan(files)
    for rel, line in hits:
        print(f"CONFLICT MARKERS: {rel}:{line} (resolve the merge; never commit markers)", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
