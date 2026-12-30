"""Guest uploads go overnight unless still in Up Next (#10057); any doubt keeps the file."""
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace

import pytest

import growing_http
import guest_upload_tidy as tidy
import portal_uploads
import room_checkpoint
import room_journal
import room_store

HOUR = 3600
DAY = 24 * HOUR


class Room:
    """An upload folder in tmp_path with a live queue, a saved queue and a clock at local noon."""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setattr("streamer.ffprobe", lambda _path: SimpleNamespace(
            duration=1.0, audio_streams=[], has_video=True))
        self.root = tmp_path / "portal-uploads"
        self.checkpoint = tmp_path / "config" / "room-checkpoint.json"
        self.queue, self.playing = [], None
        day = time.localtime()
        self.now = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 12, 0, 0, 0, 0, -1))
        self.save()
        self.open()

    def open(self):
        self.uploads = portal_uploads.UploadManager(
            self.root, clock=lambda: self.now, disk_usage=shutil.disk_usage,
            checkpoint=self.checkpoint, active_playback_path=lambda: self.playing)
        self.uploads.live_queue = lambda: list(self.queue)

    def restart(self):
        self.uploads.close()
        self.open()

    def save(self):
        room_checkpoint.write_checkpoint(self.checkpoint, [str(p) for p in self.queue])

    def set_queue(self, *paths):
        self.queue = [str(path) for path in paths]
        self.save()

    def upload(self, name="film.mkv", *, guest=True, finish=True, owner="someone"):
        uid = self.uploads.create(owner, name, 3, queue_only=True, guest_upload=guest)["id"]
        if not finish:
            return self.root / f"{uid}.partial"
        self.uploads.append(owner, uid, "bytes 0-2/3", 3, BytesIO(b"abc"))
        path, _, _ = self.uploads.finalize(owner, uid, queue_only=True)
        self.uploads.finish_dispatch(owner, uid, accepted=True)
        os.utime(path, (self.now, self.now))
        return Path(path)

    def hours(self, count):
        """Run the hourly check ``count`` times."""
        for _ in range(count):
            self.now += HOUR + 1
            self.uploads.sweep_stale()


@pytest.fixture
def room(tmp_path, monkeypatch):
    return Room(tmp_path, monkeypatch)


def marker(path):
    return tidy.marker_path(path.parent, path.stem)


def test_an_unqueued_guest_upload_goes_overnight_and_not_during_the_day(room):
    path = room.upload()
    room.hours(11)  # until about 23:00
    assert path.exists()
    room.hours(7)  # past 04:00
    assert not path.exists() and not marker(path).exists()
    assert room.uploads.completed_media() == []


def test_a_queued_guest_upload_stays_and_goes_the_night_after_it_leaves_the_queue(room):
    path = room.upload()
    room.set_queue(path)
    room.hours(48)
    assert path.exists()
    room.set_queue()
    room.hours(3)  # same afternoon: leaving the queue is not an immediate delete
    assert path.exists()
    room.hours(20)
    assert not path.exists()


def test_removal_after_a_long_stay_still_knows_the_file_came_from_a_guest(room):
    path = room.upload()
    room.set_queue(path)
    for _ in range(10):  # the sidecar goes after seven days
        room.now += DAY
        room.uploads.sweep_stale()
    assert not list(room.root.glob("*.upload.json")) and path.exists()
    room.restart()
    os.utime(path, (room.now, room.now))  # so the older 14-day rule cannot be what deletes it
    room.set_queue()
    room.hours(24)
    assert not path.exists()


@pytest.mark.parametrize("held_by", ["live queue", "saved queue"])
def test_either_queue_alone_keeps_the_file(room, held_by):
    path = room.upload()
    if held_by == "live queue":
        room.queue = [str(path)]
    else:
        room_checkpoint.write_checkpoint(room.checkpoint, [str(path)])
    room.hours(48)
    assert path.exists()


def _journal(room, *paths):
    """A real room store whose journal, not the saved copy, holds the queue."""
    log = room.checkpoint.with_name(room_journal.JOURNAL_NAME)
    store = room_store.RoomStore()
    store.adopt_journal(room_journal.RoomJournal(log))
    for number, path in enumerate(paths):
        assert store.submit(room_store.Command(room_store.ADD, f"k{number}", str(path), path.name)).ok
    room_checkpoint.write_checkpoint(room.checkpoint, [], journaled=True)
    return store, log


def test_a_file_queued_only_in_the_journal_stays(room):
    path = room.upload()
    _store, log = _journal(room, path)
    before = log.read_bytes()
    room.hours(48)  # two nights, with an empty live queue and an empty saved copy
    assert path.exists() and log.read_bytes() == before
    room_checkpoint.write_checkpoint(room.checkpoint, [], journaled=False)
    room.hours(24)
    assert not path.exists()


@pytest.mark.parametrize("damage", ["missing", "corrupt", "quarantined", "mark ahead", "header"])
def test_a_journal_that_cannot_be_read_keeps_every_file(room, damage):
    path = room.upload()
    _store, log = _journal(room, room.root / "other.mkv")
    mark = log.with_name(log.name + room_journal.COMMIT_SUFFIX)
    if damage == "missing":
        log.unlink()
    elif damage == "corrupt":
        log.write_bytes(log.read_bytes() + b"rubbish\n")
    elif damage == "quarantined":
        log.with_name(log.name + ".corrupt").write_bytes(b"")
    elif damage == "mark ahead":
        mark.write_text('{"offset":999,"schema":1,"seq":9}\n')
    else:
        log.write_bytes(b"# something else\n")
    before = sorted(p.name for p in log.parent.iterdir())
    room.hours(48)
    assert path.exists() and sorted(p.name for p in log.parent.iterdir()) == before


def test_a_readable_journal_does_not_stop_the_tidy(room):
    path = room.upload()
    _journal(room, room.root / "other.mkv")
    room.hours(24)
    assert not path.exists()


def test_a_file_a_phone_is_playing_or_played_lately_stays(room):
    path = room.upload()
    room.hours(12)
    with tidy.serving(room.uploads, path):
        room.hours(10)  # one long stream, well past 04:00
        assert path.exists()
    room.hours(1)
    assert path.exists()  # finished an hour ago
    room.hours(2)
    assert not path.exists() and room.uploads.served == {}


def test_the_media_route_reports_what_it_serves(monkeypatch):
    import portal_screens_http
    server = SimpleNamespace(uploads=SimpleNamespace(served={}, _clock=lambda: 5.0))
    handler = SimpleNamespace(server=server, path="/api/media/x")
    name = "M" * 32
    monkeypatch.setattr(portal_screens_http, "_resolve", lambda *_a, **_k: {"path": f"/up/{name}.mkv"})
    during = []

    def fail(*_args):
        during.append(server.uploads.served[name][0])
        raise RuntimeError("the phone went away")

    monkeypatch.setattr(portal_screens_http, "_send_media", fail)
    with pytest.raises(RuntimeError):
        portal_screens_http._media(handler, "x", False)
    assert during == [1] and server.uploads.served == {name: [0, 5.0]}


def test_an_unknown_queue_or_player_keeps_the_file(room):
    path = room.upload()

    def broken():
        raise RuntimeError("not known")

    room.uploads.live_queue = broken
    room.hours(24)
    room.uploads.live_queue = None
    room.hours(24)
    room.uploads.live_queue = lambda: []
    room.uploads._active_playback_path = broken
    room.hours(24)
    room.uploads._active_playback_path = None
    room.hours(24)
    room.uploads._active_playback_path = lambda: None
    room.checkpoint.write_text("not json", encoding="utf-8")
    room.hours(24)
    assert path.exists()


@pytest.mark.parametrize("alias", [False, True])
def test_a_playing_guest_upload_stays(room, alias):
    path = room.upload()
    room.playing = str(path.with_suffix(".partial") if alias else path)
    room.hours(24)
    assert path.exists()
    room.playing = None
    room.hours(24)
    assert not path.exists()


@pytest.mark.parametrize("starts", ["playback", "queue", "pin"])
def test_a_use_that_starts_just_before_the_delete_keeps_the_file(room, monkeypatch, starts):
    path = room.upload()
    catalogue = room.uploads._media_catalogue()
    real, reached = catalogue.get, []

    def lookup(key):  # the last step before the final recheck, reached only when a delete is due
        reached.append(key)
        if starts == "playback":
            room.playing = str(path)
        elif starts == "queue":
            room.set_queue(path)
        else:
            assert room.uploads.pin_queue_paths([str(path)])
        return real(key)

    monkeypatch.setattr(catalogue, "get", lookup)
    room.hours(24)
    assert reached == [path.stem] and path.exists()


def test_a_pending_queue_pin_keeps_the_file(room):
    path = room.upload()
    assert room.uploads.pin_queue_paths([str(path)])
    room.hours(24)
    assert path.exists()
    room.uploads.confirm_queue_checkpoint()
    room.hours(24)
    assert not path.exists()


def test_host_and_unmarked_uploads_are_never_touched(room):
    host = room.upload("host.mkv", guest=False)
    legacy = room.root / ("L" * 32 + ".mkv")
    legacy.write_bytes(b"abc")
    os.utime(legacy, (room.now, room.now))
    room.hours(72)
    assert host.exists() and legacy.exists()
    assert not marker(host).exists() and not marker(legacy).exists()


def test_a_marker_never_outweighs_an_upload_known_to_be_the_hosts(room):
    host = room.upload("host.mkv", guest=False)
    marker(host).write_text(json.dumps({"version": 1, "id": host.stem, "name": "host.mkv", "size": 3,
                                        "free_since": room.now - DAY}), encoding="ascii")
    room.hours(48)
    assert host.exists()


def test_a_storage_only_upload_is_never_marked(room):
    upload = SimpleNamespace(guest_upload=True, storage_only=True, receipt_saved=True,
                             upload_id="S" * 32, name="a.mkv", size=3)
    tidy.mark(room.root, upload)
    assert not list(room.root.glob(".*.guest.json"))


def test_an_unfinished_or_recovering_guest_upload_stays(room):
    partial = room.upload(finish=False)
    room.hours(24)
    room.restart()
    room.hours(24)
    assert partial.exists() and not list(room.root.glob(".*.guest.json"))


def test_a_file_whose_recovery_is_unsettled_stays(room):
    path = room.upload()
    room.hours(11)
    room.uploads._uploads.clear()  # its sidecar is on disk but recovery did not take it up
    assert list(room.root.glob("*.upload.json"))
    room.hours(24)
    assert path.exists()


@pytest.mark.parametrize("change", [
    {"dispatch_pending": True}, {"receipt_saved": False}, {"early_cast": "requested"}, {"cancelled": True}])
def test_an_unsettled_transfer_stays(room, change):
    path = room.upload()
    room.hours(11)
    upload = room.uploads._uploads[path.stem]
    for name, value in change.items():
        setattr(upload, name, value)
    room.uploads._expire_uploads = lambda: None
    room.hours(24)
    assert path.exists()


def test_a_file_still_read_as_a_growing_source_stays(room, monkeypatch):
    path = room.upload()
    arriving = [True]
    monkeypatch.setattr(growing_http, "is_arriving", lambda _path: arriving[0])
    room.hours(24)
    assert path.exists()
    arriving[0] = False
    room.hours(24)
    assert not path.exists()


def test_a_busy_upload_lock_keeps_the_file(room):
    path = room.upload()
    with room.uploads._uploads[path.stem].lock:
        room.hours(24)
    assert path.exists()


def test_links_are_never_followed_or_removed(room, tmp_path):
    outside = tmp_path / "holiday.mkv"
    outside.write_bytes(b"abc")
    path = room.upload()
    path.unlink()
    path.symlink_to(outside)
    linked_marker = room.upload("second.mkv")
    real = tmp_path / "marker.json"
    shutil.move(marker(linked_marker), real)
    marker(linked_marker).symlink_to(real)
    room.uploads._uploads.pop(linked_marker.stem)
    for sidecar in room.root.glob(f"{linked_marker.stem}.upload.json"):
        sidecar.unlink()
    room.hours(48)
    assert path.is_symlink() and outside.read_bytes() == b"abc"
    assert linked_marker.exists() and real.exists()


def test_a_link_of_exactly_the_recorded_size_is_still_refused(room):
    path = room.upload()
    target = room.root / "abc"  # a link's own size is the length of its target: three, like the upload
    target.write_bytes(b"abc")
    path.unlink()
    path.symlink_to("abc")
    assert path.lstat().st_size == (0 if os.name == "nt" else 3)  # Windows reports no size for a link
    room.hours(48)
    assert path.is_symlink() and target.read_bytes() == b"abc"


def test_guest_files_from_before_the_mark_existed_survive_the_first_night(room):
    """An upload made before #10222: accepted receipt, catalogued, but no guest mark anywhere."""
    path = room.upload(guest=False)
    room.restart()
    room.hours(48)
    room.restart()
    room.hours(24)
    assert path.exists() and not marker(path).exists()


def test_a_linked_upload_folder_is_left_alone(room, tmp_path):
    path = room.upload()
    moved = tmp_path / "moved"
    room.root.rename(moved)
    room.root.symlink_to(moved, target_is_directory=True)
    room.hours(48)
    assert (moved / path.name).exists()


@pytest.mark.parametrize("damage", [
    "not json", "[]", '{"version":2}', '{"version":1,"id":"other"}'])
def test_a_damaged_marker_keeps_the_file(room, damage):
    path = room.upload()
    room.hours(11)
    marker(path).write_text(damage, encoding="ascii")
    room.hours(48)
    assert path.exists()


def test_a_changed_or_uncatalogued_file_stays(room, monkeypatch):
    changed, unknown = room.upload("a.mkv"), room.upload("b.mkv")
    changed.write_bytes(b"different")
    catalogue = room.uploads._media_catalogue()
    real = catalogue.get
    monkeypatch.setattr(catalogue, "get", lambda key: None if key == unknown.stem else real(key))
    room.hours(48)
    assert changed.exists() and unknown.exists()


def test_a_restart_keeps_the_wait_and_deletes_nothing_at_start_up(room):
    path = room.upload()
    room.hours(3)
    room.uploads.close()
    room.now += DAY  # the computer was off all night
    room.open()
    assert path.exists()  # a cast may still be about to resume
    room.hours(1)
    assert not path.exists()


def test_a_failed_delete_is_tried_again(room, monkeypatch):
    path = room.upload()
    room.hours(11)
    real = Path.unlink

    def refuse(self, *args, **kwargs):
        if self == path:
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    room.hours(8)
    assert path.exists() and marker(path).exists()
    monkeypatch.setattr(Path, "unlink", real)
    room.hours(1)
    assert not path.exists() and not marker(path).exists()


def test_a_clock_set_back_restarts_the_wait(room):
    path = room.upload()
    room.hours(3)
    room.now -= 5 * DAY
    room.uploads._last_sweep = 0
    room.uploads.sweep_stale()
    assert path.exists()
    assert json.loads(marker(path).read_text())["free_since"] == room.now


def test_last_night_is_the_latest_four_oclock():
    noon = time.mktime((2026, 12, 28, 12, 0, 0, 0, 0, -1))
    four = time.mktime((2026, 12, 28, 4, 0, 0, 0, 0, -1))
    assert tidy.last_night(noon) == tidy.last_night(four) == four
    assert tidy.last_night(four - 1) == time.mktime((2026, 12, 27, 4, 0, 0, 0, 0, -1))


def test_the_server_runs_the_hourly_check_without_any_request():
    import portal
    calls = []
    quiet = SimpleNamespace(retain_owner_keys=lambda _keep: None)
    server = SimpleNamespace(
        _lock=threading.Lock(), _sessions={}, clock=time.time, screens=quiet, browser_ranges=quiet,
        _expire_sessions=lambda _now: None, room=SimpleNamespace(expire_inactive=lambda _now: None),
        uploads=SimpleNamespace(sweep_stale_soon=lambda: calls.append(1)))
    portal._PortalHTTPServer.service_actions(server)
    server.uploads = None
    portal._PortalHTTPServer.service_actions(server)
    assert calls == [1]


def test_the_room_reports_the_item_on_the_tv_whoever_controls_it():
    import headless_portal
    playback = {"item": "/film.mkv", "status": "playing", "owner": "external"}
    host = SimpleNamespace(owner=SimpleNamespace(room=SimpleNamespace(
        snapshot=lambda: {"queue": {"items": [{"item": "/next.mkv"}]}, "playback": playback})))
    held = headless_portal.HeadlessPortalHost.held_items
    assert held(host) == ["/next.mkv", "/film.mkv"]
    playback["status"] = "idle"
    assert held(host) == ["/next.mkv"]


@pytest.fixture
def cached(room, tmp_path, monkeypatch):
    """A guest upload that also joined this computer's mesh cache, as every accepted one does."""
    import mesh_upload_cache
    import portal
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=tmp_path / "house"))

    def connect():
        server.uploads = room.uploads
        room.uploads.forget_copy = lambda key: portal._PortalHTTPServer._forget_mesh_copy(server, key)
    connect()
    path = room.upload()
    assert mesh_upload_cache.store(path, tmp_path / "house", 10**9) == "cached"
    copy, = (tmp_path / "house").iterdir()
    return SimpleNamespace(path=path, copy=copy, server=server, connect=connect)


def test_the_mesh_cache_copy_goes_with_the_upload(room, cached):
    room.hours(30)
    assert not cached.path.exists() and not cached.copy.exists()
    assert not marker(cached.path).exists()


@pytest.mark.parametrize("held", ["playing", "queued", "no library"])
def test_a_mesh_cache_copy_that_could_not_go_yet_is_still_owed_after_a_restart(room, cached, held):
    library = cached.server.library_browser
    if held == "playing":
        room.playing = str(cached.copy)
    elif held == "queued":
        room.set_queue(cached.copy)
    else:
        cached.server.library_browser = None
    room.hours(30)
    assert not cached.path.exists() and cached.copy.exists()
    room.playing, cached.server.library_browser = None, library
    room.set_queue()
    room.restart()
    cached.connect()
    room.hours(1)
    assert not cached.copy.exists() and not marker(cached.path).exists()


def test_the_mesh_cache_copy_goes_even_when_the_fourteen_day_rule_deleted_the_upload(room, cached):
    """A computer never left on for an hour runs no overnight check, only the start-up one."""
    for _ in range(16):
        room.now += DAY
        room.restart()
        cached.connect()
    assert not cached.path.exists() and cached.copy.exists()
    room.hours(1)
    assert not cached.copy.exists() and not marker(cached.path).exists()


def test_a_key_that_cannot_be_recorded_keeps_the_upload_for_a_later_check(room, cached, monkeypatch):
    def full(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(tidy, "_write", full)
    for _ in range(16):
        room.now += DAY
        room.restart()
    assert cached.path.exists()


def test_a_mesh_cache_copy_in_an_up_next_that_could_not_be_saved_stays(room, cached):
    room.queue = [str(cached.copy)]  # the live queue only: saving it failed
    room.hours(30)
    assert not cached.path.exists() and cached.copy.exists() and marker(cached.path).exists()
    room.queue = []
    room.hours(1)
    assert not cached.copy.exists() and not marker(cached.path).exists()


@pytest.mark.parametrize("owner, restart", [("host", False), ("host", True), ("guest", False)])
def test_the_mesh_cache_copy_stays_while_an_identical_upload_does(room, cached, owner, restart):
    """The cache holds one copy per film, whoever sent it; the last upload to go takes it along."""
    other = room.upload("same film.mkv", guest=owner == "guest", owner="another")
    room.set_queue(other)
    room.hours(30)
    assert not cached.path.exists() and other.exists() and cached.copy.exists()
    room.set_queue()
    if owner == "host":
        room.uploads.remove_room_media(other.stem, "same film.mkv")
    if restart:
        room.restart()
        cached.connect()
    room.hours(30)
    assert not other.exists() and not cached.copy.exists()
    assert not marker(cached.path).exists() and not marker(other).exists()


def test_a_host_upload_the_fourteen_day_rule_deleted_no_longer_holds_the_copy(room, cached):
    other = room.upload("same film.mkv", guest=False, owner="host")
    room.hours(30)
    assert other.exists() and cached.copy.exists()
    room.now += 15 * DAY
    room.hours(2)  # the catalogue still lists the deleted file as published
    assert not other.exists() and not cached.copy.exists() and not marker(cached.path).exists()


def test_a_different_film_of_the_same_size_does_not_hold_the_copy(room, cached):
    other = room.upload("other.mkv", guest=False, owner="host")
    other.write_bytes(b"xyz")
    room.hours(30)
    assert other.exists() and not cached.copy.exists() and not marker(cached.path).exists()


@pytest.mark.parametrize("unknown", ["catalogue", "file"])
def test_the_copy_stays_while_other_uploads_cannot_be_checked(room, cached, monkeypatch, unknown):
    other = room.upload("same film.mkv", guest=False, owner="host")
    real, asked = tidy.fingerprint.quick_hash, []

    def refuse(path=None):
        if path is None or path == other:
            asked.append(path)
            raise PermissionError("not now")
        return real(path)

    with monkeypatch.context() as patch:
        if unknown == "file":
            patch.setattr(tidy.fingerprint, "quick_hash", refuse)
        else:
            patch.setattr(room.uploads._media_catalogue(), "list", refuse)
            patch.setattr(room.uploads, "_catalogue_pins", lambda: frozenset())
        room.hours(30)
    assert asked and not cached.path.exists() and cached.copy.exists() and marker(cached.path).exists()


def test_the_room_server_gives_its_uploads_the_way_to_forget_a_copy(room):
    import portal
    server = portal._PortalHTTPServer(("127.0.0.1", 0), "1234", lambda *_args: None, uploads=room.uploads)
    try:
        assert room.uploads.forget_copy == server._forget_mesh_copy
    finally:
        server.server_close()
