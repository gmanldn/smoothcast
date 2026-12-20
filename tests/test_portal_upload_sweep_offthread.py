"""The hourly upload sweep never runs on a request thread (#5798)."""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_uploads


def _manager(tmp_path, now):
    return portal_uploads.UploadManager(tmp_path, clock=lambda: now[0], disk_usage=lambda _p: None)


def test_due_sweep_returns_at_once_while_the_sweep_is_slow(tmp_path):
    now = [time.time()]
    uploads = _manager(tmp_path, now)
    release, started = threading.Event(), threading.Event()
    real = uploads._remove_stale_completed

    def slow(pinned=frozenset()):
        started.set()
        release.wait(5)
        real(pinned)
    uploads._remove_stale_completed = slow
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    t0 = time.monotonic()
    uploads.sweep_stale_soon()
    assert time.monotonic() - t0 < 0.05
    assert started.wait(2)
    # A second due request while one sweep is in flight starts nothing new.
    before = threading.active_count()
    uploads.sweep_stale_soon()
    assert threading.active_count() == before
    release.set()
    assert uploads.wait_for_sweep()


def test_background_sweep_still_reclaims_stale_media(tmp_path):
    now = [time.time()]
    uploads = _manager(tmp_path, now)
    stale = tmp_path / ("Z" * 32 + ".mkv")
    stale.write_bytes(b"x")
    stamp = now[0] - 20 * 24 * 3600
    os.utime(stale, (stamp, stamp))
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    uploads.sweep_stale_soon()
    assert uploads.wait_for_sweep()
    assert not stale.exists()


def test_not_due_starts_no_thread_and_a_failing_sweep_is_contained(tmp_path):
    now = [time.time()]
    uploads = _manager(tmp_path, now)
    uploads.sweep_stale_soon()
    assert uploads._sweep_thread is None

    def boom(*a, **k):
        raise RuntimeError("scan failed")
    uploads.sweep_stale = boom
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    uploads.sweep_stale_soon()
    assert uploads.wait_for_sweep()


def test_closed_manager_starts_no_sweep(tmp_path):
    now = [time.time()]
    uploads = _manager(tmp_path, now)
    uploads.close()
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    uploads.sweep_stale_soon()
    assert uploads._sweep_thread is None
