"""Bounded, resumable LAN portal file staging."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import os
import stat
from unittest.mock import patch
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_uploads


@pytest.fixture(autouse=True)
def _isolate_growing_http():
    """Keep growing_http's process-global slots independent per test.

    UploadManager.close() intentionally retains partials owned by a progressive
    cast, so early-cast registrations survive in the shared module by design.
    Because that table is bounded, one test's leftovers would otherwise decline
    the next test's early cast.
    """
    import growing_http
    with growing_http._lock:
        growing_http._ARRIVING.clear()
        growing_http._INPUT_URLS.clear()
    yield


def manager(tmp_path, *, free=10 * 1024**3, early_cast_min_bytes=portal_uploads.EARLY_CAST_MIN_BYTES):
    return portal_uploads.UploadManager(
        tmp_path / "uploads",
        disk_usage=lambda _path: SimpleNamespace(free=free),
        early_cast_min_bytes=early_cast_min_bytes)


def _box(kind, payload=b""):
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


# moov before mdat: a faststart/progressive MP4 that can cast while arriving.
FASTSTART_MP4 = _box(b"ftyp", b"isom") + _box(b"moov") + _box(b"mdat", b"\x00" * 16)
# mdat before moov: the index is at the end, so it must arrive fully first.
INDEXED_MP4 = _box(b"ftyp", b"isom") + _box(b"mdat", b"\x00" * 16) + _box(b"moov")


def test_chunks_are_bounded_resumable_and_owner_private(tmp_path):
    uploads = manager(tmp_path)
    created = uploads.create("session-one", "../holiday.mp4", 6)
    assert created["name"] == "holiday.mp4"
    path = uploads.root / f"{created['id']}.partial"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert uploads.append("session-one", created["id"], "bytes 0-2/6", 3,
                          BytesIO(b"abc"))["received"] == 3
    with pytest.raises(portal_uploads.UploadError, match="Upload not found"):
        uploads.status("other-session", created["id"])
    with pytest.raises(portal_uploads.UploadError, match="expects byte offset 3"):
        uploads.append("session-one", created["id"], "bytes 0-2/6", 3, BytesIO(b"xyz"))
    result = uploads.append("session-one", created["id"], "bytes 3-5/6", 3,
                            BytesIO(b"def"))
    assert result["complete"] and path.read_bytes() == b"abcdef"
    final, name, first_dispatch = uploads.finalize("session-one", created["id"])
    assert (name, final.read_bytes(), first_dispatch) == ("holiday.mp4", b"abcdef", True)
    with pytest.raises(portal_uploads.UploadError, match="still processing") as pending:
        uploads.finalize("session-one", created["id"])
    assert pending.value.status == 409
    assert uploads.status("session-one", created["id"])["dispatch_state"] == "pending"
    uploads.finish_dispatch("session-one", created["id"], accepted=False)
    assert uploads.status("session-one", created["id"])["dispatch_state"] == "not_submitted"
    assert uploads.finalize("session-one", created["id"])[2] is True
    uploads.finish_dispatch("session-one", created["id"], accepted=True)
    assert uploads.finalize("session-one", created["id"])[2] is False
    assert uploads.status("session-one", created["id"])["dispatch_state"] == "accepted"
    uploads.close()


def test_short_chunk_rolls_back_to_acknowledged_offset(tmp_path):
    uploads = manager(tmp_path)
    created = uploads.create("owner", "movie.mkv", 4)
    with pytest.raises(portal_uploads.UploadError, match="ended early"):
        uploads.append("owner", created["id"], "bytes 0-3/4", 4, BytesIO(b"xy"))
    assert uploads.status("owner", created["id"])["received"] == 0
    assert (uploads.root / f"{created['id']}.partial").stat().st_size == 0
    uploads.close()


@pytest.mark.parametrize("name", ["movie.txt", "", "..", "bad\nname.mp4"])
def test_rejects_unsafe_names(name, tmp_path):
    uploads = manager(tmp_path)
    with pytest.raises(portal_uploads.UploadError):
        uploads.create("owner", name, 1)
    uploads.close()


def test_reserves_space_caps_concurrency_and_cancels_partial(tmp_path):
    uploads = manager(tmp_path, free=portal_uploads.MIN_FREE_BYTES + 9)
    first = uploads.create("owner", "one.mp4", 5)
    with pytest.raises(portal_uploads.UploadError) as error:
        uploads.create("owner", "too-large.mp4", 5)
    assert error.value.status == 507
    uploads.cancel("owner", first["id"])
    assert not (uploads.root / f"{first['id']}.partial").exists()
    uploads.close()


def test_close_retains_partials_and_completed_sources(tmp_path):
    uploads = manager(tmp_path)
    partial = uploads.create("owner", "partial.mp4", 1, queue_only=True)
    complete = uploads.create("owner", "complete.mp4", 1)
    uploads.append("owner", complete["id"], "bytes 0-0/1", 1, BytesIO(b"x"))
    final, _, _ = uploads.finalize("owner", complete["id"])
    uploads.close()
    assert (uploads.root / f"{partial['id']}.partial").exists()
    assert (uploads.root / f"{partial['id']}.upload.json").exists()
    assert final.read_bytes() == b"x"


def test_symlink_partial_is_rejected_without_reading_target(tmp_path):
    if not hasattr(os, "symlink") or os.name == "nt":
        pytest.skip("symlink checks require POSIX permissions")
    uploads = manager(tmp_path)
    created = uploads.create("owner", "safe.mp4", 1)
    partial = uploads.root / f"{created['id']}.partial"
    partial.unlink()
    target = tmp_path / "target"
    target.write_bytes(b"x")
    partial.symlink_to(target)
    with pytest.raises(OSError):
        uploads.append("owner", created["id"], "bytes 0-0/1", 1, BytesIO(b"y"))
    assert target.read_bytes() == b"x"
    partial.unlink()
    uploads.close()


def test_busy_host_retries_by_time_not_chunk_count(tmp_path):
    now = [1000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3),
        early_cast_min_bytes=1,
    )
    created = uploads.create("owner", "film.mkv", 80, "192.168.1.5")
    uid = created["id"]
    try:
        for n in range(0, 20, 2):
            got = uploads.append("owner", uid, f"bytes {n}-{n}/80", 1, BytesIO(b"x"))
            assert got["ready_to_cast"] is True
            uploads.mark_early_cast(uid, accepted=False, transient=True)
            # Fast chunks must continue without retrying the busy receiver.
            got = uploads.append("owner", uid, f"bytes {n+1}-{n+1}/80", 1, BytesIO(b"x"))
            assert got["ready_to_cast"] is False
            now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
        got = uploads.append("owner", uid, "bytes 20-20/80", 1, BytesIO(b"x"))
        assert got["ready_to_cast"] is True
        uploads.mark_early_cast(uid, accepted=True)
        now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
        assert uploads.append("owner", uid, "bytes 21-21/80", 1, BytesIO(b"x"))["ready_to_cast"] is False
    finally:
        uploads.close()


def test_transient_early_cast_retry_keeps_published_reader(tmp_path):
    import growing_http

    now = [1000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0], early_cast_min_bytes=1,
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    uid = uploads.create("owner", "film.mkv", 12)["id"]
    try:
        first = uploads.append("owner", uid, "bytes 0-2/12", 3, BytesIO(b"abc"))
        assert first["ready_to_cast"]
        path = first["cast_path"]
        reader = growing_http._ARRIVING[path]
        # Model a decoder that opened the source before a transient refusal.
        with patch.dict(growing_http._INPUT_URLS, {path: "http://127.0.0.1/source"}):
            uploads.mark_early_cast(uid, accepted=False, transient=True)
            now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
            second = uploads.append("owner", uid, "bytes 3-5/12", 3, BytesIO(b"def"))
            assert second["ready_to_cast"]
            assert growing_http._ARRIVING[path] is reader
    finally:
        uploads.close()


def test_early_cast_retries_when_reader_capacity_becomes_available(tmp_path):
    import growing_http

    now = [1000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0], early_cast_min_bytes=1,
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    uid = uploads.create("owner", "film.mkv", 12)["id"]
    try:
        with patch.object(growing_http, "register", return_value=False) as register:
            first = uploads.append("owner", uid, "bytes 0-2/12", 3, BytesIO(b"abc"))
            assert not first["ready_to_cast"]
            second = uploads.append("owner", uid, "bytes 3-5/12", 3, BytesIO(b"def"))
            assert not second["ready_to_cast"]
            assert register.call_count == 1
        now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
        third = uploads.append("owner", uid, "bytes 6-8/12", 3, BytesIO(b"ghi"))
        assert third["ready_to_cast"]
    finally:
        uploads.close()


def test_startup_sweep_preserves_checkpoint_media_until_queue_removal(tmp_path):
    import room_checkpoint

    root = tmp_path / "uploads"
    root.mkdir()
    checkpoint = tmp_path / "room.json"
    completed = root / ("a" * 32 + ".mkv")
    partial = root / ("b" * 32 + ".partial")
    alias = partial.with_suffix(".mkv")
    orphan = root / ("c" * 32 + ".mkv")
    for path in (completed, partial, orphan):
        path.write_bytes(b"media")
        os.utime(path, (1, 1))
    os.link(partial, alias)
    room_checkpoint.write_checkpoint(
        checkpoint, [str(completed), str(partial)],
        display_names={str(partial): "film.mkv"})
    uploads = portal_uploads.UploadManager(
        root, checkpoint=checkpoint, clock=lambda: 2_000_000.0)
    try:
        assert completed.exists()
        assert alias.samefile(partial)
        assert not orphan.exists()
        assert room_checkpoint.load_checkpoint(checkpoint).items == (
            str(completed), str(alias))
        room_checkpoint.write_checkpoint(checkpoint, [])
        uploads.sweep_stale(force=True)
        assert not completed.exists()
        assert not partial.exists()
        assert not alias.exists()
    finally:
        uploads.close()


def test_unreadable_checkpoint_defers_disk_reclamation(tmp_path):
    import room_checkpoint

    root = tmp_path / "uploads"
    root.mkdir()
    media = root / ("a" * 32 + ".mp4")
    media.write_bytes(b"media")
    os.utime(media, (1, 1))
    checkpoint = tmp_path / "room.json"
    checkpoint.write_text("{broken")
    uploads = portal_uploads.UploadManager(
        root, checkpoint=checkpoint, clock=lambda: 2_000_000.0)
    try:
        assert media.exists()
        room_checkpoint.write_checkpoint(checkpoint, [])
        uploads.sweep_stale(force=True)
        assert not media.exists()
    finally:
        uploads.close()


def test_live_queue_pin_closes_sweep_handoff_until_checkpoint(tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()
    uploads = portal_uploads.UploadManager(root, clock=lambda: 2_000_000.0)
    media = root / ("d" * 32 + ".mkv")
    media.write_bytes(b"media")
    os.utime(media, (1, 1))
    try:
        assert uploads.pin_queue_paths([str(media)])
        uploads.sweep_stale(force=True)
        assert media.exists()
        uploads.confirm_queue_checkpoint()
        uploads.sweep_stale(force=True)
        assert not media.exists()
    finally:
        uploads.close()


def test_periodic_sweep_preserves_live_progressive_source_and_completed_alias(tmp_path):
    now = [2_000_000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0], early_cast_min_bytes=1,
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    uid = uploads.create("owner", "film.mkv", 6)["id"]
    try:
        receipt = uploads.append("owner", uid, "bytes 0-2/6", 3, BytesIO(b"abc"))
        assert receipt["ready_to_cast"]
        path = Path(receipt["cast_path"])
        os.utime(path, (1, 1))
        now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 1
        uploads.sweep_stale(force=True)
        assert path.read_bytes() == b"abc"
        assert uploads.status("owner", uid)["received"] == 3
        uploads.mark_early_cast(uid, accepted=True)
        uploads.append("owner", uid, "bytes 3-5/6", 3, BytesIO(b"def"))
        final, _, dispatch = uploads.finalize("owner", uid)
        assert dispatch and final == path
        uploads.finish_dispatch("owner", uid, accepted=True)
        alias = path.with_suffix(".mkv")
        os.utime(path, (1, 1))
        uploads.sweep_stale(force=True)
        assert alias.samefile(path)
        assert path.read_bytes() == b"abcdef"
    finally:
        uploads.close()


def test_periodic_sweep_skips_locked_transfer_but_removes_abandoned_files(tmp_path):
    now = [2_000_000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    uid = uploads.create("owner", "film.mkv", 6)["id"]
    try:
        upload = uploads._get("owner", uid)
        os.utime(upload.partial_path, (1, 1))
        orphan_partial = uploads.root / ("a" * 32 + ".partial")
        orphan_complete = uploads.root / ("b" * 32 + ".mkv")
        for path in (orphan_partial, orphan_complete):
            path.write_bytes(b"old")
            os.utime(path, (1, 1))
        now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 1
        with upload.lock:
            uploads.sweep_stale(force=True)
            assert upload.partial_path.exists()
        assert not orphan_partial.exists()
        assert not orphan_complete.exists()
        uploads.sweep_stale(force=True)
        assert not upload.partial_path.exists()
    finally:
        uploads.close()


def test_early_cast_starts_once_for_a_streamable_container_and_keeps_the_path(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mkv", 6, "192.168.1.5")
    first = uploads.append("owner", created["id"], "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert first["ready_to_cast"] is True
    assert first["cast_path"] == str(uploads.root / f"{created['id']}.partial")
    assert first["client"] == "192.168.1.5"
    assert uploads.status("owner", created["id"])["ready_to_cast"] is True
    # The threshold is crossed only once.
    second = uploads.append("owner", created["id"], "bytes 3-5/6", 3, BytesIO(b"def"))
    assert second["ready_to_cast"] is False
    uploads.mark_early_cast(created["id"], accepted=True)
    assert uploads.by_id(created["id"])["phase"] == "casting"
    path, name, dispatch = uploads.finalize("owner", created["id"])
    assert (name, dispatch) == ("film.mkv", True)
    # A cast may still be reading the growing file, so the path stays stable.
    assert path == uploads.root / f"{created['id']}.partial"
    assert path.read_bytes() == b"abcdef"
    # The active path stays stable; restart restores the completed alias.
    import room_checkpoint
    checkpoint = tmp_path / "room.json"
    room_checkpoint.write_checkpoint(checkpoint, [str(path)],
                                     display_names={str(path): name})
    uploads.close()
    recovered = room_checkpoint.load_checkpoint(checkpoint)
    final = path.with_suffix(".mkv")
    assert final.samefile(path)
    assert recovered.items == (str(final),)
    assert recovered.display_names == ((str(final), name),)
    assert recovered.unavailable == 0
    # The completed file survives even after the obsolete partial is removed.
    path.unlink()
    assert room_checkpoint.load_checkpoint(checkpoint).items == (str(final),)
    assert final.read_bytes() == b"abcdef"


def test_interrupted_progressive_upload_is_not_restored_as_complete(tmp_path):
    import room_checkpoint
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mkv", 6)
    first = uploads.append("owner", created["id"], "bytes 0-2/6", 3, BytesIO(b"abc"))
    path = Path(first["cast_path"])
    checkpoint = tmp_path / "room.json"
    room_checkpoint.write_checkpoint(checkpoint, [str(path)],
                                     display_names={str(path): "film.mkv"})
    uploads.close()
    assert path.exists()
    assert not path.with_suffix(".mkv").exists()
    assert room_checkpoint.load_checkpoint(checkpoint).unavailable == 1
    # A conflicting unrelated final file is not a completion alias.
    path.with_suffix(".mkv").write_bytes(b"unrelated")
    recovered = room_checkpoint.load_checkpoint(checkpoint)
    assert recovered.items == () and recovered.unavailable == 1


def test_queue_only_upload_never_starts_an_early_cast(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mkv", 6, queue_only=True)
    assert uploads.is_queue_only("owner", created["id"]) is True
    result = uploads.append("owner", created["id"], "bytes 0-5/6", 6, BytesIO(b"abcdef"))
    assert result["ready_to_cast"] is False
    valid_video = SimpleNamespace(
        has_video=True, audio_streams=[], is_audio_only=False, duration=2.0,
    )
    with patch("streamer.ffprobe", return_value=valid_video):
        path, name, dispatch = uploads.finalize("owner", created["id"])
    assert dispatch is True and name == "film.mkv" and path.read_bytes() == b"abcdef"
    uploads.close()


def test_queue_only_rejects_unreadable_media_without_a_completed_source(tmp_path):
    uploads = manager(tmp_path)
    created = uploads.create("owner", "film.mkv", 6, queue_only=True)
    uploads.append("owner", created["id"], "bytes 0-5/6", 6, BytesIO(b"abcdef"))
    with patch("streamer.ffprobe", side_effect=RuntimeError("invalid media")):
        with pytest.raises(portal_uploads.UploadError, match="not readable media") as error:
            uploads.finalize("owner", created["id"])
    assert error.value.status == 422
    with pytest.raises(portal_uploads.UploadError, match="Upload not found"):
        uploads.status("owner", created["id"])
    assert not (uploads.root / f"{created['id']}.mkv").exists()
    uploads.close()


def test_rejected_queue_finalize_releases_declined_early_cast_reader(tmp_path):
    """A discarded upload must not keep one of growing_http's bounded slots."""
    import growing_http

    uploads = manager(tmp_path, early_cast_min_bytes=1)
    uid = uploads.create("owner", "film.mkv", 6)["id"]
    first = uploads.append("owner", uid, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert first["ready_to_cast"]
    path = first["cast_path"]
    assert path in growing_http._ARRIVING
    uploads.mark_early_cast(uid, accepted=False)  # receiver declined: state "declined"
    uploads.append("owner", uid, "bytes 3-5/6", 3, BytesIO(b"def"))
    with patch("streamer.ffprobe", side_effect=RuntimeError("invalid media")):
        with pytest.raises(portal_uploads.UploadError, match="not readable media"):
            uploads.finalize("owner", uid, queue_only=True)
    assert path not in growing_http._ARRIVING
    uploads.close()


def test_indexed_mp4_is_not_cast_before_it_finishes_arriving(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mp4", len(INDEXED_MP4))
    result = uploads.append("owner", created["id"], f"bytes 0-{len(INDEXED_MP4) - 1}/{len(INDEXED_MP4)}",
                            len(INDEXED_MP4), BytesIO(INDEXED_MP4))
    assert result["ready_to_cast"] is False
    assert uploads.by_id(created["id"])["phase"] == "finalizing"
    uploads.close()


def test_faststart_mp4_is_cast_while_arriving(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    prefix = FASTSTART_MP4[:24]
    created = uploads.create("owner", "film.mp4", len(FASTSTART_MP4))
    result = uploads.append("owner", created["id"], f"bytes 0-{len(prefix) - 1}/{len(FASTSTART_MP4)}",
                            len(prefix), BytesIO(prefix))
    assert result["ready_to_cast"] is True
    uploads.close()


def test_faststart_mp4_waits_for_complete_front_index_and_retries(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    ftyp = _box(b"ftyp", b"isom")
    moov = _box(b"moov", b"12345678")
    data = ftyp + moov + _box(b"mdat", b"1234567890123456")
    created = uploads.create("owner", "film.mp4", len(data))
    offset = 0
    for end, ready in ((len(ftyp), False), (len(ftyp) + 8, False),
                       (len(ftyp + moov), True), (len(data), False)):
        result = uploads.append("owner", created["id"],
                                f"bytes {offset}-{end - 1}/{len(data)}",
                                end - offset, BytesIO(data[offset:end]))
        assert result["ready_to_cast"] is ready
        offset = end
    uploads.close()


def test_chunked_mp4_index_scan_resumes_from_verified_box_boundary(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    boxes = b"".join(_box(b"free", b"12345678") for _ in range(200))
    moov = _box(b"moov", b"x" * (256 * 1024))
    tail = _box(b"mdat", b"y" * (64 * 1024))
    data = _box(b"ftyp", b"isom") + boxes + moov + tail
    upload = uploads.create("owner", "many-boxes.mp4", len(data))
    cursor = uploads._uploads[upload["id"]].mp4_index_cursor
    offset = 0
    ready_count = 0
    chunk_size = 16 * 1024
    while offset < len(data):
        end = min(offset + chunk_size, len(data))
        result = uploads.append(
            "owner", upload["id"], f"bytes {offset}-{end - 1}/{len(data)}",
            end - offset, BytesIO(data[offset:end]))
        ready_count += result["ready_to_cast"]
        offset = end

    assert ready_count == 1
    assert result["ready_to_cast"] is False  # Complete upload is never an early cast.
    # ftyp + 200 free boxes + moov: each verified header is read once, including
    # the large moov header while its payload arrives across many chunks.
    assert cursor.headers_read == 202
    uploads.close()


def test_rear_index_mp4_never_starts_early_after_later_chunks(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    data = INDEXED_MP4
    created = uploads.create("owner", "film.mp4", len(data))
    offset = 0
    for end in (12, 20, len(data) - 1, len(data)):
        result = uploads.append("owner", created["id"],
                                f"bytes {offset}-{end - 1}/{len(data)}",
                                end - offset, BytesIO(data[offset:end]))
        assert result["ready_to_cast"] is False
        offset = end
    uploads.close()


def test_declined_early_cast_falls_back_and_snapshot_reports_progress(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "film.mkv", 6)
    uploads.append("owner", created["id"], "bytes 0-2/6", 3, BytesIO(b"abc"))
    uploads.mark_early_cast(created["id"], accepted=False)
    assert uploads.by_id(created["id"])["phase"] == "receiving"
    snapshot = uploads.snapshot()
    assert snapshot and snapshot[0]["name"] == "film.mkv"
    assert snapshot[0]["received"] == 3 and snapshot[0]["percent"] == 50
    assert uploads.by_id("missing") is None
    uploads.close()


def test_format_portal_activity_summarises_phases():
    assert portal_uploads.format_portal_activity([]) == "No client activity"
    text = portal_uploads.format_portal_activity([
        {"name": "film.mkv", "phase": "casting", "percent": 40, "client": "192.168.1.5"},
        {"name": "clip.mp4", "phase": "receiving", "percent": 10,
         "bytes_per_second": 5 * 1024 * 1024, "client": ""},
    ])
    assert "192.168.1.5 · film.mkv: casting now (40% received)" in text
    assert "clip.mp4: receiving 10% (5.0 MB/s)" in text


def test_chunk_cannot_exceed_declared_file_size(tmp_path):
    uploads = manager(tmp_path)
    created = uploads.create("owner", "movie.mp4", 2)
    with pytest.raises(portal_uploads.UploadError, match="range or size"):
        uploads.append("owner", created["id"], "bytes 0-2/2", 3, BytesIO(b"abc"))
    assert uploads.status("owner", created["id"])["received"] == 0
    uploads.append("owner", created["id"], "bytes 0-1/2", 2, BytesIO(b"ab"))
    with pytest.raises(portal_uploads.UploadError, match="range or size"):
        uploads.append("owner", created["id"], "bytes 2-2/2", 1, BytesIO(b"c"))
    uploads.close()


def test_create_reclaims_idle_slots_but_preserves_recent_progress(tmp_path):
    now = 0
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now,
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3),
    )
    active, *idle = [uploads.create("owner", "movie.mp4", 2)["id"]
                     for _ in range(portal_uploads.MAX_ACTIVE_UPLOADS)]
    now = portal_uploads.PARTIAL_TTL_SECONDS - 1
    uploads.append("owner", active, "bytes 0-0/2", 1, BytesIO(b"a"))
    now += 1
    uploads.create("owner", "new.mp4", 2)
    for upload_id in idle:
        with pytest.raises(portal_uploads.UploadError, match="Upload not found"):
            uploads.status("owner", upload_id)
    assert uploads.status("owner", active)["received"] == 1
    uploads.close()


def test_can_cancel_staged_upload_after_cast_rejection(tmp_path):
    uploads = manager(tmp_path)
    created = uploads.create("owner", "movie.mp4", 1)
    uploads.append("owner", created["id"], "bytes 0-0/1", 1, BytesIO(b"x"))
    path, _, _ = uploads.finalize("owner", created["id"])
    with pytest.raises(portal_uploads.UploadError, match="Casting has already been requested"):
        uploads.cancel("owner", created["id"])
    uploads.finish_dispatch("owner", created["id"], accepted=False)
    uploads.cancel("owner", created["id"])
    assert not path.exists()


def test_large_chunk_is_streamed_in_bounded_reads_and_synced_once(tmp_path):
    """One 8 MiB chunk streams in bounded reads; fsync deferred to the
    16 MiB coalesced checkpoint, not per chunk."""
    uploads = manager(tmp_path)
    size = portal_uploads.CHUNK_SIZE
    assert size == 8 * 1024 * 1024
    created = uploads.create("owner", "large.mkv", size)
    assert created["chunk_size"] == size

    class MeasuredSource:
        def __init__(self):
            self.reads = []

        def read(self, amount):
            assert 0 < amount <= portal_uploads.READ_SIZE
            self.reads.append(amount)
            return b"x" * amount

    source = MeasuredSource()
    with patch("portal_uploads.os.fsync", wraps=os.fsync) as synced:
        result = uploads.append("owner", created["id"], f"bytes 0-{size - 1}/{size}",
                                size, source)
        assert result["received"] == size
        assert len(source.reads) == size // portal_uploads.READ_SIZE
        assert synced.call_count == 0  # below 16 MiB checkpoint threshold
        # Finalization also bootstraps and durably links the private media catalogue.
        uploads.finalize("owner", created["id"])
        # POSIX also fsyncs the directories; Windows has no directory fsync (hosted CI: 2).
        assert synced.call_count == (5 if os.name != "nt" else 2)
    uploads.close()


def test_small_legacy_chunks_resume_and_oversized_chunk_is_rejected(tmp_path):
    uploads = manager(tmp_path)
    size = portal_uploads.CHUNK_SIZE
    legacy = 2 * 1024 * 1024
    total = legacy + size + 1  # Oversized second chunk fits file but exceeds cap.
    created = uploads.create("owner", "movie.mkv", total)
    uploads.append("owner", created["id"], f"bytes 0-{legacy - 1}/{total}",
                   legacy, BytesIO(b"a" * legacy))
    assert uploads.status("owner", created["id"])["received"] == legacy
    with pytest.raises(portal_uploads.UploadError, match="range or size"):
        uploads.append("owner", created["id"],
                       f"bytes {legacy}-{legacy + size}/{total}",
                       size + 1, BytesIO(b""))
    assert uploads.status("owner", created["id"])["received"] == legacy
    uploads.close()


def test_activity_snapshot_never_waits_for_inflight_chunk(tmp_path):
    """GTK must not wait for the lock held while reading a browser chunk."""
    import threading

    uploads = manager(tmp_path)
    upload_id = uploads.create("owner", "clip.mkv", 6)["id"]
    uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    upload = uploads._get("owner", upload_id)
    results = []
    done = threading.Event()

    def read_activity():
        try:
            results.extend((uploads.snapshot()[0], uploads.by_id(upload_id)))
        finally:
            done.set()

    with upload.lock:
        thread = threading.Thread(target=read_activity, daemon=True)
        thread.start()
        completed_without_waiting = done.wait(1.0)
    thread.join(timeout=2.0)
    assert completed_without_waiting, "activity refresh blocked behind a live HTTP chunk"
    assert len(results) == 2
    assert all(row["received"] == 3 and row["percent"] == 50 for row in results)
    uploads.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows does not require directory fsync")
def test_finalize_retry_preserves_file_after_directory_sync_failure(tmp_path):
    """A rename that succeeds before fsync fails must remain recoverable."""
    import errno

    uploads = manager(tmp_path)
    upload_id = uploads.create("owner", "clip.mp4", 6)["id"]
    uploads.append("owner", upload_id, "bytes 0-5/6", 6, BytesIO(b"abcdef"))
    with patch.object(portal_uploads.os, "fsync", side_effect=OSError(errno.EIO, "sync failed")):
        with pytest.raises(OSError, match="sync failed"):
            uploads.finalize("owner", upload_id)
        assert uploads.status("owner", upload_id)["complete"] is False
    final, name, dispatch = uploads.finalize("owner", upload_id)
    assert (final.read_bytes(), name, dispatch) == (b"abcdef", "clip.mp4", True)
    assert uploads.status("owner", upload_id)["complete"] is True
    uploads.finish_dispatch("owner", upload_id, accepted=True)
    assert uploads.finalize("owner", upload_id)[2] is False
    uploads.close()


def test_accepted_upload_cannot_report_a_different_room_action(tmp_path):
    uploads = manager(tmp_path)
    upload_id = uploads.create("owner", "clip.mp4", 3)["id"]
    uploads.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    assert uploads.finalize("owner", upload_id, queue_only=False)[2]
    uploads.finish_dispatch("owner", upload_id, accepted=True)
    with pytest.raises(portal_uploads.UploadError, match="different accepted room action"):
        uploads.finalize("owner", upload_id, queue_only=True)
    assert uploads.finalize("owner", upload_id, queue_only=False)[2] is False
    uploads.close()


def test_rejected_media_does_not_exhaust_guest_upload_slots(tmp_path):
    uploads = manager(tmp_path)
    with patch("streamer.ffprobe", side_effect=RuntimeError("invalid media")):
        for index in range(portal_uploads.MAX_ACTIVE_UPLOADS + 2):
            upload_id = uploads.create(
                "owner", f"broken-{index}.mkv", 3, queue_only=True)["id"]
            uploads.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"bad"))
            with pytest.raises(portal_uploads.UploadError) as error:
                uploads.finalize("owner", upload_id)
            assert error.value.status == 422
    good = uploads.create("owner", "good.mp4", 3)
    assert good["received"] == 0
    assert len(uploads.snapshot()) == 1
    uploads.close()


def test_overlapping_cast_uploads_reserve_one_lane_and_queue_the_rest(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    uploads = manager(tmp_path, early_cast_min_bytes=2)
    gate = Barrier(3)
    def create(index):
        gate.wait(timeout=3)
        owner = f"guest-{index}"
        return owner, uploads.create(owner, f"film-{index}.mkv", 6, cast_target="target")

    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(create, range(3)))
    assert sum(not row["queue_only"] for _, row in rows) == 1
    for owner, row in rows:
        ident = row["id"]
        assert uploads.status(owner, ident)["queue_only"] is row["queue_only"]
        receipt = uploads.append(owner, ident, "bytes 0-2/6", 3, BytesIO(b"abc"))
        assert bool(receipt["ready_to_cast"]) is not row["queue_only"]
        assert uploads.cast_target(owner, ident) == (None if row["queue_only"] else "target")
    uploads.close()


def test_confirmed_new_cast_supersedes_only_unsubmitted_same_target(tmp_path):
    uploads = manager(tmp_path, early_cast_min_bytes=2)
    try:
        old = uploads.create("old", "old.mkv", 12, cast_target="target")
        uploads.append("old", old["id"], "bytes 0-0/12", 1, BytesIO(b"a"))
        new = uploads.create("new", "new.mkv", 12, cast_target="target",
                             supersede_pending=True)
        assert not new["queue_only"]
        status = uploads.status("old", old["id"])
        assert status["queue_only"]
        assert status["queue_reason"] == "superseded_cast"
        assert uploads.cast_target("old", old["id"]) is None
        receipt = uploads.append("old", old["id"], "bytes 1-2/12", 2, BytesIO(b"bc"))
        assert receipt["queue_only"] and not receipt["ready_to_cast"]
        assert receipt["received"] == 3
        receipt = uploads.append("new", new["id"], "bytes 0-2/12", 3, BytesIO(b"abc"))
        assert receipt["ready_to_cast"]
        newer = uploads.create("newer", "newer.mkv", 12, cast_target="target",
                               supersede_pending=True)
        assert newer["queue_only"] and newer["queue_reason"] == "cast_lane_busy"
    finally:
        uploads.close()


def test_confirmed_cast_cannot_supersede_different_target_or_locked_upload(tmp_path):
    uploads = manager(tmp_path)
    try:
        old = uploads.create("old", "old.mkv", 12, cast_target="target")
        other = uploads.create("other", "other.mkv", 12, cast_target="different",
                               supersede_pending=True)
        assert other["queue_only"]
        with uploads._get("old", old["id"]).lock:
            newer = uploads.create("new", "new.mkv", 12, cast_target="target",
                                   supersede_pending=True)
            assert newer["queue_only"]
        assert not uploads.status("old", old["id"])["queue_only"]
    finally:
        uploads.close()


def test_cancelled_cast_reservation_releases_lane(tmp_path):
    uploads = manager(tmp_path)
    first = uploads.create("a", "first.mkv", 6)
    second = uploads.create("b", "second.mkv", 6)
    assert second["queue_only"]
    uploads.cancel("a", first["id"])
    third = uploads.create("c", "third.mkv", 6)
    assert not third["queue_only"]
    uploads.close()

@pytest.mark.parametrize("accepted", [None, True])
def test_cancel_cannot_remove_progressive_cast_source(tmp_path, accepted):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    created = uploads.create("owner", "movie.mkv", 6)
    upload_id = created["id"]
    first = uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert first["ready_to_cast"]
    if accepted is not None:
        uploads.mark_early_cast(upload_id, accepted=accepted)
    path = Path(first["cast_path"])
    with pytest.raises(portal_uploads.UploadError, match="Casting has already been requested") as exc:
        uploads.cancel("owner", upload_id)
    assert exc.value.status == 409
    assert path.read_bytes() == b"abc"
    assert uploads.status("owner", upload_id)["received"] == 3
    uploads.mark_early_cast(upload_id, accepted=False)
    uploads.cancel("owner", upload_id)
    assert not path.exists()



def test_missing_acknowledged_prefix_is_never_zero_extended(tmp_path):
    uploads = manager(tmp_path)
    upload_id = uploads.create("owner", "movie.mkv", 6)["id"]
    uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    path = uploads.root / f"{upload_id}.partial"
    path.write_bytes(b"a")
    for _ in range(2):
        with pytest.raises(portal_uploads.UploadError, match="restart it") as err:
            uploads.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
        assert err.value.status == 409
        assert path.read_bytes() == b"a"
        assert uploads.status("owner", upload_id)["received"] == 3
    uploads.close()


def test_oversized_source_read_preserves_acknowledged_prefix(tmp_path):
    class OversizedRead(BytesIO):
        def read(self, size=-1):
            return super().read(size + 1)

    uploads = manager(tmp_path)
    upload_id = uploads.create("owner", "movie.mkv", 6)["id"]
    uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    path = uploads.root / f"{upload_id}.partial"
    with pytest.raises(portal_uploads.UploadError, match="exceeds its declared size"):
        uploads.append("owner", upload_id, "bytes 3-5/6", 3, OversizedRead(b"defg"))
    assert path.read_bytes() == b"abc"
    assert uploads.status("owner", upload_id)["received"] == 3
    uploads.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
    assert path.read_bytes() == b"abcdef"
    uploads.close()


@pytest.mark.parametrize("accepted", [None, True])
def test_expiry_preserves_progressive_cast_until_declined(tmp_path, accepted):
    now = [100.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3),
        early_cast_min_bytes=1)
    upload_id = uploads.create("owner", "movie.mkv", 6)["id"]
    receipt = uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert receipt["ready_to_cast"]
    if accepted is not None:
        uploads.mark_early_cast(upload_id, accepted=accepted)
    path = Path(receipt["cast_path"])
    now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 1
    uploads.create("other", "next.mkv", 6, queue_only=True)
    assert path.read_bytes() == b"abc"
    assert uploads.status("owner", upload_id)["received"] == 3
    uploads.mark_early_cast(upload_id, accepted=False)
    uploads.create("other", "another.mkv", 6, queue_only=True)
    assert not path.exists()
    uploads.close()


@pytest.mark.parametrize("accepted", [None, True, False])
def test_close_preserves_progressive_source_even_if_cast_declined(tmp_path, accepted):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    upload_id = uploads.create("owner", "movie.mkv", 6)["id"]
    receipt = uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert receipt["ready_to_cast"]
    if accepted is not None:
        uploads.mark_early_cast(upload_id, accepted=accepted)
    path = Path(receipt["cast_path"])
    uploads.close()
    assert path.read_bytes() == b"abc"

@pytest.mark.parametrize("accepted", [None, True])
def test_progressive_upload_cannot_switch_to_queue_during_finalize(tmp_path, accepted):
    uploads = manager(tmp_path, early_cast_min_bytes=1)
    upload_id = uploads.create("owner", "film.mkv", 6)["id"]
    first = uploads.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert first["ready_to_cast"]
    if accepted is not None:
        uploads.mark_early_cast(upload_id, accepted=accepted)
    uploads.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
    source = Path(first["cast_path"])
    with patch("streamer.ffprobe") as probe:
        with pytest.raises(portal_uploads.UploadError) as error:
            uploads.finalize("owner", upload_id, queue_only=True)
        assert error.value.status == 409
        probe.assert_not_called()
    assert source.read_bytes() == b"abcdef"
    assert uploads.status("owner", upload_id)["ready_to_cast"]
    uploads.mark_early_cast(upload_id, accepted=False)
    media = SimpleNamespace(has_video=True, audio_streams=[], is_audio_only=False, duration=2.0)
    with patch("streamer.ffprobe", return_value=media):
        path, _, dispatch = uploads.finalize("owner", upload_id, queue_only=True)
    assert path == source and dispatch
    uploads.close()


def test_close_never_unlinks_resumable_partials(tmp_path):
    uploads = manager(tmp_path)
    first = uploads.create("owner", "locked.mp4", 1, queue_only=True)
    second = uploads.create("owner", "other.mp4", 1, queue_only=True)
    blocked = uploads.root / f"{first['id']}.partial"
    other = uploads.root / f"{second['id']}.partial"
    unlink = Path.unlink

    def selective_unlink(path, *args, **kwargs):
        if path == blocked:
            raise PermissionError("file locked")
        return unlink(path, *args, **kwargs)

    with patch.object(Path, "unlink", selective_unlink):
        uploads.close()
    assert blocked.exists()
    assert other.exists()
    assert uploads.snapshot() == []


@pytest.mark.parametrize("accepted", [None, True])
def test_stale_live_progressive_upload_keeps_cast_lane(tmp_path, accepted):
    now = [100.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3),
        early_cast_min_bytes=1)
    first = uploads.create("first", "film.mkv", 6, cast_target="first-target")
    receipt = uploads.append("first", first["id"], "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert receipt["ready_to_cast"]
    if accepted is not None:
        uploads.mark_early_cast(first["id"], accepted=accepted)
    now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 1
    second = uploads.create("second", "next.mkv", 6, cast_target="second-target")
    assert second["queue_only"] is True
    assert uploads.cast_target("second", second["id"]) is None
    assert not uploads.append("second", second["id"], "bytes 0-2/6", 3,
                              BytesIO(b"abc"))["ready_to_cast"]
    assert Path(receipt["cast_path"]).read_bytes() == b"abc"
    uploads.mark_early_cast(first["id"], accepted=False)
    third = uploads.create("third", "another.mkv", 6, cast_target="third-target")
    assert third["queue_only"] is False
    uploads.close()


def test_stale_pending_final_dispatch_keeps_cast_lane(tmp_path):
    now = [100.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3))
    first = uploads.create("first", "film.mkv", 3)
    uploads.append("first", first["id"], "bytes 0-2/3", 3, BytesIO(b"abc"))
    _, _, dispatch = uploads.finalize("first", first["id"])
    assert dispatch
    now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 1
    assert uploads.create("second", "next.mkv", 3)["queue_only"]
    uploads.finish_dispatch("first", first["id"], accepted=True)
    assert not uploads.create("third", "another.mkv", 3)["queue_only"]
    uploads.close()


def _recovered_queue_upload(tmp_path, clock=lambda: 100.0, *, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 3)
    previous = "p" * 43
    created = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=clock,
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3))
    upload_id = created.create(previous, "resume.mkv", 6, queue_only=True)["id"]
    created.append(previous, upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    # Simulate process loss: close() deliberately cleans up queue-only files.
    del created
    recovered = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=clock,
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3))
    return recovered, upload_id, previous


def test_rebind_metadata_failure_keeps_recovered_upload_with_previous_owner(tmp_path, monkeypatch):
    uploads, upload_id, previous = _recovered_queue_upload(tmp_path, monkeypatch=monkeypatch)
    replacement = "n" * 43

    def fail_metadata(_upload):
        raise OSError("metadata storage unavailable")

    with patch.object(uploads, "_write_metadata", fail_metadata):
        assert uploads.rebind_recovered_owner(previous, replacement) == 0

    assert uploads.status(previous, upload_id)["received"] == 3
    with pytest.raises(portal_uploads.UploadError, match="Upload not found"):
        uploads.status(replacement, upload_id)
    assert uploads._uploads[upload_id].recovered is True
    uploads.close()


def test_concurrent_rebind_has_single_winner_and_preserves_upload_access(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    uploads, upload_id, previous = _recovered_queue_upload(tmp_path, monkeypatch=monkeypatch)
    replacement = "n" * 43
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: uploads.rebind_recovered_owner(previous, replacement), range(2)))

    assert sorted(results) == [0, 1]
    assert uploads.status(replacement, upload_id)["received"] == 3
    with pytest.raises(portal_uploads.UploadError, match="Upload not found"):
        uploads.status(previous, upload_id)
    uploads.close()


def test_expired_recovered_upload_is_not_rebound(tmp_path, monkeypatch):
    now = [100.0]
    uploads, upload_id, previous = _recovered_queue_upload(
        tmp_path, clock=lambda: now[0], monkeypatch=monkeypatch)
    now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 1

    assert uploads.rebind_recovered_owner(previous, "n" * 43) == 0
    assert uploads.status(previous, upload_id)["received"] == 3
    with pytest.raises(portal_uploads.UploadError, match="Upload not found"):
        uploads.status("n" * 43, upload_id)
    assert uploads._uploads[upload_id].recovered is True
    uploads.close()


def test_announced_batch_is_visible_then_consumed(tmp_path):
    manager = portal_uploads.UploadManager(tmp_path)
    assert manager.announce("tok", [{"name": "a.mp4", "size": 5}, {"name": "b.mp3", "size": 6},
                                    {"name": "../x", "size": -1}]) == 2
    rows = manager.room_transfers()
    assert [(r["title"], r["stage"], r["intent"]) for r in rows] == [
        ("a.mp4", "waiting", "queue"), ("b.mp3", "waiting", "queue")]
    manager.create("tok", "a.mp4", 5)
    stages = {r["title"]: r["stage"] for r in manager.room_transfers()}
    assert stages == {"a.mp4": "receiving", "b.mp3": "waiting"}
    assert manager.announce("tok", []) == 0
    assert [r["title"] for r in manager.room_transfers()] == ["a.mp4"]
    manager.close()


def test_early_cast_rate_excludes_browser_preparation(tmp_path):
    now = [100.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3))
    total = 256 * 1024**2
    size = portal_uploads.EARLY_CAST_MIN_BYTES
    created = uploads.create("owner", "film.mkv", total)
    now[0] += 120  # browser fingerprinting / setup before transfer

    class TimedSource(BytesIO):
        def read(self, length=-1):
            data = super().read(length)
            now[0] += len(data) / (20 * 1024**2)
            return data

    try:
        # The floor spans several browser-sized chunks (#2303); readiness comes on the last.
        step = portal_uploads.CHUNK_SIZE
        for start in range(0, size, step):
            length = min(step, size - start)
            receipt = uploads.append(
                "owner", created["id"], f"bytes {start}-{start + length - 1}/{total}",
                length, TimedSource(b"x" * length))
            assert receipt["ready_to_cast"] == (start + length == size)
        assert receipt["received"] == size < total
    finally:
        uploads.close()


def test_configured_storage_folder_routes_new_upload_managers(tmp_path, monkeypatch):
    import storage_folder

    chosen = tmp_path / "big"
    chosen.mkdir()
    monkeypatch.setattr(storage_folder, "configured",
                        lambda app_root, config_file=None: chosen)
    first = portal_uploads.UploadManager(
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    assert first.root == chosen / "portal-uploads"

    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(storage_folder, "configured",
                        lambda app_root, config_file=None: other)
    # An already-created manager keeps the root it started with.
    assert first.root == chosen / "portal-uploads"
    second = portal_uploads.UploadManager(
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    assert second.root == other / "portal-uploads"


def test_unset_storage_folder_uses_the_cache_default(tmp_path, monkeypatch):
    import paths
    import storage_folder

    monkeypatch.setattr(storage_folder, "configured",
                        lambda app_root, config_file=None: None)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    uploads = portal_uploads.UploadManager(
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    assert uploads.root == tmp_path / "cache" / paths.APP_DIR / "portal-uploads"


def test_room_transfer_correlation_is_stable_and_never_exposes_upload_handle(tmp_path):
    manager = portal_uploads.UploadManager(tmp_path)
    try:
        first = manager.create("first", "same.mp4", 5)
        second = manager.create("second", "same.mp4", 5)
        public_ids = {row["id"] for row in manager.room_transfers()}
        assert public_ids == {first["room_transfer_id"], second["room_transfer_id"]}
        assert len(public_ids) == 2
        assert first["id"] not in public_ids and second["id"] not in public_ids
        assert manager.status("first", first["id"])["room_transfer_id"] == first["room_transfer_id"]
        with pytest.raises(portal_uploads.UploadError):
            manager.status("second", first["id"])
    finally:
        manager.close()


def test_early_cast_finalizes_without_hard_link_support(tmp_path):
    # exFAT/FAT32/SMB upload roots refuse os.link; finalize must still finish (#2406).
    import errno
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", early_cast_min_bytes=1,
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    uid = uploads.create("owner", "film.mkv", 6)["id"]
    try:
        receipt = uploads.append("owner", uid, "bytes 0-2/6", 3, BytesIO(b"abc"))
        assert receipt["ready_to_cast"]
        uploads.mark_early_cast(uid, accepted=True)
        uploads.append("owner", uid, "bytes 3-5/6", 3, BytesIO(b"def"))
        with patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links")):
            final, _, _ = uploads.finalize("owner", uid)
        assert final == Path(receipt["cast_path"]) and final.read_bytes() == b"abcdef"
    finally:
        uploads.close()


def test_early_cast_stops_retrying_after_bounded_refusals(tmp_path):
    # A lasting Cast Now preflight failure must not replay on every chunk (#2407).
    now = [1000.0]
    size = portal_uploads.EARLY_CAST_MAX_TRANSIENT_RETRIES + 3
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0], early_cast_min_bytes=1,
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    uid = uploads.create("owner", "film.mkv", size)["id"]
    requests = 0
    try:
        for offset in range(size - 1):
            receipt = uploads.append("owner", uid, f"bytes {offset}-{offset}/{size}", 1, BytesIO(b"x"))
            if receipt["ready_to_cast"]:
                requests += 1
                uploads.mark_early_cast(uid, accepted=False, transient=True)
            now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
        assert requests == portal_uploads.EARLY_CAST_MAX_TRANSIENT_RETRIES + 1
        assert uploads.status("owner", uid)["early_cast_state"] == "declined"
    finally:
        uploads.close()


def test_concurrent_recovery_never_drops_a_sidecar_written_after_it_was_read(tmp_path):
    """A recovering manager must not delete a newer sidecar from a live peer (#4118)."""
    import json
    live = manager(tmp_path)
    created = live.create("session-one", "clip.mp4", 6)
    live.append("session-one", created["id"], "bytes 0-2/6", 3, BytesIO(b"abc"))
    sidecar = live.root / f"{created['id']}{portal_uploads._UPLOAD_META_SUFFIX}"
    assert sidecar.is_file()
    stale = json.loads(sidecar.read_text(encoding="utf-8"))
    advanced = dict(stale, committed=6)
    fired = []

    def peer_advances_after_read(text, *args, **kwargs):
        parsed = json.loads(text, *args, **kwargs)
        if not fired and parsed.get("id") == created["id"]:
            fired.append(True)
            # The live peer finishes the upload: new sidecar, partial promoted.
            portal_uploads.store.replace_bytes(
                sidecar, json.dumps(advanced, separators=(",", ":")).encode("ascii"))
            os.replace(live.root / f"{created['id']}.partial",
                       live.root / f"{created['id']}.mp4")
        return parsed

    hooked = SimpleNamespace(loads=peer_advances_after_read, dumps=json.dumps)
    with patch.object(portal_uploads, "json", hooked):
        second = manager(tmp_path)
    assert fired
    assert sidecar.is_file(), "recovery deleted the peer's newer sidecar"
    assert json.loads(sidecar.read_text(encoding="utf-8"))["committed"] == 6
    second.close()
    live.close()


def test_recovery_still_discards_an_unchanged_invalid_sidecar(tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()
    sidecar = root / f"{'a' * 32}{portal_uploads._UPLOAD_META_SUFFIX}"
    sidecar.write_text("{not json", encoding="utf-8")
    uploads = manager(tmp_path)
    assert not sidecar.exists()
    assert not [p for p in root.iterdir() if ".claim-" in p.name]
    uploads.close()


def test_idle_upload_releases_the_play_now_lane_after_two_minutes(tmp_path):
    now = [1_000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3))
    try:
        stale = uploads.create("old", "old.mp4", 12, cast_target="target")
        now[0] += portal_uploads.CAST_LANE_IDLE_SECONDS - 1
        busy = uploads.create("busy", "busy.mp4", 12, cast_target="target")
        assert busy["queue_only"] and busy["queue_reason"] == "cast_lane_busy"
        now[0] += 2
        fresh = uploads.create("new", "new.mp4", 12, cast_target="target")
        assert not fresh["queue_only"]
        # The idle partial keeps its bytes for resume; only the lane is released.
        assert uploads.status("old", stale["id"])["received"] == 0
    finally:
        uploads.close()


@pytest.mark.parametrize("refusal", ["busy", "reader_capacity"])
def test_chunked_front_index_survives_transient_cast_refusal(tmp_path, refusal):
    import growing_http

    now = [1000.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3),
        early_cast_min_bytes=1,
    )
    ftyp = _box(b"ftyp", b"isom")
    moov = _box(b"moov", b"x" * 64)
    data = ftyp + moov + _box(b"mdat", b"y" * 128)
    uid = uploads.create("owner", "film.mp4", len(data))["id"]
    end = len(ftyp + moov)
    first_end = end - 1
    try:
        first = uploads.append("owner", uid, f"bytes 0-{first_end - 1}/{len(data)}",
                               first_end, BytesIO(data[:first_end]))
        assert not first["ready_to_cast"]

        def finish_index():
            return uploads.append("owner", uid, f"bytes {first_end}-{end - 1}/{len(data)}",
                                  1, BytesIO(data[first_end:end]))

        if refusal == "reader_capacity":
            with patch.object(growing_http, "register", return_value=False):
                assert not finish_index()["ready_to_cast"]
        else:
            assert finish_index()["ready_to_cast"]
            uploads.mark_early_cast(uid, accepted=False, transient=True)

        now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
        next_end = end + 16
        retry = uploads.append("owner", uid, f"bytes {end}-{next_end - 1}/{len(data)}",
                               16, BytesIO(data[end:next_end]))
        assert retry["ready_to_cast"]
        uploads.mark_early_cast(uid, accepted=True)
        final = uploads.append("owner", uid, f"bytes {next_end}-{len(data) - 1}/{len(data)}",
                               len(data) - next_end, BytesIO(data[next_end:]))
        assert not final["ready_to_cast"]
    finally:
        uploads.close()
