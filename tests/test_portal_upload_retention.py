"""Finished portal uploads unused for two weeks are reclaimed at start-up and while serving."""
import os
import time

import portal_uploads


def _touch(path, age):
    path.write_bytes(b"x")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))


def test_stale_finished_uploads_are_removed_and_recent_or_foreign_files_kept(tmp_path):
    day = 24 * 3600
    stale = tmp_path / ("A" * 32 + ".mkv")
    recent = tmp_path / ("B" * 32 + ".mp4")
    foreign = tmp_path / "notes.mkv"
    sub = tmp_path / "link-acquisitions"
    sub.mkdir()
    _touch(stale, 20 * day)
    _touch(recent, 2 * day)
    _touch(foreign, 20 * day)
    portal_uploads.UploadManager(tmp_path, disk_usage=lambda p: None)
    assert not stale.exists()
    assert recent.exists() and foreign.exists() and sub.exists()


def test_recently_read_upload_is_kept(tmp_path):
    path = tmp_path / ("C" * 32 + ".mkv")
    path.write_bytes(b"x")
    old = time.time() - 30 * 24 * 3600
    os.utime(path, (time.time(), old))  # read yesterday, written a month ago
    portal_uploads.UploadManager(tmp_path, disk_usage=lambda p: None)
    assert path.exists()


def _manager(root, now):
    return portal_uploads.UploadManager(root, clock=lambda: now[0], disk_usage=lambda p: None)


def test_long_running_host_reclaims_uploads_that_age_out_after_startup(tmp_path):
    day = 24 * 3600
    now = [time.time()]
    manager = _manager(tmp_path, now)
    stale = tmp_path / ("D" * 32 + ".mkv")
    _touch(stale, 20 * day)
    assert stale.exists()
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    manager.sweep_stale()
    assert not stale.exists()


def test_periodic_sweep_is_limited_to_once_per_interval(tmp_path):
    day = 24 * 3600
    now = [time.time()]
    manager = _manager(tmp_path, now)
    fresh_stale = tmp_path / ("E" * 32 + ".mkv")
    _touch(fresh_stale, 20 * day)
    manager.sweep_stale()  # still inside the interval opened at start-up
    assert fresh_stale.exists()
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    manager.sweep_stale()
    assert not fresh_stale.exists()


def test_recent_upload_survives_periodic_sweep(tmp_path):
    day = 24 * 3600
    now = [time.time()]
    manager = _manager(tmp_path, now)
    recent = tmp_path / ("F" * 32 + ".mp4")
    _touch(recent, 2 * day)
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    manager.sweep_stale()
    assert recent.exists()


def test_active_playback_upload_is_pinned_until_owner_reports_idle(tmp_path):
    day = 24 * 3600
    now = [time.time()]
    playing = tmp_path / ("G" * 32 + ".mkv")
    _touch(playing, 20 * day)
    current = [str(playing)]
    manager = portal_uploads.UploadManager(
        tmp_path, clock=lambda: now[0], disk_usage=lambda p: None,
        active_playback_path=lambda: current[0])

    assert playing.exists()
    current[0] = None
    now[0] += portal_uploads.SWEEP_INTERVAL_SECONDS + 1
    manager.sweep_stale()
    assert not playing.exists()


def test_unknown_playback_snapshot_fails_closed_on_retention(tmp_path):
    day = 24 * 3600
    now = [time.time()]
    playing = tmp_path / ("H" * 32 + ".mkv")
    _touch(playing, 20 * day)

    def unavailable():
        raise RuntimeError("owner status is temporarily unavailable")

    portal_uploads.UploadManager(
        tmp_path, clock=lambda: now[0], disk_usage=lambda p: None,
        active_playback_path=unavailable)
    assert playing.exists()
