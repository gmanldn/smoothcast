"""Upload-and-cast media is cached for the mesh only while it fits (#5547)."""
from pathlib import Path
from types import SimpleNamespace

import cache_policy
import config_control
import fingerprint
import house_fetch
import mesh_cache_forget as mcf
import mesh_upload_cache as muc
import room_checkpoint
import room_journal
import room_store
import settings_catalog

GB = 1024 ** 3


def _upload(tmp_path: Path, data: bytes = b"film" * 1000, name: str = "a" * 32 + ".mkv") -> Path:
    root = tmp_path / "uploads"
    root.mkdir(exist_ok=True)
    path = root / name
    path.write_bytes(data)
    return path


def test_upload_is_cached_under_its_content_key(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = fingerprint.quick_hash(source)
    assert house_fetch.cached(cache, key, ".mkv").read_bytes() == source.read_bytes()
    assert muc.store(source, cache, GB) == "present"
    assert source.is_file()


def test_damaged_same_size_copy_is_replaced_not_trusted(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    copy = house_fetch.cached(cache, fingerprint.quick_hash(source), ".mkv")
    copy.unlink()  # a hard link would share bytes with the upload; damage a separate file
    copy.write_bytes(b"X" * source.stat().st_size)
    assert muc.store(source, cache, source.stat().st_size) == "cached"  # fits: the bad copy is replaced
    assert copy.read_bytes() == source.read_bytes()
    assert muc.store(source, cache, GB) == "present"


def test_full_cache_skips_and_evicts_nothing(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    cache.mkdir()
    older = cache / ("0" * 32 + ".mp4")
    older.write_bytes(b"x" * 3000)
    assert muc.store(source, cache, 3000 + source.stat().st_size - 1) == "full"
    assert [p.name for p in cache.iterdir()] == [older.name]
    assert muc.store(source, cache, 0) == "full"
    assert muc.store(source, cache, 3000 + source.stat().st_size) == "cached"
    assert older.is_file()


def test_copy_fallback_respects_free_disk(tmp_path, monkeypatch):
    source, cache = _upload(tmp_path), tmp_path / "house"

    def no_link(*_a, **_k):
        raise OSError("cross-device")
    monkeypatch.setattr(muc.os, "link", no_link)
    low = lambda _p: SimpleNamespace(free=house_fetch.MIN_FREE_BYTES)  # noqa: E731
    assert muc.store(source, cache, GB, disk_usage=low) == "full"
    assert not list(cache.glob("*"))
    roomy = lambda _p: SimpleNamespace(free=10 * GB)  # noqa: E731
    assert muc.store(source, cache, GB, disk_usage=roomy) == "cached"
    assert house_fetch.cached(cache, fingerprint.quick_hash(source), ".mkv") is not None


def test_missing_source_is_unavailable(tmp_path):
    assert muc.store(tmp_path / "gone.mkv", tmp_path / "house", GB) == "unavailable"


def test_offer_runs_off_thread_and_forget_removes_the_copy(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))
    worker = muc.offer(server, source, limit=lambda: GB)
    worker.join(10)
    key = muc.key_of(source)
    assert house_fetch.cached(cache, key, ".mkv") is not None
    assert muc.forget(server, key) == 1
    assert not list(cache.glob("*")) and source.is_file()
    assert muc.forget(server, None) == 0 and muc.forget(server, "../x") == 0
    assert muc.offer(SimpleNamespace(), source) is None  # no mesh library: nothing to do


def test_mesh_cache_size_setting(tmp_path):
    cfg = tmp_path / "config.json"
    assert cache_policy.configured_mesh_cache_bytes(cfg) == 20 * GB
    cfg.write_text('{"mesh_cache_gb": 3}')
    assert cache_policy.configured_mesh_cache_bytes(cfg) == 3 * GB
    cfg.write_text('{"mesh_cache_gb": 0}')
    assert cache_policy.configured_mesh_cache_bytes(cfg) == 0
    for bad in ('{"mesh_cache_gb": -1}', '{"mesh_cache_gb": "big"}', '{"mesh_cache_gb": true}'):
        cfg.write_text(bad)
        assert cache_policy.configured_mesh_cache_bytes(cfg) == 20 * GB
    defaults = {"mesh_cache_gb": 20}
    assert config_control.sanitise_config({"mesh_cache_gb": 0}, defaults)["mesh_cache_gb"] == 0
    assert config_control.sanitise_config({"mesh_cache_gb": 10 ** 7}, defaults)["mesh_cache_gb"] == 20
    control = settings_catalog.HOST_CONTROLS["mesh_cache_gb"]
    assert control["title"] == "Mesh cache size (GB)" and control["default"] == 20


def test_forget_leaves_a_copy_that_is_playing_or_of_unknown_state(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = muc.key_of(source)
    copy = house_fetch.cache_path(cache, key, ".mkv")
    library = SimpleNamespace(cache_dir=cache)

    def server(provider):
        return SimpleNamespace(library_browser=library, uploads=SimpleNamespace(
            _checkpoint=None, _active_playback_path=provider))

    def broken():
        raise RuntimeError("player state unavailable")
    assert muc.forget(server(lambda: str(copy)), key) == 0 and copy.is_file()
    assert muc.forget(server(broken), key) == 0 and copy.is_file()
    assert muc.forget(server(lambda: 7), key) == 0 and copy.is_file()
    assert muc.forget(server(lambda: str(source)), key) == 1 and not copy.exists()


def test_forget_leaves_a_queued_copy(tmp_path, monkeypatch):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = muc.key_of(source)
    copy = house_fetch.cache_path(cache, key, ".mkv")
    state = SimpleNamespace(error=None, items=[str(copy)], journaled=False)
    monkeypatch.setattr(room_checkpoint, "load_checkpoint", lambda _p: state)
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache),
                             uploads=SimpleNamespace(_checkpoint=tmp_path / "cp.json",
                                                     _active_playback_path=None))
    assert muc.forget(server, key) == 0 and copy.is_file()
    state.error = "unreadable"
    state.items = []
    assert muc.forget(server, key) == 0 and copy.is_file()
    state.error = None
    assert muc.forget(server, key) == 1 and not copy.exists()


def test_forget_leaves_a_copy_in_a_live_queue_that_was_not_saved(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = muc.key_of(source)
    copy = house_fetch.cache_path(cache, key, ".mkv")

    def broken():
        raise RuntimeError("queue unavailable")
    uploads = SimpleNamespace(_checkpoint=None, _active_playback_path=None, live_queue=lambda: [str(copy)])
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache), uploads=uploads)
    assert muc.forget(server, key) == 0 and copy.is_file()
    for unknown in (broken, lambda: None, lambda: [7]):
        uploads.live_queue = unknown
        assert muc.sweep(server) == 0 and copy.is_file()
    uploads.live_queue = lambda: []
    assert muc.sweep(server) == 1 and not copy.exists()


def test_forget_leaves_a_copy_queued_only_in_the_journal(tmp_path):
    """#10307: the saved queue is out of date while the journal holds the real one."""
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = muc.key_of(source)
    copy = house_fetch.cache_path(cache, key, ".mkv")
    (tmp_path / "config").mkdir()
    checkpoint = tmp_path / "config" / "room-checkpoint.json"
    log = checkpoint.with_name(room_journal.JOURNAL_NAME)
    store = room_store.RoomStore()
    store.adopt_journal(room_journal.RoomJournal(log))
    assert store.submit(room_store.Command(room_store.ADD, "k", str(copy), "Film")).ok
    room_checkpoint.write_checkpoint(checkpoint, [], journaled=True)
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache),
                             uploads=SimpleNamespace(_checkpoint=checkpoint, _active_playback_path=None))
    assert muc.forget(server, key) == 0 and copy.is_file()
    log.write_bytes(log.read_bytes() + b"rubbish\n")
    assert muc.sweep(server) == 0 and copy.is_file()  # an untrusted journal: keep it and try later
    room_checkpoint.write_checkpoint(checkpoint, [])
    assert muc.sweep(server) == 1 and not copy.exists()


def test_publish_goes_through_the_durable_promote_helper(tmp_path, monkeypatch):
    seen = []
    real = muc.promote_file
    monkeypatch.setattr(muc, "promote_file", lambda src, dst, **kw: seen.append((src, dst, kw)) or real(src, dst, **kw))
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    assert len(seen) == 1 and seen[0][0].name.endswith(".part")
    assert "mode" not in seen[0][2]  # part may be a hard link to the upload; never chmod it


def test_crash_at_rename_leaves_no_partial_and_the_upload_untouched(tmp_path, monkeypatch):
    source, cache = _upload(tmp_path), tmp_path / "house"
    before, mode = source.read_bytes(), source.stat().st_mode

    def boom(_src, _dst):
        raise OSError("disk fell over at rename")
    monkeypatch.setattr("store._replace", boom)
    assert muc.store(source, cache, GB) == "unavailable"
    assert source.read_bytes() == before and source.stat().st_mode == mode
    assert not list(cache.glob("*.part")) and not any(p.suffix == ".mkv" for p in cache.iterdir())



def test_unexpected_copy_failure_is_catalogued_and_releases_admission(tmp_path, monkeypatch):
    import error_log
    logged = []
    monkeypatch.setattr(error_log, "_THROTTLE", {})
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append((msg, kw.get("code"))))
    source, cache = _upload(tmp_path), tmp_path / "house"
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))
    before = source.read_bytes()

    def boom():
        raise RuntimeError("unexpected")
    for _ in range(2):
        worker = muc.offer(server, source, limit=boom)
        assert worker is not None
        worker.join(10)
        assert not worker.is_alive()
    assert [code for _, code in logged] == ["network.mesh_cleanup_failed"]
    assert not list(cache.glob("*")) and source.read_bytes() == before
    assert muc._waiting._value == muc.MAX_WAITING
    again = muc.offer(server, source, limit=lambda: GB)
    assert again is not None
    again.join(10)
    assert not again.is_alive()
    assert house_fetch.cached(cache, muc.key_of(source), ".mkv") is not None


def test_failed_copy_leaves_no_orphaned_partial(tmp_path, monkeypatch):
    """Eviction skips .part files, so a failed copy must clean up its own (#5935)."""
    source, cache = _upload(tmp_path), tmp_path / "house"
    before = source.read_bytes()

    def no_link(_src, _dst):
        raise OSError("different filesystem")
    monkeypatch.setattr(muc.os, "link", no_link)
    real_chmod = muc.os.chmod

    def boom(path, mode):
        if str(path).endswith(".part"):
            raise OSError("disk full")
        return real_chmod(path, mode)
    monkeypatch.setattr(muc.os, "chmod", boom)
    assert muc.store(source, cache, GB, disk_usage=lambda _d: SimpleNamespace(free=10 * GB)) == "unavailable"
    assert not list(cache.glob("*.part")) and source.read_bytes() == before
    monkeypatch.setattr(muc.os, "chmod", real_chmod)
    assert muc.store(source, cache, GB, disk_usage=lambda _d: SimpleNamespace(free=10 * GB)) == "cached"


def test_unexpected_copy_exception_leaves_no_partial(tmp_path, monkeypatch):
    source, cache = _upload(tmp_path), tmp_path / "house"
    monkeypatch.setattr(muc.os, "link", lambda _s, _d: (_ for _ in ()).throw(OSError("no link")))
    monkeypatch.setattr(muc, "COPY_CHUNK", 1)
    real_open = open

    class Flaky:
        def __init__(self, handle):
            self._h = handle
        def write(self, _data):
            raise RuntimeError("unexpected")
        def __getattr__(self, name):
            return getattr(self._h, name)
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            self._h.close()
    monkeypatch.setattr(muc, "open", lambda p, m="r", *a, **k: Flaky(real_open(p, m, *a, **k)) if "w" in m else real_open(p, m, *a, **k), raising=False)
    try:
        muc.store(source, cache, GB, disk_usage=lambda _d: SimpleNamespace(free=10 * GB))
    except RuntimeError:
        pass
    assert not list(cache.glob("*.part"))

def test_full_cache_outcome_reaches_the_media_pane_row(tmp_path):
    import portal_pool
    import share_ledger
    source, cache = _upload(tmp_path), tmp_path / "house"
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache),
                             uploads=SimpleNamespace(root=tmp_path / "uploads", by_id=lambda _i: None),
                             room=SimpleNamespace(snapshot=lambda: {"participants": []}))
    upload_id = source.stem
    ledger = server.share_ledger = share_ledger.ShareLedger(tmp_path / "uploads")
    ledger.note_started(upload_id, "film.mkv", source.stat().st_size, "Sam", "p1")
    ledger.note_complete(upload_id)
    muc.offer(server, source, limit=lambda: 0,
              on_outcome=lambda o: muc.note_outcome(server, upload_id, o)).join(10)
    rows, _ = portal_pool._shared_rows(server, "p1")
    assert rows[0]["note"] == "Uploaded to this computer · not cached: mesh cache full"
    muc.note_outcome(server, upload_id, "cached")
    rows, _ = portal_pool._shared_rows(server, "p1")
    assert rows[0]["note"] == "Uploaded to this computer"


def test_unavailable_cache_outcome_reaches_the_media_pane_row(tmp_path):
    import portal_pool
    import share_ledger
    source = _upload(tmp_path)
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=tmp_path / "house"),
                             uploads=SimpleNamespace(root=tmp_path / "uploads", by_id=lambda _i: None),
                             room=SimpleNamespace(snapshot=lambda: {"participants": []}))
    upload_id = source.stem
    ledger = server.share_ledger = share_ledger.ShareLedger(tmp_path / "uploads")
    ledger.note_started(upload_id, "film.mkv", source.stat().st_size, "Sam", "p1")
    ledger.note_complete(upload_id)
    muc.note_outcome(server, upload_id, "unavailable")
    rows, _ = portal_pool._shared_rows(server, "p1")
    assert rows[0]["note"] == "Uploaded to this computer · not cached: mesh cache unavailable"
    muc.note_outcome(server, upload_id, "present")
    rows, _ = portal_pool._shared_rows(server, "p1")
    assert rows[0]["note"] == "Uploaded to this computer"


def test_copy_in_use_is_deleted_once_its_use_ends(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = muc.key_of(source)
    copy = house_fetch.cache_path(cache, key, ".mkv")
    playing = [str(copy)]
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache),
                             uploads=SimpleNamespace(_checkpoint=None,
                                                     _active_playback_path=lambda: playing[0]))
    assert muc.sweep(server) == 0
    assert muc.forget(server, key) == 0 and copy.is_file()
    assert muc.sweep(server) == 0 and copy.is_file()      # still playing
    playing[0] = None
    assert muc.sweep(server) == 1 and not copy.exists()
    assert server.mesh_cache_pending == set()
    assert muc.sweep(server) == 0


def test_pending_delete_is_cancelled_when_the_content_is_cached_again(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    assert muc.store(source, cache, GB) == "cached"
    key = muc.key_of(source)
    copy = house_fetch.cache_path(cache, key, ".mkv")
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache),
                             uploads=SimpleNamespace(_checkpoint=None,
                                                     _active_playback_path=lambda: str(copy)))
    muc.forget(server, key)
    muc.unremember(server, key)
    server.uploads._active_playback_path = lambda: None
    assert muc.sweep(server) == 0 and copy.is_file()


def test_pending_deletes_are_bounded(tmp_path):
    server = SimpleNamespace()
    for n in range(mcf.PENDING_LIMIT + 10):
        mcf.remember(server, f"k{n}")
    assert len(server.mesh_cache_pending) == mcf.PENDING_LIMIT


def test_an_upload_and_an_incoming_copy_of_one_film_do_not_share_a_file(tmp_path):
    """A guest uploads the film another computer is sending: both arrive whole (#10740)."""
    from test_house_fetch_framing import Connection, Reply

    data = b"film" * 1000
    source, cache = _upload(tmp_path, data), tmp_path / "house"
    key = fingerprint.quick_hash(source)
    film = Connection(Reply(200, {"Content-Length": str(len(data))}, [data[:1500], data[1500:]]))
    stored = []

    def progress(_have, _total):
        if not stored:
            stored.append(muc.store(source, cache, GB))

    copy = house_fetch.fetch("http://127.0.0.1:80/", key, cache, suffix=".mkv", min_free=0,
                             progress=progress, connect=lambda *a, **k: film)
    assert stored == ["cached"]
    assert copy.read_bytes() == data and source.read_bytes() == data
    assert [path.name for path in cache.iterdir()] == [copy.name]


def _leftovers(cache, key):
    """What a crash leaves: an upload being cached, and a copy from another computer."""
    cache.mkdir(exist_ok=True)
    upload, incoming = (cache / f"{key[3:]}.mkv{end}" for end in (".upload.part", ".part"))
    upload.write_bytes(b"half")
    incoming.write_bytes(b"half")
    return upload, incoming


def test_an_upload_left_half_cached_by_a_crash_is_removed_but_a_copy_to_resume_is_kept(tmp_path):
    source, cache = _upload(tmp_path), tmp_path / "house"
    key = fingerprint.quick_hash(source)
    upload, incoming = _leftovers(cache, key)
    assert house_fetch.evict(cache, GB) == []            # plenty of room: only the leftover goes
    assert not upload.exists() and incoming.read_bytes() == b"half"
    upload, incoming = _leftovers(cache, key)
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))
    assert muc.forget(server, "qh:" + "0" * 32) == 0 and upload.exists()     # another film's
    assert muc.forget(server, key) == 0
    assert not upload.exists() and incoming.read_bytes() == b"half"
    _leftovers(cache, "qh:" + "0" * 32)                  # no longer fills the cache either
    assert muc.store(source, cache, source.stat().st_size + 2 * len(b"half")) == "cached"


def test_clean_up_never_takes_an_upload_that_is_still_being_cached(tmp_path, monkeypatch):
    source, cache = _upload(tmp_path), tmp_path / "house"
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))
    real, during = muc.promote_file, []

    def promote(part, dest, **options):
        house_fetch.evict(cache, 0)
        mcf.forget(server, fingerprint.quick_hash(source))
        during.append(part.is_file())
        return real(part, dest, **options)

    monkeypatch.setattr(muc, "promote_file", promote)
    assert muc.store(source, cache, GB) == "cached" and during == [True]
