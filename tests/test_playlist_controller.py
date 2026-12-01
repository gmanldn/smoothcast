"""PlaylistController behaviour without GTK (#691): queue changes and toasts."""
from __future__ import annotations

import ast
import pathlib
from types import SimpleNamespace

import playlist_control

SRC = pathlib.Path(__file__).parents[1] / "src" / "playlist_ui.py"


class GLibError(Exception):
    pass


class SyncAsync:
    @staticmethod
    def run(work, done=None, failed=None):
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001 - mirrors Async failure routing
            failed(str(exc))
        else:
            done(result)


def make_controller(queue):
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    cls.decorator_list = []
    module = ast.Module(body=[cls], type_ignores=[])
    ns = {"GLib": SimpleNamespace(Error=GLibError), "Gtk": None, "Gio": None,
          "pathlib": pathlib, "playlist_control": playlist_control, "Async": SyncAsync}
    exec(compile(ast.fix_missing_locations(module), str(SRC), "exec"), ns)  # noqa: S102
    toasts = []
    added = []
    window = SimpleNamespace(
        queue=queue,
        toast=lambda msg, error=False: toasts.append((msg, error)),
        _enqueue=lambda items: (added.extend(items), queue.extend(items)),
    )
    return ns["PlaylistController"](window), window, toasts, added


class Dialog:
    def __init__(self, path=None, cancel=False):
        self.path, self.cancel = path, cancel

    def _finish(self, _result):
        if self.cancel:
            raise GLibError("dismissed")
        return SimpleNamespace(get_path=lambda: self.path)

    open_finish = save_finish = _finish


def test_cancelled_open_leaves_queue_and_stays_silent():
    ctl, w, toasts, added = make_controller(["a.mp4"])
    ctl._playlist_open_chosen(Dialog(cancel=True), None)
    assert w.queue == ["a.mp4"] and not toasts and not added


def test_load_adds_only_new_items_and_reports_skipped(tmp_path):
    keep = tmp_path / "a.mp4"
    new = tmp_path / "b.mp4"
    keep.write_bytes(b"x")
    new.write_bytes(b"x")
    playlist = tmp_path / "list.m3u"
    playlist.write_text(f"{keep}\n{new}\n{tmp_path / 'gone.mp4'}\n", encoding="utf-8")
    ctl, w, toasts, added = make_controller([str(keep)])
    ctl._playlist_open_chosen(Dialog(str(playlist)), None)
    assert added == [str(new)]
    assert toasts == [("Playlist: 1 added, 1 missing or invalid", False)]


def test_failed_load_preserves_queue_changes_made_while_load_was_running(tmp_path, monkeypatch):
    callbacks = {}
    monkeypatch.setattr(
        SyncAsync, "run",
        staticmethod(lambda _work, done=None, failed=None: callbacks.update(failed=failed)),
    )
    ctl, w, toasts, _ = make_controller(["a.mp4"])
    ctl._playlist_open_chosen(Dialog(str(tmp_path / "x.m3u")), None)
    w.queue.append("added-during-load.mp4")
    callbacks["failed"]("bad playlist")
    assert w.queue == ["a.mp4", "added-during-load.mp4"]
    assert toasts == [("bad playlist", True)]


def test_empty_queue_cannot_be_saved():
    ctl, w, toasts, _ = make_controller([])
    ctl._save_playlist()
    assert toasts == [("Queue is empty", True)]


def test_save_writes_file_and_reports_count(tmp_path):
    dest = tmp_path / "out.m3u"
    ctl, w, toasts, _ = make_controller([str(tmp_path / "a.mp4")])
    ctl._playlist_save_chosen(Dialog(str(dest)), None)
    assert dest.exists()
    assert toasts == [("Playlist saved: out.m3u (1 videos)", False)]


def test_cancelled_save_writes_nothing(tmp_path):
    ctl, w, toasts, _ = make_controller(["a.mp4"])
    ctl._playlist_save_chosen(Dialog(cancel=True), None)
    assert not toasts and not list(tmp_path.iterdir())
