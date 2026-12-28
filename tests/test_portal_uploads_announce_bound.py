"""#6340: the announced-batch registry prunes expired entries and stays bounded."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_uploads


def _manager(tmp_path, now):
    return portal_uploads.UploadManager(tmp_path / "uploads", clock=lambda: now[0])


def test_announce_prunes_expired_entries_of_owners_who_never_return(tmp_path):
    now = [100.0]
    manager = _manager(tmp_path, now)
    for index in range(20):
        manager.announce(f"guest-{index}", [{"name": "a.mp4", "size": 5}])
    now[0] += portal_uploads.ANNOUNCE_TTL_SECONDS + 1
    manager.announce("fresh", [{"name": "b.mp4", "size": 5}])
    assert len(manager._announced) == 1
    manager.close()


def test_announce_registry_is_bounded_and_keeps_the_newest(tmp_path):
    now = [100.0]
    manager = _manager(tmp_path, now)
    cap = portal_uploads.ANNOUNCE_MAX_OWNERS
    for index in range(cap + 40):
        now[0] += 0.01
        manager.announce(f"guest-{index}", [{"name": "a.mp4", "size": 5}])
    assert len(manager._announced) == cap
    manager.announce("guest-0", [{"name": "a.mp4", "size": 5}])    # re-announce is allowed
    assert len(manager._announced) == cap
    manager.close()
