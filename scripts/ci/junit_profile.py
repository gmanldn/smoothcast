#!/usr/bin/env python3
"""Profile existing JUnit and hosted job durations; never rerun tests."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

MAX_XML = 32 * 1024 * 1024
MAX_CASES = 100_000
MODULE = re.compile(r"test_[A-Za-z0-9_]+")


def profile(path: Path) -> list[tuple[str, float, int, int, int]]:
    """Rows: module, aggregate case seconds, count, red, skipped."""
    with path.open("rb") as stream:
        raw = stream.read(MAX_XML + 1)
    if len(raw) > MAX_XML or b"\0" in raw or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
        raise ValueError("oversized or unsafe JUnit XML")
    root = ET.fromstring(raw)
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("unexpected JUnit root")
    totals = defaultdict(lambda: [0.0, 0, 0, 0])
    for count, case in enumerate(root.iter("testcase"), 1):
        if count > MAX_CASES:
            raise ValueError("JUnit case budget exceeded")
        seconds = float(case.get("time", "0"))
        if not math.isfinite(seconds) or not 0 <= seconds <= 86400:
            raise ValueError("invalid testcase duration")
        # Pytest xunit2 classname contains module and optional class. Restrict
        # output to safe module names, never print captured output or case IDs.
        parts = case.get("classname", "").split(".")
        name = next((part for part in parts if MODULE.fullmatch(part)), "unattributed")
        row = totals[name]
        row[0] += seconds
        row[1] += 1
        row[2] += int(case.find("failure") is not None or case.find("error") is not None)
        row[3] += int(case.find("skipped") is not None)
    if not totals:
        raise ValueError("empty JUnit report")
    return sorted(((name, *row) for name, row in totals.items()),
                  key=lambda row: (-row[1], row[0]))


def render(rows: list[tuple[str, float, int, int, int]], limit: int = 15) -> str:
    total = sum(row[1] for row in rows)
    cases = sum(row[2] for row in rows)
    red = sum(row[3] for row in rows)
    skipped = sum(row[4] for row in rows)
    lines = ["### Regression cost profile",
             f"{cases} reported cases; {red} failed/errored; {skipped} skipped; "
             f"{total:.1f} aggregate case-seconds (not elapsed wall time).",
             "", "| Module | Case seconds | Share | Cases | Red | Skipped |",
             "|---|---:|---:|---:|---:|---:|"]
    for name, seconds, count, failures, skips in rows[:limit]:
        share = 100 * seconds / total if total else 0
        lines.append(f"| {name} | {seconds:.2f} | {share:.1f}% | {count} | {failures} | {skips} |")
    return "\n".join(lines) + "\n"



def job_cost(path: Path, limit: int = 15) -> str:
    """Summarise completed jobs from one API response, without guessing dependencies."""
    with path.open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("job response exceeds budget")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid job response")
    jobs = data.get("jobs")
    if not isinstance(jobs, list) or len(jobs) > 100 or data.get("total_count") != len(jobs):
        raise ValueError("incomplete job response")
    rows = []
    seen = set()
    for job in jobs:
        if not isinstance(job, dict) or type(job.get("id")) is not int or job["id"] in seen:
            raise ValueError("invalid or duplicate job")
        seen.add(job["id"])
        if job.get("status") != "completed" or job.get("conclusion") == "skipped":
            continue
        start, end = job.get("started_at"), job.get("completed_at")
        if not isinstance(start, str) or not isinstance(end, str):
            raise ValueError("missing completed job timestamps")
        start = datetime.fromisoformat(start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("job timestamps must include timezone")
        seconds = (end - start).total_seconds()
        if not 0 <= seconds <= 86400:
            raise ValueError("invalid job duration")
        # Never interpolate arbitrary markdown or HTML from remote job metadata.
        name = re.sub(r"[^A-Za-z0-9 ._()/+:-]", "?", str(job.get("name", "")))[:160]
        status = re.sub(r"[^a-z_]", "", str(job.get("conclusion", "")))[:32]
        rows.append((seconds, name, status, start, end))
    if not rows:
        raise ValueError("no completed jobs")
    elapsed = (max(row[4] for row in rows) - min(row[3] for row in rows)).total_seconds()
    total = sum(row[0] for row in rows)
    lines = ["### Hosted qualification cost (completed jobs only)",
             f"{len(rows)} completed non-skipped jobs; {total / 60:.1f} runner-minutes; "
             f"{elapsed / 60:.1f} minutes from first start to last finish.",
             "Runner-minutes are summed job durations, not billed minutes or a dependency critical path.",
             "", "| Longest completed jobs | Minutes | Result |", "|---|---:|---|"]
    for seconds, name, status, _, _ in sorted(rows, key=lambda row: (-row[0], row[1]))[:limit]:
        lines.append(f"| {name} | {seconds / 60:.1f} | {status} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--jobs", action="store_true", help="profile a bounded GitHub jobs JSON response")
    parser.add_argument("--limit", type=int, choices=range(1, 51), default=15)
    args = parser.parse_args(argv)
    try:
        print(job_cost(args.report, args.limit) if args.jobs else render(profile(args.report), args.limit), end="")
    except (OSError, ValueError, TypeError, RecursionError, ET.ParseError) as exc:
        print(f"CI profiling unavailable: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
