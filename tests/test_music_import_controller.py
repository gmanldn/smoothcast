"""MusicImportController scan lifecycle and result handling without GTK (#691)."""
from __future__ import annotations

import ast
import pathlib
import threading
from types import SimpleNamespace

import music_import

SRC = pathlib.Path(__file__).parents[1] / "src" / "music_import_ui.py"


class Widget:
    def __init__(self):
        self.text, self.visible, self.fraction, self.pulses = "", None, None, 0

    def set_text(self, t):
        self.text = t

    def set_visible(self, v):
        self.visible = v

    def set_fraction(self, f):
        self.fraction = f

    def pulse(self):
        self.pulses += 1


def make():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    ns = {"Path": pathlib.Path, "threading": threading, "music_import": music_import,
          "streamer": SimpleNamespace(MediaInfo=object, AUDIO_EXTS=(), MEDIA_EXTS=()),
          "Gtk": None, "Adw": None, "Gio": None, "GLib": None, "Gdk": None}
    exec(compile(ast.fix_missing_locations(ast.Module([cls], [])), str(SRC), "exec"), ns)  # noqa: S102
    toasts, enqueued = [], []
    w = SimpleNamespace(
        _closing=False, _media_cache={}, queue_durations={},
        _music_scan_status=Widget(), _music_scan_label=Widget(), _music_scan_bar=Widget(),
        toast=lambda m, error=False: toasts.append((m, error)),
        _enqueue=lambda items: enqueued.append(items),
    )
    ctl = ns["MusicImportController"](w)
    for name in ("_finish_music_import", "_accept_music_import", "_cancel_music_import",
                 "_show_music_import_preview", "_start_music_import"):
        setattr(w, name, getattr(ctl, name))
    return ctl, w, toasts, enqueued


def result(paths=(), visited=0, skipped=0, truncated=False, cancelled=False):
    return music_import.Discovery(tuple(paths), visited, skipped, truncated, cancelled)


def test_empty_drop_is_refused_with_a_hint():
    ctl, w, toasts, _ = make()
    files = SimpleNamespace(get_files=lambda: [SimpleNamespace(get_path=lambda: None)])
    assert ctl._drop_queue_media(None, files, 0, 0) is False
    assert toasts and toasts[0][1] is True


def test_progress_from_a_stale_scan_is_ignored():
    ctl, w, *_ = make()
    w._music_scan_generation = 2
    ctl._show_music_import_progress(1, 50)
    assert w._music_scan_label.text == "" and w._music_scan_bar.pulses == 0
    ctl._show_music_import_progress(2, 1234)
    assert "1,234" in w._music_scan_label.text and w._music_scan_bar.pulses == 1


def test_tag_progress_fraction_guards_zero_total():
    ctl, w, *_ = make()
    w._music_scan_generation = 1
    ctl._show_music_tag_progress(1, 0, 0)
    assert w._music_scan_bar.fraction == 0
    ctl._show_music_tag_progress(1, 5, 10)
    assert w._music_scan_bar.fraction == 0.5


def test_stale_finish_does_not_hide_the_current_scan_status():
    ctl, w, *_ = make()
    w._music_scan_generation = 3
    w._music_scan_cancel = threading.Event()
    assert ctl._finish_music_import(2) is False
    assert w._music_scan_status.visible is None and w._music_scan_cancel is not None
    assert ctl._finish_music_import(3) is True
    assert w._music_scan_status.visible is False and w._music_scan_cancel is None


def test_stale_done_and_failed_do_nothing():
    ctl, w, toasts, enq = make()
    w._music_scan_generation = 5
    ctl._music_import_done(4, result(["a.mp3"]), {}, False)
    ctl._music_import_failed(4, "boom")
    assert not toasts and not enq


def test_done_enqueues_without_preview_and_reports_skips():
    ctl, w, toasts, enq = make()
    w._music_scan_generation = 1
    ctl._music_import_done(1, result(["a.mp3", "b.mp3"], skipped=3), {}, False)
    assert enq == [["a.mp3", "b.mp3"]]
    assert toasts == [("Imported 2; skipped 3 unsupported or unreadable items", False)]


def test_preview_order_routes_to_preview_not_queue():
    ctl, w, toasts, enq = make()
    shown = []
    ctl._show_music_import_preview = lambda *a: shown.append(a)  # methods here take the controller as `w`
    w._music_scan_generation = 1
    ctl._music_import_done(1, result(["a.mp3"]), {}, True)
    assert shown and not enq


def test_outcome_messages():
    ctl, w, toasts, _ = make()
    ctl._accept_music_import([], result(cancelled=True, visited=1500), {})
    ctl._accept_music_import(["a"], result(["a"], truncated=True), {})
    ctl._accept_music_import([], result(), {})
    assert toasts == [("Import cancelled after 1,500 entries", False),
                      ("Import capped at 1 items; choose a smaller folder", False),
                      ("No supported media files found", True)]


def test_failure_toast_for_current_scan():
    ctl, w, toasts, _ = make()
    w._music_scan_generation = 1
    ctl._music_import_failed(1, "disk gone")
    assert toasts == [("Music import failed: disk gone", True)]


def test_cancel_sets_event_and_says_stopping():
    ctl, w, *_ = make()
    w._music_scan_cancel = threading.Event()
    ctl._cancel_music_import()
    assert w._music_scan_cancel.is_set() and "Stopping" in w._music_scan_label.text
    ctl2, w2, *_ = make()
    ctl2._cancel_music_import()  # no scan running: no error
