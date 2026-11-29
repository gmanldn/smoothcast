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
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "QueueRowController")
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

    def item(path):
        return SimpleNamespace(path=path)
    # Dropping row 0 on the lower half of row 1 puts it after b.
    assert ctl._drop_queue_row(None, item("a"), 0, 30, 40, item("b")) is True
    assert w.queue == ["b", "a", "c"]
    # Upper half of row 0 for row 2 puts it before a.
    assert ctl._drop_queue_row(None, item("c"), 0, 5, 40, item("b")) is True
    assert w.queue == ["c", "b", "a"]


def test_drop_from_foreign_list_is_ignored():
    ctl, w, _ = make(["a", "b"])
    foreign = SimpleNamespace(path="elsewhere")
    here = SimpleNamespace(path="b")
    assert ctl._drop_queue_row(None, foreign, 0, 5, 40, here) is False
    assert w.queue == ["a", "b"]


def test_move_affordances_follow_hover_and_recycled_list_item_selection():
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
            self._list_item = SimpleNamespace(get_selected=lambda: selected)

    selected = Row(selected=True)
    ctl._show_queue_moves(selected, False)
    assert all(button.visible for button in selected.move_buttons)
    hovered = Row()
    ctl._show_queue_moves(hovered, True)
    assert all(button.visible for button in hovered.move_buttons)
    ctl._show_queue_moves(hovered, False)
    assert all(not button.visible for button in hovered.move_buttons)


def test_move_actions_are_disabled_at_the_queue_ends():
    """#773: the first and last rows expose only valid move actions."""
    source = SRC.read_text(encoding="utf-8")
    assert "(row.move_buttons[0], index > 0)" in source
    assert "(row.move_buttons[1], index + 1 < len(w.queue))" in source
    # Even if a row outlives a queue shrink, the move path refuses out-of-range moves.
    ctl, _w, _calls = make(["only"])
    assert ctl._move_queue(0, -1) is False
    assert ctl._move_queue(0, 1) is False
