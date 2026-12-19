#!/usr/bin/env python3
"""Refuse unresolved merge-conflict markers (#700, #3441).

    python3 scripts/ci/conflict_markers.py [FILE ...]      # default: files changed vs origin/develop

A marker is a column-0 ``<<<<<<< `` or ``>>>>>>> `` line (or the bare seven
characters), plus ``=======`` / ``|||||||`` only while a ``<<<<<<<`` block is
open, so RST/Markdown underlines never match. Every marker line is reported.
Cheap, takes no permit, and ``agent.py ship`` runs it even under --skip-checks
and on the queue path.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 2_000_000


def marker_lines(text: str) -> list[int]:
    """1-based line numbers of every conflict-marker line."""
    hits: list[int] = []
    inside = False
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("<<<<<<< ") or line == "<<<<<<<":
            hits.append(n)
            inside = True
        elif line.startswith(">>>>>>> ") or line == ">>>>>>>":
            hits.append(n)
            inside = False
        elif inside and (line == "=======" or line.startswith("||||||| ") or line == "|||||||"):
            hits.append(n)
    return hits


def scan(paths: list[str], root: Path = ROOT) -> list[tuple[str, list[int]]]:
    """(path, marker lines) for each existing file under *root* that has markers."""
    hits = []
    for rel in paths:
        path = root / rel
        try:
            if not path.is_file() or path.stat().st_size > MAX_BYTES:
                continue
            lines = marker_lines(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if lines:
            hits.append((rel, lines))
    return hits


def describe(hits: list[tuple[str, list[int]]]) -> str:
    return "; ".join(f"{rel} lines {', '.join(map(str, lines[:12]))}{' ...' if len(lines) > 12 else ''}"
                     for rel, lines in hits)


def changed_files(root: Path = ROOT, base: str = "origin/develop") -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=d", f"{base}...HEAD"], cwd=root,
                         capture_output=True, text=True, timeout=60, check=True).stdout
    return [f for f in out.splitlines() if f]


def main(argv: list[str] | None = None) -> int:
    files = list(sys.argv[1:] if argv is None else argv) or changed_files()
    hits = scan(files)
    if hits:
        print(f"CONFLICT MARKERS (resolve the merge; never commit markers): {describe(hits)}", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
