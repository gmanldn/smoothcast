"""A transport command after an accepted play is ordered after its LOAD (#2007)."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402


def test_command_waits_for_the_pending_load(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    gate, seen = threading.Event(), []

    def slow_load(media):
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
