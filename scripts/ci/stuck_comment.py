"""One comment on a stuck PR saying what it needs and from whom (#10763).

The coordinator knew why a PR was not merging but said so only in its own journal and in a
desktop notice. This leaves the reason on the PR, in one comment that is edited when the
reason changes. The reasons come from ``stuck_prs`` (the coordinator's own records) and
``queue_explain`` (GitHub). Advice only: nothing here admits, labels, approves or merges.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import time

import hold_ledger
import stuck_prs

sys.path.append(str(Path(__file__).resolve().parents[1]))  # the service starts in scripts/ci
import queue_explain

MARKER = "<!-- sc-stuck-pr v1 -->"
FIELDS = "number,title,headRefOid,headRefName,createdAt,isDraft,isCrossRepository,mergeable,labels"
LIST_LIMIT = 100
LOOK_AGAIN = 3600  # a check can finish without the PR changing; otherwise only a change is looked at
MAX_COMMENT_PAGES = 10
ASKS, ASK_AGAIN = 3, 5.0  # GitHub works a conflict out only when asked, and answers "unknown" meanwhile
_HOLD = re.compile(r"^\s*\[[^\]]*\bhold\b[^\]]*\]", re.I)
_TURN = re.compile(r"^waiting on (?:owner|author): ")
RESOLVED = (f"{MARKER}\nNothing is needed from anyone now. This PR is queued, and the coordinator "
            "will merge it when its checks pass.")


def _plain(text: str) -> str:
    """Quoted text may not notify anyone or open an HTML comment."""
    return text.replace("@", "@\u200b").replace("<!--", "<! --")[:600].rstrip(" .")


def need(row: dict, queued: bool, reason: str, held: object, fetch) -> str | None:
    """What this PR needs and from whom; empty when nothing, None when that could not be read."""
    number, head = row["number"], row["headRefOid"]
    ticket = row["headRefName"].split("-")[1]
    then = "" if queued else " It also has to be queued after that."
    if reason == "conflicts with develop" or (not queued and row.get("mergeable") == "CONFLICTING"):
        return ("**Needed from the author:** resolve the conflict with develop. "
                f"Run `python3 scripts/agent.py recover {ticket}`, merge `origin/develop` and push.{then}")
    approve = ("**Needed from the owner:** approve the change to the protected visual check with "
               f"`python3 scripts/approve_visual.py {number}`.{then}")
    if reason.startswith("needs your visual approval") or (
            reason.startswith("held: ") and hold_ledger.awaits_owner(held)):
        return approve
    if reason.startswith("held: "):
        return f"**Needed from the author:** fix this and push: {_plain(reason[6:])}.{then}"
    found = queue_explain.explain(fetch, number, head, queued=queued)
    if found is None:
        return None
    turn, text, _since = found
    if turn == queue_explain.OWNER:
        return approve
    if turn == queue_explain.AUTHOR:
        return f"**Needed from the author:** fix this and push: {_plain(_TURN.sub('', text))}.{then}"
    if queued:
        return ""
    if row.get("isDraft"):
        return ("**Needed from the author:** this is still a draft, so the queue ignores it. When it is finished "
                "and reviewed, mark it ready and queue it with the `sc-integration-ready` label. If it is waiting "
                "on purpose, start its title with the reason, such as `[hold until 2.9.0 ships]`.")
    return ("**Needed from the author or a reviewer:** queue it. It has no `sc-integration-ready` label, so it will "
            "never merge by itself. No failing check or conflict was found.")


def _find(gh, repo: str, number: int) -> dict:
    """Our own earlier comment, if the local record of it was lost."""
    login = json.loads(gh("api", "user"))["login"]
    for page in range(1, MAX_COMMENT_PAGES + 1):
        rows = json.loads(gh("api", f"repos/{repo}/issues/{number}/comments?per_page=100&page={page}"))
        for row in rows:
            if row["user"]["login"] == login and row["body"].startswith(MARKER):
                return {"id": row["id"], "body": row["body"]}
        if len(rows) < 100:
            return {}
    raise RuntimeError("too many comments to be sure there is no earlier one")


def _publish(gh, repo: str, number: int, body: str, entry: dict) -> None:
    if entry.get("id") is None:
        entry.update(_find(gh, repo, number))
    if entry.get("id") is None:
        made = json.loads(gh("api", "-X", "POST", f"repos/{repo}/issues/{number}/comments", "-f", f"body={body}"))
        entry.update(id=made["id"], body=body)
    elif entry.get("body") != body:
        known, entry["id"] = entry["id"], None  # if it was deleted, the next pass searches again
        gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{known}", "-f", f"body={body}")
        entry.update(id=known, body=body)


def _unsettled(row: dict, label: str) -> bool:
    """GitHub has not worked out yet whether this unqueued PR conflicts with develop."""
    queued = label in {entry.get("name") for entry in row.get("labels") or []}
    return not queued and row.get("mergeable") not in ("MERGEABLE", "CONFLICTING")


def _rows(gh, repo: str, label: str, spent: Callable[[], bool], pause: Callable[[float], None]) -> list[dict]:
    """The open PRs. "Unknown" means ask again; a PR that stays unknown is asked about in the next pass."""
    for ask in range(ASKS):
        if ask:
            pause(ASK_AGAIN)
        rows = json.loads(gh("pr", "list", "--repo", repo, "--base", "develop", "--state", "open",
                             "--limit", str(LIST_LIMIT), "--json", FIELDS) or "[]")
        if spent() or not any(_unsettled(row, label) for row in rows):
            break
    return rows


def update(*, gh, repo: str, label: str, conflicts: dict, approvals: dict, holds: dict, memo: dict,
           save: Callable[[dict], None], now: float, spent: Callable[[], bool] = lambda: False, log=print,
           pause: Callable[[float], None] = time.sleep) -> None:
    """Write or edit the comment of each stuck PR, longest unseen first, until time is *spent*."""
    rows = _rows(gh, repo, label, spent, pause)
    if len(rows) < LIST_LIMIT:
        still_open = {str(row["number"]) for row in rows}
        for number in [number for number in memo if number not in still_open]:
            del memo[number]
    due = []
    for row in rows:
        number = str(row["number"])
        created = datetime.fromisoformat(row["createdAt"].replace("Z", "+00:00")).timestamp()
        if (now - created < stuck_prs.STUCK_AFTER or _HOLD.match(row["title"]) or row.get("isCrossRepository")
                or not stuck_prs._TICKET.match(row["headRefName"])):
            continue
        queued = label in {entry.get("name") for entry in row.get("labels") or []}
        if _unsettled(row, label):
            log(f"PR #{number}: GitHub does not know yet whether it conflicts; asking again in the next pass")
            continue  # keep what is there
        reason = stuck_prs.reason_for(row["number"], row["headRefOid"], conflicts, approvals, holds)
        conflict = not queued and row["mergeable"] == "CONFLICTING"
        key = [row["headRefOid"], queued, bool(row.get("isDraft")), conflict, reason]
        entry = memo.get(number) if isinstance(memo.get(number), dict) else {}
        if entry.get("key") != key or now - entry["looked"] >= LOOK_AGAIN:
            due.append((entry.get("looked", 0), row["number"], row, queued, reason, key, entry))
    for _looked, number, row, queued, reason, key, entry in sorted(due, key=lambda item: item[:2]):
        if spent():
            return
        memo[str(number)] = entry
        entry.pop("key", None)  # until this look succeeds, the next pass looks again
        entry["looked"] = now
        try:
            text = need(row, queued, reason, holds.get(str(number)),
                        lambda path: json.loads(gh("api", path)))
            if text is not None:
                if text:
                    _publish(gh, repo, number,
                             f"{MARKER}\n**This PR has been open for over two hours and is not merging.**\n\n{text}\n\n"
                             "_The merge coordinator edits this comment when the reason changes._", entry)
                elif "id" in entry:
                    _publish(gh, repo, number, RESOLVED, entry)
                entry["key"] = key
        except Exception as exc:  # noqa: BLE001 - a comment is advice; the next pass tries again
            log(f"PR #{number}: stuck comment not updated ({type(exc).__name__})")
        save(memo)
