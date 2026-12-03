#!/usr/bin/env python3
"""One call: the next ticket an agent can start without wasting a turn (#2433).

Agents lost turns on tickets that were already claimed, overlapped a live
claim's files, were blocked on a human, or whose fix had already landed on
develop. This ranks open issues and drops those, printing at most ``--limit``
ready picks with their exact start command and a one-line reason per skip
class. Read-only: it never claims anything.

    python3 scripts/agent_pick.py [--limit 3] [--lane src/portal] [--why]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent  # noqa: E402

SKIP_LABELS = {
    "awaiting-verification": "fix already landed; verify it, do not rebuild",
    "needs-human": "needs a human decision",
    "needs-human-decision": "needs a human decision",
    "needs-split": "too big; split first",
    "later": "scheduled for later",
    "blocked": "blocked",
    "wontfix": "declined",
    "epic": "epic; pick a slice ticket",
}
_LANDED = re.compile(r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+#(\d+)", re.IGNORECASE)
_PRIORITY = re.compile(r"\bP([0-3])\b")


def landed_numbers(log_text: str) -> set[int]:
    """Issue numbers that recent develop commits say they fix/close."""
    return {int(n) for n in _LANDED.findall(log_text or "")}


def priority(issue: dict) -> int:
    for label in issue.get("labels", ()):
        found = _PRIORITY.fullmatch(label)
        if found:
            return int(found.group(1))
    found = _PRIORITY.search(issue.get("title", ""))
    return int(found.group(1)) if found else 4


def rank_key(issue: dict, files: set[str]) -> tuple:
    labels = set(issue.get("labels", ()))
    urgency = 0 if "now" in labels else 1 if "next" in labels else 2
    ready = 0 if "agent-ready" in labels else 1
    # Small, well-named scopes finish in one slice; unknown scope sorts after them.
    scope = len(files) if files else 99
    return (priority(issue), urgency, ready, scope, issue["number"])


def triage(issues: list[dict], claims: list[dict], landed: set[int], me: str,
           lane: str = "", limit: int = 3, files_of=None) -> tuple[list[dict], collections.Counter]:
    """Pure ranking: returns (picks, skip-reason counts)."""
    files_of = files_of or (lambda issue: agent.predicted_files(issue.get("body") or ""))
    skipped: collections.Counter = collections.Counter()
    ready: list[tuple[tuple, dict, set[str]]] = []
    for issue in issues:
        labels = set(issue.get("labels", ()))
        reason = next((why for label, why in SKIP_LABELS.items() if label in labels), None)
        if reason:
            skipped[reason] += 1
            continue
        if issue["number"] in landed:
            skipped["a recent develop commit already says it fixes this"] += 1
            continue
        files = files_of(issue)
        if lane and files and not any(lane in f for f in files):
            skipped[f"outside lane {lane}"] += 1
            continue
        blocked = agent.conflicts(issue["number"], files, me, claims)
        if blocked:
            skipped["claimed or overlapping a live claim"] += 1
            continue
        ready.append((rank_key(issue, files), issue, files))
    ready.sort(key=lambda item: item[0])
    picks = [{"number": issue["number"], "title": issue["title"], "priority": priority(issue),
              "files": sorted(files)[:4], "start": f"python3 scripts/agent.py start {issue['number']}"}
             for _, issue, files in ready[:limit]]
    return picks, skipped


def fetch_issues() -> list[dict]:
    out = subprocess.run(["gh", "issue", "list", "--state", "open", "-L", "400",
                          "--json", "number,title,body,labels"],
                         capture_output=True, text=True, check=False)
    if out.returncode:
        raise SystemExit(f"gh issue list failed: {out.stderr.strip()[:200]}")
    return normalize_issues(out.stdout)


def normalize_issues(text: str) -> list[dict]:
    """Parse ``gh issue list`` JSON defensively: drop rows that are not usable issues."""
    try:
        rows = json.loads(text or "[]")
    except ValueError:
        raise SystemExit("gh issue list returned invalid JSON") from None
    if not isinstance(rows, list):
        raise SystemExit("gh issue list returned an unexpected payload")
    issues = []
    for row in rows:
        number = row.get("number") if isinstance(row, dict) else None
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        labels = [label["name"] for label in row.get("labels") or []
                  if isinstance(label, dict) and isinstance(label.get("name"), str)]
        issues.append({**row, "title": str(row.get("title") or ""), "body": str(row.get("body") or ""),
                       "labels": labels})
    return issues


def recent_landed() -> set[int]:
    out = subprocess.run(["git", "log", "origin/develop", "--since=3 days ago", "--format=%s%n%b"],
                         capture_output=True, text=True, check=False, cwd=agent.ROOT)
    return landed_numbers(out.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--lane", default="", help="only tickets whose files contain this substring")
    parser.add_argument("--why", action="store_true", help="also print why tickets were skipped")
    args = parser.parse_args(argv)
    subprocess.run(["git", "fetch", "-q", "origin", "develop"], cwd=agent.ROOT, capture_output=True, check=False)
    claims = agent.active_claims(agent.parse_events(agent.recent_comments()), agent.utcnow())
    me = os.environ.get("SC_AGENT") or agent.agent_id()
    picks, skipped = triage(fetch_issues(), claims, recent_landed(), me, args.lane, args.limit)
    if not picks:
        print("nothing ready: every open ticket is claimed, landed, blocked or out of lane")
    for pick in picks:
        print(f"#{pick['number']} P{pick['priority']} {pick['title'][:90]}")
        print(f"   files: {', '.join(pick['files']) or 'unknown (read the brief)'}")
        print(f"   {pick['start']}")
    if args.why:
        for reason, count in skipped.most_common():
            print(f"skipped {count}: {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
