"""Peer copies survive an update restart (#7903)."""
import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

import pending_copies
from cast_portal_queue import PortalQueueMixin


def test_round_trip_expiry_and_bounds(tmp_path):
    for n in range(12):
        pending_copies.add(tmp_path, f"k{n}", "append", "Alex")
    rows = pending_copies.load(tmp_path)
    assert [r["key"] for r in rows] == [f"k{n}" for n in range(4, 12)]
    pending_copies.remove(tmp_path, "k11")
    assert "k11" not in [r["key"] for r in pending_copies.load(tmp_path)]
    assert pending_copies.load(tmp_path, now=10 ** 12) == []
    (tmp_path / pending_copies.NAME).write_text("not json")
    assert pending_copies.load(tmp_path) == []


class Host(PortalQueueMixin):
    def __init__(self, cache):
        self.queue, self.queue_durations, self.closing = [], {}, False
        self._closing = False
        self.now_playing = None
        self._portal = SimpleNamespace(server=SimpleNamespace(session_key_active=lambda k: True))
        self._mesh_library = SimpleNamespace(
            cache_dir=cache,
            remote_source=lambda key: {"title": "Film", "name": "Peer", "duration": 60},
            fetch_remote=lambda *a, **k: "/cache/film.mkv")

    def _portal_run_async(self, work, done, failed):
        self.work, self.done, self.failed = work, done, failed

    def toast(self, *a, **k):
        pass


def test_copy_is_remembered_until_delivered_and_kept_when_closing(tmp_path):
    host = Host(tmp_path)
    host._portal_enqueue_contributed = lambda path, who, source, **kw: host.queue.append(path)
    host._portal_fetch_remote("qh:" + "a" * 32, "Alex", None)
    assert [r["key"] for r in pending_copies.load(tmp_path)] == ["qh:" + "a" * 32]
    host._closing = True               # the app is shutting down for an update
    host.failed(RuntimeError("closing"))
    assert pending_copies.load(tmp_path), "a restart must be able to resume the copy"
    host._closing = False
    host._portal_fetch_remote("qh:" + "b" * 32, "Alex", None)
    host.done("/cache/film.mkv")
    assert "qh:" + "b" * 32 not in [r["key"] for r in pending_copies.load(tmp_path)]


def test_resume_restarts_interrupted_copy_without_cutting_in_on_playback(tmp_path):
    from cast_portal_queue import PortalQueueController
    host = Host(tmp_path)
    started = []
    pending_copies.add(tmp_path, "qh:" + "c" * 32, "now", "Alex")
    controller = PortalQueueController(host)
    controller._portal_fetch_remote = lambda key, who, session, placement: started.append((key, placement))
    host.now_playing = "/lib/current.mkv"
    assert controller.resume_pending_copies() == 1
    assert started == [("qh:" + "c" * 32, "next")]


def test_resume_retries_a_peer_that_appears_late(tmp_path):
    """A copy whose peer is not discovered at attach is retried, then started once (#7911)."""
    import cast_portal_queue
    from portal_errors import PortalRequestError
    import pending_copies
    pending_copies.add(tmp_path, "qh:" + "a" * 32, "next", {"id": "g"})
    calls, timers = [], []

    class Ctl(cast_portal_queue.PortalQueueController):
        def __init__(self):
            self.w = type("W", (), {"_mesh_library": type("M", (), {"cache_dir": tmp_path})(),
                                    "now_playing": None, "busy": False, "_closing": False})()

        def _portal_fetch_remote(self, key, contributor, auth, placement="end"):
            calls.append(key)
            if len(calls) < 3:
                raise PortalRequestError(404, "asleep")
            return "Copying"

    class Timer:
        def __init__(self, fn): self.fn = fn
        def start(self): timers.append(self.fn)

    ctl = Ctl()
    ctl.resume_pending_copies(schedule=Timer)
    while timers:
        timers.pop()()
    assert len(calls) == 3 and ctl.__dict__["_resumed"] == {"qh:" + "a" * 32}
    ctl.resume_pending_copies(schedule=Timer)
    assert len(calls) == 3  # started copies are not started twice


def _waiting_resume(tmp_path, monkeypatch, back_after=None, each_time=lambda: None):
    """Resume one copy whose computer is away; returns (seconds passed, attempts, whether it started)."""
    import cast_portal_queue
    from portal_errors import PortalRequestError

    clock, timers, attempts = [1_000_000.0], [], []
    began = clock[0]
    monkeypatch.setattr(pending_copies, "time", SimpleNamespace(time=lambda: clock[0]))
    pending_copies.add(tmp_path, "qh:" + "a" * 32, "next", "Alex")
    room = SimpleNamespace(_mesh_library=SimpleNamespace(cache_dir=tmp_path), _closing=False)
    controller = cast_portal_queue.PortalQueueController(room)

    def fetch(key, who, session, placement):
        attempts.append(clock[0] - began)
        each_time()
        if back_after is None or clock[0] - began < back_after:
            raise PortalRequestError(404, "asleep")

    controller._portal_fetch_remote = fetch
    controller.resume_pending_copies(schedule=timers.append)
    while timers:
        clock[0] += controller.RESUME_RETRY_SECONDS
        timers.pop()()
    return clock[0] - began, len(attempts), bool(controller.__dict__.get("_resumed"))


def test_after_a_restart_a_computer_back_within_the_hour_still_finishes_its_copy(tmp_path, monkeypatch):
    """A restart must not cut the hour a waiting copy has anyway down to two minutes (#10748)."""
    passed, _attempts, started = _waiting_resume(tmp_path, monkeypatch, back_after=50 * 60)
    assert started and passed == 50 * 60


def test_after_a_restart_waiting_ends_with_the_entry(tmp_path, monkeypatch):
    passed, attempts, started = _waiting_resume(tmp_path, monkeypatch)
    assert not started and passed == pending_copies.MAX_AGE_S and attempts == 180


def test_after_a_restart_waiting_ends_once_the_copy_is_no_longer_wanted(tmp_path, monkeypatch):
    passed, attempts, started = _waiting_resume(
        tmp_path, monkeypatch, each_time=lambda: pending_copies.remove(tmp_path, "qh:" + "a" * 32))
    assert not started and attempts == 1 and passed == 20


def test_resume_never_replays_old_cast_now_even_when_idle(tmp_path):
    from cast_portal_queue import PortalQueueController
    host = Host(tmp_path)
    started = []
    pending_copies.add(tmp_path, "qh:" + "d" * 32, "now", "Alex")
    controller = PortalQueueController(host)
    controller._portal_fetch_remote = lambda key, who, session, placement: started.append((key, placement))
    assert host.now_playing is None
    assert controller.resume_pending_copies() == 1
    assert started == [("qh:" + "d" * 32, "next")]


@pytest.mark.parametrize("change", [
    lambda folder: pending_copies.add(folder, "k3", "next", "Sam"),
    lambda folder: pending_copies.remove(folder, "k1"),
], ids=["add", "remove"])
def test_a_passing_read_error_never_erases_the_other_copies(tmp_path, monkeypatch, change):
    """A journal that could not be read is not an empty one (#7947)."""
    for key in ("k1", "k2"):
        pending_copies.add(tmp_path, key, "append", "Alex")
    before = (tmp_path / pending_copies.NAME).read_bytes()
    real_read = Path.read_text

    def unreadable(path, *args, **kwargs):
        if path.name == pending_copies.NAME:
            raise OSError(errno.EIO, "fixture read error")
        return real_read(path, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "read_text", unreadable)
        change(tmp_path)
        assert pending_copies.load(tmp_path) == []
    assert (tmp_path / pending_copies.NAME).read_bytes() == before
    change(tmp_path)                    # the fault has passed: changes are saved again
    kept = [row["key"] for row in pending_copies.load(tmp_path)]
    assert kept in (["k1", "k2", "k3"], ["k2"])


def test_a_copy_that_takes_hours_is_still_resumed_after_a_restart(tmp_path, monkeypatch):
    """Arriving bytes keep the journal entry alive, without a write for each piece (#10744)."""
    import house_fetch
    import mesh_library

    clock, saves, seen = [1_000_000.0], [], []
    monkeypatch.setattr(pending_copies, "time",
                        SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    real_save = pending_copies._save
    monkeypatch.setattr(pending_copies, "_save", lambda *a: saves.append(clock[0]) or real_save(*a))
    for key in ("long", "stuck", "other"):
        pending_copies.add(tmp_path, key, "append", "Alex")
    saves.clear()

    def three_hours(_url, _key, _folder, *, progress, **_options):
        for second in range(3 * 3600):
            clock[0] += 1
            progress(second, 3 * 3600)
        assert [row["key"] for row in pending_copies.load(tmp_path)] == ["long"]  # the idle ones lapse
        return tmp_path / "film.mkv"

    monkeypatch.setattr(house_fetch, "fetch", three_hours)
    mesh = SimpleNamespace(_budget=None, cache_dir=tmp_path, remote_sources=lambda key: [],
                           _note_over=lambda over: None)
    source = {"origin": "a", "name": "Study PC", "url": "http://127.0.0.1:9/", "suffix": ".mkv"}
    mesh_library.MeshLibrary.fetch_remote(mesh, "long", source, progress=lambda *a: seen.append(a))
    assert 3 <= len(saves) <= 3 * 3600 / 300
    assert len(seen) == 3 * 3600 + 1                     # the room still hears every step


def test_progress_never_brings_back_a_copy_that_was_removed(tmp_path, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(pending_copies, "time",
                        SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    for key in ("k1", "k2"):
        pending_copies.add(tmp_path, key, "append", "Alex")
    arriving = pending_copies.keep_alive(tmp_path, "k1")
    pending_copies.remove(tmp_path, "k1")
    clock[0] += 1800
    before = (tmp_path / pending_copies.NAME).read_bytes()
    arriving()
    assert (tmp_path / pending_copies.NAME).read_bytes() == before
