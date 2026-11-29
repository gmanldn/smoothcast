"""QueueRowController reorder behaviour without GTK (#691)."""
from __future__ import annotations

import ast
import pathlib
import secrets
from types import SimpleNamespace

import playlist_control
import room_events
import room_service

SRC = pathlib.Path(__file__).parents[1] / "src" / "queue_row_ui.py"


def make(queue, busy=False, closing=False, selected=None, with_room_service=False):
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    ns = {"playlist_control": playlist_control, "room_events": room_events,
          "secrets": secrets, "Gtk": None}
    exec(compile(ast.fix_missing_locations(ast.Module([cls], [])), str(SRC), "exec"), ns)  # noqa: S102
    calls = []
    paths = list(queue)
    window = SimpleNamespace(
        queue=paths, busy=busy, _closing=closing, selected_index=selected,
        queue_list=object(),
        _rebuild_queue=lambda: calls.append("rebuild"),
        _prewarm_queue_media=lambda: calls.append("prewarm"),
    )
    if with_room_service:
        store = room_events.QueueStore(paths)
        window._room_service = room_service.RoomService(queue_store=store)
        window._queue_ctl = SimpleNamespace(
            _submit_queue=lambda kind, *args, expected_revision=None:
                window._room_service.submit_queue(
                    secrets.token_hex(8), kind, *args, expected_revision=expected_revision))
    window._move_queue = ns["QueueRowController"](window)._move_queue
    return ns["QueueRowController"](window), window, calls


def test_move_reorders_and_follows_selection():
    ctl, w, calls = make(["a", "b", "c"], selected=0)
    assert ctl._move_queue(0, 1) is True
    assert w.queue == ["b", "a", "c"] and w.selected_index == 1
    assert calls == ["rebuild", "prewarm"]


def test_move_uses_room_service_queue_facade():
    ctl, w, _calls = make(["a", "b", "c"], selected=0, with_room_service=True)
    assert ctl._move_queue(0, 1) is True
    assert w.queue == ["b", "a", "c"]
    assert room_events.replay(w._room_service.queue.log).items == w.queue
    assert w._room_service.snapshot()["queue"]["revision"] == 2


def test_move_refused_when_busy_closing_or_out_of_range():
    for kwargs, idx, delta in (({"busy": True}, 0, 1), ({"closing": True}, 0, 1),
                               ({}, 0, -1), ({}, 2, 1), ({}, 1, 0)):
        ctl, w, calls = make(["a", "b", "c"], **kwargs)
        assert ctl._move_queue(idx, delta) is False
        assert w.queue == ["a", "b", "c"] and not calls


def test_drop_uses_row_midpoint_boundary():
    ctl, w, _ = make(["a", "b", "c"])

    def row(index, parent=None):
        return SimpleNamespace(get_parent=lambda: parent or w.queue_list,
                               get_index=lambda: index, get_height=lambda: 40)
    # Dropping row 0 on the lower half of row 1 puts it after b.
    assert ctl._drop_queue_row(None, row(0), 0, 30, row(1)) is True
    assert w.queue == ["b", "a", "c"]
    # Upper half of row 0 for row 2 puts it before a.
    assert ctl._drop_queue_row(None, row(2), 0, 5, row(0)) is True
    assert w.queue == ["c", "b", "a"]


def test_drop_from_foreign_list_is_ignored():
    ctl, w, _ = make(["a", "b"])
    foreign = SimpleNamespace(get_parent=lambda: object(), get_index=lambda: 0, get_height=lambda: 40)
    here = SimpleNamespace(get_parent=lambda: w.queue_list, get_index=lambda: 1, get_height=lambda: 40)
    assert ctl._drop_queue_row(None, foreign, 0, 5, here) is False
    assert w.queue == ["a", "b"]
