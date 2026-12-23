"""Named SQLite busy budgets and a bounded connection helper (#5757).

Additive: modules may adopt ``connect_bounded`` one at a time. Each budget is
the longest a caller may block on a locked database, in seconds.
"""
from __future__ import annotations

import sqlite3
from typing import Any

# UI/foreground reads must never stall the interface.
BUDGET_INTERACTIVE_S = 0.15
# Background workers may wait for a writer to finish a short transaction.
BUDGET_BACKGROUND_S = 5.0
# Maintenance (migration, backup, rebuild) may wait longest, still bounded.
BUDGET_MAINTENANCE_S = 30.0

BUDGETS = {
    "interactive": BUDGET_INTERACTIVE_S,
    "background": BUDGET_BACKGROUND_S,
    "maintenance": BUDGET_MAINTENANCE_S,
}


def busy_budget(name: str) -> float:
    """Return the busy budget in seconds for a named class."""
    try:
        return BUDGETS[name]
    except KeyError:
        raise ValueError(f"unknown SQLite busy budget: {name!r}") from None


def connect_bounded(database: Any, budget: str = "background", **kwargs: Any) -> sqlite3.Connection:
    """Open a connection whose lock wait is bounded by the named budget.

    Sets both the driver timeout and ``PRAGMA busy_timeout`` so they agree.
    """
    seconds = busy_budget(budget)
    kwargs.pop("timeout", None)
    connection = sqlite3.connect(database, timeout=seconds, **kwargs)
    try:
        connection.execute(f"PRAGMA busy_timeout={int(seconds * 1000)}")
    except Exception:  # noqa: BLE001 - close the half-open connection, then re-raise
        connection.close()
        raise
    return connection
