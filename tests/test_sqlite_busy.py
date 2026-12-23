import sqlite3
import time

import pytest

from src import sqlite_busy


def test_budgets_ordered_and_unknown_rejected():
    assert (sqlite_busy.busy_budget("interactive") < sqlite_busy.busy_budget("background")
            < sqlite_busy.busy_budget("maintenance"))
    with pytest.raises(ValueError):
        sqlite_busy.busy_budget("nope")


def test_connect_bounded_sets_pragma(tmp_path):
    db = sqlite_busy.connect_bounded(tmp_path / "a.db", "interactive")
    try:
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 150
    finally:
        db.close()


def test_interactive_budget_fails_fast_when_locked(tmp_path):
    path = tmp_path / "b.db"
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("CREATE TABLE t(x)")
    holder.execute("BEGIN IMMEDIATE")
    db = sqlite_busy.connect_bounded(path, "interactive", isolation_level=None)
    try:
        start = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            db.execute("BEGIN IMMEDIATE")
        assert time.monotonic() - start < 2
    finally:
        db.close()
        holder.close()
