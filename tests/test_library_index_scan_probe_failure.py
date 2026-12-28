"""An unexpected probe/build failure on one file must not abort the folder scan (#5105)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import error_log
import library_folders as lf
import library_index_v2 as li


def _indexer(tmp_path, failing, exc):
    lib = tmp_path / "lib"
    lib.mkdir()
    for i in range(6):
        (lib / f"f{i}.mp3").write_bytes(b"x" * (10 + i))
    calls = {"n": 0}

    def probe(_path):
        calls["n"] += 1
        if calls["n"] == failing:
            raise exc
        return {}

    idx = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=probe)
    idx.set_folders([lf.LibraryFolder("f_1", str(lib), "Films")])
    return idx


@pytest.mark.parametrize("exc", [RuntimeError("boom"), OverflowError("x"), ValueError("v"), OSError("io")])
def test_one_failing_file_skips_only_that_file(tmp_path, exc):
    idx = _indexer(tmp_path, 3, exc)
    idx.scan_all()
    assert idx.count() == 5
    assert not idx._conn.in_transaction  # nothing left uncommitted holding the write lock
    other = sqlite3.connect(tmp_path / "db.sqlite3", timeout=0.5)
    try:
        assert other.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 5
    finally:
        other.close()
    idx.probe = lambda _p: {}
    idx.scan_all()
    assert idx.count() == 6


def test_unexpected_failure_is_logged_but_expected_oserror_is_not(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(error_log, "log_throttled", lambda *a, **k: seen.append(k.get("code")))
    _indexer(tmp_path, 2, OSError("gone")).scan_all()
    assert seen == []
    (tmp_path / "b").mkdir()
    _indexer(tmp_path / "b", 2, RuntimeError("boom")).scan_all()
    assert seen == ["runtime.background_job_failed"]
