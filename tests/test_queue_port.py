"""Contract test: every QueuePort implementation behaves the same (#691)."""
import pytest
from types import SimpleNamespace
from unittest.mock import Mock

import room_events
from room_events import QueuePort, QueueSnapshot, QueueState, QueueStore


class FakeQueue:
    """Smallest correct QueuePort: a list and a revision, no event log."""

    def __init__(self):
        self.state = QueueState([], 0)
        self._seen = {}

    @property
    def revision(self):
        return self.state.revision

    def snapshot(self):
        return QueueSnapshot(tuple(self.state.items), self.revision)

    def submit(self, command_id, kind, *args, expected_revision=None):
        if command_id in self._seen:
            return self._seen[command_id]
        if expected_revision is not None and expected_revision != self.state.revision:
            return ()
        items = self.state.items
        before = list(items)
        if kind == "add":
            items.extend(p for p in args[0] if p not in items)
        elif kind == "remove":
            if 0 <= args[0] < len(items):
                items.pop(args[0])
        elif kind == "move":
            index, pos = args
            if 0 <= index < len(items) and 0 <= pos < len(items):
                items.insert(pos, items.pop(index))
        elif kind == "clear":
            items.clear()
        else:
            raise ValueError(kind)
        changed = (1,) if items != before else ()
        if changed:
            self.state.revision += 1
        self._seen[command_id] = changed
        return changed

    def has_command(self, command_id):
        return command_id in self._seen


@pytest.fixture(params=[QueueStore, FakeQueue], ids=["store", "fake"])
def port(request) -> QueuePort:
    return request.param()


def test_add_dedupes_and_orders(port):
    port.submit("1", "add", ["a", "b"])
    port.submit("2", "add", ["b", "c"])
    assert list(port.snapshot().items) == ["a", "b", "c"]


def test_move_remove_clear(port):
    port.submit("1", "add", ["a", "b", "c"])
    port.submit("2", "move", 2, 0)
    assert list(port.snapshot().items) == ["c", "a", "b"]
    port.submit("3", "remove", 1)
    assert list(port.snapshot().items) == ["c", "b"]
    port.submit("4", "clear")
    assert list(port.snapshot().items) == []


def test_command_ids_are_idempotent(port):
    port.submit("1", "add", ["a"])
    port.submit("1", "add", ["z"])
    assert list(port.snapshot().items) == ["a"]


def test_revision_fence_rejects_stale_edit(port):
    port.submit("1", "add", ["a"])
    rev = port.snapshot().revision
    port.submit("2", "add", ["b"])
    assert port.submit("3", "clear", expected_revision=rev) == ()
    assert list(port.snapshot().items) == ["a", "b"]


def test_host_selection_adds_through_queue_port():
    from cast_queue import QueueController
    from queue_selection import QueueSelectionController

    window = SimpleNamespace(
        queue=[], selected_index=None,
        queue_list=SimpleNamespace(get_row_at_index=lambda _index: None),
        now_playing=None, busy=True, external=False, session=None,
        _rebuild_queue=Mock(), _refresh_controls=Mock(), _select_queue_path=Mock(),
    )
    controller = QueueController(window)
    window._submit_queue = controller._submit_queue
    window._pin_upload_paths = controller._pin_upload_paths
    window._release_upload_pins = controller._release_upload_pins
    QueueSelectionController(window).set_selection("/media/film.mkv")

    assert window.queue == ["/media/film.mkv"]
    assert isinstance(window._queue_store, QueueStore)
    assert window._queue_store.state.revision == 1
    assert window._queue_store.log[-1].kind == "added"
    window._rebuild_queue.assert_called_once_with()


def test_host_selection_uses_the_room_service_queue_facade():
    from cast_queue import QueueController
    from queue_selection import QueueSelectionController
    from room_service import RoomService

    paths = []
    store = QueueStore(paths)
    service = RoomService(queue_store=store)
    window = SimpleNamespace(
        queue=paths, selected_index=None, _room_service=service,
        queue_list=SimpleNamespace(get_row_at_index=lambda _index: None),
        now_playing=None, busy=True, external=False, session=None,
        _rebuild_queue=Mock(), _refresh_controls=Mock(), _select_queue_path=Mock(),
    )

    controller = QueueController(window)
    window._submit_queue = controller._submit_queue
    window._pin_upload_paths = controller._pin_upload_paths
    window._release_upload_pins = controller._release_upload_pins
    QueueSelectionController(window).set_selection("/private/film.mkv")

    assert paths == ["/private/film.mkv"]
    assert room_events.replay(store.log).items == paths
    assert service.snapshot()["queue"]["items"][0]["item"] != paths[0]
    assert service.snapshot()["queue"]["revision"] == 1
