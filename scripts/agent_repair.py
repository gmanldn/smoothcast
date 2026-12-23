"""Fail-closed, exact-source recovery eligibility; no GitHub mutations."""
from __future__ import annotations

import json
import re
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
