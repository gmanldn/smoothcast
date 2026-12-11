"""SQLite diagnostics must fail closed around symlinked database paths."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import diagnostics


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"file symlinks are unavailable: {type(exc).__name__}")


def test_main_database_symlink_is_not_followed_or_disclosed(tmp_path):
    target = tmp_path / "private-database.sqlite3"
    with sqlite3.connect(target) as db:
        db.execute("CREATE TABLE private_media (name TEXT)")
        db.execute("INSERT INTO private_media VALUES ('PRIVATE-CONTENT')")
    before = target.read_bytes()
    link = tmp_path / "configured-database.sqlite3"
    _symlink_or_skip(target, link)

    with mock.patch.object(diagnostics.sqlite3, "connect",
                           side_effect=AssertionError("symlink target must not be opened")):
        result = diagnostics.sqlite_storage(link)

    assert result["status"] == "unavailable"
    assert result["main_bytes"] is None
    encoded = json.dumps(result)
    assert str(tmp_path) not in encoded
    assert target.name not in encoded
    assert link.name not in encoded
    assert "PRIVATE-CONTENT" not in encoded
    assert link.is_symlink()
    assert target.read_bytes() == before


def test_wal_sidecar_symlink_fails_closed_without_reading_target(tmp_path):
    database = tmp_path / "library.sqlite3"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE media (id INTEGER)")
    before_database = database.read_bytes()

    target = tmp_path / "private-sidecar-target.bin"
    target.write_bytes(b"PRIVATE-SIDECAR-CONTENT")
    before_target = target.read_bytes()
    wal = Path(f"{database}-wal")
    _symlink_or_skip(target, wal)

    with mock.patch.object(diagnostics.sqlite3, "connect",
                           side_effect=AssertionError("symlink sidecar must not be opened")):
        result = diagnostics.sqlite_storage(database)

    assert result["status"] == "unavailable"
    assert result["main_bytes"] == len(before_database)
    assert result["wal_bytes"] is None
    encoded = json.dumps(result)
    assert str(tmp_path) not in encoded
    assert database.name not in encoded
    assert target.name not in encoded
    assert wal.name not in encoded
    assert "PRIVATE-SIDECAR-CONTENT" not in encoded
    assert wal.is_symlink()
    assert target.read_bytes() == before_target
    assert database.read_bytes() == before_database


def test_process_metrics_export_counts_without_sql_paths_or_error_text(tmp_path):
    import sqlite_observe
    import threading

    metrics = sqlite_observe.Metrics()
    secret = str(tmp_path / "SECRET-DB-PATH.sqlite3")
    with pytest.raises(sqlite3.OperationalError):
        with metrics.operation("replica_search", threading.Lock()):
            raise sqlite3.OperationalError(f"unable to open {secret} SELECT SECRET-QUERY")
    metrics.cache_result("miss")

    with mock.patch.object(sqlite_observe, "metrics", metrics):
        result = diagnostics.sqlite_diagnostics(tmp_path)

    exported = result["process_metrics"]
    assert exported["operations"]["replica_search"]["failed"] == 1
    assert exported["cache_results"]["miss"] == 1
    encoded = json.dumps(result)
    for leaked in (str(tmp_path), "SECRET-DB-PATH", "SECRET-QUERY"):
        assert leaked not in encoded
