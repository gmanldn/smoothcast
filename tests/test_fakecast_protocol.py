"""Loopback CASTV2 integration against the real PyChromecast sender."""
from __future__ import annotations

import time
import uuid
from types import SimpleNamespace

import pychromecast
import pytest

from fakecast import FakeCastReceiver
from fakecast.receiver import NS_HEARTBEAT, NS_MEDIA, NS_RECEIVER
from pychromecast_backend import PyChromecastBackend


def wait_for(predicate, timeout: float = 3.0) -> bool:
    """Poll for *timeout* seconds of running time.

    The receiver and the sender are threads of this process, so while a busy host pauses it they
    cannot answer either. Each poll therefore spends at most 0.1 s of the budget (#7214).
    """
    left, last = timeout, time.monotonic()
    while left > 0:
        if predicate():
            return True
        time.sleep(0.01)
        now = time.monotonic()
        left, last = left - min(now - last, 0.1), now
    return bool(predicate())


def test_a_paused_process_does_not_use_up_the_wait(monkeypatch):
    now, polls = [0.0], []

    def sleep(seconds):
        now[0] += 5.0 if len(polls) == 1 else seconds       # the host stops us once for 5 s

    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", sleep)
    assert wait_for(lambda: polls.append(1) or len(polls) == 4)
    polls.clear()
    assert not wait_for(lambda: polls.append(1)) and now[0] < 15.0      # still bounded


@pytest.mark.parametrize("jitter_seed", [
    pytest.param(None, id="baseline"),
    pytest.param(7, id="jitter-seed-7"),
    pytest.param(29, id="jitter-seed-29"),
])
def test_receiver_accepts_tls_castv2_and_answers_backend_cast_command(jitter_seed):
    with FakeCastReceiver() as receiver:
        if jitter_seed is not None:
            receiver.jitter_commands(seed=jitter_seed, max_ms=20)
        cast = pychromecast.get_chromecast_from_host(
            (
                receiver.host,
                receiver.port,
                uuid.uuid4(),
                "test-model",
                "Loopback Receiver",
            ),
            tries=1,
            retry_wait=0.1,
            timeout=1,
        )
        browser = SimpleNamespace(stop_discovery=lambda: None)

        def discover(*, callback, **_kwargs):
            callback(cast)
            return browser

        backend = PyChromecastBackend(discover=discover)
        updates: list[dict[str, object]] = []
        try:
            devices = backend.scan(timeout=0)
            assert [device.name for device in devices] == ["Loopback Receiver"]
            cast.wait(timeout=2)
            cast.start_app("CC1AD845")
            assert wait_for(lambda: any(
                namespace == NS_RECEIVER and data.get("type") == "LAUNCH"
                for namespace, data in receiver.calls
            ))
            unsubscribe = backend.subscribe("Loopback Receiver", updates.append)
            assert backend.command(
                "Loopback Receiver", "cast", "http://127.0.0.1/movie.mp4",
            )[0]
            assert wait_for(lambda: any(
                namespace == NS_MEDIA and data.get("type") == "LOAD"
                for namespace, data in receiver.calls
            ))
            assert wait_for(lambda: any(
                status.get("player_state") == "PLAYING" for status in updates
            ))
            assert backend.command("Loopback Receiver", "pause", timeout=3)[0]
            assert wait_for(lambda: any(
                namespace == NS_MEDIA and data.get("type") == "PAUSE"
                for namespace, data in receiver.calls
            ))
            assert any(namespace == NS_HEARTBEAT for namespace, _data in receiver.calls)
            assert any(namespace == NS_RECEIVER for namespace, _data in receiver.calls)
            assert wait_for(lambda: any(
                status.get("player_state") == "PAUSED" for status in updates
            ))
            unsubscribe()
        finally:
            backend.close()


def test_repeated_passive_sender_restart_never_launches_or_loads_receiver():
    """A new daemon/backend generation may observe, but never claim HDMI input."""
    with FakeCastReceiver() as receiver:
        for _ in range(3):
            cast = pychromecast.get_chromecast_from_host(
                (receiver.host, receiver.port, uuid.uuid4(), "test-model", "Loopback Receiver"),
                tries=1, retry_wait=0.1, timeout=1,
            )
            def discover(*, callback, **_kwargs):
                callback(cast)
                return SimpleNamespace(stop_discovery=lambda: None)
            backend = PyChromecastBackend(discover=discover)
            try:
                assert backend.scan(timeout=0)
                cast.wait(timeout=2)
                backend.subscribe("Loopback Receiver", lambda status: None)
                backend._refresh_status(str(cast.uuid))
                assert wait_for(lambda: any(ns == NS_RECEIVER and data.get("type") == "GET_STATUS"
                                            for ns, data in receiver.calls))
            finally:
                backend.close()
            assert not [data for ns, data in receiver.calls if data.get("type") in
                        {"LAUNCH", "LOAD", "PLAY", "STOP", "SET_VOLUME"}], receiver.calls
            receiver.calls.clear()


def test_backend_reconnects_and_refreshes_status_after_receiver_reboot():
    with FakeCastReceiver() as receiver:
        cast = pychromecast.get_chromecast_from_host(
            (
                receiver.host,
                receiver.port,
                uuid.uuid4(),
                "test-model",
                "Loopback Receiver",
            ),
            tries=None,
            retry_wait=0.1,
            timeout=1,
        )
        browser = SimpleNamespace(stop_discovery=lambda: None)

        def discover(*, callback, **_kwargs):
            callback(cast)
            return browser

        backend = PyChromecastBackend(discover=discover)
        updates: list[dict[str, object]] = []
        try:
            assert [device.name for device in backend.scan(timeout=0)] == ["Loopback Receiver"]
            cast.wait(timeout=2)
            unsubscribe = backend.subscribe("Loopback Receiver", updates.append)
            assert unsubscribe is not None
            cast.start_app("CC1AD845")
            assert wait_for(lambda: any(
                namespace == NS_RECEIVER and data.get("type") == "LAUNCH"
                for namespace, data in receiver.calls
            ))
            assert wait_for(lambda: any(
                status.get("app_id") == "CC1AD845" for status in updates
            )), "initial receiver status was not observed before the reboot"

            receiver.calls.clear()
            receiver.reboot(delay=0.1)
            assert wait_for(lambda: {} in updates, timeout=3), "disconnect was not published"
            disconnected_at = max(index for index, status in enumerate(updates) if not status)
            assert wait_for(
                lambda: any(
                    status.get("app_id") == "" and status.get("player_state") == "UNKNOWN"
                    for status in updates[disconnected_at + 1:]
                ),
                timeout=15,
            ), "receiver status was not refreshed after the socket reconnected"
            # The cleared UNKNOWN refresh was observed in the updates above; by now a later
            # genuine idle status may have replaced the stored player state.
            info = backend.info("Loopback Receiver") or {}
            assert info.get("player_state") in {"UNKNOWN", "IDLE"}, info
            assert any(namespace == NS_RECEIVER and data.get("type") == "GET_STATUS"
                       for namespace, data in receiver.calls)

            assert not [data for _, data in receiver.calls if data.get("type") in {"LAUNCH", "LOAD"}]

            # The same persistent backend can issue control after reconnection.
            assert backend.command("Loopback Receiver", "volumemute", "true", timeout=3) == (True, "")
            # Mute goes to the receiver namespace (the TV's own mute).
            # The command was accepted above; hosted macOS/Windows runners deliver it to the
            # fake receiver well after Linux does, so allow a generous (still bounded) wait.
            assert wait_for(lambda: any(
                namespace == NS_RECEIVER and data.get("type") == "SET_VOLUME"
                for namespace, data in receiver.calls
            ), timeout=10), (
                f"SET_VOLUME never reached the receiver; calls since reboot="
                f"{receiver.calls[-10:]}; info={backend.info('Loopback Receiver')}"
            )
            unsubscribe()
        finally:
            backend.close()


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.1"])
def test_receiver_refuses_non_loopback_bind(host: str):
    with pytest.raises(ValueError, match="only to loopback"):
        FakeCastReceiver(host=host)


def test_receiver_refuses_unknown_profile():
    with pytest.raises(ValueError, match="unknown receiver profile"):
        FakeCastReceiver(profile="made-up-model")
