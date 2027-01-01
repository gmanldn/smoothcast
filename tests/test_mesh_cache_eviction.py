"""Making room in the mesh cache never takes a copy that is in use (#10334).

Linux keeps serving a deleted file through a handle that is already open, so the
harm shows on a jump or a retry: that is what these tests do after the clean-up.
"""
from __future__ import annotations

import io
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import error_log
import fingerprint
import headless_owner
import headless_portal
import house_evict
import house_fetch as hf
import mesh_library
import room_checkpoint
import room_journal
import room_store
import streamer

SIZE = 1000


@pytest.fixture(autouse=True)
def no_claims():
    for state in (house_evict._claims, house_evict._unreadable, house_evict._replaced):
        state.clear()
    yield
    for state in (house_evict._claims, house_evict._unreadable, house_evict._replaced):
        state.clear()


@pytest.fixture
def room(tmp_path, monkeypatch):
    """A headless room whose real MeshLibrary keeps two films' worth of copies; the peer is asleep."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(mesh_library.cache_policy, "configured_mesh_cache_bytes", lambda: 2 * SIZE)
    logged = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: logged.append(message))
    mesh = object.__new__(mesh_library.MeshLibrary)
    mesh._budget, mesh._cache_over = None, False
    mesh.remote_sources = lambda key: []
    mesh.remote_source = lambda key: {"origin": "peer", "url": "http://127.0.0.1:9/", "name": "Study PC",
                                      "title": "Film", "suffix": ".mkv", "duration": 60}
    mesh.files = SimpleNamespace(open_playback_source=lambda key: None)
    mesh.cache_dir.mkdir(parents=True)

    owner = headless_owner.HeadlessOwner()
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    host._publish_portal_status = lambda: None
    host._mesh_library = mesh
    state = SimpleNamespace(playing=None)
    monkeypatch.setattr(type(host), "now_playing", property(lambda self: state.playing), raising=False)
    checkpoint = tmp_path / "config" / "room-checkpoint.json"
    checkpoint.parent.mkdir()
    uploads = SimpleNamespace(_checkpoint=checkpoint, live_queue=host.held_items,
                              _active_playback_path=lambda: state.playing)
    host._portal = SimpleNamespace(server=SimpleNamespace(uploads=uploads, session_key_active=lambda key: True))
    copies = []
    host._portal_run_async = lambda work, done, failed: copies.append((work, done, failed))

    def film(letter, age):
        """A finished copy already in the cache, last used ``age`` seconds after the epoch."""
        body = letter.encode() * SIZE
        draft = mesh.cache_dir / "draft"
        draft.write_bytes(body)
        key = fingerprint.quick_hash(draft)
        path = hf.cache_path(mesh.cache_dir, key, ".mkv")
        os.replace(draft, path)
        os.utime(path, (age, age))
        return key, path

    def copy(letter, during=lambda: None):
        """Copy one more film from the peer through the room; ``during`` runs while it copies."""
        body = letter.encode() * SIZE
        draft = tmp_path / "remote"
        draft.write_bytes(body)
        key = fingerprint.quick_hash(draft)

        def fetch(url, wanted, directory, *, suffix, **_kw):
            path = hf.cache_path(directory, wanted, suffix)
            path.write_bytes(body)
            os.utime(path, (1, 1))  # even the oldest date must not make the new copy a candidate
            during()
            return path
        monkeypatch.setattr(hf, "fetch", fetch)
        host._portal_queue_action("queue_add_key", {"key": key})
        work, done, _failed = copies.pop()
        path = work()
        done(path)
        return path

    def jump(key, path):
        """What a jump or retry does first: a verified local copy, else the computer that holds it."""
        host._mesh_cast_sources[str(path)] = (mesh, key, ".mkv")
        assert host._resolve_mesh_source(str(path)) is None
        with open(path, "rb") as again:
            again.seek(SIZE // 2)
            return again.read(1)

    return SimpleNamespace(host=host, mesh=mesh, state=state, uploads=uploads, checkpoint=checkpoint,
                           logged=logged, film=film, copy=copy, jump=jump)


def test_a_jump_still_works_after_a_copy_makes_room_beside_the_playing_film(room):
    key, playing = room.film("a", 100)
    _, idle = room.film("b", 200)
    room.state.playing = str(playing)  # on the TV, and already gone from Up Next
    with open(playing, "rb") as stream:
        assert stream.read(1) == b"a"
        new = room.copy("c")
        assert stream.read(1) == b"a"  # the open stream never notices either way
        assert room.jump(key, playing) == b"a"
    assert new.exists() and not idle.exists()


def test_a_film_queued_while_the_copy_ran_survives(room):
    key, queued = room.film("a", 100)
    room.film("b", 200)
    room.copy("c", during=lambda: room.host._enqueue([str(queued)]))
    assert room.jump(key, queued) == b"a"


def test_a_film_queued_only_in_the_journal_survives(room):
    key, queued = room.film("a", 100)
    room.film("b", 200)
    store = room_store.RoomStore()
    store.adopt_journal(room_journal.RoomJournal(room.checkpoint.with_name(room_journal.JOURNAL_NAME)))
    assert store.submit(room_store.Command(room_store.ADD, "k", str(queued), "Film")).ok
    room_checkpoint.write_checkpoint(room.checkpoint, [], journaled=True)
    room.copy("c")
    assert room.jump(key, queued) == b"a"


def test_a_film_queued_between_two_deletes_survives(room, monkeypatch):
    """The keep list is asked again before every delete, not once for the whole clean-up."""
    _, first = room.film("a", 100)
    key, second = room.film("b", 200)
    room.film("d", 300)
    real = Path.unlink

    def unlink(path, *args, **kwargs):
        real(path, *args, **kwargs)
        if path == first:
            room.host._enqueue([str(second)])
    monkeypatch.setattr(Path, "unlink", unlink)
    room.copy("c")
    assert not first.exists() and room.jump(key, second) == b"b"


def test_a_film_found_in_the_cache_but_not_queued_yet_survives(tmp_path):
    """Picked after the in-use check and before the delete: the cache itself remembers handing it out."""
    draft = tmp_path / "draft"
    draft.write_bytes(b"a" * SIZE)
    key = fingerprint.quick_hash(draft)
    path = hf.cache_path(tmp_path, key, ".mkv")
    os.replace(draft, path)

    def keep():
        assert hf.cached(tmp_path, key, ".mkv") == path  # another request picks it at this moment
        return set()
    assert hf.evict(tmp_path, 0, keep=keep) == []
    assert path.exists()


def test_a_handed_out_copy_can_be_evicted_again_later(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(hf.time, "monotonic", lambda: now[0])
    path = tmp_path / "film.mkv"
    path.write_bytes(b"x")
    assert house_evict.claim(path)
    assert hf.evict(tmp_path, 0) == []
    now[0] += house_evict.CLAIM_SECONDS
    assert hf.evict(tmp_path, 0) == ["film.mkv"]


@pytest.mark.parametrize("unknown", ["checkpoint", "journal", "playback", "no uploads", "live queue"])
def test_nothing_is_evicted_when_use_is_unknown_and_the_log_says_so_once(room, unknown):
    kept = [room.film(letter, age)[1] for letter, age in (("a", 100), ("b", 200))]
    if unknown == "checkpoint":
        room.checkpoint.write_text("not json")
    elif unknown == "journal":
        room_checkpoint.write_checkpoint(room.checkpoint, [], journaled=True)  # its journal is missing
    elif unknown == "playback":
        room.uploads._active_playback_path = lambda: 7
    elif unknown == "live queue":
        room.uploads.live_queue = None
    else:
        room.host._portal.server.uploads = None
    first, second = room.copy("c"), room.copy("d")
    assert all(path.exists() for path in (*kept, first, second))
    assert len([line for line in room.logged if "over its size limit" in line]) == 1


def test_the_log_speaks_again_only_after_the_cache_fitted(room):
    for over in (True, True, False, True):
        room.mesh._note_over(over)
    assert len(room.logged) == 2


def test_a_copy_stops_when_free_disk_falls_below_the_reserve(tmp_path, monkeypatch):
    """Keeping an over-full cache must not fill the disk: the reserve is checked during the copy too."""
    body = b"x" * 4000

    class Conn:
        def __init__(self, *a, **k):
            self._body = io.BytesIO(body)

        def request(self, *a, **k):
            pass

        def getresponse(self):
            return SimpleNamespace(status=200, read=self._body.read, getheader=lambda name: (
                str(len(body)) if name == "Content-Length" else None))

        def close(self):
            pass
    monkeypatch.setattr(hf, "CHUNK", 1000)
    monkeypatch.setattr(hf, "FREE_CHECK_BYTES", 1000, raising=False)
    free = iter([10_000, 5000, 900])  # room for it at the start, then something else fills the disk
    monkeypatch.setattr(hf.shutil, "disk_usage", lambda _d: shutil._ntuple_diskusage(0, 0, next(free, 900)))
    with pytest.raises(hf.FetchError, match="enough free disk space"):
        hf.fetch("http://127.0.0.1:9/", "qh:" + "a" * 32, tmp_path, suffix=".mkv", connect=Conn, min_free=1000)
    assert list(tmp_path.iterdir()) == []


def _unreadable(monkeypatch):
    calls = []

    def quick_hash(path):
        calls.append(path)
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(hf.fingerprint, "quick_hash", quick_hash)
    return calls


def test_a_read_error_keeps_the_copy_and_a_later_retry_plays_it(room, monkeypatch):
    key, path = room.film("a", 100)
    room.host._mesh_cast_sources[str(path)] = (room.mesh, key, ".mkv")
    with monkeypatch.context() as broken:
        calls = _unreadable(broken)
        with pytest.raises(streamer.StreamPreparationError, match="could not be read"):
            room.host._resolve_mesh_source(str(path))
        assert path.exists() and len(calls) <= 2  # asked again once, never in a loop
    assert room.jump(key, path) == b"a"


def test_a_read_error_fails_a_new_copy_plainly_instead_of_replacing_it(tmp_path, monkeypatch):
    path = tmp_path / ("a" * 32 + ".mkv")
    path.write_bytes(b"x")
    calls = _unreadable(monkeypatch)
    with pytest.raises(hf.FetchError, match="could not be read") as failure:
        hf.fetch("http://127.0.0.1:9/", "qh:" + "a" * 32, tmp_path, suffix=".mkv",
                 connect=lambda *a, **k: pytest.fail("no network copy may start"))
    assert not isinstance(failure.value, hf.Interrupted)  # that kind is retried by the room
    assert path.exists() and len(calls) == 1


def test_a_copy_whose_contents_differ_is_still_removed(tmp_path):
    path = tmp_path / ("a" * 32 + ".mkv")
    path.write_bytes(b"x")
    assert hf.cached(tmp_path, "qh:" + "a" * 32, ".mkv") is None
    assert not path.exists()


@pytest.fixture
def broken_copy(tmp_path, monkeypatch):
    """A saved copy the disk refuses to read, a peer that has the film, and a clock."""
    key = "qh:" + "a" * 32
    mesh = object.__new__(mesh_library.MeshLibrary)
    mesh._budget, mesh._cache_over = None, False
    source = {"origin": "peer", "url": "http://127.0.0.1:9/", "name": "Study PC", "suffix": ".mkv"}
    mesh.remote_sources = lambda _key: [source, {**source, "origin": "other", "name": "Attic PC"}]
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(mesh_library.cache_policy, "configured_mesh_cache_bytes", lambda: 10 * SIZE)
    mesh.cache_dir.mkdir(parents=True)
    path = hf.cache_path(mesh.cache_dir, key, ".mkv")
    path.write_bytes(b"old")
    state = SimpleNamespace(path=path, now=100.0, held=set(), bad={b"old"}, copies=0)
    monkeypatch.setattr(house_evict.time, "monotonic", lambda: state.now)

    def quick_hash(target):
        if Path(target).read_bytes() in state.bad:
            raise OSError(5, "Input/output error")
        return key
    monkeypatch.setattr(hf.fingerprint, "quick_hash", quick_hash)

    def fetch(url, key, dest_dir, **kw):
        found = hf.cached(dest_dir, key, kw["suffix"])  # the real check; only the network part is faked
        if found is None:
            state.copies += 1
            path.write_bytes(b"new")
            found = path
        return found
    monkeypatch.setattr(hf, "fetch", fetch)

    def ask(wait=60.0):
        state.now += wait
        return mesh.fetch_remote(key, source, keep=lambda: state.held)
    state.ask = ask
    return state


def _refused(state, words, **kw):
    with pytest.raises(hf.FetchError, match=words) as failure:
        state.ask(**kw)
    assert not isinstance(failure.value, hf.Interrupted)  # the room must not retry it by itself


def test_a_copy_that_stays_unreadable_is_replaced_on_the_third_request(broken_copy):
    for _ in range(2):
        _refused(broken_copy, "Try again in a moment")
        assert broken_copy.path.read_bytes() == b"old"
    assert broken_copy.ask().read_bytes() == b"new"
    assert broken_copy.copies == 1


def test_quick_presses_or_a_good_read_do_not_replace_a_copy(broken_copy):
    for _ in range(5):
        _refused(broken_copy, "Try again in a moment", wait=0.1)
    _refused(broken_copy, "Try again in a moment")
    broken_copy.bad.clear()
    assert broken_copy.ask().read_bytes() == b"old"  # it reads again: earlier trouble is forgotten
    broken_copy.bad.add(b"old")
    _refused(broken_copy, "Try again in a moment")
    assert broken_copy.copies == 0


@pytest.mark.parametrize("held,words", [("path", "still playing or in Up Next"), (None, "can't tell yet")])
def test_an_unreadable_copy_in_use_or_perhaps_in_use_is_never_removed(broken_copy, held, words):
    broken_copy.held = {str(broken_copy.path)} if held else None
    for _ in range(2):
        _refused(broken_copy, "Try again in a moment")
    for _ in range(3):
        _refused(broken_copy, words)
    assert broken_copy.path.read_bytes() == b"old" and broken_copy.copies == 0
    broken_copy.held = set()
    assert broken_copy.ask().read_bytes() == b"new"


def test_a_failing_disk_is_named_and_the_film_is_not_copied_over_and_over(broken_copy):
    for _ in range(2):
        _refused(broken_copy, "Try again in a moment")
    broken_copy.ask()
    broken_copy.bad.add(b"new")
    for _ in range(4):
        _refused(broken_copy, "disk that keeps these copies may be failing")
    assert broken_copy.copies == 1 and broken_copy.path.exists()


def test_a_disk_that_refuses_the_copy_is_named_and_not_waited_for(tmp_path, monkeypatch):
    class Conn:
        def __init__(self, *a, **k): pass
        def request(self, *a, **k): pass
        def close(self): pass
        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda n: b"x" * n,
                                   getheader=lambda name, default=None: "10" if name == "Content-Length" else default)

    def disk_usage(_directory):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(hf.shutil, "disk_usage", disk_usage)
    with pytest.raises(hf.FetchError, match="disk that keeps copies") as failure:
        hf.fetch("http://127.0.0.1:9/", "qh:" + "a" * 32, tmp_path, suffix=".mkv", connect=Conn)
    assert not isinstance(failure.value, hf.Interrupted)
