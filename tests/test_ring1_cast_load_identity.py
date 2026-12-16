"""Deterministic pre-LOAD identity, without real receivers or sleeps."""
from types import SimpleNamespace

import pytest

import receiver_watch as rw
from headless_owner_status import ReceiverStatusMixin
from unittest.mock import Mock

URL = "http://127.0.0.1:5000/movie-new.m3u8"
OLD = "http://127.0.0.1:5000/movie-old.m3u8"


def row(state, content=URL, **extra):
    return {"player_state": state, "content_id": content, **extra}


def armed():
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm("film", generation=7, require_content_identity=True)
    return watch, events


@pytest.mark.parametrize("stale", [OLD, ""])
def test_unidentified_active_status_cannot_own_or_retire_a_preparing_load(stale):
    watch, events = armed()
    watch.feed(row("BUFFERING", stale))
    watch.feed(row("IDLE", stale, idle_reason="ERROR"))
    assert events == []
    assert watch.bind_content(URL, generation=7)
    watch.feed(row("PLAYING", stale))
    watch.feed(row("IDLE", stale, idle_reason="FINISHED"))
    assert events == []
    watch.feed(row("BUFFERING"))
    watch.feed(row("PLAYING"))
    assert watch.feed(row("IDLE", idle_reason="FINISHED")) == rw.WatchEvent(
        rw.FINISHED, "film", generation=7)
    assert len(events) == 1


def test_stale_terminal_for_previous_url_cannot_retire_owned_hls():
    watch, events = armed()
    assert watch.bind_content(URL, generation=7)
    watch.feed(row("BUFFERING"))
    assert watch.feed(row("IDLE", OLD, idle_reason="ERROR")) is None
    assert watch.feed(row("IDLE", OLD, idle_reason="FINISHED")) is None
    assert events == []
    assert watch.feed(row("IDLE", idle_reason="ERROR")).kind == rw.FAILED


@pytest.mark.parametrize("terminal,expected", [
    (row("PLAYING", OLD), rw.LOST),
    (row("IDLE", idle_reason="CANCELLED"), rw.LOST),
    (row("IDLE", idle_reason="FINISHED"), rw.FINISHED),
    (row("IDLE", idle_reason="ERROR"), rw.FAILED),
])
def test_owned_load_still_reports_genuine_outcomes(terminal, expected):
    watch, events = armed()
    assert watch.bind_content(URL, generation=7)
    watch.feed(row("BUFFERING"))
    assert watch.feed(terminal).kind == expected
    assert len(events) == 1


def test_old_load_callback_cannot_rebind_new_generation():
    watch, _ = armed()
    watch.arm("film", generation=8, require_content_identity=True)
    assert not watch.bind_content(OLD, generation=7)
    assert watch.bind_content(URL, generation=8)
    assert not watch.bind_content(OLD, generation=8)
    watch.disarm()
    assert not watch.bind_content(URL, generation=8)


def test_offline_before_confirmation_belongs_to_load_not_status_watcher():
    watch, events = armed()
    for _ in range(4):
        watch.feed(None)
    assert watch.bind_content(URL, generation=7)
    for _ in range(4):
        watch.feed(None)
    assert events == []
    watch.feed(row("BUFFERING"))
    for _ in range(3):
        watch.feed(None)
    assert [event.kind for event in events] == [rw.LOST]


def test_owner_binds_generation_before_load_and_clears_for_native_youtube():
    events, callbacks = [], []
    status = rw.ReceiverStatus(events.append)
    owner = SimpleNamespace(recovery=Mock(), _status=status, _load_generation=7)
    port = SimpleNamespace(bind_hls_identity=callbacks.append)
    ReceiverStatusMixin._arm(owner, "film", port)
    first = callbacks[-1]
    owner._load_generation = 8
    ReceiverStatusMixin._arm(owner, "film", port)
    assert not first(OLD)
    assert callbacks[-1](URL)
    status.watch.feed(row("BUFFERING"))
    assert status.watch.feed(row("IDLE", idle_reason="FINISHED")).generation == 8
    owner._load_generation = 9
    ReceiverStatusMixin._arm(owner, "sc-youtube:abcdefghijk", port)
    assert callbacks[-1] is None
