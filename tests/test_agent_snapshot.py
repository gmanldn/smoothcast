"""Offline concurrency and freshness tests for advisory fleet backlog cache."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_snapshot as snapshot


def test_forty_workers_share_one_refresh(tmp_path):
    calls = []
    def fetch():
        calls.append(1)
        time.sleep(0.1)
        return {7: {"number": 7}}, {7, 8}
    with ThreadPoolExecutor(max_workers=40) as pool:
        results = list(pool.map(lambda _: snapshot.backlog(tmp_path, "repo", fetch), range(40)))
    assert calls == [1]
    assert results == [({7: {"number": 7}}, {7, 8})] * 40


def test_expiry_and_repo_namespace(tmp_path):
    calls = []
    def fetch():
        calls.append(1)
        n = len(calls)
        return {n: {"number": n}}, {n}
    assert snapshot.backlog(tmp_path, "a", fetch, ttl=0)[1] == {1}
    assert snapshot.backlog(tmp_path, "a", fetch)[1] == {1}
    assert snapshot.backlog(tmp_path, "b", fetch)[1] == {2}
    assert snapshot.backlog(tmp_path, "a", fetch, ttl=0)[1] == {3}


def test_corruption_and_fetch_failure_never_publish_stale_data(tmp_path):
    def fetch():
        return {1: {"number": 1}}, {1}
    snapshot.backlog(tmp_path, "a", fetch)
    next(tmp_path.glob("*.json")).write_text("{broken", encoding="utf-8")
    def fail():
        raise RuntimeError("incomplete feed")
    with pytest.raises(RuntimeError, match="incomplete"):
        snapshot.backlog(tmp_path, "a", fail)
    assert snapshot.backlog(tmp_path, "a", fetch) == ({1: {"number": 1}}, {1})


def test_lock_busy_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "_lock", lambda handle: False)
    def unexpected():
        pytest.fail("must not stampede the remote")
    with pytest.raises(snapshot.SnapshotBusy):
        snapshot.backlog(tmp_path, "a", unexpected, wait=0)


def test_waiters_sleep_with_bounded_jitter(tmp_path, monkeypatch):
    delays = []
    monkeypatch.setattr(snapshot, "_lock", lambda handle: False)
    monkeypatch.setattr(snapshot.time, "sleep", delays.append)
    ticks = iter(range(0, 40))
    monkeypatch.setattr(snapshot.time, "monotonic", lambda: next(ticks) * 0.05)
    with pytest.raises(snapshot.SnapshotBusy):
        snapshot.backlog(tmp_path, "a", lambda: pytest.fail("no fetch"), wait=0.5)
    assert delays and all(0.04 <= d <= 0.08 for d in delays)
    assert len(set(delays)) > 1


def test_empty_lock_never_needs_a_sentinel_write(tmp_path, monkeypatch):
    """An unowned byte-zero write can fail under another Windows lock."""
    import os

    real_lock = snapshot._lock
    sizes = []

    def observe(handle):
        sizes.append(os.fstat(handle.fileno()).st_size)
        assert sizes[-1] == 0
        return real_lock(handle)

    monkeypatch.setattr(snapshot, "_lock", observe)
    def fetch():
        return {7: {"number": 7}}, {7, 8}

    for _ in range(2):
        assert snapshot.backlog(tmp_path, "repo", fetch, ttl=0) == (
            {7: {"number": 7}}, {7, 8})
    assert sizes == [0, 0]
    locks = list(tmp_path.glob("*.lock"))
    assert len(locks) == 1 and locks[0].stat().st_size == 0
