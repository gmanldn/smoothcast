"""Remote copy receipts are separate from queue membership and fence revoked sessions."""
from types import SimpleNamespace

from cast_portal_queue import PortalQueueMixin, portal_queue_id


class Host(PortalQueueMixin):
    def __init__(self):
        self.queue = []
        self.queue_durations = {}
        self.active = True
        self._portal = SimpleNamespace(server=SimpleNamespace(
            session_key_active=lambda key: self.active,
        ))
        self._mesh_library = SimpleNamespace(
            remote_source=lambda key: {"title": "Film", "name": "Peer"},
            fetch_remote=lambda *args, **kwargs: "/private/film.mkv",
        )

    def _portal_run_async(self, work, done, failed):
        self.work, self.done, self.failed = work, done, failed

    def _enqueue(self, paths):
        self.queue.extend(paths)

    def toast(self, *args, **kwargs):
        pass


def test_copy_receipt_is_not_a_queue_item_until_delivery():
    host = Host()
    host._portal_fetch_remote("secret-content-key", "Alex", "secret-session-key")
    assert not host.queue
    row = host._portal_copy_status()[0]
    assert row["stage"] == "copying"
    assert "secret" not in str(row)
    assert "private" not in str(row)
    host.done(host.work())
    assert host._portal_copy_status()[0]["stage"] == "ready"
    assert host._portal_queue_status()[0]["contributor"] == "Alex"


def test_revoked_session_cannot_deliver_completed_copy():
    host = Host()
    host._portal_fetch_remote("key", "Alex", "session")
    host.active = False
    host.done("/private/film.mkv")
    assert not host.queue
    assert host._portal_copy_status()[0]["stage"] == "cancelled"


def test_copy_failure_is_reported_without_private_exception():
    host = Host()
    host._portal_fetch_remote("key", "Alex", "session")
    host.failed(RuntimeError("/private/secret"))
    assert not host.queue
    assert host._portal_copy_status()[0]["stage"] == "failed"
    assert "secret" not in str(host._portal_copy_status())


def test_copy_progress_and_completion_correlate_by_queue_identity():
    host = Host()
    def fetch(*args, progress, **kwargs):
        progress(None, None, "Peer 2")
        progress(40, 100, "Peer 2")
        row, = host._portal_copy_status()
        assert (row["received"], row["size"], row["origin"]) == (40, 100, "Peer 2")
        progress(100, 100, "Peer 2")
        return "/private/film.mkv"
    host._mesh_library.fetch_remote = fetch
    host._portal_fetch_remote("key", "Alex", "session")
    host.done(host.work())
    row, = host._portal_copy_status()
    assert row["stage"] == "ready"
    assert row["queue_id"] == portal_queue_id(host.queue[0])
    assert row["size"] == row["received"] == 100
    assert "/private/" not in str(row)


def test_cast_now_copy_casts_first_when_delivered():
    """Cast on a peer-only item: top of the queue, cast once the copy lands (#7893)."""
    host = Host()
    host.queue = ["/lib/a.mkv"]
    host.busy = False
    cast = []
    host._cast_path = lambda path, offset: cast.append(str(path))
    host._portal_enqueue_contributed = lambda path, who, source, **kw: host.queue.append(path)
    host._portal_observe_queue = lambda: 0
    host._portal_queue_action = lambda op, payload: host.queue.insert(0, host.queue.pop())
    host._portal_fetch_remote("key", "Alex", "session", placement="now")
    host.done("/cache/film.mkv")
    assert host.queue[0] == "/cache/film.mkv"
    assert cast == ["/cache/film.mkv"]


def test_peer_duration_is_provisional_first_paint_length():
    """The peer's indexed length shows before the host probe confirms it (#7895)."""
    import cast_first_paint
    host = Host()
    host._mesh_library.remote_source = lambda key: {"title": "Film", "name": "Peer", "duration": 5400}
    host._portal_fetch_remote("key", "Alex", "session")
    host.done("/cache/film.mkv")
    assert cast_first_paint.known_duration(host, "/cache/film.mkv") == (5400.0, True)
