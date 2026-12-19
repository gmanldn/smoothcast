"""A publisher lock stamped in the real future is reclaimed (#6044)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import error_tail  # noqa: E402


def test_lock_stamped_far_in_the_future_is_reclaimed(tmp_path):
    lock = tmp_path / "state.lock"
    lock.write_text("held", encoding="utf-8")
    future = time.time() + 10 * 365 * 86400
    os.utime(lock, (future, future))
    assert error_tail.acquire_publisher_lock(lock, now=time.time(), stale_after=60)
    error_tail.release_publisher_lock(lock)


def test_freshly_taken_lock_is_still_honoured(tmp_path):
    lock = tmp_path / "state.lock"
    assert error_tail.acquire_publisher_lock(lock, now=time.time(), stale_after=60)
    assert not error_tail.acquire_publisher_lock(lock, now=time.time(), stale_after=60)
    error_tail.release_publisher_lock(lock)
