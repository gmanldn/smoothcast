#!/usr/bin/env python3
"""Report open issues that break the priority and horizon rules (#9220).

Read-only unless ``--apply approved.csv`` names an owner-approved change file
with the header ``number,add,remove`` (several labels separated by ``;``).
The rules are in ``docs/ISSUES.md``. Exit 1 means more than ``MAX_P0`` issues
carry ``P0`` or an open issue has no milestone.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import time
from urllib.parse import quote

REPO = "gmanldn/smoothcast"
MAX_P0 = 60
MAX_PAGES = 100
WRITES_PER_MINUTE = 30
HORIZONS = frozenset({"now", "next", "later", "icebox"})
BLOCKER_LABELS = frozenset({"CI_BLOCKED", "ci-blocked", "release-blocker"})
MILESTONE = re.compile(r"^(10|[1-9]) · ")  # the ten roadmap sections, "1 · ..." to "10 · ..."


def gh_api(method: str, path: str, payload: dict | None = None):
    """One REST request through the authenticated ``gh`` command."""
    command = ["gh", "api", "--method", method, path]
    if payload is not None:
        command += ["--input", "-"]
    done = subprocess.run(command, input=None if payload is None else json.dumps(payload),
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(f"gh api {method} {path} failed: {done.stderr.strip()[-300:]}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def open_issues(api, repo: str) -> list[dict]:
    """Every open issue (pull requests excluded); refuse a truncated listing."""
    found: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        rows = api("GET", f"repos/{repo}/issues?state=open&per_page=100&page={page}")
        found += [
            {"number": row["number"], "title": row.get("title") or "",
             "labels": {label["name"] for label in row.get("labels") or []},
             "milestone": (row.get("milestone") or {}).get("title") or ""}
            for row in rows if "pull_request" not in row
        ]
        if len(rows) < 100:
            return found
    raise RuntimeError(f"more than {MAX_PAGES * 100} open records; refusing a partial report")


def is_blocker(issue: dict) -> bool:
    return bool(issue["labels"] & BLOCKER_LABELS
                or issue["title"].startswith("CI_BLOCKED")
                or "[CI_BLOCKED]" in issue["title"])


def rule_breaks(issue: dict) -> list[str]:
    """The mechanically checkable rules this issue breaks."""
    labels = issue["labels"]
    broken = []
    if not MILESTONE.match(issue["milestone"]):
        broken.append("no roadmap milestone")
    if "P0" in labels and "enhancement" in labels and not is_blocker(issue):
        broken.append("P0 on a feature or hardening ticket")
    horizons = sorted(labels & HORIZONS)
    if len(horizons) > 1:
        broken.append(f"several horizon labels ({', '.join(horizons)})")
    if "now" in labels and not (is_blocker(issue) or "[SCR-" in issue["title"]
                                or {"P0", "in-flight"} <= labels):
        broken.append("`now` without a blocker, roadmap or in-flight P0 reason")
    return broken


def report(issues: list[dict]) -> tuple[str, int]:
    """The printed report and the exit status."""
    p0 = sum("P0" in issue["labels"] for issue in issues)
    orphans = sum(not issue["milestone"] for issue in issues)
    lines = [
        f"open issues: {len(issues)}",
        f"P0: {p0} (limit {MAX_P0})",
        f"now: {sum('now' in issue['labels'] for issue in issues)}",
        f"no milestone: {orphans}",
    ]
    broken = [(issue, rule_breaks(issue)) for issue in sorted(issues, key=lambda i: i["number"])]
    broken = [(issue, reasons) for issue, reasons in broken if reasons]
    lines.append(f"issues breaking a rule: {len(broken)}")
    lines += [f"  #{issue['number']} {issue['title'][:70]}: {'; '.join(reasons)}"
              for issue, reasons in broken]
    return "\n".join(lines), int(p0 > MAX_P0 or orphans > 0)


def read_changes(path: str) -> list[tuple[str, int, str]]:
    """Validate the whole approved file before anything is written."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = csv.DictReader(handle)
        if rows.fieldnames != ["number", "add", "remove"]:
            raise ValueError("the approved file must start with the header number,add,remove")
        changes = []
        for line, row in enumerate(rows, start=2):
            number = (row["number"] or "").strip()
            if not number.isdigit() or None in row:
                raise ValueError(f"line {line}: expected number,add,remove")
            found = [(action, int(number), name.strip())
                     for action in ("add", "remove")
                     for name in (row[action] or "").split(";") if name.strip()]
            if not found:
                raise ValueError(f"line {line}: no label to add or remove")
            changes += found
    return changes


def apply_changes(api, repo: str, changes: list[tuple[str, int, str]],
                  sleep=time.sleep) -> None:
    """Write the label changes, never faster than ``WRITES_PER_MINUTE``."""
    for index, (action, number, label) in enumerate(changes):
        if index:
            sleep(60 / WRITES_PER_MINUTE)
        path = f"repos/{repo}/issues/{number}/labels"
        if action == "add":
            api("POST", path, {"labels": [label]})
        else:
            api("DELETE", f"{path}/{quote(label, safe='')}")
        print(f"{action} {label!r} on #{number}")


def main(argv: list[str] | None = None, api=gh_api, sleep=time.sleep) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--apply", metavar="approved.csv",
                        help="change labels as listed in an owner-approved file")
    args = parser.parse_args(argv)
    try:
        if args.apply:
            apply_changes(api, args.repo, read_changes(args.apply), sleep)
        text, status = report(open_issues(api, args.repo))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"priority triage failed: {error}", file=sys.stderr)
        return 2
    print(text)
    return status


if __name__ == "__main__":
    sys.exit(main())
