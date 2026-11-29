"""Fast, headless regressions for the desktop house-search debounce (#776)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]


class _Timers:
    def __init__(self):
        self.next_id = 1
        self.callbacks = {}
        self.removed = []

    def timeout_add(self, _delay, callback):
        return self._add(callback, ())

    def idle_add(self, callback, *args):
        return self._add(callback, args)

    def _add(self, callback, args):
        source = self.next_id
        self.next_id += 1
        self.callbacks[source] = (callback, args)
        return source

    def source_remove(self, source):
        self.removed.append(source)
        self.callbacks.pop(source, None)

    def fire(self, source):
        callback, args = self.callbacks.pop(source)
        return callback(*args)


class _Rows:
    def __init__(self):
        self.items = []

    def get_row_at_index(self, index):
        return self.items[index] if index < len(self.items) else None

    def remove(self, row):
        self.items.remove(row)

    def append(self, row):
        self.items.append(row)


class _ActionRow:
    created = 0

    def __init__(self, *, title, subtitle):
        type(self).created += 1
        self.title = title
        self.subtitle = subtitle


class _Async:
    def __init__(self):
        self.jobs = []

    def run(self, work, *, done, failed, **_kwargs):
        self.jobs.append((work, done, failed))


class _Entry:
    def __init__(self):
        self.text = ""

    def get_text(self):
        return self.text


@pytest.fixture
def find_window(monkeypatch):
    timers = _Timers()
    async_jobs = _Async()
    adw = SimpleNamespace(Window=object, ActionRow=_ActionRow)
    gtk = SimpleNamespace()
    glib = SimpleNamespace(timeout_add=timers.timeout_add,
                           idle_add=timers.idle_add,
                           source_remove=timers.source_remove,
                           markup_escape_text=lambda value: value)
    gi = ModuleType("gi")
    gi.require_version = lambda *_args: None
    gi_repository = ModuleType("gi.repository")
    gi_repository.Adw = adw
    gi_repository.GLib = glib
    gi_repository.Gtk = gtk
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", gi_repository)
    monkeypatch.setitem(sys.modules, "find_results", ModuleType("find_results"))
    monkeypatch.setitem(sys.modules, "portal", ModuleType("portal"))
    cast_widgets = ModuleType("cast_widgets")
    cast_widgets.Async = async_jobs
    monkeypatch.setitem(sys.modules, "cast_widgets", cast_widgets)

    spec = importlib.util.spec_from_file_location("_find_ui_under_test", ROOT / "src/find_ui.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    owner = SimpleNamespace(searches=[], _house_search=lambda query: owner.searches.append(query))
    window = object.__new__(module.FindWindow)
    window.owner = owner
    window._module = module
    window.entry = _Entry()
    window.status_updates = []
    window.status = SimpleNamespace(set_text=window.status_updates.append)
    window._timer = 0
    window._ticket = 0
    window._render_source = 0
    window.get_visible = lambda: True
    window.rendered = []
    window._render = lambda data, query: window.rendered.append((data, query))
    return window, owner, timers, async_jobs


def _install_result_rows(window, count, prefix="row"):
    rows = [SimpleNamespace(title=f"{prefix} {i}", subtitle="", key="", can_add=False)
            for i in range(count)]
    window._module.find_results.flatten = lambda _data: rows
    window.list = _Rows()
    window.status = SimpleNamespace(set_text=lambda _text: None)
    window._render = window._module.FindWindow._render.__get__(window)
    return rows


def test_rapid_prefixes_then_clear_cancel_every_pending_debounce(find_window):
    window, owner, timers, _async_jobs = find_window
    for query in ("a", "al", "alp", ""):
        window.entry.text = query
        window._queue_search(window.entry)

    assert timers.removed == [1, 2, 3]
    assert list(timers.callbacks) == [4]
    assert owner.searches == []

    timers.fire(4)
    assert owner.searches == []
    assert window.rendered == [({"groups": []}, "")]


def test_clear_fences_old_response_and_fresh_query_renders_its_own_results(find_window):
    window, owner, timers, async_jobs = find_window

    window.entry.text = "old query"
    window._queue_search(window.entry)
    timers.fire(window._timer)
    old_work, old_done, old_failed = async_jobs.jobs[-1]
    assert old_work() is None
    assert owner.searches == ["old query"]

    window.entry.text = ""
    window._queue_search(window.entry)
    timers.fire(window._timer)
    assert window.rendered == [({"groups": []}, "")]
    assert old_done({"groups": ["stale"]}) is False
    old_failed(RuntimeError("late failure"))
    assert window.rendered == [({"groups": []}, "")]
    assert window.status_updates == ["Searching..."]

    window.entry.text = "fresh query"
    window._queue_search(window.entry)
    timers.fire(window._timer)
    fresh_work, fresh_done, _fresh_failed = async_jobs.jobs[-1]
    assert fresh_work() is None
    fresh_result = {"groups": ["fresh"]}
    fresh_done(fresh_result)
    assert owner.searches == ["old query", "fresh query"]
    assert window.rendered[-1] == (fresh_result, "fresh query")


def test_thousand_result_rows_are_built_in_visible_batches_of_at_most_fifty(find_window):
    window, _owner, timers, _async_jobs = find_window
    rows = _install_result_rows(window, 1000)
    _ActionRow.created = 0

    window._render({"groups": ["large"]}, "large")

    assert _ActionRow.created == 50
    assert [row.title for row in window.list.items] == [row.title for row in rows[:50]]
    assert window._render_source in timers.callbacks
    while window._render_source:
        source = window._render_source
        before = _ActionRow.created
        timers.fire(source)
        assert 0 < _ActionRow.created - before <= 50
    assert len(window.list.items) == 1000


def test_replaced_query_drops_old_batch_without_clobbering_fresh_batch(find_window):
    window, _owner, timers, _async_jobs = find_window
    old_rows = _install_result_rows(window, 120, "old")
    _ActionRow.created = 0
    window._render({"groups": ["old"]}, "old")
    stale_source = window._render_source
    stale_callback, stale_args = timers.callbacks[stale_source]

    window.entry.text = "new"
    window._queue_search(window.entry)
    assert stale_source in timers.removed
    fresh_rows = _install_result_rows(window, 80, "fresh")
    window._render({"groups": ["new"]}, "new")
    fresh_source = window._render_source
    assert [row.title for row in window.list.items] == [row.title for row in fresh_rows[:50]]

    # An idle already dispatched by GLib can still run after source_remove.
    assert stale_callback(*stale_args) is False
    assert [row.title for row in window.list.items] == [row.title for row in fresh_rows[:50]]
    assert window._render_source == fresh_source
    assert old_rows[0].title not in [row.title for row in window.list.items]

    timers.fire(fresh_source)
    assert [row.title for row in window.list.items] == [row.title for row in fresh_rows]
