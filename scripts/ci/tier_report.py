#!/usr/bin/env python3
"""Run each pytest tier and print count and wall time per tier (#699).

Report only unless --budget TIER=SECONDS is given (repeatable), then exit 1 on overrun.
    python3 scripts/ci/tier_report.py [--tiers unit,contract] [--budget unit=60] [-- pytest args]
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TIERS = ("unit", "contract", "integration", "e2e")


def run_tier(tier: str, extra: list[str]) -> tuple[int, int, float]:
    start = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-m", tier, "-q", "-n", "auto", *extra],
        cwd=ROOT, capture_output=True, text=True)
    wall = time.monotonic() - start
    m = re.search(r"(\d+) passed", proc.stdout)
    return proc.returncode, int(m.group(1)) if m else 0, wall


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tiers", default="unit")
    ap.add_argument("--budget", action="append", default=[], metavar="TIER=SECONDS")
    ap.add_argument("extra", nargs="*")
    args = ap.parse_args(argv)
    budgets = {k: float(v) for k, v in (b.split("=", 1) for b in args.budget)}
    failed = False
    for tier in args.tiers.split(","):
        rc, count, wall = run_tier(tier, args.extra)
        over = tier in budgets and wall > budgets[tier]
        print(f"{tier:<12}{count:>6} passed{wall:>9.1f}s rc={rc}"
              + (f"  OVER BUDGET {budgets[tier]:.0f}s" if over else ""))
        failed = failed or over or rc not in (0, 5)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
