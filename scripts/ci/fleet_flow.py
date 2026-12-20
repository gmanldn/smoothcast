#!/usr/bin/env python3
"""Read-only fleet flow: current GitHub snapshots, not an acceptance ledger."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import re
import subprocess
import sys

REPO = "gmanldn/smoothcast"
BRANCH = re.compile(r"sc/issue-([1-9][0-9]*)-[a-zA-Z0-9._-]+")


def stamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return result.astimezone(timezone.utc)


def api(path):
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True,
                            timeout=45, check=True)
    return json.loads(result.stdout)


def pages(endpoint, max_pages, *, cutoff=None, fetch=api):
    """Bounded complete traversal (or descending updated-time prefix)."""
    rows, seen = [], set()
    previous = None
    for page in range(1, max_pages + 1):
        batch = fetch(f"repos/{REPO}/{endpoint}&per_page=100&page={page}")
        if not isinstance(batch, list) or len(batch) > 100:
            raise ValueError("invalid GitHub page")
        for row in batch:
            if not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] < 1:
                raise ValueError("invalid GitHub row")
            if row["number"] in seen:
                raise ValueError("pagination moved during read; retry report")
            seen.add(row["number"])
            if cutoff is not None:
                updated = stamp(row["updated_at"])
                if previous is not None and updated > previous:
                    raise ValueError("PR update order changed; retry report")
                previous = updated
                if updated < cutoff:
                    return rows
            rows.append(row)
        if len(batch) < 100:
            return rows
    raise ValueError("pagination bound reached; increase --max-pages")


def ticket_number(pr):
    head = pr["head"]
    source = head["repo"]
    if source is None or source["full_name"].casefold() != REPO.casefold():
        return None
    if pr["base"]["ref"] != "develop":
        return None
    match = BRANCH.fullmatch(head["ref"])
    return int(match[1]) if match else None


def latency_summary(seconds):
    """Observed PR-open-to-merge seconds; nearest-rank P95, ordinary median."""
    import math
    import statistics

    values = sorted(seconds)
    if not values:
        return {"samples": 0, "median_seconds": None, "p95_seconds": None}
    return {"samples": len(values),
            "median_seconds": round(statistics.median(values), 1),
            "p95_seconds": round(values[math.ceil(.95 * len(values)) - 1], 1)}


def summarise(issues, open_issues, prs, open_prs, start, end):
    """Separate observable issue flow from canonical ticket PR integrations."""
    days = {}
    day = start.date()
    while day <= end.date():
        days[day.isoformat()] = {"opened": 0, "latest_closed": 0,
                                 "merged_ticket_prs": 0, "tickets_integrated": set()}
        day += timedelta(days=1)
    def bucket(value):
        if value is None:
            return None
        when = stamp(value)
        return days[when.date().isoformat()] if start <= when < end else None

    for issue in issues:
        if "pull_request" in issue:
            continue
        if (row := bucket(issue["created_at"])) is not None:
            row["opened"] += 1
        if issue["state"] == "closed" and (row := bucket(issue["closed_at"])) is not None:
            row["latest_closed"] += 1
    integrated = set()
    delivery = {"all": [], "queue_label": [], "other": []}
    invalid_delivery = 0
    for pr in prs:
        number = ticket_number(pr)
        if number is not None and (row := bucket(pr["merged_at"])) is not None:
            row["merged_ticket_prs"] += 1
            row["tickets_integrated"].add(number)
            integrated.add(number)
            try:
                elapsed = (stamp(pr["merged_at"]) - stamp(pr["created_at"])).total_seconds()
                if elapsed < 0:
                    raise ValueError("merge precedes creation")
                cohort = ("queue_label" if any(label["name"] == "sc-integration-ready"
                                                for label in pr["labels"]) else "other")
            except (ValueError, KeyError, TypeError, AttributeError):
                invalid_delivery += 1
            else:
                delivery["all"].append(elapsed)
                delivery[cohort].append(elapsed)
    for row in days.values():
        row["tickets_integrated"] = len(row["tickets_integrated"])
        row["net_observed_opened"] = row["opened"] - row["latest_closed"]
    backlog = [i for i in open_issues if "pull_request" not in i and i["state"] == "open"]
    waiting = sum(any(label["name"] == "awaiting-verification" for label in i["labels"])
                  for i in backlog)
    pending = [(pr, ticket_number(pr)) for pr in open_prs if pr["state"] == "open"]
    # A PR opened after the report cutoff (it is read after `end` is fixed)
    # is outside this snapshot; ignore it rather than failing the whole report.
    pending = [(pr, n) for pr, n in pending
               if n is not None and stamp(pr["created_at"]) <= end]
    ages = [(end - stamp(pr["created_at"])).total_seconds() / 3600 for pr, _ in pending]
    return {"start_utc": start.isoformat(), "end_utc": end.isoformat(),
            "daily": days, "distinct_tickets_integrated": len(integrated),
            "current_open_issues": len(backlog), "awaiting_verification_label": waiting,
            "pending_ticket_prs": len(pending), "pending_distinct_tickets": len({n for _, n in pending}),
            "serial_queue_label": sum(any(label["name"] == "sc-integration-ready" for label in pr["labels"])
                                      for pr, _ in pending),
            "oldest_pending_pr_age_hours": round(max(ages), 1) if ages else None,
            "pr_open_to_merge": {name: latency_summary(values) for name, values in delivery.items()},
            "invalid_delivery_timestamps": invalid_delivery}


def collect(days, max_pages, now=None, fetch=api):
    end = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    start = end.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    since = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    issues = pages(f"issues?state=all&since={since}", max_pages, fetch=fetch)
    backlog = pages("issues?state=open", max_pages, fetch=fetch)
    prs = pages("pulls?state=all&base=develop&sort=updated&direction=desc", max_pages,
                cutoff=start, fetch=fetch)
    pending = pages("pulls?state=open&base=develop", max_pages, fetch=fetch)
    return summarise(issues, backlog, prs, pending, start, end)


def human(report):
    lines = [f"UTC window {report['start_utc']} to {report['end_utc']}",
             "date        opened  latest closed  net observed  merged PRs  tickets integrated"]
    for day, row in report["daily"].items():
        lines.append(f"{day}  {row['opened']:>6}  {row['latest_closed']:>13}  "
                     f"{row['net_observed_opened']:>12}  {row['merged_ticket_prs']:>10}  "
                     f"{row['tickets_integrated']:>18}")
    lines += [f"Current open issues: {report['current_open_issues']}; awaiting-verification label: "
              f"{report['awaiting_verification_label']}; distinct tickets integrated in window: "
              f"{report['distinct_tickets_integrated']}",
              f"Pending ticket PRs: {report['pending_ticket_prs']} across "
              f"{report['pending_distinct_tickets']} tickets; serial queue: {report['serial_queue_label']}; "
              f"oldest PR age (hours): {report['oldest_pending_pr_age_hours'] if report['oldest_pending_pr_age_hours'] is not None else 'n/a'}",
              "Snapshots are not atomic or full event history; reopened/previous closures are not counted.",
              "Merged PRs and closed issues do not independently prove qualified acceptance or duplicate work."]
    lines.append("Observed PR open-to-merge (seconds; not commit-to-merge or qualification latency):")
    for name, row in report["pr_open_to_merge"].items():
        median = row["median_seconds"] if row["samples"] else "n/a"
        p95 = row["p95_seconds"] if row["samples"] else "n/a"
        lines.append(f"  {name}: n={row['samples']}; median={median}; P95={p95}")
    lines.append(f"Excluded invalid delivery records: {report['invalid_delivery_timestamps']}. "
                 "Queue label is current snapshot, not historical handoff; drafts and recovery PRs may skew durations.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=range(1, 32), default=1,
                        help="UTC calendar dates including today's partial date")
    parser.add_argument("--max-pages", type=int, choices=range(1, 101), default=20,
                        help="maximum pages per snapshot; refuse incomplete data")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = collect(args.days, args.max_pages)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        print(f"fleet flow unavailable: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
