"""Transcode lifecycle activity events (#822)."""
from __future__ import annotations

import time

import pytest

import streamer


def test_attempt_outcomes_map_to_a_controlled_vocabulary():
    assert streamer._transcode_outcome_event("started") == ("transcode_start", "started")
    assert streamer._transcode_outcome_event("stalled-retry-software") == (
        "transcode_failure", "stalled")
    assert streamer._transcode_outcome_event("failed") == ("transcode_failure", "failed")


def test_end_attempt_records_only_a_controlled_result(monkeypatch):
    recorded = []
    monkeypatch.setattr(streamer, "_record_transcode_event",
                        lambda *args, **kwargs: recorded.append((args, kwargs)))
    session = streamer.Session()
    session._attempt = None
    session._attempt_started = 0.0

    session._end_attempt("started", "software encode")
    session._end_attempt("failed", "receiver did not accept the stream: http://192.168.1.5/x")
    session._end_attempt("stalled-retry-software", "no media segments within 15s")

    assert recorded == [
        (("transcode_start", "started"), {"duration_ms": 0}),
        (("transcode_failure", "failed"), {"duration_ms": 0}),
        (("transcode_failure", "stalled"), {"duration_ms": 0}),
    ]


def test_record_transcode_event_is_bounded_and_never_raises(monkeypatch):
    import install_store

    seen = []
    monkeypatch.setattr(install_store, "record_event",
                        lambda event_type, details=None: seen.append((event_type, details)) or True)
    streamer._record_transcode_event("transcode_start", "started", duration_ms=42)
    streamer._record_transcode_event("transcode_failure", "failed")
    assert seen == [("transcode_start", {"result": "started", "duration_ms": 42}),
                    ("transcode_failure", {"result": "failed"})]

    def boom(*_args, **_kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(install_store, "record_event", boom)
    streamer._record_transcode_event("transcode_failure", "failed")  # must not raise


def test_stop_records_transcode_stop_for_a_transcode_session(monkeypatch, tmp_path):
    recorded = []
    monkeypatch.setattr(streamer, "_record_transcode_event",
                        lambda *args, **kwargs: recorded.append((args, kwargs)))
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", lambda: None)

    session = streamer.Session()
    session.state = streamer.SessionState(
        file="film.mkv", mode="transcode", offset=0, duration=60,
        device="TV", title="Film", started_at=time.time())
    session.stop("TV", send_stop=False)

    assert recorded == [(("transcode_stop", "stopped"), {"duration_ms": pytest.approx(0, abs=5000)})]


def test_stop_records_nothing_without_a_transcode_session(monkeypatch, tmp_path):
    recorded = []
    monkeypatch.setattr(streamer, "_record_transcode_event",
                        lambda *args, **kwargs: recorded.append((args, kwargs)))
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", lambda: None)

    session = streamer.Session()
    session.state = streamer.SessionState(
        file="film.mkv", mode="direct", offset=0, duration=60, device="TV", title="Film")
    session.stop("TV", send_stop=False)

    assert recorded == []
