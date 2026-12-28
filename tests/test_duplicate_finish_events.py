"""Queue completion is consumed once while the previous session cleans up (#782)."""
from __future__ import annotations

import pathlib
from types import SimpleNamespace
from unittest import mock

import pytest

import cast_session

_PATCHES: list = []


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    while _PATCHES:
        _PATCHES.pop().stop()


def _completion_controller():
    jobs = []

    class Async:
        @staticmethod
        def run(work, done=None, failed=None, **kwargs):
            jobs.append((work, done, failed, kwargs))

    for name, fake in (
        ("Async", Async),
        ("reliability_metrics", SimpleNamespace(finish_active=lambda *_a: None)),
    ):
        patcher = mock.patch.object(cast_session, name, fake)
        patcher.start()
        _PATCHES.append(patcher)

    class CompletionController(cast_session.SessionMixin):
        def __init__(self):
            pass  # state is assigned by the test, as the window would hold it

    return CompletionController, jobs


class Session:
    def __init__(self, path):
        self.path = path
        self.stops = []

    def stop(self, device, *, send_stop):
        self.stops.append((device, send_stop))
        return True


def test_duplicate_completion_during_cleanup_advances_once_and_later_track_finishes():
    Controller, jobs = _completion_controller()
    host = Controller()
    host.queue = ["A.mkv", "B.mkv", "C.mkv"]
    host.cfg = {"loop": False, "autonext": True, "loop_all": False}
    host.busy = False
    host._closing = False
    session_a = Session("A.mkv")
    host.session = session_a
    host.now_playing = "A.mkv"
    host._finished_handled = False
    host.started = []
    host._device = lambda: "test receiver"
    host._record_watch = lambda *_a: None
    host._stop_monitor = lambda: None
    host._set_levels_hint = lambda *_a: None
    host._refresh_controls = lambda: None
    host._rebuild_queue = lambda: None
    host._notify = lambda *_a: None
    host.toast = lambda *_a, **_kw: None

    def cast_path(path, offset):
        host.started.append((path, offset))
        host.now_playing = str(path)
        host.session = Session(str(path))
        host._finished_handled = False
        host.busy = False

    host._cast_path = cast_path

    # Timer and receiver completion both reach the ordinary completion guard
    # before A's asynchronous cleanup has released the queue.
    host._maybe_finished()
    host._maybe_finished()
    assert host.busy and host.session is None
    assert len(jobs) == 1
    assert host.started == []

    cleanup, done, _failed, _options = jobs.pop(0)
    assert cleanup() is True
    assert session_a.stops == [("test receiver", False)]
    done(True)
    assert host.started == [(pathlib.Path("B.mkv"), 0.0)]
    assert host.now_playing == "B.mkv"
    assert host.session.path == "B.mkv"

    # B receives its own completion normally and advances to C exactly once.
    session_b = host.session
    host._maybe_finished()
    host._maybe_finished()
    assert len(jobs) == 1
    cleanup, done, _failed, _options = jobs.pop(0)
    cleanup()
    assert session_b.stops == [("test receiver", False)]
    done(True)
    assert host.started == [
        (pathlib.Path("B.mkv"), 0.0),
        (pathlib.Path("C.mkv"), 0.0),
    ]
    assert host.now_playing == "C.mkv"
