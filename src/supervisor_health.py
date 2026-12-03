"""JSON-safe, bounded health snapshot of supervised services (ARCH-04, #2815). GTK-free.

Kept apart from ``supervisor`` so the core stays small. ``snapshot`` reads plain
entry attributes only (no service calls), so it can never block on a hung service.
"""
from __future__ import annotations

MAX_SERVICES = 64
MAX_NAME = 64
MAX_ERROR = 200


def entry_row(entry) -> dict:
    """One service's state; ``exhausted`` means automatic recovery has given up."""
    state = str(entry.state)
    restarts, stuck = int(entry.restarts), int(entry.stuck_attempts)
    limit = int(entry.max_restarts)
    exhausted = ((state == "failed" and restarts >= limit and not entry.start_inflight)
                 or (state == "stuck" and stuck > limit))
    return {"state": state, "last_error": str(entry.last_error)[:MAX_ERROR],
            "restarts": restarts, "stuck_attempts": stuck,
            "late_starts": int(entry.late_starts), "exhausted": exhausted}


def snapshot(entries: dict) -> dict:
    """Per-service rows plus a ``problems`` list of exhausted or STUCK services."""
    services: dict = {}
    for name, entry in list(entries.items())[:MAX_SERVICES]:
        services[str(name)[:MAX_NAME]] = entry_row(entry)
    problems = sorted(n for n, row in services.items()
                      if row["exhausted"] or row["state"] == "stuck")
    return {"services": services, "problems": problems,
            "truncated": len(entries) > MAX_SERVICES}
