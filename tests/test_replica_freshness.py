"""Replication freshness diagnostics: read-only, redacted, explicit unknowns (#5767)."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import replica_freshness as rf
import replica_store

NOW = 1_000_000.0


def _db(tmp_path, rows):
    path = tmp_path / "replicas.sqlite3"
    replica_store.ReplicaStore(path).close()
    db = sqlite3.connect(path)
    for r in rows:
        db.execute("INSERT INTO origins(origin_id,name,last_synced_at,last_seen_at,state,fail_count) "
                   "VALUES(?,?,?,?,?,?)", r)
    db.commit()
    db.close()
    return path


def test_summary_counts_states_ages_and_failures_without_identity(tmp_path):
    path = _db(tmp_path, [("secret-origin-1", "Alice's NAS", NOW - 30, NOW, "fresh", 0),
                          ("secret-origin-2", "Den PC", NOW - 7200, NOW, "stale", 3),
                          ("secret-origin-3", "New", None, NOW, "stale", 0)])
    out = rf.freshness(path, now=NOW)
    assert out["status"] == "available" and out["origins"] == 3
    assert out["states"] == {"fresh": 1, "stale": 2}
    assert out["never_synced"] == 1 and out["failing"] == 1
    assert out["oldest_sync_age"] == "lt_1d"
    text = json.dumps(out)
    assert "secret" not in text and "NAS" not in text and str(tmp_path) not in text


def test_unknown_state_text_is_bucketed_and_future_stamp_is_unknown(tmp_path):
    path = _db(tmp_path, [("o", "n", NOW + 999, NOW, "weird state", 0)])
    out = rf.freshness(path, now=NOW)
    assert out["states"] == {"other": 1} and out["oldest_sync_age"] is None


def test_missing_corrupt_and_symlink_fail_closed_without_writing(tmp_path):
    assert rf.freshness(tmp_path / "none.db", now=NOW)["status"] == "missing"
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    assert rf.freshness(bad, now=NOW)["status"] in {"corrupt", "unavailable"}
    real = _db(tmp_path, [])
    link = tmp_path / "link.db"
    try:
        link.symlink_to(real)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks unavailable")
    before = real.read_bytes()
    assert rf.freshness(link, now=NOW)["status"] == "unavailable"
    assert real.read_bytes() == before
