"""Integration-queue health for ``agent.py fleet`` and ``board`` (#3356).

A stalled serial coordinator (for example standing down under CPU load) must be
visible within minutes. Read-only, best effort, never raises. Age is measured
from PR creation, which bounds how long a ready PR has waited.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone

LABEL = "sc-integration-ready"
STALL_MINUTES = 15
UNIT = "smoothcast-integration"


@dataclass(frozen=True)
class Health:
    count: int
    oldest_minutes: float | None

    @property
    def stalled(self) -> bool:
        return self.oldest_minutes is not None and self.oldest_minutes > STALL_MINUTES


def summarize(rows: list[dict], now: datetime) -> Health:
    ages, count = [], 0
    for r in rows:
        if not isinstance(r, dict) or "pull_request" not in r:
            continue
        if LABEL not in {label.get("name") for label in r.get("labels") or [] if isinstance(label, dict)}:
            continue
        count += 1
        try:
            made = datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
            ages.append((now - made).total_seconds() / 60)
        except (KeyError, ValueError):
            continue
    return Health(count, max(ages) if ages else None)


def coordinator_reason() -> str | None:
    """Last log line of the local coordinator unit, if one runs here."""
    try:
        out = subprocess.run(["journalctl", "--user", "-u", UNIT, "-n", "1", "--no-pager", "-o", "cat"],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.stdout.strip().splitlines()
    if out.returncode or not text:
        return None
    return re.sub(r"^.*?\w+\[\d+\]:\s*", "", text[-1]).strip()[:160] or None


def lines(health: Health, reason: str | None) -> list[str]:
    if not health.count:
        out = ["integration queue: empty"]
    else:
        age = f", oldest {int(health.oldest_minutes)} min" if health.oldest_minutes is not None else ""
        out = [f"integration queue: {health.count} ready PR{'s' * (health.count != 1)}{age}"]
    if health.stalled:
        out.append(f"WARNING: oldest queued PR has waited over {STALL_MINUTES} min; "
                   "the coordinator may be stalled (CPU load or crashed)")
    if reason:
        out.append(f"  coordinator: {reason}")
    return out


CONFLICTS_NAME = "sc-integration-conflicts.json"  # integration_queue's own memo (#3544)


def _memo_path():
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    common = out.stdout.strip()
    return Path(common).resolve() / CONFLICTS_NAME if out.returncode == 0 and common else None


def _format_conflicts(now: datetime, memo: object,
                      current_conflicts: dict[int, str] | None = None) -> list[str]:
    if not isinstance(memo, dict):
        return []
    rows = []
    for number, entry in memo.items():
        if not isinstance(entry, dict) or not str(number).isdigit():
            continue
        since = entry.get("since")
        when = (datetime.fromtimestamp(since, timezone.utc) if isinstance(since, (int, float))
                and not isinstance(since, bool) else None)
        rows.append((when or now, int(number), entry))
    out = []
    for when, number, entry in sorted(rows, key=lambda r: r[0]):
        if current_conflicts is not None and current_conflicts.get(number) != entry.get("head"):
            continue
        mins = int((now - when).total_seconds() // 60)
        paths = ", ".join((entry.get("paths") or sorted(entry.get("blobs") or {}))[:3])
        head = str(entry.get("head", ""))[:12]
        out.append(f"  waiting on owner rebase: #{number} since {when:%H:%M}Z ({mins // 60}h {mins % 60:02d}m) "
                   f"at {head}: {paths}")
    return out


def conflict_lines(now: datetime, path: Path | None = None) -> list[str]:
    """Read the local coordinator conflict memo without claiming its entries are current."""
    path = path or _memo_path()
    try:
        memo = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        memo = {}
    return _format_conflicts(now, memo)


def report(fetch, now: datetime | None = None) -> list[str]:
    """``fetch(path)`` returns decoded GitHub JSON (agent.py's ``gh``)."""
    try:
        rows = fetch(f"repos/gmanldn/smoothcast/issues?labels={LABEL}&state=open&per_page=100")
        if not isinstance(rows, list):
            raise ValueError("unexpected response")
        now = now or datetime.now(timezone.utc)
        health = summarize(rows, now)
        recovery, conflicts = _recovery_snapshot(fetch, now)
        return (lines(health, coordinator_reason() if health.count else None)
                + conflicts + recovery)
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break fleet/board
        return [f"integration queue: unavailable ({type(exc).__name__})"]


def _recovery_snapshot(fetch, now: datetime, path: Path | None = None, *, max_pages: int = 10
                       ) -> tuple[list[str], list[str]]:
    """One bounded open-PR read for both the inventory and exact-head conflict lines."""
    try:
        path = path or _memo_path()
        try:
            memo = json.loads(path.read_text(encoding="utf-8")) if path else {}
        except (OSError, ValueError):
            memo = {}
        if not isinstance(memo, dict):
            memo = {}
        found = []
        current_conflicts = {}
        for page in range(1, max_pages + 1):
            rows = fetch(f"repos/gmanldn/smoothcast/pulls?state=open&base=develop&per_page=100&page={page}")
            if not isinstance(rows, list):
                return ["PR recovery inventory: unavailable"], []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                head, base = row.get("head"), row.get("base")
                if not isinstance(head, dict) or not isinstance(base, dict):
                    continue
                source = head.get("repo")
                if not isinstance(source, dict):
                    continue
                repository = source.get("full_name")
                branch = head.get("ref")
                sha = head.get("sha")
                n = row.get("number")
                if (not isinstance(repository, str) or repository.casefold() != "gmanldn/smoothcast"
                        or base.get("ref") != "develop" or type(n) is not int or n <= 0
                        or not isinstance(branch, str)
                        or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)):
                    continue
                raw_labels = row.get("labels")
                if not isinstance(raw_labels, list):
                    continue
                labels = {label["name"] for label in raw_labels if isinstance(label, dict)
                          and isinstance(label.get("name"), str)}
                valid_branch = re.fullmatch(r"sc/issue-[1-9][0-9]*-[a-zA-Z0-9._-]+", branch)
                if not valid_branch and LABEL not in labels:
                    continue  # unrelated open PRs are not coordinator work
                entry = memo.get(str(n))
                if not valid_branch:
                    reason = ("invalid ticket branch; requeue same source SHA on "
                              "sc/issue-<number>-<slug>")
                elif row.get("draft") is True:
                    reason = "draft; review blocker before admission"
                elif isinstance(entry, dict) and entry.get("head") == sha:
                    reason = "exact-head conflict; owner recovery required"
                    if LABEL in labels:
                        current_conflicts[n] = sha
                elif isinstance(entry, dict) and LABEL in labels:
                    reason = "queued; head changed since last block; coordinator will retry"
                elif LABEL in labels:
                    reason = "queued; coordinator outcome not established"
                else:
                    reason = "not queued; review handoff"
                try:
                    made = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
                    age = max(0, int((now - made).total_seconds() // 60))
                except (KeyError, ValueError, TypeError):
                    age = None
                if not valid_branch and age is not None:
                    if age >= 30:
                        reason = "ESCALATE: " + reason
                    elif age >= 10:
                        reason = "INVESTIGATE: " + reason
                found.append((age, n, sha, reason))
            if len(rows) < 100:
                break
        else:
            return ["PR recovery inventory: incomplete (pagination bound)"], []
        out = [f"PR recovery inventory: {len(found)} open ticket PRs (oldest first)"]
        for age, n, sha, reason in sorted(found, key=lambda item: (-(item[0] if item[0] is not None else -1), item[1])):
            age_text = f"{age} min" if age is not None else "age unknown"
            out.append(f"  #{n} {sha[:12]} {age_text}: {reason}")
        return out, _format_conflicts(now, memo, current_conflicts)
    except Exception as exc:  # diagnostics must not interrupt dispatch
        return [f"PR recovery inventory: unavailable ({type(exc).__name__})"], []


def recovery_lines(fetch, now: datetime, path: Path | None = None, *, max_pages: int = 10) -> list[str]:
    """Bounded, read-only inventory; a local memo is evidence only for its exact head."""
    return _recovery_snapshot(fetch, now, path, max_pages=max_pages)[0]
