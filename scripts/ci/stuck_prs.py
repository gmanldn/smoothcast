"""Stop ready PRs sitting unnoticed (#8746). Owner decisions, 2026-12-23.

Any open PR to develop older than two hours raises one desktop notification per head and
reason. One that has conflicted with develop for two hours is closed, so any
agent can redo the ticket on a fresh branch. Its branch is kept; nothing is
force-pushed. A PR waiting for the owner's visual approval is never closed.

One the coordinator has held for 30 minutes on a fix only its author can make is
handed back (#10026): its ticket is told once, per head, that any agent may adopt
it, with the reason and the command. The PR stays open and queued; a push is
retried at once.
"""
from __future__ import annotations

from datetime import datetime
import json
import re
import shutil
import subprocess

STUCK_AFTER = 2 * 3600
# Owner 27 Dec (#10154): the idle time after which `agent.py adopt` is already allowed.
HAND_BACK_AFTER = 30 * 60
_TICKET = re.compile(r"sc/issue-([1-9][0-9]*)-")


def notify(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "--app-name=SmoothCast", title, body],
                       check=False, timeout=10, capture_output=True)


def reason_for(number: int, head: str, conflicts: dict, approvals: dict, holds: dict) -> str:
    entry = conflicts.get(str(number))
    if isinstance(entry, dict) and entry.get("head") == head:
        return "conflicts with develop"
    notice = approvals.get(str(number))
    if isinstance(notice, dict) and notice.get("head") == head:
        return "needs your visual approval: python3 scripts/approve_visual.py " + str(number)
    held = holds.get(str(number))
    if isinstance(held, dict) and held.get("head") == head:
        return f"held: {held.get('reason', '')}"
    return "still queued"


def handed_back(number: int, head: str, held: object, approvals: dict, now: float) -> bool:
    """True when this exact head has sat on an author-only hold for HAND_BACK_AFTER."""
    notice = approvals.get(str(number))
    return (isinstance(held, dict) and held.get("head") == head and "approvals" not in held
            and not (isinstance(notice, dict) and notice.get("head") == head)
            and isinstance(held.get("since"), (int, float)) and not isinstance(held.get("since"), bool)
            and now - held["since"] >= HAND_BACK_AFTER)


def hand_back_comment(number: int, head: str, held: dict, ticket: str, now: float) -> str:
    mins = int((now - held["since"]) // 60)
    return (f"PR #{number} has been held for {mins} min at `{head}` on a fix only its author can make: "
            f"{str(held.get('reason', ''))[:600]}\n\n"
            "Handed back: any agent may adopt it. The PR stays open and queued, and a push is retried at once.\n"
            f"```sh\npython3 scripts/agent.py adopt {ticket} --why \"held {mins} min: <what you will fix>\"\n```")


def check(*, gh, repo: str, label: str, conflicts: dict, approvals: dict, seen: dict,
          now: float, holds: dict | None = None, tell=notify, log=print) -> dict:
    """Notify and release stuck PRs; return the updated once-only memo."""
    rows = json.loads(gh("pr", "list", "--repo", repo, "--base", "develop", "--state", "open",
                         "--limit", "100", "--json",
                         "number,headRefOid,headRefName,createdAt,labels") or "[]")
    kept = {}
    for row in rows:
        number, head = row["number"], row["headRefOid"]
        created = datetime.fromisoformat(row["createdAt"].replace("Z", "+00:00")).timestamp()
        # Before the age gate: the hold's own clock decides, not how old the PR is (#10154).
        ticket = _TICKET.match(row["headRefName"])
        back = f"{number}:{head}:handed-back"
        if ticket and handed_back(number, head, (holds or {}).get(str(number)), approvals, now):
            if back not in seen:
                gh("issue", "comment", ticket[1], "--repo", repo, "--body",
                   hand_back_comment(number, head, holds[str(number)], ticket[1], now))
                log(f"PR #{number}: held on an author fix; handed back on #{ticket[1]}")
            kept[back] = True
        if now - created < STUCK_AFTER:
            continue
        reason = reason_for(number, head, conflicts, approvals, holds or {})
        if label not in {entry.get("name") for entry in row.get("labels") or []}:
            reason = f"has no {label} label, so it will never merge by itself"
        since = (conflicts.get(str(number)) or {}).get("since")
        if reason == "conflicts with develop" and since and now - since >= STUCK_AFTER:
            ticket = _TICKET.match(row["headRefName"])
            gh("pr", "close", str(number), "--repo", repo, "--comment",
               "Closed automatically: conflicted with develop for over two hours (#8746). "
               "The branch is kept. Redo the ticket on a fresh branch from develop.")
            if ticket:
                gh("issue", "comment", ticket[1], "--repo", repo, "--body",
                   f"PR #{number} was closed after two hours of conflicts. Ready to be redone on "
                   f"a fresh branch; the old work is at {head}.")
            log(f"PR #{number}: closed after two hours of conflicts; branch kept")
            tell(f"SmoothCast PR #{number} released", "Conflicted for 2h; ticket is free again.")
            continue
        key = f"{number}:{head}:{reason}"
        if key not in seen:
            tell(f"SmoothCast PR #{number} is stuck", reason)
            log(f"PR #{number}: stuck over two hours; {reason}")
        kept[key] = True
    return kept
