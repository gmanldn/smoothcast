"""Cancellation is neither a failed tracker nor fresh evidence (Refs #8747)."""
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

import link_acquisition as la
import task_runtime
import tracker_book as tb
import tracker_probe as tp


class Book:
    def __init__(self):
        self.writes = []
        self.on = True

    def chosen_sources(self):
        return tuple(tb.SOURCES)

    def enabled(self):
        return self.on

    def due(self):
        return True

    def due_sources(self):
        return self.chosen_sources()

    def due_for_probe(self, limit):
        return ["https://fixture.example.org/announce"][:limit]

    def ingest(self, *args, **kwargs):
        self.writes.append("ingest")
        return 1

    def note_failed_refresh(self, **kwargs):
        self.writes.append("failure")

    def record_probe(self, *args, **kwargs):
        self.writes.append("probe")


@pytest.mark.parametrize("fail", [False, True])
def test_revoked_feed_does_not_commit_or_retry_mirrors(fail):
    book = Book()
    calls = []

    def fetch(url, limit):
        calls.append(url)
        book.on = False
        if fail:
            raise OSError("cancelled")
        return b"https://fixture.example.org/announce\n"

    assert tb.refresh(fetch, book, cancelled=lambda: not book.on) == -1
    assert len(calls) == 1
    assert book.writes == []


def test_revoked_probe_does_not_record_health(monkeypatch):
    book = Book()

    def probe(fetch, url):
        book.on = False
        return False, 0, 0

    monkeypatch.setattr(tp, "probe", probe)
    assert tp.probe_due(None, book, cancelled=lambda: not book.on) == 0
    assert book.writes == []


def test_revoked_queued_refresh_releases_admission(monkeypatch):
    book = Book()
    active = [True]
    jobs = []
    future = Future()

    def submit(lane, scope, work):
        assert lane == "network"
        jobs.append((scope, work))
        return future

    runtime = SimpleNamespace(scope=task_runtime.Scope, submit=submit)
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    assert tb.refresh_in_background(None, book, active=lambda: active[0])
    active[0] = False
    scope, work = jobs[0]
    future.set_result(work(scope))
    assert book.writes == []
    assert not tb._REFRESH_LOCK.locked()
    assert not tb.refresh_in_background(None, book, active=lambda: active[0])


def test_room_maintenance_refreshes_trackers_without_search(monkeypatch):
    calls = []
    def active():
        return True

    provider = SimpleNamespace(
        magnet_search_available=lambda: True,
        _warm_public_catalogue=lambda policy, **kw: calls.append(("publisher", kw["active"])),
        _refresh_trackers=lambda **kw: calls.append(("trackers", kw["active"])),
    )
    monkeypatch.setattr(la.magnet_sources, "Policy", lambda: SimpleNamespace(read=lambda: {}))
    la.CommandProvider.maintain_public_catalogue(provider, active)
    assert calls == [("publisher", active), ("trackers", active)]
    la.CommandProvider.maintain_public_catalogue(provider, lambda: False)
    assert len(calls) == 2
