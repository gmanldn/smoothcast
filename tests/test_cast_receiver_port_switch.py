"""Switching media retires the previous stream before the next starts (#3369).

``streamer.Session.stop`` clears shared HLS state (server, segments, playlist, session
record), so the desktop (cast_session) stops the old session first. Stopping it after
the new start reset the new stream: measured as ConnectionResetError on the fake's
fetch of the second item.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402


class Session:
    def __init__(self, log, name, fail=False):
        self.log, self.name, self.fail = log, name, fail

    def start_transcode(self, *args, **kwargs):
        self.log.append(("start", self.name))
        if self.fail:
            raise RuntimeError("encoder refused")

    def stop(self, device, *, send_stop=True):
        self.log.append(("stop", self.name, send_stop))


def port_with(monkeypatch, plan):
    log, names = [], iter(plan)
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1", session_factory=lambda: Session(log, *next(names)))
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path: object())
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    return port, log


def test_the_previous_stream_stops_before_the_next_starts(monkeypatch):
    port, log = port_with(monkeypatch, [("one",), ("two",)])
    assert port.load("a.wav") and port.load("b.wav")
    assert log == [("start", "one"), ("stop", "one", False), ("start", "two")]
    assert port._session.name == "two"


def test_unreadable_media_keeps_the_current_stream(monkeypatch):
    port, log = port_with(monkeypatch, [("one",)])
    assert port.load("a.wav")

    def refuse(path):
        raise OSError("not media")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", refuse)
    assert port.load("bad.txt") is False
    assert log == [("start", "one")] and port._session.name == "one"


def test_a_failed_start_leaves_no_stale_session(monkeypatch):
    port, log = port_with(monkeypatch, [("one",), ("two", True)])
    assert port.load("a.wav")
    assert port.load("b.wav") is False
    assert log == [("start", "one"), ("stop", "one", False), ("start", "two"),
                   ("stop", "two", False)]
    assert port._session is None
    assert port.wait_loaded(0)


def test_failed_initial_start_retires_candidate_without_remote_stop(monkeypatch):
    port, log = port_with(monkeypatch, [("one", True)])
    assert port.load("a.wav") is False
    assert log == [("start", "one"), ("stop", "one", False)]
    assert port._session is None and port.wait_loaded(0)


def test_session_factory_failure_does_not_clean_up_a_nonexistent_candidate(monkeypatch):
    port, log = port_with(monkeypatch, [])

    def fail():
        raise OSError("cannot allocate session")

    port._session_factory = fail
    assert port.load("a.wav") is False
    assert log == [] and port._session is None and port.wait_loaded(0)
