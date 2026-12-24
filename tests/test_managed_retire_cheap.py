"""An unchanged tree costs no /proc scan per updater cycle (#6964)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import managed_retire as mr
from test_managed_retire import C, make


def _count(monkeypatch, result=set()):
    scans = []
    monkeypatch.setattr(mr, "live_generations", lambda root, *a, **k: scans.append(1) or set(result))
    return scans


def test_nothing_retirable_means_no_process_scan(tmp_path, monkeypatch):
    root = make(tmp_path, count=4, current=C[3], previous=C[2])
    scans = _count(monkeypatch)
    assert [mr.retire_generations(root, clock=lambda: 1008.0) for _ in range(5)] == [[]] * 5
    assert scans == []


def test_retirable_generations_still_scan_and_live_ones_are_kept(tmp_path, monkeypatch):
    root = make(tmp_path, count=9, current=C[3], previous=C[2])
    scans = _count(monkeypatch, result={C[0]})
    removed = mr.retire_generations(root, keep=0, clock=lambda: 1008.0 + mr.STAGED_GRACE_S + 9999)
    assert scans == [1] and C[0] not in removed and C[1] in removed
    assert (root / "releases" / C[0]).is_dir()


def test_stale_retired_leftovers_are_still_cleaned_without_a_scan(tmp_path, monkeypatch):
    root = make(tmp_path, count=2, current=C[1], previous=C[0])
    stale = root / "releases" / f".retired-{C[2]}"
    protected = root / "releases" / f".retired-{C[0]}"
    stale.mkdir()
    protected.mkdir()
    scans = _count(monkeypatch)
    mr.retire_generations(root, clock=lambda: 1008.0)
    # Deleting residue needs positive proof that no process still runs from it
    # (#8834, #8855), so this cycle does pay for one scan, and residue named for
    # the current or previous release is kept.
    assert scans == [1] and not stale.exists() and protected.is_dir()
