"""Scanning must not run COUNT(*) per new file (O(n^2) on a first scan) and must keep the cap (#5766)."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf
import library_index_v2 as li


def _make(tmp_path, n):
    lib = tmp_path / "lib"
    lib.mkdir()
    for i in range(n):
        (lib / f"t{i:03d}.mp3").write_bytes(f"c{i}".encode() * 4)
    idx = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})
    idx.set_folders([lf.LibraryFolder("f_1", str(lib), "M")])
    return idx


def test_first_scan_counts_a_constant_number_of_times(tmp_path, monkeypatch):
    idx = _make(tmp_path, 40)
    calls = []
    real = idx.count
    monkeypatch.setattr(idx, "count", lambda: calls.append(1) or real())
    idx.scan_all()
    assert real() == 40
    assert len(calls) <= 3


def test_result_set_identical_and_cap_still_enforced(tmp_path, monkeypatch):
    idx = _make(tmp_path, 12)
    monkeypatch.setattr(li, "MAX_ENTRIES", 7)
    idx.scan_all()
    assert idx.count() == 7
    rows = [r[0] for r in idx._conn.execute("SELECT rel_path FROM entries ORDER BY rel_path")]
    assert len(set(rows)) == 7 and set(rows) <= {f"t{i:03d}.mp3" for i in range(12)}
    idx.scan_all()
    assert idx.count() == 7
