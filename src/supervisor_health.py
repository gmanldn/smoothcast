"""JSON-safe, bounded health snapshot of supervised services (ARCH-04, #2815). GTK-free.

Kept apart from ``supervisor`` so the core stays small. ``snapshot`` reads plain
entry attributes only (no service calls), so it can never block on a hung service.
"""
from __future__ import annotations

import threading
import weakref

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


_live: list = []            # weakrefs to live Supervisor instances; dead ones are pruned
_live_lock = threading.Lock()


def register(supervisor) -> None:
    """Remember *supervisor* (weakly) so diagnostics can report it without plumbing."""
    with _live_lock:
        _live[:] = [r for r in _live if r() is not None]
        _live.append(weakref.ref(supervisor))


def live_snapshot() -> dict | None:
    """Merged snapshot of every live supervisor, or None when there is none.

    Service names from later supervisors that collide with earlier ones are
    prefixed ``<n>:`` so no row is lost. Never raises: a failing supervisor is
    reported as an ``errors`` count instead.
    """
    with _live_lock:
        sups = [s for s in (r() for r in _live) if s is not None]
    if not sups:
        return None
    services: dict = {}
    problems: list = []
    truncated, errors = False, 0
    for index, sup in enumerate(sups):
        try:
            snap = sup.snapshot()
        except Exception:  # noqa: BLE001 - diagnostics must never fail on a probe
            errors += 1
            continue
        truncated = truncated or bool(snap.get("truncated"))
        for name, row in snap.get("services", {}).items():
            key = name if name not in services else f"{index}:{name}"[:MAX_NAME]
            if len(services) >= MAX_SERVICES:
                truncated = True
                break
            services[key] = row
            if name in snap.get("problems", ()):
                problems.append(key)
    out = {"services": services, "problems": sorted(problems), "truncated": truncated}
    if errors:
        out["errors"] = errors
    return out
