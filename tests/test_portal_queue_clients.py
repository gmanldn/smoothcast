"""Three guests adding to Up Next: retries and races never duplicate or drop items."""
from __future__ import annotations

from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_queue_http
from cast_portal_queue import PortalQueueMixin, portal_queue_id
from room_events import store_for
from room_service import RoomService


class Room(PortalQueueMixin):
    def __init__(self, root: Path):
        self.queue: list[str] = []
        self.queue_durations = {}
        self.now_playing = "/private/playing.mkv"
        self.session = object()
        self.busy = True  # receiver preparation in flight
        self.selected_index = None
        self._portal = SimpleNamespace(server=SimpleNamespace(uploads=SimpleNamespace(root=root)))
        self._gtk = threading.Lock()  # the portal marshals every edit onto one GTK thread

    def _enqueue(self, paths):
        self.queue.extend(paths)

    def _rebuild_queue(self):
        pass

    def add(self, path: Path, name: str = "x.mp4"):
        with self._gtk:
            return self._portal_queue_action("queue_add", {"path": str(path), "name": name})


def _files(tmp_path: Path, count: int) -> list[Path]:
    paths = []
    for index in range(count):
        path = tmp_path / f"clip{index}.mp4"
        path.write_bytes(b"x")
        paths.append(path)
    return paths


def test_three_guests_retrying_the_same_upload_queue_it_once(tmp_path):
    room = Room(tmp_path)
    clip, = _files(tmp_path, 1)
    barrier = threading.Barrier(3)

    def guest():
        barrier.wait()
        for _ in range(5):
            assert room.add(clip) == "Added to the queue."

    threads = [threading.Thread(target=guest) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert room.queue == [str(clip)]
    assert room.now_playing == "/private/playing.mkv"


def test_concurrent_distinct_uploads_all_land_exactly_once_while_busy(tmp_path):
    room = Room(tmp_path)
    clips = _files(tmp_path, 9)
    barrier = threading.Barrier(3)

    def guest(mine):
        barrier.wait()
        for clip in mine:
            room.add(clip)
            room.add(clip)  # duplicate retry

    threads = [threading.Thread(target=guest, args=(clips[i::3],)) for i in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(room.queue) == sorted(str(clip) for clip in clips)
    assert room.session is not None and room.now_playing == "/private/playing.mkv"


def test_rejoining_guest_sees_committed_queue_without_duplicates(tmp_path):
    room = Room(tmp_path)
    clips = _files(tmp_path, 2)
    for clip in clips:
        room.add(clip)
    before = [row["id"] for row in room._portal_queue_status()]
    room.add(clips[0])  # reconnect replays the last submit
    assert [row["id"] for row in room._portal_queue_status()] == before


def test_batch_queue_edits_are_atomic_and_stale_edits_leave_queue_unchanged(tmp_path):
    import pytest
    from cast_portal_queue import portal_queue_id
    from portal_errors import PortalRequestError

    room = Room(tmp_path)
    paths = [str(path) for path in _files(tmp_path, 5)]
    room.queue.extend(paths)
    revision = room._portal_observe_queue()
    ids = [portal_queue_id(paths[index]) for index in (1, 3)]
    payload = {"ids": ids, "direction": "earlier", "queue_revision": revision}
    assert room._portal_queue_action("queue_move", payload) == "Selected items moved together."
    assert room.queue == [paths[index] for index in (1, 0, 3, 2, 4)]
    assert room._portal_observe_queue() == revision + 1
    with pytest.raises(PortalRequestError) as stale:
        room._portal_queue_action("queue_remove", {"ids": ids, "queue_revision": revision})
    assert stale.value.status == 409
    with pytest.raises(PortalRequestError) as missing:
        room._portal_queue_action("queue_remove", {
            "ids": [ids[0], "missing"], "queue_revision": revision + 1,
        })
    assert missing.value.status == 409
    assert room.queue == [paths[index] for index in (1, 0, 3, 2, 4)]
    room._portal_queue_action("queue_remove", {"ids": ids, "queue_revision": revision + 1})
    assert room.queue == [paths[index] for index in (0, 2, 4)]
    assert room._portal_observe_queue() == revision + 2
    assert room.now_playing == "/private/playing.mkv"


def test_batch_remove_of_the_playing_item_succeeds_but_moving_it_is_refused(tmp_path):
    import pytest
    from cast_portal_queue import portal_queue_id
    from portal_errors import PortalRequestError

    room = Room(tmp_path)
    paths = [str(path) for path in _files(tmp_path, 3)]
    room.queue.extend(paths)
    room.now_playing = paths[1]
    room.session = SimpleNamespace(state="playing")
    revision = room._portal_observe_queue()
    ids = [portal_queue_id(paths[1])]
    with pytest.raises(PortalRequestError) as moved:
        room._portal_queue_action("queue_move", {"ids": ids, "direction": "earlier", "queue_revision": revision})
    assert moved.value.status == 409
    room._portal_queue_action("queue_remove", {"ids": ids, "queue_revision": revision})
    assert room.queue == [paths[0], paths[2]]
    assert room.now_playing == paths[1]  # playback is untouched


@pytest.mark.parametrize("backend", ["none", "desktop"])
def test_a_drop_by_neighbour_survives_other_edits_and_retries_once(tmp_path, backend):
    """The whole server path of #9371: receipt ledger, dispatch, queue owner and store."""
    room = Room(tmp_path)
    paths = [str(path) for path in _files(tmp_path, 6)]
    room.queue.extend(paths)
    if backend == "desktop":
        room._room_service = RoomService(queue_store=store_for(room))
    ids = [portal_queue_id(path) for path in paths]
    server = portal._PortalHTTPServer(("127.0.0.1", 0), "234567", room._portal_queue_action)
    now = [server.clock()]
    server.clock = lambda: now[0]

    def order():
        return [paths.index(path) for path in room.queue]

    try:
        drag = server.create_session("Ann")[2].id
        # Someone else removes the first row while Ann is dragging row 5 above row 1.
        del room.queue[0]
        drop = {"action": "queue_move", "id": ids[5], "before_id": ids[1], "prev_id": ids[0],
                "queue_command_id": "d1"}
        status, reply = server.execute_queue_command(drag, drop)
        assert (status, reply, reply.moved) == (202, "Queue order updated.", True)
        assert reply.revision == room._portal_observe_queue()
        assert order() == [5, 1, 2, 3, 4]
        # The retry answers the same and moves nothing, even after the receipt has expired.
        room.queue.append(room.queue.pop(0))
        for elapsed in (0, portal.QUEUE_COMMAND_TTL + 1):
            now[0] += elapsed
            status, reply = server.execute_queue_command(drag, drop)
            assert (status, reply.moved, order()) == (202, True, [1, 2, 3, 4, 5])
        # Both rows around the drop have gone: the row stays, plainly, and nothing is announced.
        seq = server.room.seq
        gone = {**drop, "before_id": ids[0], "prev_id": "missing", "queue_command_id": "d2"}
        for _ in range(2):
            status, reply = server.execute_queue_command(drag, gone)
            assert (status, reply, reply.moved) == (202, portal_queue_http.MOVE_KEPT_PLACE, False)
        assert order() == [1, 2, 3, 4, 5] and server.room.seq == seq
        # A dragged row that has itself gone is a 404; a move by position still needs its revision.
        assert server.execute_queue_command(drag, {
            **drop, "id": ids[0], "before_id": ids[1], "prev_id": ids[2],
            "queue_command_id": "d3"})[0] == 404
        assert server.execute_queue_command(drag, {
            "action": "queue_move", "id": ids[5], "position": 0, "queue_command_id": "d4"})[0] == 400
    finally:
        server.server_close()
