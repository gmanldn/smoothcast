"""A failing library scan on the worker thread is logged, not swallowed silently (#5766)."""
from __future__ import annotations

from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import error_log
import library_index_v2 as li


def test_run_logs_scan_failure_and_keeps_looping(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(error_log, "log_throttled", lambda *a, **k: seen.append(k.get("code")))
    idx = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})
    calls = []

    def scan_all():
        calls.append(1)
        if len(calls) == 2:
            idx._stop.set()
        raise RuntimeError("scan blew up")

    monkeypatch.setattr(idx, "scan_all", scan_all)
    monkeypatch.setattr(idx, "housekeep", lambda: None)
    idx.rescan_seconds = 0
    idx._run(types.SimpleNamespace(cancelled=False))
    assert len(calls) == 2
    assert seen == ["runtime.background_job_failed"] * 2
