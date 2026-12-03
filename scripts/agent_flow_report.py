#!/usr/bin/env python3
"""Where do concurrent agents step on each other? (#2343)

Reads merged-PR history from GitHub (read-only, one ``gh pr list`` call) and
ranks the files and tickets that most PRs touch, plus open-to-merge latency.
``src/version.py`` is excluded from the file ranking and reported separately
because every ticket PR carries the version bump (#2340).

    python3 scripts/agent_flow_report.py [--limit 200] [--top 10] [--json]
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import subprocess

VERSION_FILE = "src/version.py"
_TICKET = re.compile(r"^sc/issue-(\d+)-")


def _time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def summarize(prs: list[dict], top: int = 10) -> dict:
    """Pure: rank hot files/tickets and compute merge latency from PR rows."""
    files: collections.Counter = collections.Counter()
    tickets: collections.Counter = collections.Counter()
    latencies: list[float] = []
    version_prs = 0
    prs = [pr for pr in prs if isinstance(pr, dict)]
    for pr in prs:
        paths = {str(item.get("path") or "") for item in pr.get("files") or [] if isinstance(item, dict)}
        version_prs += VERSION_FILE in paths
        files.update(paths - {VERSION_FILE, ""})
        found = _TICKET.match(str(pr.get("headRefName") or ""))
        if found:
            tickets[int(found.group(1))] += 1
        try:
            latencies.append((_time(pr["mergedAt"]) - _time(pr["createdAt"])).total_seconds())
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    latencies.sort()

    def pct(fraction: float) -> float | None:
        return round(latencies[min(len(latencies) - 1, int(len(latencies) * fraction))], 1) if latencies else None

    return {"prs": len(prs), "version_file_prs": version_prs,
            "hot_files": files.most_common(top), "hot_tickets": tickets.most_common(top),
            "merge_seconds": {"median": pct(0.5), "p90": pct(0.9), "max": latencies[-1] if latencies else None}}


def render(summary: dict) -> str:
    total = summary["prs"] or 1
    lines = [f"{summary['prs']} merged PRs; {VERSION_FILE} in {summary['version_file_prs']} "
             f"({100 * summary['version_file_prs'] // total}%)",
             "open→merge seconds: " + ", ".join(f"{k} {v}" for k, v in summary["merge_seconds"].items()),
             "", "Tickets with the most PRs (parallel slices):"]
    lines += [f"  #{number:<6} {count}" for number, count in summary["hot_tickets"]]
    lines += ["", "Files touched by the most PRs (excluding the version bump):"]
    lines += [f"  {count:>4}  {path}" for path, count in summary["hot_files"]]
    return "\n".join(lines)


def fetch(limit: int) -> list[dict]:
    result = subprocess.run(
        ["gh", "pr", "list", "--state", "merged", "-L", str(limit),
         "--json", "number,headRefName,createdAt,mergedAt,files"],
        capture_output=True, text=True, check=False)
    if result.returncode:
        raise SystemExit(f"gh pr list failed: {result.stderr.strip()[:200]}")
    try:
        rows = json.loads(result.stdout or "[]")
    except ValueError:
        raise SystemExit("gh pr list returned invalid JSON") from None
    if not isinstance(rows, list):
        raise SystemExit("gh pr list returned an unexpected payload")
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    summary = summarize(fetch(args.limit), args.top)
    print(json.dumps(summary, indent=2) if args.json else render(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
