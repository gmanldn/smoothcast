"""Remote copy receipts are separate from queue membership and fence revoked sessions."""
from pathlib import Path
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
    host._cast_path = lambda path, offset: cast.append(Path(path).as_posix())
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


def _deferred_cast_host():
    host = Host()
    host.queue = ["/lib/current.mkv"]
    host.now_playing = "/lib/current.mkv"
    host.owner = SimpleNamespace(_load_generation=7)
    host.busy = False
    host.target = "a" * 64
    host._portal_upload_target = lambda: {"target_id": host.target}
    casts = []
    moves = []
    host._cast_path = lambda path, offset: casts.append(Path(path).as_posix())
    host._portal_enqueue_contributed = lambda path, who, source, **kw: host.queue.append(path)
    host._portal_observe_queue = lambda: 0

    def move(op, payload):
        moves.append(op)
        host.queue.insert(0, host.queue.pop())

    host._portal_queue_action = move
    return host, casts, moves


def test_deferred_cast_revalidates_confirmed_receiver():
    host, casts, moves = _deferred_cast_host()
    host._portal_fetch_remote("key", "Alex", "session", placement="now",
                              cast_target=host.target)
    host.target = "b" * 64
    host.done("/cache/film.mkv")
    assert host.queue == ["/lib/current.mkv", "/cache/film.mkv"]
    assert not casts and not moves
    row, = host._portal_copy_status()
    assert row["stage"] == "ready"
    assert row["queue_id"] == portal_queue_id("/cache/film.mkv")


def test_deferred_cast_never_replaces_a_newer_load_of_the_same_item():
    host, casts, moves = _deferred_cast_host()
    host._portal_fetch_remote("key", "Alex", "session", placement="now",
                              cast_target=host.target)
    host.owner._load_generation += 1
    host.done("/cache/film.mkv")
    assert host.queue[-1] == "/cache/film.mkv"
    assert not casts and not moves


def test_deferred_cast_never_replaces_a_newer_current_item():
    host, casts, moves = _deferred_cast_host()
    host._portal_fetch_remote("key", "Alex", "session", placement="now",
                              cast_target=host.target)
    host.now_playing = "/lib/new.mkv"
    host.done("/cache/film.mkv")
    assert host.queue[-1] == "/cache/film.mkv"
    assert not casts and not moves


def test_only_latest_remote_cast_now_can_autoplay():
    host, casts, moves = _deferred_cast_host()
    host._portal_fetch_remote("old", "Alex", "session", placement="now",
                              cast_target=host.target)
    old_done = host.done
    host._portal_fetch_remote("new", "Alex", "session", placement="now",
                              cast_target=host.target)
    new_done = host.done
    old_done("/cache/old.mkv")
    assert not casts and not moves
    new_done("/cache/new.mkv")
    assert casts == ["/cache/new.mkv"]
    assert host.queue[0] == "/cache/new.mkv"
    assert "/cache/old.mkv" in host.queue
    assert moves == ["queue_move"]


def test_unchanged_deferred_cast_preserves_authorized_playback():
    host, casts, moves = _deferred_cast_host()
    host._portal_fetch_remote("key", "Alex", "session", placement="now",
                              cast_target=host.target)
    host.done("/cache/film.mkv")
    assert casts == ["/cache/film.mkv"]
    assert host.queue[0] == "/cache/film.mkv"
    assert moves == ["queue_move"]


def test_cast_now_takes_over_a_copy_that_was_only_added():
    """The copy keeps going for whoever asked last, also after the first guest has left (#10809)."""
    host, casts, _moves = _deferred_cast_host()
    gone = set()
    host._portal.server.session_key_active = lambda key: key not in gone
    host._portal_fetch_remote("key", "Alex", "first guest")
    done = host.done
    host.owner._load_generation += 1                # something else was cast before Cast now was pressed
    host._portal_fetch_remote("key", "Sam", "second guest", placement="now", cast_target=host.target)
    gone.add("first guest")
    done("/cache/film.mkv")
    assert casts == ["/cache/film.mkv"]
    assert host.queue[0] == "/cache/film.mkv"


def test_something_cast_after_that_still_wins():
    host, casts, _moves = _deferred_cast_host()
    host._portal_fetch_remote("key", "Alex", "session")
    done = host.done
    host._portal_fetch_remote("key", "Alex", "session", placement="now", cast_target=host.target)
    host.owner._load_generation += 1
    done("/cache/film.mkv")
    assert not casts and host.queue[-1] == "/cache/film.mkv"
