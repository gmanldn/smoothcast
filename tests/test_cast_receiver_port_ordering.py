"""A transport command after an accepted play is ordered after its LOAD (#2007)."""
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402
import native_youtube  # noqa: E402


def test_command_waits_for_the_pending_load(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    gate, seen = threading.Event(), []

    def slow_load(media, start, **kwargs):
        gate.wait(5)
        port._device = "dev"
        seen.append("load")
        return True

    monkeypatch.setattr(port, "_load", slow_load)
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a, **_kw: (seen.append(a[1]) or True, ""))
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
                        lambda *a, **_kw: (sent.append(a[1:]) or True, ""))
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
                        lambda *a, **_kw: (sent.append(a) or True, ""))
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
                        lambda *args, **_kw: (sent.append(args) or True, ""))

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
    from test_headless_cast_helper_connect import fake_pychromecast

    calls = []
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    # The full fake (with `models`): a guard that let a host through must reach the recorded call.
    monkeypatch.setitem(sys.modules, "pychromecast", fake_pychromecast(lambda *a, **k: calls.append(a)))
    monkeypatch.setitem(sys.modules, "pychromecast.error", SimpleNamespace(NotConnected=OSError))
    for host in ("192.0.2.1", "chromecast.local", "0.0.0.0", "::ffff:192.0.2.1"):
        assert headless_cast_helper.main([
            host + ":8009", "-d", "dev", "cast", "http://127.0.0.1/media.mp4",
        ]) == 1
    assert not calls
    assert "refuses non-loopback" in capsys.readouterr().err


# #5502: one hung receiver call must not hold the room's single control lane for 12 s.

def _settled_port(monkeypatch, reply=(True, "")):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    calls = []

    def command(device, *args, **kwargs):
        calls.append((device, args, kwargs))
        return reply() if callable(reply) else reply

    monkeypatch.setattr(cast_receiver_port.castctl, "command", command)
    return port, calls


def test_transport_timeout_is_shorter_than_the_http_wait_and_the_backend_default():
    import inspect

    import portal_dispatch

    assert portal_dispatch.OWNER_WAIT_SECONDS == 4
    assert 0 < cast_receiver_port.TRANSPORT_TIMEOUT < portal_dispatch.OWNER_WAIT_SECONDS
    backend_default = inspect.signature(cast_receiver_port.castctl.command).parameters["timeout"].default
    assert cast_receiver_port.TRANSPORT_TIMEOUT < backend_default == 12


def test_every_interactive_transport_command_carries_the_short_timeout(monkeypatch):
    port, calls = _settled_port(monkeypatch)
    monkeypatch.setattr(port.clock, "stream_time", lambda position: position)
    assert port.pause() and port.resume() and port.seek(42.0)
    assert port.set_volume(0.5) and port.set_muted(True)
    assert port.stop()
    assert [args[0] for _device, args, _kw in calls] == ["pause", "play", "seek", "volume", "volumemute", "stop"]
    assert all(kw == {"timeout": cast_receiver_port.TRANSPORT_TIMEOUT} for _device, _args, kw in calls)
    assert all(device == "dev" for device, _args, _kw in calls)


def test_a_receiver_that_does_not_answer_in_time_is_a_refusal_not_a_stall(monkeypatch):
    port, calls = _settled_port(monkeypatch, reply=(False, cast_receiver_port.castctl.COMMAND_TIMEOUT_MESSAGE))
    monkeypatch.setattr(port.clock, "stream_time", lambda position: position)
    transported = []
    monkeypatch.setattr(port.clock, "transport", lambda *a: transported.append(a))
    assert port.pause() is False and port.resume() is False and port.seek(10.0) is False
    assert len(calls) == 3  # one bounded attempt each: no blind retry holding the lane
    assert not transported  # an unacknowledged command never moves the local clock


def test_the_next_command_runs_as_soon_as_a_timed_out_one_returns(monkeypatch):
    """The stall seen on the install: a hung play/pause made the seek behind it wait."""
    replies = iter([(False, cast_receiver_port.castctl.COMMAND_TIMEOUT_MESSAGE), (True, "")])
    port, calls = _settled_port(monkeypatch, reply=lambda: next(replies))
    monkeypatch.setattr(port.clock, "stream_time", lambda position: position)
    assert port.pause() is False
    assert port.seek(30.0) is True
    assert [args for _device, args, _kw in calls] == [("pause",), ("seek", "30.0")]


def test_real_castctl_passes_the_short_timeout_down_to_the_backend(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    seen = []

    class Backend:
        def command(self, device, *args, timeout):
            seen.append((device, args, timeout))
            return True, ""

    monkeypatch.setattr(cast_receiver_port.castctl, "_backend", Backend())
    assert port.pause()
    assert seen == [("dev", ("pause",), cast_receiver_port.TRANSPORT_TIMEOUT)]


def test_another_apps_media_is_controlled_with_the_same_short_timeout(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    seen = []

    def own_backend(name):
        assert name == "command"
        return lambda device, *args, **kwargs: seen.append((device, args, kwargs)) or (True, "")

    monkeypatch.setattr(port, "_own_backend", own_backend)
    assert port.control_external("pause") and port.control_external("resume")
    assert seen == [("dev", ("pause",), {"timeout": cast_receiver_port.TRANSPORT_TIMEOUT}),
                    ("dev", ("play",), {"timeout": cast_receiver_port.TRANSPORT_TIMEOUT})]


def test_a_backend_that_raises_is_still_a_refusal_for_external_media(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"

    def boom(*_a, **_kw):
        raise OSError("receiver went away")

    monkeypatch.setattr(port, "_own_backend", lambda name: boom)
    assert port.control_external("pause") is False


def _reserved_port(tmp_path, monkeypatch, target):
    import media_worker_reservation as reservations
    import paths

    claim = reservations.reserve_cast_target(target, root=tmp_path / "reservations")
    monkeypatch.setenv(paths.MEDIA_WORKER_ENV, claim.receipt.worker)
    monkeypatch.setattr(cast_receiver_port.streamer, "_MEDIA_WORKER", claim.receipt.worker)
    monkeypatch.setattr(cast_receiver_port.streamer, "ROOT", paths.hls_cache_dir())
    monkeypatch.setattr(cast_receiver_port, "_scoped_port_created", False)
    return cast_receiver_port.CastReceiverPort("127.0.0.1:8009", reservation=claim)


@pytest.mark.parametrize("route", ["youtube", "recovery"])
def test_reserved_real_port_refuses_unqualified_loads_for_its_own_target(
        tmp_path, monkeypatch, route):
    """The refusal must not depend on the receiver identity having changed (#8273)."""
    import headless_cast_helper as helper

    port = _reserved_port(tmp_path, monkeypatch, "12345678123442348234123456789abc")
    monkeypatch.setattr(helper, "verify_target_uuid", lambda *_: None)
    reached = []

    def record(name):
        return lambda *a, **kw: reached.append(name) or True

    for name in ("_attach", "_connect", "_load", "_load_youtube"):
        monkeypatch.setattr(port, name, record(name))
    if route == "youtube":
        accepted = port.load(native_youtube.item("dQw4w9WgXcQ"))
    else:
        accepted = port.load_recovery("/films/movie.mkv", 30.0, {
            "receiver_session_id": "app-session", "media_session_id": 7,
            "content_id": "http://host/movie-old.m3u8"})
    assert not reached
    assert accepted is False


def test_reserved_real_port_binds_guard_to_hls_helper_and_refuses_retarget(tmp_path, monkeypatch):
    import headless_cast_helper as helper

    target = "12345678123442348234123456789abc"
    port = _reserved_port(tmp_path, monkeypatch, target)
    seen = []
    monkeypatch.setattr(helper, "verify_target_uuid", lambda host, uuid: seen.append((host, uuid)))
    monkeypatch.setattr(port, "_attach", lambda: "TV")
    monkeypatch.setattr(cast_receiver_port.castctl, "set_backend", lambda _: None)
    builders = []
    monkeypatch.setattr(cast_receiver_port.castctl, "set_cast_helper", builders.append)
    assert port._connect() == "TV"
    args = ["-d", "TV", "cast", "http://host/movie.m3u8"]
    assert builders[0](args)[2:] == ["127.0.0.1:8009", "--sc-target-uuid", target, *args]
    assert seen == [("127.0.0.1", target)]
    port._device = "TV"
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a, **kw: (sent.append(a) or True, ""))
    def foreign(*args):
        raise PermissionError("changed target")
    monkeypatch.setattr(helper, "verify_target_uuid", foreign)
    assert not port.pause() and not port.stop()
    assert not port.control_external("stop")
    assert not sent
    assert not port.load(native_youtube.item("dQw4w9WgXcQ"))
