"""Stop reaches the receiver before slow local teardown (#5575)."""
from __future__ import annotations

import subprocess
from unittest import mock

import pytest

import streamer


class Proc:
    """Popen-shaped fake; time advances only when a caller waits for an exit."""
    def __init__(self, name, events, clock, cost=0.0):
        self.name, self.events, self.clock, self.cost = name, events, clock, cost
        self.exit_at = None

    def poll(self):
        return 0 if self.exit_at is not None and self.clock[0] >= self.exit_at else None

    def terminate(self):
        self.events.append(f"terminate:{self.name}")
        # Windows Popen.terminate is itself forceful (TerminateProcess).
        # Model its repeated fallback as an immediate exit, as with kill().
        self.exit_at = (self.clock[0] if self.exit_at is not None else self.clock[0] + self.cost)

    def kill(self):
        self.events.append(f"kill:{self.name}")
        self.exit_at = self.clock[0]

    def wait(self, timeout=None):
        self.events.append(f"wait:{self.name}")
        assert self.exit_at is not None, "wait before signal"
        remaining = max(0.0, self.exit_at - self.clock[0])
        if timeout is not None and remaining > timeout:
            self.clock[0] += timeout
            raise subprocess.TimeoutExpired(self.name, timeout)
        self.clock[0] += remaining
        return 0


def make_session(tmp_path, monkeypatch, events, clock, cost=1.0, stop=None, running=("caster", "ffmpeg", "server")):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", lambda: events.append("clear"))
    monkeypatch.setattr(streamer, "_terminate_pid", mock.Mock())

    # Keep the actual process signalling and shared-deadline wait implementation.
    # Only this module's clock is replaced; no real processes or sleeping.
    fake_time = mock.Mock(wraps=streamer.time)
    fake_time.monotonic.side_effect = lambda: clock[0]
    monkeypatch.setattr(streamer, "time", fake_time)

    def send_stop(device):
        events.append("receiver_stop")
        clock.append(clock[0])  # time at which the receiver was contacted
        if stop is not None:
            return stop()
        return True, "ok"

    monkeypatch.setattr(streamer.castctl, "stop", send_stop)
    session = streamer.Session()
    session.state = streamer.SessionState(file="f.mp4", mode="direct", offset=0, duration=60,
                                          device="TV", title="F")
    session._playlist_name = "unmanaged.m3u8"
    session._segment_pattern = "unused-*.ts"
    session._stop_sampler = mock.Mock()
    for name in running:
        setattr(session, name, Proc(name, events, clock, cost if name != "caster" else 0.0))
    return session


def test_receiver_stop_is_sent_before_encoder_and_server_teardown(tmp_path, monkeypatch):
    events, clock = [], [0.0]
    session = make_session(tmp_path, monkeypatch, events, clock, cost=1.0)
    assert session.stop("TV") is True
    assert events.index("receiver_stop") < events.index("terminate:ffmpeg")
    assert events.index("receiver_stop") < events.index("terminate:server")
    # A still-running load helper is ended first so it cannot re-load after STOP.
    assert events.index("terminate:caster") < events.index("receiver_stop")
    assert clock[1] == 0.0, "time to receiver STOP must not include 2 s of local teardown"
    assert max(events.index("terminate:ffmpeg"), events.index("terminate:server")) < min(
        events.index("wait:ffmpeg"), events.index("wait:server"))
    assert clock[0] == 1.0  # both children exit in parallel, not two serial seconds


def test_no_receiver_contact_without_send_stop(tmp_path, monkeypatch):
    events, clock = [], [0.0]
    session = make_session(tmp_path, monkeypatch, events, clock)
    assert session.stop("TV", send_stop=False) is False
    assert "receiver_stop" not in events
    assert {"terminate:ffmpeg", "terminate:server", "clear"} <= set(events)


def test_receiver_stop_failure_still_tears_down_everything_and_propagates(tmp_path, monkeypatch):
    events, clock = [], [0.0]

    def boom():
        raise OSError("receiver unreachable")

    session = make_session(tmp_path, monkeypatch, events, clock, stop=boom)
    with pytest.raises(OSError, match="receiver unreachable"):
        session.stop("TV")
    for step in ("terminate:caster", "terminate:ffmpeg", "terminate:server", "clear"):
        assert step in events
    assert session.ffmpeg is None and session.server is None and session.caster is None
    assert session.state is None


def test_failed_receiver_result_is_still_reported_false(tmp_path, monkeypatch):
    events, clock = [], [0.0]
    session = make_session(tmp_path, monkeypatch, events, clock, stop=lambda: (False, "offline"))
    assert session.stop("TV") is False
    assert "terminate:server" in events


def test_parallel_teardown_escalates_stubborn_helpers_after_shared_grace(tmp_path, monkeypatch):
    events, clock = [], [0.0]
    session = make_session(tmp_path, monkeypatch, events, clock, cost=10.0)
    assert session.stop("TV") is True
    assert clock[1] == 0.0
    assert clock[0] == 4.0
    assert max(events.index("terminate:ffmpeg"), events.index("terminate:server")) < min(
        events.index("wait:ffmpeg"), events.index("wait:server"))
    for name in ("ffmpeg", "server"):
        if hasattr(streamer.signal, "SIGKILL"):
            assert events.count(f"kill:{name}") == 1
        else:
            assert events.count(f"terminate:{name}") == 2
        assert events.count(f"wait:{name}") == 2  # graceful wait and final reap
    assert session.ffmpeg is None and session.server is None
    assert session.state is None
