#!/usr/bin/env python3
"""Dispatch hygiene (#2433): never hand a worker a ticket nobody can finish.

Pure, offline-testable rules that classify an open ticket as dispatchable or as
needing the owner: fix already landed on develop, label-driven owner states, or a
latest handover whose remaining work is hardware/decision only. ``agent.py`` calls
:func:`assess` from one hook; tickets it flags feed the owner queue instead.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

OWNER_LABELS = {
    "needs-human": "needs a human decision",
    "needs-human-decision": "needs a human decision",
    "awaiting-verification": "fix landed; owner verifies",
    "verify-close": "fix landed; owner closes",
    "needs-hardware": "needs real hardware",
}
_CLOSER = re.compile(r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+#(\d+)", re.IGNORECASE)
_REF = re.compile(r"\brefs?\s+#(\d+)", re.IGNORECASE)
_OWNER_ONLY = re.compile(
    r"\b(hardware|real (?:receivers?|devices?|speakers?|tv)|physical (?:device|receiver)s?|"
    r"owner[- ]only|owner (?:decision|to close|must|verif\w+)|needs? (?:the )?owner|"
    r"human decision|manual (?:verification|test)|on[- ]device)\b", re.IGNORECASE)
_HANDOVER = re.compile(r"^\s*(?:Handover|Remaining|Next)\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class Verdict:
    bucket: str    # "landed" | "owner"
    reason: str    # one line for next --explain / fleet
    evidence: str  # what the owner should look at


def _ts(value: object) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def parse_log(text: str) -> tuple[dict[int, tuple[float, str]], dict[int, float]]:
    """``git log --format=%H%x1f%ct%x1f%B%x1e`` -> (closers, refs): newest commit per issue."""
    closers: dict[int, tuple[float, str]] = {}
    refs: dict[int, float] = {}
    for record in text.split("\x1e"):
        parts = record.strip().split("\x1f", 2)
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        sha, when, body = parts[0], float(parts[1]), parts[2]
        for n in map(int, _CLOSER.findall(body)):
            if when > closers.get(n, (0.0, ""))[0]:
                closers[n] = (when, sha[:10])
        for n in map(int, _REF.findall(body)):
            refs[n] = max(when, refs.get(n, 0.0))
    return closers, refs


def develop_log(root: Path, days: int = 14) -> tuple[dict[int, tuple[float, str]], dict[int, float]]:
    out = subprocess.run(["git", "log", "origin/develop", f"--since={days} days ago",
                          "--format=%H%x1f%ct%x1f%B%x1e"],
                         capture_output=True, text=True, check=False, cwd=root)
    return parse_log(out.stdout) if out.returncode == 0 else ({}, {})


def last_handover(comments: list[dict]) -> tuple[float, str]:
    """(timestamp, text) of the newest comment carrying a Handover/Remaining/Next line."""
    best = (0.0, "")
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        found = _HANDOVER.findall(str(comment.get("body") or ""))
        stamp = _ts(comment.get("created_at"))
        if found and stamp >= best[0]:
            best = (stamp, " ".join(found[-1].split())[:200])
    return best


def assess(number: int, labels: set[str], comments: list[dict],
           closers: dict[int, tuple[float, str]]) -> Verdict | None:
    """None when dispatchable; otherwise why a worker must not be handed this ticket."""
    for label, why in OWNER_LABELS.items():
        if label in labels:
            return Verdict("owner", why, f"label {label}")
    stamp, text = last_handover(comments)
    closer = closers.get(number)
    if closer and closer[0] > stamp:
        return Verdict("landed", f"commit {closer[1]} says it fixes this; verify and close",
                       f"develop commit {closer[1]}")
    if text and _OWNER_ONLY.search(text):
        return Verdict("owner", "latest handover leaves only owner/hardware work", f"handover: {text}")
    return None
