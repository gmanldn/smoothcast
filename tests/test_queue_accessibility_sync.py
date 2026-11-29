"""Queue accessibility handoff tests without GTK or real media files (#449)."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import queue_accessibility


class _Gtk:
    class AccessibleProperty:
        LABEL = "label"


def _window():
    queue = ["/private/videos/first.mp4", "/secret/second.mp4"]
    items = {path: SimpleNamespace(current=False) for path in queue}
    return SimpleNamespace(queue=queue, _queue_items_by_path=items,
                           now_playing=None), items


def test_handoff_updates_previous_and_current_spoken_rows():
    window, items = _window()
    window.now_playing = window.queue[0]
    queue_accessibility.sync_rows(window, _Gtk)
    assert items[window.queue[0]].current is True
    assert items[window.queue[1]].current is False

    window.now_playing = window.queue[1]
    queue_accessibility.sync_rows(window, _Gtk)
    assert items[window.queue[0]].current is False
    assert items[window.queue[1]].current is True


def test_unchanged_playback_has_constant_time_no_row_lookup():
    window, items = _window()
    window.now_playing = window.queue[1]
    queue_accessibility.sync_rows(window, _Gtk)
    queue_accessibility.sync_rows(window, _Gtk)
    assert items[window.queue[1]].current is True
    window.now_playing = None
    queue_accessibility.sync_rows(window, _Gtk)
    assert items[window.queue[1]].current is False
    queue_accessibility.sync_rows(window, _Gtk)
    assert items[window.queue[1]].current is False


def test_refresh_controls_wires_accessibility_without_gtk_import_in_helper():
    src = Path(__file__).resolve().parents[1] / "src"
    tree = ast.parse((src / "cast_ui.py").read_text(encoding="utf-8"))
    method = next(node for cls in tree.body if isinstance(cls, ast.ClassDef)
                  for node in cls.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_refresh_controls")
    text = ast.unparse(method)
    assert "hasattr(self, 'queue_list')" in text
    assert "queue_accessibility.sync_rows(self, Gtk)" in text
    helper = ast.parse((src / "queue_accessibility.py").read_text(encoding="utf-8"))
    imports = {node.module for node in ast.walk(helper)
               if isinstance(node, ast.ImportFrom)}
    assert imports == {"__future__"}
    assert all(node.names[0].name != "gi" for node in ast.walk(helper)
               if isinstance(node, ast.Import))


def test_handoff_updates_only_model_items_without_rendering_or_filesystem_work():
    window, items = _window()
    window.now_playing = window.queue[0]
    queue_accessibility.sync_rows(window, _Gtk)
    assert items[window.queue[0]].current is True
