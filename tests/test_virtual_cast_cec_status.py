"""Native CASTV2 power/input variation, independent of real HDMI hardware.

Reported CEC state may differ from actual playback. Inject it at the wire
boundary, not into the production watcher. All connections are loopback.
Refs #9758 #9599.
"""
from itertools import product
from types import SimpleNamespace
import uuid

import pychromecast
import pytest

from fakecast import FakeCastReceiver
from fakecast.receiver import NS_MEDIA, NS_RECEIVER
from pychromecast_backend import PyChromecastBackend
import receiver_watch as rw
from test_fakecast_protocol import wait_for
from test_virtual_cast_matrix import READ_ONLY, await_connected


PROFILES = ("chromecast-gen2", "chromecast-with-google-tv")
HISTORIES = {
    "normal": [(True, False)],
    "other_input": [(False, False)],
    "standby": [(True, True)],
    "restored": [(False, True), (True, False)],
}
APP = "CC1AD845"
CONTENT = "http://127.0.0.1/synthetic-cec.mp4"
SESSION = "fixture-receiver-session"
WAIT = 30.0


class CecStatusReceiver(FakeCastReceiver):
    """Change only the reported receiver flags, not simulated playback."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.reported_power = (True, False)

    def _send(self, client, request, namespace, data):
        if namespace == NS_RECEIVER and data.get("type") == "RECEIVER_STATUS":
            with self._lock:
                active, standby = self.reported_power
            status = dict(data["status"], isActiveInput=active, isStandBy=standby)
            # A real Cast app session is a string; make the recovery guard
            # exercise that identity rather than the fake's default integer.
            status["applications"] = [
                dict(app, sessionId=SESSION) for app in status["applications"]
            ]
            data = dict(data, status=status)
        super()._send(client, request, namespace, data)


@pytest.mark.parametrize("profile,history,reason",
                         list(product(PROFILES, HISTORIES, ("FINISHED", "ERROR"))))
def test_power_reports_do_not_take_over_or_finish_playback(profile, history, reason):
    with CecStatusReceiver(profile=profile, advertise=False) as receiver:
        with receiver._lock:
            receiver._app_id = APP
            receiver._media_state = "PLAYING"
            receiver._content_id = CONTENT
            receiver._current_time = 37.25
            receiver._duration = 180.0
        identifier = uuid.uuid4()
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, identifier, profile, "CEC fixture"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates, events = [], []
        watch = rw.ReceiverWatch(events.append)
        unsubscribe = None

        def observe(status):
            watch.feed(status)
            updates.append(status)

        def active_at(status, position):
            return (status.get("app_id") == APP
                    and status.get("receiver_session_id") == SESSION
                    and status.get("content_id") == CONTENT
                    and status.get("player_state") == "PLAYING"
                    and status.get("current_time") == position)

        def flags(status, active, standby):
            return (status.get("is_active_input") is active
                    and status.get("is_stand_by") is standby)

        try:
            assert backend.scan(timeout=0)
            await_connected(cast)
            unsubscribe = backend.subscribe("CEC fixture", observe)
            assert unsubscribe is not None
            backend._refresh_status(str(identifier))
            assert wait_for(lambda: any(active_at(s, 37.25) for s in updates), WAIT), updates
            watch.arm("fixture", generation=41, require_content_identity=True)
            assert watch.bind_content(CONTENT, generation=41)

            with receiver._lock:
                receiver._current_time = 38.5
            before = len(updates)
            backend._refresh_status(str(identifier))
            assert wait_for(lambda: any(active_at(s, 38.5) for s in updates[before:]), WAIT)

            for active, standby in HISTORIES[history]:
                with receiver._lock:
                    receiver.reported_power = active, standby
                before = len(updates)
                cast.socket_client.receiver_controller.update_status()
                assert wait_for(lambda active=active, standby=standby, before=before: any(
                    active_at(s, 38.5) and flags(s, active, standby)
                    for s in updates[before:]), WAIT), updates[before:]
                assert not events and watch.item == "fixture"

            # An unsolicited terminal report follows the power change.
            # Keep the underlying simulated transport active to detect any
            # accidental outgoing STOP/LOAD/SEEK, independent of telemetry.
            terminal = dict(receiver._media_status(reason), playerState="IDLE")
            receiver.emit_media_status(terminal)
            assert wait_for(lambda: bool(events), WAIT), updates
            assert len(events) == 1
            event = events[0]
            away = history in ("other_input", "standby")
            expected = rw.FAILED if reason == "ERROR" else rw.LOST if away else rw.FINISHED
            assert event.kind == expected and event.generation == 41
            if reason == "FINISHED" and away:
                assert event.allow_recovery is False
            if reason == "ERROR":
                assert event.tv_away is away
                if away:
                    assert event.recovery is None
                else:
                    assert event.recovery is not None
                    assert event.recovery.elapsed == 38.5
                    assert event.recovery.guard()["receiver_session_id"] == SESSION

            # A repeated terminal packet cannot produce a second outcome.
            before = len(updates)
            receiver.emit_media_status(terminal)
            assert wait_for(lambda: any(
                s.get("player_state") == "IDLE" and s.get("idle_reason") == reason
                for s in updates[before:]), WAIT)
            assert events == [event] and watch.item is None
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()
        assert wait_for(lambda: not receiver._clients, WAIT)
        with receiver._lock:
            calls = {(ns, data.get("type")) for ns, data in receiver.calls}
            assert receiver._app_id == APP and receiver._media_state == "PLAYING"
            assert receiver._content_id == CONTENT and receiver._current_time == 38.5
        assert (NS_RECEIVER, "GET_STATUS") in calls and (NS_MEDIA, "GET_STATUS") in calls
        assert calls <= READ_ONLY, calls - READ_ONLY
