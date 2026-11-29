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


def test_move_affordances_write_only_changed_rows():
    """#773: re-syncing the reorder arrows never rewrites an unchanged control."""
    ctl, w, _calls = make(["a", "b", "c"], selected=0)
    w._show_queue_moves = ctl._show_queue_moves

    class Button:
        def __init__(self):
            self.visible = False
            self.writes = 0

        def get_visible(self):
            return self.visible

        def set_visible(self, value):
            self.writes += 1
            self.visible = value

    class Row:
        def __init__(self, selected=False):
            self.move_buttons = (Button(), Button())
            self.selected = selected

        def is_selected(self):
            return self.selected

    rows = [Row(selected=True), Row(), Row()]
    w.queue_list = SimpleNamespace(
        get_row_at_index=lambda i: rows[i] if i < len(rows) else None)
    ctl._sync_queue_moves()
    # The selected row alone exposes its arrows; the others stay hidden.
    assert [b.visible for row in rows for b in row.move_buttons] == [True, True, False, False, False, False]
    settled = [b.writes for row in rows for b in row.move_buttons]
    # A second, unchanged sync writes nothing at all.
    ctl._sync_queue_moves()
    assert [b.writes for row in rows for b in row.move_buttons] == settled

    # Hovering another row reveals only its arrows; repeating is a no-op.
    ctl._show_queue_moves(rows[1], True)
    assert [b.visible for b in rows[1].move_buttons] == [True, True]
    assert [b.visible for b in rows[2].move_buttons] == [False, False]
    shown = [b.writes for row in rows for b in row.move_buttons]
    ctl._show_queue_moves(rows[1], True)
    assert [b.writes for row in rows for b in row.move_buttons] == shown

    # Shrinking to one row exposes no move actions and stays write-free.
    one = [Row()]
    w.queue_list = SimpleNamespace(get_row_at_index=lambda i: one[i] if i < len(one) else None)
    ctl._sync_queue_moves()
    assert [b.visible for b in one[0].move_buttons] == [False, False]
    quiet = [b.writes for b in one[0].move_buttons]
    ctl._sync_queue_moves()
    assert [b.writes for b in one[0].move_buttons] == quiet


def test_move_actions_are_disabled_at_the_queue_ends():
    """#773: the first and last rows expose only valid move actions."""
    source = SRC.read_text(encoding="utf-8")
    assert "up.set_sensitive(index > 0)" in source
    assert "down.set_sensitive(index + 1 < len(w.queue))" in source
    # Even if a row outlives a queue shrink, the move path refuses out-of-range moves.
    ctl, _w, _calls = make(["only"])
    assert ctl._move_queue(0, -1) is False
    assert ctl._move_queue(0, 1) is False
