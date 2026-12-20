"""The replica store opens SQLite through the shared bounded helper (#5758)."""
from __future__ import annotations

import sqlite3

import replica_store
import sqlite_busy


def test_replica_store_connection_uses_the_shared_background_budget(tmp_path, monkeypatch):
    budgets, raw = [], []
    real_bounded, real_connect = sqlite_busy.connect_bounded, sqlite3.connect

    def bounded(database, budget="background", **kwargs):
        budgets.append(budget)
        return real_bounded(database, budget, **kwargs)

    def connect(*args, **kwargs):
        raw.append(args)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite_busy, "connect_bounded", bounded)
    monkeypatch.setattr(sqlite3, "connect", connect)
    store = replica_store.ReplicaStore(tmp_path / "replicas.sqlite3")
    try:
        assert budgets == ["background"]
        assert len(raw) == len(budgets)
        assert store.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        store.conn.close()
