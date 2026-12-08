"""A transport command after an accepted play is ordered after its LOAD (#2007)."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402


def test_command_waits_for_the_pending_load(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    gate, seen = threading.Event(), []

    def slow_load(media, start):
        gate.wait(5)
        port._device = "dev"
        seen.append("load")
        return True

    monkeypatch.setattr(port, "_load", slow_load)
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a: (seen.append(a[1]) or True, ""))
    port.begin_load()
    worker = threading.Thread(target=port.load, args=("m",))
    worker.start()
    result = []
    pauser = threading.Thread(target=lambda: result.append(port.pause()))
    pauser.start()
    gate.set()
    worker.join(5)
    pauser.join(5)
    assert result == [True] and seen == ["load", "pause"]


def test_volume_level_is_sent_as_the_whole_percent_castctl_expects(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a: (sent.append(a[1:]) or True, ""))
    assert port.set_volume(0.25) and port.set_volume(1.7)
    assert port.set_volume(float("nan")) is False
    assert sent == [("volume", "25"), ("volume", "100")]


def test_without_a_pending_load_commands_do_not_wait():
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    assert port.pause() is False  # no device yet, answered at once


def test_transport_timeout_does_not_send_to_unsettled_receiver(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    port.begin_load()
    monkeypatch.setattr(cast_receiver_port, "LOAD_SETTLE_TIMEOUT", 0)
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a: (sent.append(a) or True, ""))
    assert port.pause() is False
    assert port.seek(5) is False
    assert port.set_volume(0.5) is False
    assert not sent


def test_idle_close_never_sends_stop_to_a_receiver(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    sent = []
    monkeypatch.setattr(port, "stop", lambda: sent.append("stop"))
    monkeypatch.setattr(cast_receiver_port.castctl, "set_cast_helper", lambda helper: sent.append(helper))
    port.close_idle()
    assert not sent  # a never-connected candidate cannot clear another port's helper

    class Backend:
        def close(self):
            sent.append("close")

    port._backend = Backend()
    port.close_idle()
    assert sent == [None, "close"]


def test_stop_uses_session_verdict_once_without_a_second_wire_command(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *args: (sent.append(args) or True, ""))

    class Session:
        def __init__(self, result):
            self.result = result

        def stop(self, device, *, send_stop):
            sent.append(("session", device, send_stop))
            return self.result

    for accepted in (True, False):
        sent.clear()
        port._session = Session(accepted)
        assert port.stop() is accepted
        assert sent == [("session", "dev", True)]
        assert port._session is None


def test_stop_timeout_does_not_retire_an_inflight_session(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    session = object()
    port._session = session
    monkeypatch.setattr(port, "wait_loaded", lambda timeout=60: False)
    assert port.stop() is False and port._session is session


def test_status_connection_binds_routing_but_never_launches_receiver(monkeypatch):
    from types import SimpleNamespace

    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    sent = []
    port._cast = SimpleNamespace(start_app=lambda *a: sent.append("LAUNCH"))
    port._backend = object()
    monkeypatch.setattr(port, "_attach", lambda: "dev")
    monkeypatch.setattr(cast_receiver_port.castctl, "set_backend",
                        lambda b: sent.append("backend"))
    monkeypatch.setattr(cast_receiver_port.castctl, "set_cast_helper",
                        lambda h: sent.append("helper"))
    assert port.connect() == "dev"
    assert port.connect() == "dev"
    assert sent == ["backend", "helper"]


def test_cast_helper_test_context_refuses_real_destination(monkeypatch, capsys):
    from types import SimpleNamespace
    import headless_cast_helper

    calls = []
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    monkeypatch.setitem(sys.modules, "pychromecast", SimpleNamespace(
        get_chromecast_from_host=lambda *a, **k: calls.append(a)))
    for host in ("192.0.2.1", "chromecast.local", "0.0.0.0", "::ffff:192.0.2.1"):
        assert headless_cast_helper.main([
            host + ":8009", "-d", "dev", "cast", "http://127.0.0.1/media.mp4",
        ]) == 1
    assert not calls
    assert "refuses non-loopback" in capsys.readouterr().err
