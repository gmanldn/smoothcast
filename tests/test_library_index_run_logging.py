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


def test_scan_in_flight_when_folder_removed_leaves_no_ghost_entries(tmp_path):
    """Removing a folder while its scan is mid-probe must not resurrect its entries."""
    import threading
    import library_folders
    import library_index_v2

    lib = tmp_path / "lib"
    lib.mkdir()
    for n in range(4):
        (lib / f"s{n}.mp3").write_bytes(bytes([n + 1]) * 64)
    entered, gate = threading.Event(), threading.Event()

    def probe(_path):
        entered.set()
        gate.wait(10)
        return {}

    indexer = library_index_v2.LibraryIndexer(tmp_path / "i.db", probe=probe)
    folder = library_folders.LibraryFolder(id="f1", path=str(lib), label="L", shared=True)
    indexer.set_folders([folder])
    worker = threading.Thread(target=indexer.scan_folder, args=(folder,))
    worker.start()
    try:
        assert entered.wait(10)
        indexer.set_folders([])  # the user removes the folder mid-scan
    finally:
        gate.set()
        worker.join(10)
    assert not worker.is_alive()
    assert indexer.count() == 0
    assert indexer.search("s")["groups"] == []
