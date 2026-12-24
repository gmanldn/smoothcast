"""#8996: a TV that could not be reached is not a TV that rejected the LOAD.

Fake receivers and clocks only. The helper may repeat the connection once, never a
LOAD, and a Stop or newer play ends it with its process.
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_connect_retry
import cast_receiver_port
import headless_cast_helper
import streamer

ARGS = ["127.0.0.1:8009", "-d", "TV", "cast", "http://host/movie.m3u8"]


class Down(Exception):
    pass


class Helper:
    """Fake PyChromecast: each connection attempt follows the next entry of ``waits``."""

    def __init__(self, monkeypatch, waits, reply="MEDIA_STATUS", attempt_s=0.0):
        self.now = 0.0
        self.events = []
        self.deadlines = []
        plan = iter(waits)

        def build(*_args, **_kwargs):
            ok = next(plan)
            self.events.append("connect")

            def wait(timeout):
                self.now += attempt_s
                if not ok:
                    raise TimeoutError(f"Execution of wait timed out after {timeout:g} s.")

            def play(*_a, callback_function, **_kw):
                self.events.append("load")
                callback_function(True, {"type": reply})

            return SimpleNamespace(
                wait=wait, disconnect=lambda timeout: self.events.append("disconnect"),
                start_app=lambda *_a: self.events.append("app"),
                media_controller=SimpleNamespace(play_media=play,
                                                 block_until_active=lambda **kw: None))

        retry = cast_connect_retry.retry_while_connecting

        def recorded(call, **kwargs):
            self.deadlines.append(kwargs.get("deadline_s"))
            return retry(call, **kwargs)

        clock = SimpleNamespace(monotonic=lambda: self.now,
                                sleep=lambda s: setattr(self, "now", self.now + s))
        monkeypatch.delenv(headless_cast_helper.paths.MEDIA_WORKER_ENV, raising=False)
        monkeypatch.setattr(cast_connect_retry, "time", clock)
        monkeypatch.setattr(headless_cast_helper, "retry_while_connecting", recorded)
        monkeypatch.setitem(sys.modules, "pychromecast",
                            SimpleNamespace(get_chromecast_from_host=build))
        monkeypatch.setitem(sys.modules, "pychromecast.error", SimpleNamespace(NotConnected=Down))


def test_one_failed_connection_is_retried_and_loads_exactly_once(monkeypatch, capsys):
    fake = Helper(monkeypatch, [False, True])
    assert headless_cast_helper.main(ARGS) == 0
    assert fake.events == ["connect", "disconnect", "connect", "app", "load"]
    assert cast_connect_retry.CONNECT_FAILED_MARK not in capsys.readouterr().err


def test_two_failed_connections_give_up_marked_without_touching_the_app(monkeypatch, capsys):
    fake = Helper(monkeypatch, [False, False, True])
    assert headless_cast_helper.main(ARGS) == 1
    assert fake.events == ["connect", "disconnect", "connect", "disconnect"]
    # The streamer keeps only the tail of the helper's output.
    assert capsys.readouterr().err.rstrip().endswith(cast_connect_retry.CONNECT_FAILED_MARK)


def test_a_refused_load_is_neither_resent_nor_called_a_connection_failure(monkeypatch, capsys):
    fake = Helper(monkeypatch, [True, True], reply="LOAD_FAILED")
    assert headless_cast_helper.main(ARGS) == 1
    assert fake.events == ["connect", "app", "load"]
    err = capsys.readouterr().err
    assert "receiver refused the LOAD" in err
    assert cast_connect_retry.CONNECT_FAILED_MARK not in err


@pytest.mark.parametrize("waits,attempt_s,expected", [
    ([True], 5.0, 20.0),
    ([False, True], 5.0, 14.5),   # 5 s attempt plus the 0.5 s pause
    ([False, True], 10.0, 9.5),
])
def test_the_retry_spends_from_the_start_up_budget(monkeypatch, waits, attempt_s, expected):
    fake = Helper(monkeypatch, waits, attempt_s=attempt_s)
    assert headless_cast_helper.main(ARGS) == 0
    assert fake.deadlines == [expected]


def test_a_slow_first_failure_is_not_retried(monkeypatch, capsys):
    """An unanswered device probe can hold the constructor for most of the window."""
    fake = Helper(monkeypatch, [False, True], attempt_s=35.0)
    assert headless_cast_helper.main(ARGS) == 1
    assert fake.events == ["connect", "disconnect"]
    assert capsys.readouterr().err.rstrip().endswith(cast_connect_retry.CONNECT_FAILED_MARK)


@pytest.mark.parametrize("last_line,unreachable", [
    (f"headless cast helper failed: timed out {cast_connect_retry.CONNECT_FAILED_MARK}", True),
    ("headless cast helper failed: receiver refused the LOAD (LOAD_FAILED)", False),
])
def test_the_mark_survives_the_streamers_helper_output_tail(last_line, unreachable):
    transcript = "[TV(127.0.0.1):8009] Failed to connect. No retries.\n" * 12 + last_line
    caster = subprocess.Popen(
        [sys.executable, "-c", "import sys; print(sys.argv[1]); sys.exit(1)", transcript],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    session = streamer.Session.__new__(streamer.Session)
    session.caster, session._helper_output = caster, streamer._HelperOutput(caster)
    try:
        caster.wait(timeout=10)
        with pytest.raises(streamer.StreamPreparationError) as raised:
            session._confirm_receiver("TV", lambda info: False, time.monotonic() + 5, 0.1, None)
    finally:
        caster.stdout.close()
    assert cast_receiver_port._is_connection_failure(raised.value) is unreachable


def test_stopping_the_helper_ends_the_retry_with_no_further_connection():
    """The streamer ends a stopped or superseded LOAD by terminating this process."""
    pytest.importorskip("pychromecast")
    server = socket.create_server(("127.0.0.1", 0))   # accepts, never answers
    server.settimeout(20)
    accepted = []
    process = subprocess.Popen(
        [sys.executable, headless_cast_helper.__file__, f"127.0.0.1:{server.getsockname()[1]}",
         "-d", "TV", "cast", "http://127.0.0.1:9/movie.mp4"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})   # the test HOME hides user site
    try:
        accepted.append(server.accept()[0])
        streamer._terminate(process)
        assert process.poll() is not None
        server.settimeout(cast_connect_retry.CONNECT_RETRY_PAUSE_S * 2)
        with pytest.raises(TimeoutError):
            server.accept()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        for connection in accepted:
            connection.close()
        server.close()


# -- the port's log code ----------------------------------------------------
def _port_codes(monkeypatch, *, connect=None, error=None, cancel=None):
    codes = []

    class Session:
        def start_transcode(self, *args, **kwargs):
            if cancel is not None:
                cancel.set()
            raise error

        def stop(self, device, *, send_stop=True):
            return True

    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1", session_factory=Session)

    def attach():
        if connect is not None:
            raise connect
        return "TV"

    monkeypatch.setattr(port, "_connect", attach)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path: object())
    monkeypatch.setattr(cast_receiver_port.error_log, "log",
                        lambda *a, **k: codes.append(k.get("code")))
    monkeypatch.setattr(cast_receiver_port.reliability_metrics, "append", lambda *a, **k: None)
    assert port.load("film.mp4") is False
    return codes


def _failed(code, detail=None):
    return streamer.StreamPreparationError("Failed.", detail=detail, code=code)


MARKED = f"headless cast helper failed: timed out {cast_connect_retry.CONNECT_FAILED_MARK}"


@pytest.mark.parametrize("error", [
    _failed("cast.receiver_offline"),
    _failed("cast.command_failed", MARKED),
])
def test_no_connection_at_load_has_its_own_code(monkeypatch, error):
    assert _port_codes(monkeypatch, error=error) == ["cast.load_unreachable"]


def test_a_failed_attach_has_the_connection_code(monkeypatch):
    assert _port_codes(monkeypatch, connect=OSError("no answer")) == ["cast.load_unreachable"]


@pytest.mark.parametrize("error", [
    _failed("cast.command_failed", "headless cast helper failed: receiver refused the LOAD"),
    _failed("cast.command_failed"),
    _failed("cast.status_unavailable"),
    _failed("cast.playback_unconfirmed"),
    RuntimeError("encoder refused"),
])
def test_other_failures_keep_the_backend_code(monkeypatch, error):
    assert _port_codes(monkeypatch, error=error) == ["cast.backend_failure"]


def test_a_refused_identity_is_not_a_connection_failure(monkeypatch):
    refused = PermissionError("receiver reservation changed")
    assert _port_codes(monkeypatch, connect=refused) == ["cast.backend_failure"]
