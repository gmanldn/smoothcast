"""Peer copies survive an update restart (#7903)."""
from types import SimpleNamespace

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
