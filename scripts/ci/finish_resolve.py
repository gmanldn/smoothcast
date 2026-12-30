"""Resolve whether a ticket head is integrated when ``finish`` runs (#2342).

An auto-merge may squash or rebase, so the local HEAD need not be an ancestor
of ``origin/develop``. Then the merged PR for the branch is the proof: its
head commit must equal our HEAD and its merge commit must be on develop.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path


def _git_ok(root: Path, *args: str) -> bool:
    return subprocess.run(["git", *args], cwd=root, capture_output=True).returncode == 0


def merged_pr_commit(root: Path, branch: str, head: str, remote: str,
                     timeout: int = 30) -> str:
    """Merge commit on *remote* of the merged PR whose head is *head*, else ''."""
    try:
        out = subprocess.run(
            ["gh", "pr", "list", "--head", branch, "--state", "merged", "-L", "5",
             "--json", "headRefOid,mergeCommit,baseRefName"],
            cwd=root, capture_output=True, text=True, timeout=timeout)
        rows = json.loads(out.stdout or "[]") if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    for row in rows if isinstance(rows, list) else []:
        merge = ((row or {}).get("mergeCommit") or {}).get("oid") or ""
        if (row.get("headRefOid") == head and row.get("baseRefName") == "develop" and merge
                and (_git_ok(root, "cat-file", "-e", merge + "^{commit}") or
                     _git_ok(root, "fetch", "-q", "origin", "develop"))
                and _git_ok(root, "merge-base", "--is-ancestor", merge, remote)):
            return merge
    return ""


def integrated_head(root: Path, branch: str, head: str, remote: str) -> str:
    """The commit on develop that carries *head*: HEAD itself, the PR merge commit, or ''."""
    if _git_ok(root, "merge-base", "--is-ancestor", head, remote):
        return head
    return merged_pr_commit(root, branch, head, remote)


# --- Author's handover while the queued PR still waits to merge (#2816) ---
# Deliberately not an sc-finish/sc-ship marker: those count as integrated work.
_PENDING_NOTE = re.compile(r"(?m)^<!-- sc-finish-pending v1 pr=\d+ note=([0-9a-f]{16}) -->\s*$")


def pending_note(done: str, next_action: str, verification: str, checklist: str = "",
                 tests: str = "", *, closure: bool = False) -> dict:
    """The author's text, kept in the queued receipt and repeated once the PR merges."""
    note = {"done": done.strip(), "next": next_action.strip(),
            "verification": verification.strip() or "not run (unverified)"}
    if closure:
        note["next"] += "; closure NOT applied: rerun the same agent.py finish after the merge"
        note.update(checklist=checklist.strip(), tests=tests.strip())
    return note


def pending_marker(pr: int, note: dict) -> str:
    digest = hashlib.sha256(json.dumps([pr, note], sort_keys=True).encode("utf-8")).hexdigest()
    return f"<!-- sc-finish-pending v1 pr={pr} note={digest[:16]} -->"


def pending_recorded(comments: list, marker: str) -> bool:
    """Whether the newest waiting note is already this one."""
    bodies = [str(c.get("body") or "") for c in sorted(comments, key=lambda c: int(c.get("id") or 0))]
    notes = [body for body in bodies if _PENDING_NOTE.search(body)]
    return bool(notes) and marker in notes[-1]


def pending_body(pr: int, source: str, files: list, note: dict) -> str:
    lines = [f"Progress: [PR #{pr} not merged yet] {note['done']}",
             f"Handover: {note['next']}",
             f"Commit: {source}",
             f"Verification: {note['verification']}",
             f"Files: {', '.join(files[:20]) or 'see commit'}"]
    lines += [f"{label}: {note[key]}" for label, key in
              (("Checklist", "checklist"), ("Tests named for closure", "tests")) if note.get(key)]
    lines += [f"PR #{pr} was open and had not merged when this was written; "
              "nothing here is on develop yet.", pending_marker(pr, note)]
    return "\n".join(lines)
