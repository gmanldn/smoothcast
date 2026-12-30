"""Finished portal uploads unused for two weeks are reclaimed at start-up and while serving."""
import os
import time

import pytest

import portal_uploads
import room_checkpoint
import room_journal
import room_store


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


def test_published_catalogue_upload_ages_out_unless_pinned(tmp_path):
    """#5942: every finished upload is published, so catalogue records must not pin forever."""
    from io import BytesIO
    import shutil
    now = [time.time()]
    manager = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0],
                                           disk_usage=shutil.disk_usage)
    paths = []
    for name in ("old.mkv", "queued.mkv"):
        uid = manager.create("owner", name, 3)["id"]
        manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
        final, _, _ = manager.finalize("owner", uid)
        manager.finish_dispatch("owner", uid, accepted=True)
        paths.append(final)
    assert len(manager.completed_media()) == 2
    old, queued = paths
    manager._pending_queue_pins.add(queued.stem)
    for path in paths:
        os.utime(path, (now[0], now[0]))
    now[0] += portal_uploads.COMPLETED_TTL_SECONDS + 1
    for path in paths:
        os.utime(path, (now[0] - portal_uploads.COMPLETED_TTL_SECONDS - 10,) * 2)
    manager.sweep_stale(force=True)
    assert not old.exists()
    assert queued.exists()
    assert [row["id"] for row in manager.completed_media()] == [queued.stem]


def test_guest_room_upload_provenance_survives_partial_and_receipt_recovery(tmp_path, monkeypatch):
    from io import BytesIO
    import shutil
    from types import SimpleNamespace

    monkeypatch.setattr("streamer.ffprobe", lambda _path: SimpleNamespace(
        duration=1.0, audio_streams=[], has_video=True))

    def reopen():
        return portal_uploads.UploadManager(tmp_path, disk_usage=shutil.disk_usage)

    manager = reopen()
    guest = manager.create("guest", "guest.mkv", 3, queue_only=True, guest_upload=True)["id"]
    legacy = manager.create("owner", "owner.mkv", 3, queue_only=True)["id"]
    manager.close()

    manager = reopen()
    assert manager._uploads[guest].guest_upload
    assert not manager._uploads[legacy].guest_upload
    manager.append("guest", guest, "bytes 0-2/3", 3, BytesIO(b"abc"))
    manager.finalize("guest", guest, queue_only=True)
    manager.finish_dispatch("guest", guest, accepted=True)
    manager.close()

    manager = reopen()
    assert manager._uploads[guest].receipt_saved
    assert manager._uploads[guest].guest_upload
    manager.close()


def _journaled_queue(checkpoint, *queued):
    """A real journal holding the queue beside a saved copy that is out of date (#10307)."""
    log = checkpoint.with_name(room_journal.JOURNAL_NAME)
    store = room_store.RoomStore()
    store.adopt_journal(room_journal.RoomJournal(log))
    for number, path in enumerate(queued):
        assert store.submit(room_store.Command(room_store.ADD, f"k{number}", str(path), path.name)).ok
    room_checkpoint.write_checkpoint(checkpoint, [], journaled=True)
    return log


def _aged_manager(tmp_path, *paths):
    (tmp_path / "config").mkdir()
    manager = portal_uploads.UploadManager(tmp_path / "uploads", disk_usage=lambda p: None)
    manager._checkpoint = tmp_path / "config" / "room-checkpoint.json"
    for path in paths:
        _touch(path, 20 * 24 * 3600)
    return manager


@pytest.mark.parametrize("suffix", [".mkv", ".partial"])
def test_an_old_upload_queued_only_in_the_journal_is_kept(tmp_path, suffix):
    """``.partial`` is a finished early-cast upload still queued under its first name."""
    root = tmp_path / "uploads"
    queued, idle = root / ("J" * 32 + ".mkv"), root / ("K" * 32 + ".mkv")
    manager = _aged_manager(tmp_path, queued, idle)
    log = _journaled_queue(manager._checkpoint, queued.with_suffix(suffix))
    before = log.read_bytes()
    manager.sweep_stale(force=True)
    assert queued.exists() and not idle.exists()
    assert log.read_bytes() == before
    room_checkpoint.write_checkpoint(manager._checkpoint, [])  # saved without a journal: it alone counts
    manager.sweep_stale(force=True)
    assert not queued.exists()


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_an_untrusted_journal_keeps_every_old_upload(tmp_path, damage):
    path = tmp_path / "uploads" / ("L" * 32 + ".mkv")
    manager = _aged_manager(tmp_path, path)
    log = _journaled_queue(manager._checkpoint, tmp_path / "other.mkv")
    if damage == "missing":
        log.unlink()
    else:
        log.write_bytes(log.read_bytes() + b"rubbish\n")
    manager.sweep_stale(force=True)
    assert path.exists()


@pytest.mark.parametrize("entry", ["sweep_stale", "sweep_stale_soon"])
def test_a_clock_set_back_does_not_stop_the_hourly_sweep(tmp_path, entry):
    """A computer that started with a wrong, later date must not wait until that date to tidy."""
    day = 24 * 3600
    now = [time.time() + 400 * day]
    manager = _manager(tmp_path, now)
    now[0] -= 400 * day  # the network corrects the clock
    stale = tmp_path / ("G" * 32 + ".mkv")
    _touch(stale, 20 * day)
    getattr(manager, entry)()
    assert manager.wait_for_sweep()
    assert not stale.exists()
    late = tmp_path / ("H" * 32 + ".mkv")
    _touch(late, 20 * day)
    manager.sweep_stale()  # and the hourly limit counts from the corrected time
    assert late.exists()
