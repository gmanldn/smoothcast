"""Static queue-row accessibility contracts, without importing GTK (#449)."""
from __future__ import annotations

import ast
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "src" / "queue_row_ui.py"


def test_queue_rows_announce_title_ordinal_and_state_without_private_path():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "QueueRowController")
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_queue_item_bind")
    calls = [node for node in ast.walk(method)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and node.func.attr == "update_property"
             and isinstance(node.func.value, ast.Name) and node.func.value.id == "row"]
    assert len(calls) == 2, "bind and current-state changes each refresh the recycled row label"
    for call in calls:
        source = ast.unparse(call)
        assert "AccessibleProperty.LABEL" in source
        assert "len(w.queue)" in source
        assert "path" not in source, "An accessible label must not announce private media paths"
    assert "title" in ast.unparse(calls[0])
    assert "index + 1" in ast.unparse(calls[0])


def test_queue_row_label_stays_in_step_with_rebuilt_position_and_playback():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "QueueRowController")
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_queue_item_bind")
    source = ast.unparse(method)
    assert "item.current" in source
    assert "Now playing" in source
    assert "Queued" in source
    assert "w._queue_display_title(path)" in source
    assert "queue_metadata.media_title(path, media, display_name)" in ast.unparse(next(
        node for node in cls.body if isinstance(node, ast.FunctionDef)
        and node.name == "_queue_display_title"))
    assert "row.title_label.set_text(title)" in source


def test_queue_view_uses_recycled_list_view_and_splice_model():
    ui = (SOURCE.parents[1] / "src" / "cast_ui.py").read_text(encoding="utf-8")
    queue = (SOURCE.parents[1] / "src" / "cast_queue.py").read_text(encoding="utf-8")
    assert "Gtk.ListView.new(w.queue_selection, factory)" in SOURCE.read_text(encoding="utf-8")
    assert "Gio.ListStore.new(QueueItem)" in SOURCE.read_text(encoding="utf-8")
    assert "self.queue_list = self._create_queue_list()" in ui
    assert "queue_splice.splice_ops(old_paths, w.queue)" in queue
    assert "w.queue_store.splice(position, removed, items)" in queue
    assert "while w.queue_list.get_row_at_index(0)" not in queue
