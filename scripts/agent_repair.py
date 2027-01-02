"""Fail-closed, exact-source recovery eligibility; no GitHub mutations."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"[a-zA-Z0-9_./-]{1,240}")


@dataclass(frozen=True)
class Request:
    pr: int
    head: str
    paths: tuple[str, ...]


def read_requests(path: Path) -> dict[int, Request]:
    """Only bounded, well-formed local coordinator conflict evidence qualifies."""
    try:
        if path.stat().st_size > 1_000_000:
            return {}
        memo = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(memo, dict) or len(memo) > 1000:
        return {}
    found = {}
    for key, row in memo.items():
        if not re.fullmatch(r"[1-9][0-9]{0,9}", key) or not isinstance(row, dict):
            continue
        head, paths = row.get("head"), row.get("paths")
        if not isinstance(head, str) or not SHA.fullmatch(head):
            continue
        if not isinstance(paths, list) or not 1 <= len(paths) <= 32:
            continue
        if any(not isinstance(p, str) or not PATH.fullmatch(p) or p.startswith("/")
               or ".." in p.split("/") for p in paths):
            continue
        pr = int(key)
        found[pr] = Request(pr, head, tuple(sorted(set(paths))))
    return found


def journal_matches(prior: object, issue: int, branch: str, request: Request) -> bool:
    """Original source receipt only; one automatic repair assignment per head."""
    if (not isinstance(prior, dict) or prior.get("issue") != issue or prior.get("branch") != branch
            or prior.get("conflict_repair_head") == request.head
            or "pending_push" in prior or "pending_handover" in prior):
        return False
    receipt = prior.get("pending_pr")
    return (isinstance(receipt, dict) and receipt.get("queued") is True
            and receipt.get("pr") == request.pr and receipt.get("sha") == request.head
            and not receipt.get("merge_sha"))


def pr_matches(row: object, branch: str, request: Request) -> bool:
    """A current, open, ready source PR with no independent merge authority."""
    if not isinstance(row, dict) or not isinstance(row.get("labels"), list):
        return False
    labels = {label.get("name") for label in row["labels"] if isinstance(label, dict)
              and isinstance(label.get("name"), str)}
    return (row.get("number") == request.pr and row.get("headRefName") == branch
            and row.get("headRefOid") == request.head and row.get("baseRefName") == "develop"
            and row.get("state") == "OPEN" and row.get("isCrossRepository") is False
            and row.get("isDraft") is False and "autoMergeRequest" in row
            and row["autoMergeRequest"] is None and "sc-integration-ready" in labels)


# The coordinator's existing trusted ticket hand-back comment is the durable
# cross-host repair request. Never treat its human instructions as shell input.
_HAND_BACK = re.compile(
    r"\APR #([1-9][0-9]*) has been held for ([0-9]+) min at `([0-9a-f]{40})` "
    r"on a fix only its author can make:")
_BRANCH = re.compile(r"sc/issue-([1-9][0-9]*)-[A-Za-z0-9._-]+")
_MAX_SCAN = 8
_OLDEST_SCAN = 4
_ROTATE_SECONDS = 60


def held_candidates(rows: object, *, now: float | None = None) -> list[tuple[int, int, str, str]]:
    """Bounded oldest-first prefix plus rotating tail; never take clean, draft or fork work."""
    if not isinstance(rows, list):
        return []
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        branch, head, pr = (row.get(key) for key in ("headRefName", "headRefOid", "number"))
        ticket = _BRANCH.fullmatch(branch) if isinstance(branch, str) else None
        checks = row.get("statusCheckRollup")
        if (ticket is None or not isinstance(head, str) or not SHA.fullmatch(head)
                or type(pr) is not int or pr < 1 or not isinstance(checks, list)
                or not any(isinstance(c, dict) and c.get("conclusion") == "FAILURE" for c in checks)):
            continue
        request = Request(pr, head, ())
        if pr_matches(row, branch, request):
            candidates.append((int(ticket[1]), pr, branch, head))
    counts = {}
    for ticket, *_ in candidates:
        counts[ticket] = counts.get(ticket, 0) + 1
    ordered = sorted((c for c in candidates if counts[c[0]] == 1), key=lambda c: c[1])
    if len(ordered) <= _MAX_SCAN:
        return ordered
    # Each independent dispatcher sees the same bounded window during a minute.
    # Keep the oldest four preferred but do not let permanently ineligible PRs
    # consume every discovery slot. No shared cursor or extra GitHub requests.
    prefix, tail = ordered[:_OLDEST_SCAN], ordered[_OLDEST_SCAN:]
    width = _MAX_SCAN - _OLDEST_SCAN
    window = int((time.time() if now is None else now) // _ROTATE_SECONDS)
    start = (window * width) % len(tail)
    return prefix + [tail[(start + offset) % len(tail)] for offset in range(width)]


_SOURCE_REFUSALS = ("invalid test source: ", "unregistered browser qualification suites: ",
                    "source history changes generated metadata:")


def source_candidates(rows: object, *, now: float | None = None) -> list[tuple[int, int, str, str]]:
    """Probe at most two exact PRs with no failed or pending hosted checks.

    Eligibility here is only for reading comments; adoption requires a trusted
    exact-head deterministic source refusal and the normal idle-owner fences.
    """
    from time import time

    if not isinstance(rows, list):
        return []
    candidates, counts = [], {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        branch, head, pr = (row.get(key) for key in ("headRefName", "headRefOid", "number"))
        ticket = _BRANCH.fullmatch(branch) if isinstance(branch, str) else None
        if (ticket is None or not isinstance(head, str) or not SHA.fullmatch(head)
                or type(pr) is not int or pr < 1):
            continue
        number = int(ticket[1])
        if not pr_matches(row, branch, Request(pr, head, ())):
            continue
        counts[number] = counts.get(number, 0) + 1
        checks = row.get("statusCheckRollup")
        if not isinstance(checks, list) or not all(
                isinstance(c, dict) and (
                    (c.get("status") == "COMPLETED" and c.get("conclusion") == "SUCCESS")
                    or (c.get("state") == "SUCCESS" and "conclusion" not in c))
                for c in checks):
            continue
        candidates.append((number, pr, branch, head))
    ordered = sorted((c for c in candidates if counts[c[0]] == 1), key=lambda c: c[1])
    if len(ordered) <= 2:
        return ordered
    start = (int((time() if now is None else now) // 60) * 2) % len(ordered)
    return [ordered[start], ordered[(start + 1) % len(ordered)]]


def handed_back(comments: list[dict], pr: int, head: str, *, source_only=False) -> bool:
    """Only a trusted exact-head author-fix hand-back, not arbitrary PR chatter."""
    for comment in reversed(comments):
        if comment.get("author_association") not in {"OWNER", "MEMBER", "COLLABORATOR"}:
            continue
        body = comment.get("body")
        match = _HAND_BACK.match(body) if isinstance(body, str) else None
        if (match and int(match[1]) == pr and int(match[2]) >= 30 and match[3] == head
                and "Handed back: any agent may adopt it." in body):
            reason = body[match.end():].strip().split("\n", 1)[0]
            if not source_only or reason.startswith(_SOURCE_REFUSALS):
                return True
    return False


def start_held_repair(agent) -> int | None:
    """Hand idle remote repairs to a normal worker, not the merge coordinator."""
    import agent_adopt
    import subprocess

    try:
        rows = agent.queue_json("pr", "list", "--base", "develop", "--state", "open",
                                "--label", "sc-integration-ready", "--limit", "1000", "--json",
                                "number,headRefName,headRefOid,baseRefName,state,isCrossRepository,"
                                "isDraft,labels,autoMergeRequest,statusCheckRollup")
    except (agent.td.DigestError, OSError, subprocess.SubprocessError) as exc:
        print(f"held PR discovery deferred: {exc}")
        return None
    red = held_candidates(rows)
    source = source_candidates(rows)
    # Retain the rotating red tail from the fair discovery policy; spend up
    # to two of the existing comment probes on pre-publication failures.
    budget = _MAX_SCAN - len(source)
    if len(red) > budget:
        red = red[:budget - 4] + red[-4:]
    for ticket, pr, branch, head, source_only in (
            [(*candidate, True) for candidate in source]
            + [(*candidate, False) for candidate in red]):
        try:
            if not handed_back(agent.issue_comments(ticket), pr, head, source_only=source_only):
                continue
            expected = (pr, branch, head)
            if agent_adopt.inspect(agent, ticket, expected=expected) != expected:
                continue
        except (agent_adopt.Refused, agent.td.DigestError, OSError, subprocess.SubprocessError) as exc:
            print(f"held PR #{pr}: deferred ({exc})")
            continue
        print(f"repair-first: adopt held PR #{pr} for issue #{ticket} at {head[:12]}")
        # After claim attempt, no discovery catch may allow ordinary dispatch.
        return agent_adopt.run(agent, agent.argparse.Namespace(
            number=ticket, why=f"coordinator handed back held PR #{pr}", expected_repair=expected))
    return None
