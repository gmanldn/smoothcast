"""Checkpoint and retry coverage for coalesced browser uploads."""

import hashlib
from io import BytesIO
import os
from pathlib import Path
import stat
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

import portal_uploads
from media_catalogue import MediaCatalogue


@pytest.fixture
def upload(tmp_path):
    now = [1.0]
    manager = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0])
    try:
        yield manager, now
    finally:
        manager.close()


def test_second_chunk_checkpoints_by_bytes(upload, monkeypatch):
    manager, _ = upload
    chunk_size = portal_uploads.CHUNK_SIZE
    total = 2 * chunk_size
    upload_id = manager.create("owner", "film.mkv", total)["id"]
    real_sync = os.fsync
    synced = []

    def sync(fd):
        real_sync(fd)
        size = os.fstat(fd).st_size
        if size >= total:  # sidecar and directory syncs are separate metadata costs
            synced.append(size)

    monkeypatch.setattr(os, "fsync", sync)
    first = manager.append("owner", upload_id, f"bytes 0-{chunk_size - 1}/{total}",
                           chunk_size, BytesIO(b"a" * chunk_size))
    assert (first["received"], first["committed"], synced) == (chunk_size, 0, [])

    second = manager.append("owner", upload_id, f"bytes {chunk_size}-{total - 1}/{total}",
                            chunk_size, BytesIO(b"b" * chunk_size))
    assert (second["received"], second["committed"], synced) == (total, total, [total])


def test_chunk_checkpoints_by_time(upload):
    manager, now = upload
    upload_id = manager.create("owner", "film.mkv", 6)["id"]
    first = manager.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert first["committed"] == 0

    now[0] += portal_uploads.CHECKPOINT_SECONDS
    second = manager.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
    assert second["committed"] == 6


def test_failed_checkpoint_restores_offsets_and_accepts_original_range(upload, monkeypatch):
    manager, _ = upload
    upload_id = manager.create("owner", "film.mkv", 6)["id"]
    first = manager.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
    assert (first["received"], first["committed"]) == (3, 0)

    real_sync = os.fsync
    calls = 0

    def fail_second_sync(fd):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(28, "No space left on device")
        return real_sync(fd)

    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 3)
    monkeypatch.setattr(os, "fsync", fail_second_sync)
    with pytest.raises(OSError, match="No space"):
        manager.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))

    status = manager.status("owner", upload_id)
    assert (status["received"], status["committed"]) == (3, 0)
    assert manager._get("owner", upload_id).partial_path.stat().st_size == 3

    retry = manager.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
    assert (retry["received"], retry["committed"]) == (6, 6)


def test_finalize_syncs_trailing_bytes(upload, monkeypatch):
    manager, _ = upload
    upload_id = manager.create("owner", "film.mkv", 3)["id"]
    receipt = manager.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    assert receipt["committed"] == 0
    real_sync = os.fsync
    synced = []

    def sync(fd):
        real_sync(fd)
        synced.append(os.fstat(fd).st_mode)

    monkeypatch.setattr(os, "fsync", sync)
    final, _, _ = manager.finalize("owner", upload_id)
    assert manager.status("owner", upload_id)["committed"] == 3
    assert stat.S_ISREG(synced[0])
    assert final.read_bytes() == b"abc"


def test_incomplete_finalize_does_not_flush_pending_bytes(upload, monkeypatch):
    manager, _ = upload
    upload_id = manager.create("owner", "film.mkv", 10)["id"]
    receipt = manager.append("owner", upload_id, "bytes 0-3/10", 4, BytesIO(b"abcd"))
    assert (receipt["received"], receipt["committed"]) == (4, 0)

    real_sync = os.fsync
    synced_sizes = []

    def sync(fd):
        synced_sizes.append(os.fstat(fd).st_size)
        return real_sync(fd)

    monkeypatch.setattr(os, "fsync", sync)
    for _ in range(2):
        with pytest.raises(portal_uploads.UploadError) as incomplete:
            manager.finalize("owner", upload_id)
        assert incomplete.value.status == 409
    status = manager.status("owner", upload_id)
    assert (status["received"], status["committed"]) == (4, 0)
    assert synced_sizes == []

    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 100)
    receipt = manager.append("owner", upload_id, "bytes 4-9/10", 6, BytesIO(b"efghij"))
    assert (receipt["received"], receipt["committed"]) == (10, 0)
    final, _, should_dispatch = manager.finalize("owner", upload_id)
    assert should_dispatch is True
    assert synced_sizes[0] == 10  # the complete file is durable before dispatch is accepted
    assert final.read_bytes() == b"abcdefghij"
    manager.finish_dispatch("owner", upload_id, accepted=True)
    assert manager.status("owner", upload_id)["complete"] is True


def test_finalize_publishes_a_verified_private_catalogue_record(upload):
    manager, _ = upload
    upload_id = manager.create("owner", "film.mkv", 3)["id"]
    manager.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))

    final, name, should_dispatch = manager.finalize("owner", upload_id)

    record = MediaCatalogue(manager.root / ".media-catalogue.sqlite3").get(upload_id)
    assert (final.read_bytes(), name, should_dispatch) == (b"abc", "film.mkv", True)
    assert record is not None
    assert record.digest == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert (record.byte_length, record.display_name, record.state, record.location_key) == (
        3, "film.mkv", "published", upload_id)


def test_catalogue_publish_failure_keeps_completed_file_for_retry(upload, monkeypatch):
    manager, _ = upload
    upload_id = manager.create("owner", "film.mkv", 3)["id"]
    manager.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    original_put = MediaCatalogue.put

    def fail_publish(catalogue, record):
        if record.state == "published":
            raise sqlite3.OperationalError("catalogue temporarily unavailable")
        original_put(catalogue, record)

    monkeypatch.setattr(MediaCatalogue, "put", fail_publish)
    with pytest.raises(portal_uploads.UploadError) as failure:
        manager.finalize("owner", upload_id)
    assert failure.value.status == 507
    final = manager.root / f"{upload_id}.mkv"
    assert final.read_bytes() == b"abc"
    assert manager.status("owner", upload_id)["complete"] is False
    assert (manager.root / f"{upload_id}.upload.json").exists()
    assert MediaCatalogue(manager.root / ".media-catalogue.sqlite3").get(upload_id).state == "verified"

    monkeypatch.setattr(MediaCatalogue, "put", original_put)
    retried, _, _ = manager.finalize("owner", upload_id)
    assert retried == final
    assert MediaCatalogue(manager.root / ".media-catalogue.sqlite3").get(upload_id).state == "published"


def test_completed_media_is_enumerable_after_manager_restart(tmp_path):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 1.0)
    upload_id = first.create("owner", "film.mkv", 3)["id"]
    first.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    first.finalize("owner", upload_id)
    first.close()

    recovered = portal_uploads.UploadManager(tmp_path, clock=lambda: 2.0)
    try:
        entries = recovered.completed_media()
        assert entries == [{"id": upload_id, "name": "film.mkv", "size": 3,
                            "path": tmp_path / f"{upload_id}.mkv"}]
        assert recovered.status("owner", upload_id)["dispatch_state"] == "not_submitted"  # No playback replay.
    finally:
        recovered.close()


@pytest.mark.parametrize("replacement", [None, b"bad"])
def test_completed_media_hides_missing_or_changed_bytes(tmp_path, replacement):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 1.0)
    upload_id = first.create("owner", "film.mkv", 3)["id"]
    first.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    first.finalize("owner", upload_id)
    first.close()

    path = tmp_path / f"{upload_id}.mkv"
    if replacement is None:
        path.unlink()
    else:
        path.write_bytes(replacement)
    recovered = portal_uploads.UploadManager(tmp_path, clock=lambda: 2.0)
    try:
        assert recovered.completed_media() == []
        assert MediaCatalogue(tmp_path / ".media-catalogue.sqlite3").get(upload_id).state == "unavailable"
    finally:
        recovered.close()


def test_restart_recovers_queue_upload_only_to_the_durable_offset(tmp_path, monkeypatch):
    now = [1.0]
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0])
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 3)
    created = first.create("owner", "song.mp3", 6, queue_only=True)
    upload_id = created["id"]
    first.append("owner", upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))

    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 100)
    volatile = first.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
    assert (volatile["received"], volatile["committed"]) == (6, 3)
    sidecar = tmp_path / f"{upload_id}.upload.json"
    assert b'"owner":"owner"' not in sidecar.read_bytes()

    recovered = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0])
    status = recovered.status("owner", upload_id)
    assert (status["received"], status["committed"]) == (3, 3)
    assert (tmp_path / f"{upload_id}.partial").read_bytes() == b"abc"
    with pytest.raises(portal_uploads.UploadError):
        recovered.status("another-owner", upload_id)

    retry = recovered.append("owner", upload_id, "bytes 3-5/6", 3, BytesIO(b"def"))
    assert (retry["received"], retry["committed"]) == (6, 3)
    assert (tmp_path / f"{upload_id}.partial").read_bytes() == b"abcdef"
    assert sidecar.exists()
    recovered.close()
    first.close()


def test_torn_checkpoint_metadata_never_recovers_or_authorizes_partial(tmp_path):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 1.0)
    created = first.create("owner", "song.mp3", 3, queue_only=True)
    upload_id = created["id"]
    first.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    (tmp_path / f"{upload_id}.upload.json").write_text("{torn", encoding="utf-8")

    recovered = portal_uploads.UploadManager(tmp_path, clock=lambda: 2.0)
    with pytest.raises(portal_uploads.UploadError):
        recovered.status("owner", upload_id)
    assert (tmp_path / f"{upload_id}.partial").read_bytes() == b"abc"
    assert not (tmp_path / f"{upload_id}.upload.json").exists()
    recovered.close()
    first.close()


def test_restart_preserves_expiry_and_removes_abandoned_metadata_temp(tmp_path):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 1.0)
    upload_id = first.create("owner", "song.mp3", 3, queue_only=True)["id"]
    first.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    temp = tmp_path / f".{upload_id}.upload.tmp"
    temp.write_text("interrupted write", encoding="ascii")

    recovered = portal_uploads.UploadManager(
        tmp_path, clock=lambda: 2 + portal_uploads.PARTIAL_TTL_SECONDS)
    with pytest.raises(portal_uploads.UploadError):
        recovered.status("owner", upload_id)
    assert not temp.exists()
    assert not (tmp_path / f"{upload_id}.upload.json").exists()
    assert (tmp_path / f"{upload_id}.partial").read_bytes() == b"abc"
    recovered.close()
    first.close()


def test_negotiate_chunk_size_bounds():
    import portal_uploads as pu
    assert pu.negotiate_chunk_size() == pu.CHUNK_SIZE
    for bad in (True, "9", -1, 0, float("nan"), float("inf"), 1e15):
        assert pu.negotiate_chunk_size(None, bad) == pu.CHUNK_SIZE
    assert pu.negotiate_chunk_size(20, 1_000_000) == pu.MIN_CHUNK_SIZE
    assert pu.negotiate_chunk_size(20, 1_000_000_000) == pu.CHUNK_SIZE
    mid = pu.negotiate_chunk_size(20, 20_000_000)
    assert pu.MIN_CHUNK_SIZE < mid < pu.CHUNK_SIZE and mid % pu.READ_SIZE == 0
    assert pu.negotiate_chunk_size(500, 20_000_000) > mid


def _transfer_100mib(root, monkeypatch, checkpoint_bytes):
    """Append 100 MiB in CHUNK_SIZE requests; return (digest, data fsyncs, seconds, cpu)."""
    import hashlib
    import time

    chunk = portal_uploads.CHUNK_SIZE
    total = 100 * 1024 * 1024
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", checkpoint_bytes)
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_SECONDS", 1e9)
    manager = portal_uploads.UploadManager(root, clock=lambda: 100.0)
    try:
        upload_id = manager.create("owner", "film.mkv", total)["id"]
        real_sync = os.fsync
        syncs = []

        def sync(fd):
            real_sync(fd)
            if os.fstat(fd).st_size >= chunk:  # data file, not sidecar/dir
                syncs.append(1)

        monkeypatch.setattr(os, "fsync", sync)
        sent = hashlib.sha256()
        wall, cpu = time.perf_counter(), time.process_time()
        start = 0
        while start < total:
            size = min(chunk, total - start)
            data = bytes([(start // chunk) % 251]) * size
            sent.update(data)
            status = manager.append("owner", upload_id,
                                    f"bytes {start}-{start + size - 1}/{total}",
                                    size, BytesIO(data))
            assert status["committed"] <= status["received"]
            start += size
        wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
        monkeypatch.setattr(os, "fsync", real_sync)
        stored = hashlib.sha256((root / f"{upload_id}.partial").read_bytes()).hexdigest()
        assert stored == sent.hexdigest()
        return stored, len(syncs), wall, cpu
    finally:
        manager.close()


def test_coalesced_checkpoint_cuts_fsyncs_with_identical_bytes(tmp_path, monkeypatch, capsys):
    """Measured on the host disk; asserts correctness and fsync count only, never speed."""
    default_bytes = portal_uploads.CHECKPOINT_BYTES
    base_digest, base_syncs, base_wall, base_cpu = _transfer_100mib(
        tmp_path / "base", monkeypatch, 1)
    fast_digest, fast_syncs, fast_wall, fast_cpu = _transfer_100mib(
        tmp_path / "fast", monkeypatch, default_bytes)
    assert base_digest == fast_digest
    chunks = -(-100 * 1024 * 1024 // portal_uploads.CHUNK_SIZE)
    assert base_syncs == chunks
    assert 0 < fast_syncs < base_syncs
    with capsys.disabled():
        print(f"\n[568 bench] per-chunk: {base_syncs} fsyncs {base_wall:.2f}s wall "
              f"{base_cpu:.2f}s cpu; coalesced: {fast_syncs} fsyncs {fast_wall:.2f}s wall "
              f"{fast_cpu:.2f}s cpu")


def test_duplicate_and_overlapping_chunks_are_rejected_without_changing_bytes(upload):
    manager, _ = upload
    upload_id = manager.create("owner", "film.mkv", 8)["id"]
    first = manager.append("owner", upload_id, "bytes 0-3/8", 4, BytesIO(b"abcd"))
    for rng, body in (("bytes 0-3/8", b"WXYZ"),      # duplicate replay
                      ("bytes 2-5/8", b"ZZZZ"),      # overlap
                      ("bytes 6-7/8", b"QQ")):       # gap
        with pytest.raises(portal_uploads.UploadError) as err:
            manager.append("owner", upload_id, rng, len(body), BytesIO(body))
        assert err.value.status == 409
    final = manager.append("owner", upload_id, "bytes 4-7/8", 4, BytesIO(b"efgh"))
    assert (first["received"], final["received"], final["complete"]) == (4, 8, True)
    assert final["committed"] <= final["received"]  # volatile until finalize
    done = manager.finalize("owner", upload_id)
    assert done[0].read_bytes() == b"abcdefgh"


def test_checkpoint_temp_from_shared_writer_is_swept_on_restart(tmp_path):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 1.0)
    upload_id = first.create("owner", "song.mp3", 3, queue_only=True)["id"]
    first.append("owner", upload_id, "bytes 0-2/3", 3, BytesIO(b"abc"))
    assert not list(tmp_path.glob(".*.tmp"))
    temp = tmp_path / f".{upload_id}.upload.json-abc123.tmp"
    temp.write_text("interrupted", encoding="ascii")
    portal_uploads.UploadManager(tmp_path, clock=lambda: 2.0).close()
    assert not temp.exists()
    first.close()


@pytest.mark.parametrize("changed", [False, True])
def test_restart_after_rename_before_catalogue_publish(tmp_path, monkeypatch, changed):
    from types import SimpleNamespace
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0)
    previous, replacement = "p" * 43, "n" * 43
    uid = first.create(previous, "film.mkv", 3)["id"]
    first.append(previous, uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    original_put = MediaCatalogue.put

    def fail_publish(catalogue, record):
        if record.state == "published":
            raise sqlite3.OperationalError("simulated interrupted publish")
        original_put(catalogue, record)

    monkeypatch.setattr(MediaCatalogue, "put", fail_publish)
    with pytest.raises(portal_uploads.UploadError):
        first.finalize(previous, uid)
    final = tmp_path / f"{uid}.mkv"
    assert final.read_bytes() == b"abc"
    assert not (tmp_path / f"{uid}.partial").exists()
    assert (tmp_path / f"{uid}.upload.json").exists()
    first.close()
    if changed:
        final.write_bytes(b"bad")
    monkeypatch.setattr(MediaCatalogue, "put", original_put)
    monkeypatch.setattr("streamer.ffprobe", lambda _: SimpleNamespace(
        duration=10.0, audio_streams=[], has_video=True))
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0)
    try:
        assert second.rebind_recovered_owner(previous, replacement) == 1
        with pytest.raises(portal_uploads.UploadError):
            second.status(previous, uid)
        status = second.status(replacement, uid)
        assert status["received"] == status["committed"] == 3
        assert not status["complete"] and status["queue_only"]
        assert second.room_transfers()[0]["committed"] == 3
        if changed:
            with pytest.raises(portal_uploads.UploadError, match="checksum"):
                second.finalize(replacement, uid)
            assert not second.status(replacement, uid)["complete"]
            assert MediaCatalogue(tmp_path / ".media-catalogue.sqlite3").get(uid).state == "verified"
        else:
            path, name, dispatch = second.finalize(replacement, uid)
            assert path == final and name == "film.mkv" and dispatch
            assert second.status(replacement, uid)["complete"]
            assert MediaCatalogue(tmp_path / ".media-catalogue.sqlite3").get(uid).state == "published"
    finally:
        second.close()


_FILM = b"one short film, whole"
_KILLED_UPLOAD = """
import os, sys
from io import BytesIO
from pathlib import Path
sys.path[:0] = [sys.argv[1]]
import portal_uploads, store
root, point, film = Path(sys.argv[2]), sys.argv[3], bytes.fromhex(sys.argv[4])
die = lambda *_a, **_k: os._exit(9)          # as abrupt as a kill, on every platform
manager = portal_uploads.UploadManager(root, clock=lambda: 100.0)
uid = manager.create("p" * 43, "film.mkv", len(film))["id"]
half = len(film) // 2
manager.append("p" * 43, uid, f"bytes 0-{half - 1}/{len(film)}", half, BytesIO(film[:half]))
print(uid, flush=True)
if point == "writing":
    os.fsync = die                           # bytes handed to the system, never synced
manager.append("p" * 43, uid, f"bytes {half}-{len(film) - 1}/{len(film)}", len(film) - half, BytesIO(film[half:]))
persist, promote, save = manager._persist_media_record, store.promote_file, manager._save_receipt
if point == "syncing":
    os.fsync = die                           # the last bytes are only known to this process
elif point == "before_rename":
    store.promote_file = die
elif point == "after_rename":
    store.promote_file = lambda *a, **k: (promote(*a, **k), die())
elif point == "before_publish":
    manager._persist_media_record = lambda upload, state: die() if state == "published" else persist(upload, state)
elif point == "after_publish":
    manager._persist_media_record = lambda upload, state: (persist(upload, state), state == "published" and die())
manager.finalize("p" * 43, uid)
if point == "before_queue":
    die()
if point == "queued_unreceipted":            # the room took it; the receipt is not on disk
    manager._save_receipt = die
elif point == "before_reply":
    manager._save_receipt = lambda upload: (save(upload), die())
manager.finish_dispatch("p" * 43, uid, accepted=True)
raise SystemExit("never killed")
"""


@pytest.mark.parametrize("point", ["writing", "syncing", "before_rename", "after_rename", "before_publish",
                                   "after_publish", "before_queue", "queued_unreceipted", "before_reply"])
def test_a_host_killed_at_any_step_never_loses_or_invents_a_finished_upload(tmp_path, monkeypatch, point):
    """#1244: after a kill the guest's film is whole under its own name, or still resumable."""
    child = subprocess.run([sys.executable, "-c", _KILLED_UPLOAD, str(Path(portal_uploads.__file__).parent),
                            str(tmp_path), point, _FILM.hex()], capture_output=True, text=True, timeout=60)
    assert child.returncode == 9, child.stderr
    uid = child.stdout.strip()
    monkeypatch.setattr("streamer.ffprobe", lambda _: SimpleNamespace(
        duration=10.0, audio_streams=[], has_video=True))
    manager, owner = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0), "n" * 43
    try:
        assert manager.rebind_recovered_owner("p" * 43, owner) == 1
        status = manager.status(owner, uid)
        done = point == "before_reply"
        assert status["complete"] is done, "only an acknowledged upload comes back finished"
        assert status["received"] == status["committed"]
        if status["committed"] < len(_FILM):
            assert point in ("writing", "syncing")
            start = status["committed"]
            with pytest.raises(portal_uploads.UploadError, match="incomplete"):
                manager.finalize(owner, uid)
            manager.append(owner, uid, f"bytes {start}-{len(_FILM) - 1}/{len(_FILM)}",
                           len(_FILM) - start, BytesIO(_FILM[start:]))
        else:
            assert point not in ("writing", "syncing"), "bytes that were never synced are not claimed"
        path, name, dispatch = manager.finalize(owner, uid)
        assert path.read_bytes() == _FILM and name == "film.mkv"
        assert dispatch is not done, "an acknowledged queue action is never repeated"
        record = MediaCatalogue(tmp_path / ".media-catalogue.sqlite3").get(uid)
        assert record.state == "published" and hashlib.sha256(_FILM).hexdigest() in repr(record)
        assert [p for p in tmp_path.iterdir() if p.suffix in (".mkv", ".partial")] == [path]
    finally:
        manager.close()


def test_orderly_bounce_preserves_identity_and_committed_bytes(tmp_path, monkeypatch):
    now = [100.0]
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0])
    previous, replacement = "p" * 43, "n" * 43
    uid = first.create(previous, "film.mkv", 9)["id"]
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 3)
    first.append(previous, uid, "bytes 0-2/9", 3, BytesIO(b"abc"))
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 100)
    first.append(previous, uid, "bytes 3-5/9", 3, BytesIO(b"def"))
    first.close()
    now[0] += 6 * 24 * 60 * 60
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0])
    assert second.rebind_recovered_owner(previous, replacement) == 1
    status = second.status(replacement, uid)
    assert status["id"] == uid
    assert (status["received"], status["committed"]) == (3, 3)
    assert status["queue_only"] and not status["complete"]
    assert (tmp_path / f"{uid}.partial").read_bytes() == b"abc"
    with pytest.raises(portal_uploads.UploadError):
        second.status(previous, uid)
    second.append(replacement, uid, "bytes 3-8/9", 6, BytesIO(b"defghi"))
    assert (tmp_path / f"{uid}.partial").read_bytes() == b"abcdefghi"
    second.close()


def test_published_catalogue_media_is_reclaimed_after_the_completed_ttl(tmp_path):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0)
    uid = first.create("owner", "film.mkv", 3)["id"]
    first.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    final, _, _ = first.finalize("owner", uid)
    first.finish_dispatch("owner", uid, accepted=True)
    first.close()
    os.utime(final, (100, 100))
    second = portal_uploads.UploadManager(
        tmp_path, clock=lambda: 101 + portal_uploads.COMPLETED_TTL_SECONDS)
    try:
        assert not final.exists()  # #5942: published media ages out like any finished upload
        assert second.completed_media() == []
    finally:
        second.close()


def test_cancel_is_not_undone_by_graceful_bounce(tmp_path):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0)
    uid = first.create("owner", "film.mkv", 6, queue_only=True)["id"]
    first.append("owner", uid, "bytes 0-2/6", 3, BytesIO(b"abc"))
    first.cancel("owner", uid)
    first.close()
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0)
    try:
        with pytest.raises(portal_uploads.UploadError):
            second.status("owner", uid)
        assert not (tmp_path / f"{uid}.partial").exists()
    finally:
        second.close()


def test_accepted_receipt_survives_restart_and_does_not_redispatch(tmp_path, monkeypatch):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0)
    old, new = "p" * 43, "n" * 43
    uid = first.create(old, "film.mkv", 3)["id"]
    first.append(old, uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    path, _, dispatch = first.finalize(old, uid)
    assert dispatch
    first.finish_dispatch(old, uid, accepted=True)
    assert first.status(old, uid)["receipt_saved"]
    first.close()
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0)
    try:
        assert second.rebind_recovered_owner(old, new) == 1
        with pytest.raises(portal_uploads.UploadError):
            second.status(old, uid)
        status = second.status(new, uid)
        assert status["complete"] and status["receipt_saved"]
        assert status["dispatch_state"] == "accepted"
        assert second.finalize(new, uid) == (path, "film.mkv", False)
        assert path.read_bytes() == b"abc"
    finally:
        second.close()


def test_receipt_write_failure_retries_storage_not_room_action(tmp_path, monkeypatch):
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0)
    uid = first.create("owner", "film.mkv", 3)["id"]
    first.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    assert first.finalize("owner", uid)[2]
    write = first._write_metadata

    def fail(_upload):
        raise OSError("simulated disk full")

    monkeypatch.setattr(first, "_write_metadata", fail)
    with pytest.raises(portal_uploads.UploadError, match="receipt"):
        first.finish_dispatch("owner", uid, accepted=True)
    assert not first.status("owner", uid)["receipt_saved"]
    monkeypatch.setattr(first, "_write_metadata", write)
    assert first.finalize("owner", uid)[2] is False
    assert first.status("owner", uid)["receipt_saved"]
    first.close()


def test_queue_receipt_revocation_preserves_media_but_not_access(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import hashlib

    monkeypatch.setattr("streamer.ffprobe", lambda _: SimpleNamespace(
        duration=10.0, audio_streams=[], has_video=True))
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0)
    old, new = "p" * 43, "n" * 43
    uid = first.create(old, "film.mkv", 3)["id"]
    first.append(old, uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    path, _, _ = first.finalize(old, uid, queue_only=True)
    first.finish_dispatch(old, uid, accepted=True)
    assert first.status(old, uid)["queue_only"]
    first.revoke_owner_keys({hashlib.sha256(old.encode()).hexdigest()})
    first.close()
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0)
    try:
        assert second.rebind_recovered_owner(old, new) == 0
        with pytest.raises(portal_uploads.UploadError):
            second.status(new, uid)
        assert path.read_bytes() == b"abc"
        assert second.completed_media()[0]["id"] == uid
    finally:
        second.close()


def test_unsaved_receipt_remains_visible_and_fences_update(upload, monkeypatch):
    manager, now = upload
    uid = manager.create("owner", "film.mkv", 3)["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    assert manager.finalize("owner", uid)[2]
    assert manager.transfers_active()
    original = manager._write_metadata
    def full_disk(_upload):
        raise OSError("disk full")
    monkeypatch.setattr(manager, "_write_metadata", full_disk)
    with pytest.raises(portal_uploads.UploadError, match="receipt"):
        manager.finish_dispatch("owner", uid, accepted=True)
    assert manager.transfers_active()
    row, = manager.room_transfers()
    assert row["stage"] == "receipt_pending"
    assert row["received"] == row["committed"] == 3
    monkeypatch.setattr(manager, "_write_metadata", original)
    assert manager.finalize("owner", uid)[2] is False
    assert not manager.transfers_active()
    assert manager.room_transfers() == []


def test_receipt_expiry_in_live_daemon_does_not_evict_media(upload):
    manager, now = upload
    uid = manager.create("owner", "film.mkv", 3)["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    final, _, _ = manager.finalize("owner", uid)
    manager.finish_dispatch("owner", uid, accepted=True)
    now[0] += portal_uploads.PARTIAL_TTL_SECONDS - 1
    assert manager.status("owner", uid)["receipt_saved"]
    now[0] += 1
    with pytest.raises(portal_uploads.UploadError):
        manager.status("owner", uid)
    manager.sweep_stale(force=True)
    assert uid not in manager._uploads
    assert not (manager.root / f"{uid}.upload.json").exists()
    assert final.read_bytes() == b"abc"
    assert manager.completed_media()[0]["id"] == uid


def test_revoking_unaccepted_published_upload_preserves_catalogue_media(upload):
    import hashlib
    manager, _ = upload
    uid = manager.create("owner", "film.mkv", 3)["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    final, _, _ = manager.finalize("owner", uid)
    manager.finish_dispatch("owner", uid, accepted=False)
    manager.revoke_owner_keys({hashlib.sha256(b"owner").hexdigest()})
    assert final.read_bytes() == b"abc"
    assert manager.completed_media()[0]["id"] == uid
    with pytest.raises(portal_uploads.UploadError):
        manager.status("owner", uid)


DAY = 24 * 60 * 60


def _catalogue(root):
    manager = portal_uploads.UploadManager(root, clock=lambda: 100.0)
    try:
        return manager._media_catalogue()
    finally:
        manager.close()


def _checkpointed(tmp_path, clock, name="song.mp3", data=b"abc"):
    manager = portal_uploads.UploadManager(tmp_path, clock=clock)
    uid = manager.create("owner", name, len(data), queue_only=True)["id"]
    manager.append("owner", uid, f"bytes 0-{len(data) - 1}/{len(data)}", len(data), BytesIO(data))
    manager._uploads[uid].committed = len(data)
    manager._write_metadata(manager._uploads[uid])
    manager.close()
    return uid


def test_restart_recovers_checkpoint_when_clock_stepped_backwards(tmp_path):
    uid = _checkpointed(tmp_path, lambda: 10_000.0)
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 4_000.0)
    try:
        assert second.status("owner", uid)["committed"] == 3
        assert (tmp_path / f"{uid}.upload.json").exists()
        # Retention restarts from the (earlier) recovery clock, not the future stamp.
        second._clock = lambda: 4_000.0 + portal_uploads.PARTIAL_TTL_SECONDS - 1
        second.sweep_stale(force=True)
        assert (tmp_path / f"{uid}.partial").read_bytes() == b"abc"
    finally:
        second.close()


@pytest.mark.parametrize("created,last", [(5.0, 2.0), (1.0, float("inf")), (1.0, float("nan"))])
def test_malformed_checkpoint_timestamps_are_still_rejected(tmp_path, created, last):
    uid = _checkpointed(tmp_path, lambda: 10.0)
    meta = tmp_path / f"{uid}.upload.json"
    text = meta.read_text(encoding="ascii")
    import json
    data = json.loads(text)
    data["created_at"], data["last_at"] = created, last
    meta.write_text(json.dumps(data), encoding="ascii")
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 20.0)
    try:
        with pytest.raises(portal_uploads.UploadError):
            second.status("owner", uid)
        assert not meta.exists()
    finally:
        second.close()


def test_recovery_retention_boundary_is_exactly_seven_days(tmp_path):
    uid = _checkpointed(tmp_path, lambda: 100.0)
    ttl = portal_uploads.PARTIAL_TTL_SECONDS
    assert ttl == 7 * DAY
    inside = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0 + ttl)
    try:
        assert inside.status("owner", uid)["committed"] == 3
    finally:
        inside.close()
    outside = portal_uploads.UploadManager(tmp_path, clock=lambda: 100.0 + ttl + 1)
    try:
        with pytest.raises(portal_uploads.UploadError):
            outside.status("owner", uid)
    finally:
        outside.close()


def _promoted_by_hand(tmp_path, state="verified", size_on_disk=3, display="film.mkv"):
    import hashlib
    from media_catalogue import MediaRecord
    uid = _checkpointed(tmp_path, lambda: 100.0, name="film.mkv")
    (tmp_path / f"{uid}.partial").rename(tmp_path / f"{uid}.mkv")
    (tmp_path / f"{uid}.mkv").write_bytes(b"abc"[:size_on_disk] + b"x" * (size_on_disk - 3))
    _catalogue(tmp_path).put(MediaRecord(
        uid, hashlib.sha256(b"abc").hexdigest(), 3, display, state, uid))
    return uid


def test_promoted_recovery_accepts_verified_matching_record(tmp_path):
    uid = _promoted_by_hand(tmp_path)
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0)
    try:
        assert second.status("owner", uid)["committed"] == 3
    finally:
        second.close()


@pytest.mark.parametrize("kwargs", [
    {"size_on_disk": 2}, {"size_on_disk": 4}, {"state": "receiving"},
    {"state": "unavailable"}, {"display": "other.mkv"}])
def test_promoted_recovery_rejects_wrong_size_or_catalogue_identity(tmp_path, kwargs):
    uid = _promoted_by_hand(tmp_path, **kwargs)
    second = portal_uploads.UploadManager(tmp_path, clock=lambda: 101.0)
    try:
        with pytest.raises(portal_uploads.UploadError):
            second.status("owner", uid)
        assert (tmp_path / f"{uid}.mkv").exists()  # ambiguous bytes are preserved
    finally:
        second.close()


def test_sweep_protects_verified_untracked_partial_and_expires_unprotected(tmp_path):
    import hashlib
    from media_catalogue import MediaRecord
    protected, orphan, recent = "a" * 32, "b" * 32, "c" * 32
    for name in (protected, orphan, recent):
        (tmp_path / f"{name}.partial").write_bytes(b"abc")
    _catalogue(tmp_path).put(MediaRecord(
        protected, hashlib.sha256(b"abc").hexdigest(), 3, "film.mkv", "verified", protected))
    now = 10_000_000.0
    old = now - portal_uploads.PARTIAL_TTL_SECONDS - 10
    for name in (protected, orphan):
        os.utime(tmp_path / f"{name}.partial", (old, old))
    os.utime(tmp_path / f"{recent}.partial", (now - 10, now - 10))
    manager = portal_uploads.UploadManager(tmp_path, clock=lambda: now, disk_usage=lambda p: None)
    try:
        manager.sweep_stale(force=True)
        assert (tmp_path / f"{protected}.partial").exists()
        assert not (tmp_path / f"{orphan}.partial").exists()
        assert (tmp_path / f"{recent}.partial").exists()
    finally:
        manager.close()


def test_verified_tracked_upload_is_not_expired_by_age(tmp_path):
    now = [100.0]
    manager = portal_uploads.UploadManager(tmp_path, clock=lambda: now[0])
    uid = manager.create("owner", "song.mp3", 3, queue_only=True)["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    upload = manager._uploads[uid]
    upload.media_digest = "0" * 64  # verified, promotion still pending
    now[0] += portal_uploads.PARTIAL_TTL_SECONDS + 10
    try:
        with manager._lock:
            manager._expire_uploads()
        assert uid in manager._uploads and upload.partial_path.exists()
    finally:
        manager.close()


def test_queue_upload_receipts_follow_exact_identity_across_restart(tmp_path, monkeypatch):
    from cast_portal_queue import portal_queue_id

    owner = "p" * 43
    first = portal_uploads.UploadManager(tmp_path)
    try:
        uid = first.create(owner, "same.mkv", 3)["id"]
        first.append(owner, uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
        # The fixture is intentionally not a video. Stub only the codec probe,
        # as in test_portal_uploads; storage, catalogue and receipts stay real.
        probes = []

        def probe(path):
            assert path.read_bytes() == b"abc"
            probes.append(path)
            return SimpleNamespace(has_video=True, audio_streams=[],
                                   is_audio_only=False, duration=2.0)

        with monkeypatch.context() as patch:
            patch.setattr("streamer.ffprobe", probe)
            path, _, dispatch = first.finalize(owner, uid, queue_only=True)
        assert probes == [path]
        assert dispatch
        record = MediaCatalogue(tmp_path / ".media-catalogue.sqlite3").get(uid)
        assert record.state == "published"
        assert record.digest == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        ident = portal_queue_id(str(path))
        other = portal_queue_id(str(tmp_path / "same.mkv"))
        assert first.room_queue_receipts({ident, other}) == {}
        first.finish_dispatch(owner, uid, accepted=True)
        expected = {"stage": "ready", "size": 3, "received": 3, "committed": 3,
                    "kind": "video", "source": "Upload → room"}
        assert first.room_queue_receipts({ident, other}) == {ident: expected}
        assert first.room_queue_receipts({other}) == {}
        assert first.room_transfers() == []
    finally:
        first.close()
    second = portal_uploads.UploadManager(tmp_path)
    try:
        assert second.room_queue_receipts({ident, other}) == {ident: expected}
    finally:
        second.close()


def test_storage_only_intent_survives_restart_and_never_dispatches(tmp_path, monkeypatch):
    import streamer

    monkeypatch.setattr(streamer, "ffprobe", lambda path: SimpleNamespace(
        duration=20.0, audio_streams=[], has_video=True, is_audio_only=False))
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 1)
    first = portal_uploads.UploadManager(tmp_path, clock=lambda: 1.0)
    try:
        reservation = first.create("owner", "film.mkv", 6, storage_only=True,
                                   expected_sha256=hashlib.sha256(b"abcdef").hexdigest())
        uid = reservation["id"]
        assert reservation["storage_only"] is True
        first.append("owner", uid, "bytes 0-2/6", 3, BytesIO(b"abc"))
        assert first.transfers_active()
        partial = tmp_path / f"{uid}.storage-partial"
        sidecar = tmp_path / f"{uid}.storage.json"
        assert partial.read_bytes() == b"abc"
        assert sidecar.is_file()
        assert not (tmp_path / f"{uid}.partial").exists()
        assert not (tmp_path / f"{uid}.upload.json").exists()
        # These are the discovery globs used by the deployed legacy reader
        # and expiry sweep. Neither may mistake storage-only data for a
        # queue upload or remove its checkpoint as an unknown version.
        assert not list(tmp_path.glob("*.upload.json"))
        assert not list(tmp_path.glob("*.partial"))
        assert not list(tmp_path.glob(".*.upload.json-*.tmp"))
    finally:
        first.close()
    recovered = portal_uploads.UploadManager(tmp_path, clock=lambda: 2.0)
    try:
        resumed = recovered.create("owner", "film.mkv", 6, storage_only=True,
                                   expected_sha256=hashlib.sha256(b"abcdef").hexdigest())
        assert resumed["resumed"] is True and resumed["id"] == uid and resumed["received"] == 3
        status = recovered.status("owner", uid)
        assert status["storage_only"] and status["committed"] == 3
        assert not status["ready_to_cast"]
        with pytest.raises(portal_uploads.UploadError):
            recovered.status("other-owner", uid)
        recovered.append("owner", uid, "bytes 3-5/6", 3, BytesIO(b"def"))
        with pytest.raises(portal_uploads.UploadError, match="intent"):
            recovered.finalize("owner", uid, queue_only=True)
        final, _, dispatch = recovered.finalize("owner", uid, storage_only=True)
        assert final.read_bytes() == b"abcdef" and not dispatch
        assert recovered.status("owner", uid)["dispatch_state"] == "stored"
        assert recovered.status("owner", uid)["receipt_saved"]
        assert not recovered.transfers_active()
        assert (tmp_path / f"{uid}.storage.json").is_file()
        assert not list(tmp_path.glob("*.upload.json"))
        # The older completed-file sweep pins verified/published catalogue
        # entries by their unchanged opaque location key.
        assert uid in recovered._catalogue_pins()
        with pytest.raises(portal_uploads.UploadError, match="cannot dispatch"):
            recovered.finish_dispatch("owner", uid, accepted=True)
        with pytest.raises(portal_uploads.UploadError, match="committed"):
            recovered.cancel("owner", uid)
    finally:
        recovered.close()
    restarted = portal_uploads.UploadManager(tmp_path, clock=lambda: 3.0)
    try:
        assert restarted.status("owner", uid)["dispatch_state"] == "stored"
        assert restarted.finalize("owner", uid, storage_only=True) == (final, "film.mkv", False)
        assert not restarted.transfers_active()
        with pytest.raises(portal_uploads.UploadError, match="intent"):
            restarted.finalize("owner", uid)
    finally:
        restarted.close()


@pytest.mark.parametrize("name,stored_suffix", [("archive.tar.gz", ".gz"), ("README", ".bin")])
def test_storage_only_arbitrary_files_are_verified_isolated_and_recoverable(tmp_path, name, stored_suffix):
    data = b"arbitrary non-media payload"
    digest = hashlib.sha256(data).hexdigest()
    manager = portal_uploads.UploadManager(tmp_path)
    try:
        reservation = manager.create("owner", name, len(data), storage_only=True,
                                     expected_sha256=digest)
        upload_id = reservation["id"]
        manager.append("owner", upload_id, f"bytes 0-{len(data)-1}/{len(data)}",
                       len(data), BytesIO(data))
        path, returned_name, dispatch = manager.finalize("owner", upload_id, storage_only=True)
        assert path.name == upload_id + stored_suffix
        assert returned_name == name and dispatch is False
        shared_path, shared_name, size = manager.verified_storage_file(upload_id)
        assert (shared_path, shared_name, size) == (path, name, len(data))
        assert not manager.completed_media()  # non-media bytes never enter queue candidates
        path.write_bytes(b"changed payload with same rough size")
        with pytest.raises(portal_uploads.UploadError, match="source changed"):
            manager.verified_storage_file(upload_id)
    finally:
        manager.close()


def test_storage_only_audio_exceeds_playback_cap_but_regular_upload_does_not(tmp_path):
    size = portal_uploads.MAX_AUDIO_UPLOAD_BYTES + 1
    manager = portal_uploads.UploadManager(
        tmp_path, disk_usage=lambda _root: SimpleNamespace(
            free=size + portal_uploads.MIN_FREE_BYTES + 1))
    try:
        stored = manager.create("owner", "archive.mp3", size, storage_only=True,
                                expected_sha256="a" * 64)
        assert stored["storage_only"] is True and stored["size"] == size
        with pytest.raises(portal_uploads.UploadError) as too_large:
            manager.create("owner", "archive.mp3", size)
        assert too_large.value.status == 413
    finally:
        manager.close()


def test_storage_only_reservation_accepts_file_above_one_tibibyte(tmp_path):
    size = (1 << 40) + 1
    manager = portal_uploads.UploadManager(
        tmp_path, disk_usage=lambda _root: SimpleNamespace(
            free=size + portal_uploads.MIN_FREE_BYTES + 1))
    try:
        stored = manager.create("owner", "archive.tar", size, storage_only=True,
                                expected_sha256="b" * 64)
        assert stored["storage_only"] is True and stored["size"] == size
    finally:
        manager.close()


def test_storage_only_receipt_failure_remains_retryable(upload, monkeypatch):
    import streamer

    manager, _ = upload
    monkeypatch.setattr(streamer, "ffprobe", lambda path: SimpleNamespace(
        duration=20.0, audio_streams=[], has_video=True, is_audio_only=False))
    uid = manager.create("owner", "film.mkv", 3, storage_only=True,
                         expected_sha256=hashlib.sha256(b"abc").hexdigest())["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    write = manager._write_metadata

    def fail_receipt(item):
        if item.media_catalogued:
            raise OSError("receipt unavailable")
        write(item)

    monkeypatch.setattr(manager, "_write_metadata", fail_receipt)
    with pytest.raises(portal_uploads.UploadError, match="receipt"):
        manager.finalize("owner", uid, storage_only=True)
    status = manager.status("owner", uid)
    assert not status["complete"] and not status["receipt_saved"]
    assert manager.by_id(uid)["complete"] is False
    assert manager.by_id(uid)["phase"] == "finalizing"
    assert manager.transfers_active()
    monkeypatch.setattr(manager, "_write_metadata", write)
    final, _, dispatch = manager.finalize("owner", uid, storage_only=True)
    assert final.read_bytes() == b"abc" and not dispatch
    assert manager.status("owner", uid)["complete"]
    assert manager.by_id(uid)["complete"] is True
    assert not manager.transfers_active()


def test_storage_only_rejects_wrong_digest_before_catalogue_publication(upload):
    manager, _ = upload
    for invalid in (None, "bad", "A" * 64):
        with pytest.raises(portal_uploads.UploadError, match="SHA-256"):
            manager.create("owner", "film.mkv", 3, storage_only=True, expected_sha256=invalid)
    uid = manager.create("owner", "film.mkv", 3, storage_only=True,
                         expected_sha256=hashlib.sha256(b"xyz").hexdigest())["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    with pytest.raises(portal_uploads.UploadError, match="SHA-256"):
        manager.finalize("owner", uid, storage_only=True)
    assert not manager.status("owner", uid)["complete"]
    assert not (manager.root / f"{uid}.mkv").exists()
    assert MediaCatalogue(manager.root / ".media-catalogue.sqlite3").get(uid) is None
    assert manager.transfers_active()
    manager.cancel("owner", uid)


def test_storage_only_replay_refuses_changed_stored_bytes(upload, monkeypatch):
    import streamer

    manager, _ = upload
    monkeypatch.setattr(streamer, "ffprobe", lambda path: SimpleNamespace(
        duration=20.0, audio_streams=[], has_video=True, is_audio_only=False))
    uid = manager.create("owner", "film.mkv", 3, storage_only=True,
                         expected_sha256=hashlib.sha256(b"abc").hexdigest())["id"]
    manager.append("owner", uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
    final, _, _ = manager.finalize("owner", uid, storage_only=True)
    final.write_bytes(b"xyz")
    os.utime(final, ns=(1, 1))
    with pytest.raises(portal_uploads.UploadError, match="SHA-256"):
        manager.finalize("owner", uid, storage_only=True)


def test_storage_only_cancel_removes_isolated_checkpoint_and_partial(tmp_path):
    manager = portal_uploads.UploadManager(tmp_path)
    try:
        uid = manager.create("owner", "film.mkv", 3, storage_only=True,
                             expected_sha256=hashlib.sha256(b"abc").hexdigest())["id"]
        assert (tmp_path / f"{uid}.storage.json").is_file()
        assert (tmp_path / f"{uid}.storage-partial").is_file()
        manager.cancel("owner", uid)
        assert not (tmp_path / f"{uid}.storage.json").exists()
        assert not (tmp_path / f"{uid}.storage-partial").exists()
        assert not manager.transfers_active()
    finally:
        manager.close()


def test_storage_sidecar_version_cannot_be_recovered_as_queue(tmp_path):
    import json

    manager = portal_uploads.UploadManager(tmp_path)
    try:
        uid = manager.create("owner", "film.mkv", 3, storage_only=True,
                             expected_sha256=hashlib.sha256(b"abc").hexdigest())["id"]
        sidecar = tmp_path / f"{uid}.storage.json"
        data = json.loads(sidecar.read_text())
        # A cross-namespace version mismatch must never recover a room action.
        data["version"] = 1
        sidecar.write_text(json.dumps(data))
    finally:
        manager.close()
    recovered = portal_uploads.UploadManager(tmp_path)
    try:
        with pytest.raises(portal_uploads.UploadError, match="not found"):
            recovered.status("owner", uid)
        assert not recovered.transfers_active()
        assert not (tmp_path / f"{uid}.upload.json").exists()
        assert (tmp_path / f"{uid}.storage-partial").exists()
    finally:
        recovered.close()


@pytest.mark.parametrize("error_name,after_write", [
    ("ENOSPC", False), ("EROFS", False), ("EIO", True),
])
def test_finalize_checkpoint_failure_keeps_bytes_and_retries_before_dispatch(
        upload, monkeypatch, error_name, after_write):
    import errno

    manager, now = upload
    uid = manager.create("owner", "film.mkv", 6)["id"]
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 3)
    manager.append("owner", uid, "bytes 0-2/6", 3, BytesIO(b"abc"))
    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 100)
    manager.append("owner", uid, "bytes 3-5/6", 3, BytesIO(b"def"))
    row = manager._get("owner", uid)
    previous_checkpoint = row.last_checkpoint
    now[0] += 1
    write = manager._write_metadata
    calls = []
    failed = True

    def checkpoint(item):
        calls.append(item.committed)
        if failed:
            if after_write:
                write(item)
            raise OSError(getattr(errno, error_name), "injected checkpoint failure")
        write(item)

    monkeypatch.setattr(manager, "_write_metadata", checkpoint)
    with pytest.raises(OSError, match="injected checkpoint failure"):
        manager.finalize("owner", uid)
    status = manager.status("owner", uid)
    assert (status["received"], status["committed"]) == (6, 3)
    assert row.last_checkpoint == previous_checkpoint
    assert not status["complete"] and status["dispatch_state"] == "not_submitted"
    assert row.partial_path.read_bytes() == b"abcdef"
    assert row.complete_path is None and calls == [6]

    failed = False
    path, _, dispatch = manager.finalize("owner", uid)
    assert calls == [6, 6]
    assert dispatch and path.read_bytes() == b"abcdef"
    manager.finish_dispatch("owner", uid, accepted=True)
    assert manager.finalize("owner", uid) == (path, "film.mkv", False)
    status = manager.status("owner", uid)
    assert status["complete"] and status["receipt_saved"]
    assert status["committed"] == 6


def test_two_films_with_the_same_name_stay_two_films_across_a_restart(tmp_path, monkeypatch):
    """#1244: a name is only a label; neither film replaces, hides or renames the other."""
    monkeypatch.setattr("streamer.ffprobe", lambda _: SimpleNamespace(
        duration=10.0, audio_streams=[], has_video=True))
    films = {"a" * 43: b"the first film", "b" * 43: b"another film, same name"}
    manager, ids = portal_uploads.UploadManager(tmp_path), {}
    try:
        for owner, data in films.items():
            ids[owner] = manager.create(owner, "holiday.mkv", len(data))["id"]
            manager.append(owner, ids[owner], f"bytes 0-{len(data) - 1}/{len(data)}", len(data), BytesIO(data))
        for owner, data in films.items():
            path, name, _dispatch = manager.finalize(owner, ids[owner])
            assert name == "holiday.mkv" and path.read_bytes() == data
            manager.finish_dispatch(owner, ids[owner], accepted=True)
    finally:
        manager.close()
    again = portal_uploads.UploadManager(tmp_path)
    try:
        kept = [path for path in tmp_path.iterdir() if path.suffix == ".mkv"]
        assert sorted(path.read_bytes() for path in kept) == sorted(films.values())
        catalogue = MediaCatalogue(tmp_path / ".media-catalogue.sqlite3")
        for owner, data in films.items():
            record = catalogue.get(ids[owner])
            assert record.state == "published" and hashlib.sha256(data).hexdigest() in repr(record)
    finally:
        again.close()


def test_two_guests_uploading_concurrently_keep_exact_isolated_bytes(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    manager = portal_uploads.UploadManager(tmp_path)
    parts = 8
    step = 4096
    payloads = {"guest-a": os.urandom(parts * step), "guest-b": os.urandom(parts * step)}
    ids = {owner: manager.create(owner, f"{owner}.mkv", len(data))["id"]
           for owner, data in payloads.items()}
    gate = Barrier(2)

    def send(owner):
        data = payloads[owner]
        gate.wait(timeout=3)
        for start in range(0, len(data), step):
            end = start + step
            manager.append(owner, ids[owner], f"bytes {start}-{end - 1}/{len(data)}",
                           step, BytesIO(data[start:end]))

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(send, payloads))
        for owner, data in payloads.items():
            status = manager.status(owner, ids[owner])
            assert status["received"] == len(data)
            stored = (tmp_path / f"{ids[owner]}.partial").read_bytes()
            assert hashlib.sha256(stored).digest() == hashlib.sha256(data).digest()
        with pytest.raises(portal_uploads.UploadError):
            manager.status("guest-b", ids["guest-a"])
    finally:
        manager.close()
