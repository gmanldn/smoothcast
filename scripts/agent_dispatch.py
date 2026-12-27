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
_GAP = r"(?:[ \t*_]+(?:\r?\n[ \t*_]*)?|\r?\n[ \t*_]*)"  # at most one line wrap
_NEGATED = re.compile(rf"(?:\bnot|\bnever|\bcannot|\bwithout|\bno{_GAP}longer|n['\u2019]t){_GAP}"
                      rf"(?:(?:yet|actually|fully|automatically|entirely|completely){_GAP})*\Z", re.IGNORECASE)
# What GitHub itself acts on; it ignores negation, so the ship guard must too (#9357).
_GITHUB_CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?:\s*:\s*|\s+)"
    r"(?:(?:[\w.-]+/[\w.-]+)?#\d+|https?://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+)", re.IGNORECASE)
_REF = re.compile(r"\brefs?\s+#(\d+)", re.IGNORECASE)
_OWNER_ONLY = re.compile(
    r"\b(hardware|real (?:receivers?|devices?|speakers?|tv)|physical (?:device|receiver)s?|"
    r"owner[- ]only|owner (?:decision|to close|must|verif\w+)|needs? (?:the )?owner|"
    r"human decision|manual (?:verification|test)|on[- ]device)\b", re.IGNORECASE)
_SC_HANDOVER = re.compile(r"<!--\s*sc-handover v1 agent=(\S+) empty=([01])\s*-->")
HOT_PENALTY = 25
OVERLAP_PENALTY = 40
EMPTY_STOP = 2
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


def closing_matches(pattern: re.Pattern, text: str) -> list[re.Match]:
    """Matches of a closing *pattern* that are not negated ("does not ..."): landed detection only."""
    return [m for m in pattern.finditer(text) if not _NEGATED.search(text[max(0, m.start() - 80):m.start()])]


def closing_text_hits(texts: dict[str, str]) -> list[str]:
    """``where: matched text`` for every GitHub closing reference, negated or not."""
    return [f"{where}: {' '.join(m.group().split())!r}"
            for where, text in texts.items() for m in _GITHUB_CLOSING.finditer(text or "")]


def parse_log(text: str) -> tuple[dict[int, tuple[float, str]], dict[int, float]]:
    """``git log --format=%H%x1f%ct%x1f%B%x1e`` -> (closers, refs): newest commit per issue."""
    closers: dict[int, tuple[float, str]] = {}
    refs: dict[int, float] = {}
    for record in text.split("\x1e"):
        parts = record.strip().split("\x1f", 2)
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        sha, when, body = parts[0], float(parts[1]), parts[2]
        for n in (int(m[1]) for m in closing_matches(_CLOSER, body)):
            if when > closers.get(n, (0.0, ""))[0]:
                closers[n] = (when, sha[:10])
        for n in map(int, _REF.findall(body)):
            refs[n] = max(when, refs.get(n, 0.0))
    return closers, refs


def develop_log(root: Path, days: int = 14) -> tuple[dict[int, tuple[float, str]], dict[int, float]]:
    out = subprocess.run(["git", "log", "origin/develop", f"--since={days} days ago",
                          "--format=%H%x1f%ct%x1f%B%x1e"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         check=False, cwd=root)
    # Commit bodies are UTF-8 whatever the locale codec is: a decode failure in the reader
    # thread leaves stdout None on Windows, which must read as "no history", not crash.
    return parse_log(out.stdout) if out.returncode == 0 and out.stdout else ({}, {})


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


def handover_marker(agent: str, empty: bool) -> str:
    """Marker ``finish`` appends; ``--empty`` means the slice shipped nothing (#3270)."""
    return f"<!-- sc-handover v1 agent={agent} empty={1 if empty else 0} -->"


def empty_streak(comments: list[dict]) -> list[str]:
    """Agents of the newest consecutive 'nothing shipped' handovers (newest first)."""
    marked = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        found = _SC_HANDOVER.findall(str(comment.get("body") or ""))
        if found:
            marked.append((_ts(comment.get("created_at")), int(comment.get("id") or 0), found[-1]))
    streak = []
    for _, _, (agent, empty) in sorted(marked, reverse=True):
        if empty != "1":
            break
        streak.append(agent)
    return streak


def in_cooldown(released_at: dict[int, float], issue: int, now: float, minutes: int = 10) -> bool:
    """(a) The same slot is not handed a ticket it just released or skipped."""
    when = released_at.get(issue)
    return when is not None and now - when < minutes * 60


def load_released(path, now: float, minutes: int = 10) -> dict[int, float]:
    """Release times still inside the cooldown window; a missing or damaged file is empty."""
    import json
    try:
        raw = json.loads(open(path, encoding="utf-8").read())
        return {int(k): float(v) for k, v in raw.items() if now - float(v) < minutes * 60}
    except (OSError, ValueError, AttributeError):
        return {}


def note_released(path, issue: int, now: float, minutes: int = 10) -> None:
    """Remember a release so the dispatcher skips the ticket briefly; best effort."""
    import json
    rows = load_released(path, now, minutes)
    rows[int(issue)] = now
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({str(k): v for k, v in rows.items()}, handle)
    except OSError:
        pass


def hot_blocked(issue: int, files: set[str], hot: set[str], live: list[dict]) -> bool:
    """(e) At most one live ticket may edit any single hot file; others wait before work starts."""
    mine = files & hot
    return bool(mine) and any(c.get("issue") != issue and mine & set(c.get("files") or ()) for c in live)


def convergence_bonus(labels: set[str]) -> tuple[int, str]:
    """Owner's temporary 2.8 qualification-first policy; ranking only."""
    if not labels & {"release-2.8.0", "2.8-must-ship"}:
        return 0, ""
    if "CI_BLOCKED" in labels and "P0" in labels:
        return 400, "2.8 qualification blocker"
    if "P0" in labels and labels & {"bug", "regression", "release-blocker"}:
        return 200, "2.8 release-critical defect"
    return 0, ""


def spread_penalty(files: set[str], hot: set[str], claimed: set[str]) -> int:
    """(d) Prefer disjoint real file sets: penalise hot-file and already-claimed-file overlap."""
    return HOT_PENALTY * len(files & hot) + OVERLAP_PENALTY * len(files & claimed)


def explain(issue: int, bucket: str, reason: str) -> str:
    return f"#{issue} not dispatched ({bucket}): {reason}"


def owner_queue(verdicts: list[tuple[int, "Verdict"]]) -> list[str]:
    """(c) One line per done-but-open / decision-needed / hardware-only ticket."""
    return [f"#{n} {v.bucket}: {v.reason} [{v.evidence}]" for n, v in verdicts]


def assess(number: int, labels: set[str], comments: list[dict],
           closers: dict[int, tuple[float, str]]) -> Verdict | None:
    """None when dispatchable; otherwise why a worker must not be handed this ticket."""
    for label, why in OWNER_LABELS.items():
        if label in labels:
            return Verdict("owner", why, f"label {label}")
    streak = empty_streak(comments)
    if len(streak) >= EMPTY_STOP and len(set(streak[:EMPTY_STOP])) == EMPTY_STOP:
        return Verdict("owner", f"last {EMPTY_STOP} handovers by distinct agents reported nothing shipped",
                       "handovers: " + ", ".join(streak[:EMPTY_STOP]))
    stamp, text = last_handover(comments)
    closer = closers.get(number)
    if closer and closer[0] > stamp:
        return Verdict("landed", f"commit {closer[1]} says it fixes this; verify and close",
                       f"develop commit {closer[1]}")
    if text and _OWNER_ONLY.search(text):
        return Verdict("owner", "latest handover leaves only owner/hardware work", f"handover: {text}")
    return None
