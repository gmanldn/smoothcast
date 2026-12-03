#!/usr/bin/env python3
"""Attribute new develop test failures to a merge SHA and list the quarantine (#2314).

    python3 scripts/ci/regression_attribution.py quarantine   # visible owner/ticket/expiry table

`new_failures` drops failures excused by a live tests/quarantine.json entry;
`first_bad` bisects an ordered list of develop merge SHAs (oldest first, newest
assumed red) with a caller-supplied ``fails(sha)`` predicate and names the first
red one, so a new failure is blamed on its merge, never on whoever ships next.
"""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import sys
from typing import Callable

QUARANTINE = Path(__file__).resolve().parents[2] / "tests" / "quarantine.json"


def _load(path: Path) -> dict:
    try:
        entries = json.loads(path.read_text())["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return entries if isinstance(entries, dict) else {}


def _status(entry, today: str) -> str:
    if not (isinstance(entry, dict) and str(entry.get("owner", "")).strip() and entry.get("ticket")):
        return "invalid"
    return "live" if str(entry.get("expires", "")) >= today else "expired"


def quarantine_rows(path: Path = QUARANTINE, today: datetime.date | None = None) -> list[dict]:
    day = (today or datetime.date.today()).isoformat()
    return [{"id": i, "status": _status(e, day),
             "owner": str(e.get("owner", "")) if isinstance(e, dict) else "",
             "ticket": e.get("ticket") if isinstance(e, dict) else None,
             "expires": str(e.get("expires", "")) if isinstance(e, dict) else ""}
            for i, e in sorted(_load(path).items())]


def new_failures(failing: list[str], path: Path = QUARANTINE, today: datetime.date | None = None) -> list[str]:
    live = {r["id"] for r in quarantine_rows(path, today) if r["status"] == "live"}
    return [i for i in failing if i not in live]


def first_bad(shas: list[str], fails: Callable[[str], bool]) -> str | None:
    """Oldest-first ``shas``; the first sha at which ``fails`` turns true, or None if the newest passes."""
    if not shas or not fails(shas[-1]):
        return None
    lo, hi = 0, len(shas) - 1  # shas[hi] is known bad
    while lo < hi:
        mid = (lo + hi) // 2
        if fails(shas[mid]):
            hi = mid
        else:
            lo = mid + 1
    return shas[hi]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["quarantine"])
    parser.parse_args(argv)
    rows = quarantine_rows()
    for r in rows:
        print(f"{r['status']:8} {r['expires']:10} #{r['ticket']} {r['owner']}  {r['id']}")
    print(f"{len(rows)} quarantined test(s)")
    return 1 if any(r["status"] != "live" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
