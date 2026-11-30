"""Desktop queue bulk removal behavior without starting GTK (#462)."""
from __future__ import annotations

import ast
import pathlib
from types import SimpleNamespace

SRC = pathlib.Path(__file__).parents[1] / "src" / "cast_queue.py"


class Button:
    def __init__(self):
        self.label = ""
        self.sensitive = False

    def set_label(self, label):
        self.label = label

    def set_sensitive(self, sensitive):
        self.sensitive = sensitive

    def set_tooltip_text(self, _text):
        pass


class CheckButton:
    def __init__(self, active=True):
        self.active = active

    def get_active(self):
        return self.active

    def set_active(self, active):
        self.active = active


def controller(queue, selected, *, active=None, busy=False):
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "QueueController")
    ns = {}
    exec(compile(ast.fix_missing_locations(ast.Module([cls], [])), str(SRC), "exec"), ns)  # noqa: S102
    button = Button()
    removed = []
    window = SimpleNamespace(
        queue=list(queue), _queue_bulk_selected_paths=set(selected), now_playing=active,
        session=SimpleNamespace(state="playing" if active else None), external=False,
        busy=busy, _closing=False, queue_remove_selected_button=button,
        _queue_check_buttons_by_path={},
        _remove_queue=lambda index: (removed.append(window.queue[index]),
                                     window.queue.pop(index), True)[-1],
        toast=lambda message: None,
    )
    ctl = ns["QueueController"](window)
    window._refresh_bulk_queue_remove = ctl._refresh_bulk_queue_remove
    return ctl, window, button, removed


def test_bulk_selection_updates_count_and_removes_from_highest_index_first():
    ctl, window, button, removed = controller(["a", "b", "c", "d"], ["a", "c"])
    ctl._refresh_bulk_queue_remove()
    assert (button.label, button.sensitive) == ("Remove (2)", True)
    assert ctl._remove_selected_queue_items() is True
    assert removed == ["c", "a"]
    assert window.queue == ["b", "d"]
    assert button.label == "Remove (0)" and not button.sensitive


def test_current_playback_is_never_bulk_removed_or_counted():
    ctl, window, button, removed = controller(["a", "b", "c"], ["b", "c"], active="b")
    current_check = CheckButton()
    window._queue_check_buttons_by_path["b"] = current_check
    ctl._refresh_bulk_queue_remove()
    assert button.label == "Remove (1)"
    assert not current_check.active
    assert ctl._remove_selected_queue_items() is True
    assert removed == ["c"]
    assert window.queue == ["a", "b"]


def test_bulk_remove_is_disabled_while_cast_is_busy():
    ctl, window, button, removed = controller(["a", "b"], ["a"], busy=True)
    ctl._refresh_bulk_queue_remove()
    assert button.label == "Remove (1)" and not button.sensitive
    assert ctl._remove_selected_queue_items() is False
    assert window.queue == ["a", "b"] and not removed


def test_checkboxes_track_multiple_selected_rows_and_reject_current_item():
    ctl, window, button, _removed = controller(["a", "b", "c"], [], active="b")

    class Row:
        def __init__(self, path):
            self.queue_item = SimpleNamespace(path=path)

    selected = CheckButton(active=True)
    ctl._on_queue_bulk_selection_changed(Row("a"), selected)
    ctl._on_queue_bulk_selection_changed(Row("c"), CheckButton(active=True))
    assert window._queue_bulk_selected_paths == {"a", "c"}
    assert button.label == "Remove (2)"

    current = CheckButton(active=True)
    ctl._on_queue_bulk_selection_changed(Row("b"), current)
    assert not current.active
    assert window._queue_bulk_selected_paths == {"a", "c"}
