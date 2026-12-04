"""Integration-queue health for ``agent.py fleet`` and ``board`` (#3356).

A stalled serial coordinator (for example standing down under CPU load) must be
visible within minutes. Read-only, best effort, never raises. Age is measured
from PR creation, which bounds how long a ready PR has waited.
"""
from __future__ import annotations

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
        if LABEL not in {l.get("name") for l in r.get("labels") or [] if isinstance(l, dict)}:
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


def report(fetch, now: datetime | None = None) -> list[str]:
    """``fetch(path)`` returns decoded GitHub JSON (agent.py's ``gh``)."""
    try:
        rows = fetch(f"repos/gmanldn/smoothcast/issues?labels={LABEL}&state=open&per_page=100")
        if not isinstance(rows, list):
            raise ValueError("unexpected response")
        health = summarize(rows, now or datetime.now(timezone.utc))
        return lines(health, coordinator_reason() if health.count else None)
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break fleet/board
        return [f"integration queue: unavailable ({type(exc).__name__})"]
