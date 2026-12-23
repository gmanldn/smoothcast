#!/usr/bin/env python3
"""Profile pytest tiers in one collection, or measure separate wall-clock budgets (#3056)."""
from __future__ import annotations

import argparse
import math
import re
import sys
import time
from pathlib import Path

from process_budget import run_bounded

ROOT = Path(__file__).resolve().parents[2]
TIERS = ("unit", "contract", "integration", "e2e")


def command(tiers: list[str], extra: list[str], workers: int) -> list[str]:
    # Zero workers means a single pytest process, with no xdist dependency.
    parallel = ["-n", str(workers)] if workers else []
    return [sys.executable, "-m", "pytest", "-m", " or ".join(tiers), "-q",
            "-p", "no:cacheprovider", *parallel, *extra]


def run_tiers(tiers: list[str], extra: list[str], workers: int, timeout: float):
    start = time.monotonic()
    result = run_bounded(command(tiers, extra, workers), cwd=ROOT, timeout=timeout, wait=30,
                         weight=workers + 1)
    return result, time.monotonic() - start


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tiers", default="unit")
    ap.add_argument("--budget", action="append", default=[], metavar="TIER=SECONDS")
    ap.add_argument("--workers", type=int, choices=range(3), default=0,
                    help="xdist workers (default: one pytest process without xdist)")
    ap.add_argument("--timeout", type=float, default=600, help="seconds per pytest invocation")
    ap.add_argument("extra", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    tiers = list(dict.fromkeys(part.strip() for part in args.tiers.split(",")))
    if any(tier not in TIERS for tier in tiers):
        ap.error("unknown or empty tier")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        ap.error("--timeout must be finite and positive")
    budgets = {}
    for entry in args.budget:
        try:
            tier, value = entry.split("=", 1)
            seconds = float(value)
        except ValueError:
            ap.error("--budget requires TIER=SECONDS")
        if tier not in tiers or tier in budgets or not math.isfinite(seconds) or seconds <= 0:
            ap.error("budget requires a selected, unique tier and finite positive seconds")
        budgets[tier] = seconds
    extra = args.extra[1:] if args.extra[:1] == ["--"] else args.extra
    if any(arg == "-n" or arg.startswith(("-n", "--numprocesses", "--dist", "--tx", "--px"))
           for arg in extra):
        ap.error("use --workers for parallelism; extra xdist options are not budgeted")
    # Budgets measure independent wall time, not aggregate per-test call seconds.
    groups = [[tier] for tier in tiers] if budgets else [tiers]
    failed = False
    for group in groups:
        result, wall = run_tiers(group, extra, args.workers, args.timeout)
        print(result.output, end="" if result.output.endswith("\n") else "\n")
        label = ",".join(group)
        match = re.search(r"(\d+) passed", result.output)
        count = int(match.group(1)) if match else 0
        over = label in budgets and wall > budgets[label]
        print(f"{label}: {count} passed; {wall:.1f}s wall; {result.status}"
              + (f"; OVER BUDGET {budgets[label]:g}s" if over else ""))
        if result.status in ("timeout", "budget-wait"):
            print(f"UNVERIFIED: {result.status}", file=sys.stderr)
        failed = failed or over or result.status != "ok"
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
