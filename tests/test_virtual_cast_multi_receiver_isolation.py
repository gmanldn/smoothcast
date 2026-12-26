"""Conflicting Cast endpoints: real TLS sender, shared name and media identity.

Independent endpoints simulate inconsistent member/group telemetry without
claiming to implement the Cast group protocol. No real LAN or hardware.
Refs #9850 #9599.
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


NAME = "Shared speaker name"
CONTENT = "http://127.0.0.1/synthetic-group-audio.mp3"
APP = "CC1AD845"
WAIT = 30.0


def seed_receiver(receiver, state, position):
    with receiver._lock:
        receiver._app_id = APP
        receiver._media_state = state
        receiver._content_id = CONTENT
        receiver._current_time = position
        receiver._duration = 180.0


def connect(receiver, identifier):
    return pychromecast.get_chromecast_from_host(
        (receiver.host, receiver.port, identifier, receiver.profile, NAME),
        tries=None, retry_wait=.1, timeout=1,
    )


def matches(status, state, position):
    return (status.get("app_id") == APP
            and status.get("content_id") == CONTENT
            and status.get("player_state") == state
            and status.get("current_time") == position)


@pytest.mark.parametrize("state,peer_fault", list(product(
    ("PLAYING", "PAUSED"), ("FINISHED", "ERROR", "reboot"))))
def test_duplicate_name_endpoints_never_share_playback_outcomes(state, peer_fault):
    with FakeCastReceiver(profile="chromecast-gen2", advertise=False) as selected, \
            FakeCastReceiver(profile="nest-hub", advertise=False) as peer:
        seed_receiver(selected, state, 37.25)
        seed_receiver(peer, "PLAYING", 95.5)
        selected_id, peer_id = uuid.uuid4(), uuid.uuid4()
        selected_cast, peer_cast = connect(selected, selected_id), connect(peer, peer_id)

        def discover(*, callback, **_kwargs):
            callback(selected_cast)
            callback(peer_cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        selected_updates, peer_updates, events = [], [], []
        watch = rw.ReceiverWatch(events.append)
        unsubscribe_selected = unsubscribe_peer = None

        def observe_selected(status):
            watch.feed(status)
            selected_updates.append(status)

        try:
            devices = backend.scan(timeout=0)
            assert {device.uuid for device in devices} == {str(selected_id), str(peer_id)}
            assert {device.name for device in devices} == {NAME}
            assert {device.port for device in devices} == {selected.port, peer.port}
            await_connected(selected_cast)
            await_connected(peer_cast)
            # Ambiguous labels and shared loopback host must never select a target.
            for ambiguous in (NAME, selected.host):
                assert backend.subscribe(ambiguous, lambda status: None) is None
                assert backend.info(ambiguous) is None
                ok, error = backend.command(ambiguous, "stop")
                assert not ok and "Several" in error

            unsubscribe_selected = backend.subscribe(str(selected_id), observe_selected)
            unsubscribe_peer = backend.subscribe(str(peer_id), peer_updates.append)
            assert unsubscribe_selected is not None and unsubscribe_peer is not None
            backend._refresh_status(str(selected_id))
            backend._refresh_status(str(peer_id))
            assert wait_for(lambda: any(matches(s, state, 37.25) for s in selected_updates), WAIT)
            assert wait_for(lambda: any(matches(s, "PLAYING", 95.5) for s in peer_updates), WAIT)

            watch.arm("fixture", generation=81, require_content_identity=True)
            assert watch.bind_content(CONTENT, generation=81)
            before = len(selected_updates)
            seed_receiver(selected, state, 38.5)
            backend._refresh_status(str(selected_id))
            assert wait_for(lambda: any(matches(s, state, 38.5)
                                       for s in selected_updates[before:]), WAIT)

            before_peer = len(peer_updates)
            before_selected = len(selected_updates)
            if peer_fault == "reboot":
                peer.reboot(delay=.1)
                assert wait_for(lambda: {} in peer_updates[before_peer:], WAIT)
                assert wait_for(lambda: any(s.get("app_id") == ""
                                           for s in peer_updates[before_peer:]), WAIT)
            else:
                terminal = dict(peer._media_status(peer_fault), playerState="IDLE")
                peer.emit_media_status(terminal)
                assert wait_for(lambda: any(s.get("player_state") == "IDLE"
                                           and s.get("idle_reason") == peer_fault
                                           for s in peer_updates[before_peer:]), WAIT)

            assert not events and watch.item == "fixture"
            assert not any(s.get("player_state") == "IDLE" or not s
                           for s in selected_updates[before_selected:])
            assert matches(backend.info(str(selected_id)) or {}, state, 38.5)
            # Fresh observation of the selected target after the peer fault.
            seed_receiver(selected, state, 39.75 if state == "PLAYING" else 38.5)
            expected = 39.75 if state == "PLAYING" else 38.5
            before = len(selected_updates)
            backend._refresh_status(str(selected_id))
            assert wait_for(lambda: any(matches(s, state, expected)
                                       for s in selected_updates[before:]), WAIT)
            assert not events and watch.item == "fixture"

            terminal = dict(selected._media_status("FINISHED"), playerState="IDLE")
            selected.emit_media_status(terminal)
            assert wait_for(lambda: bool(events), WAIT)
            assert len(events) == 1
            assert events[0].kind == rw.FINISHED and events[0].generation == 81
            before = len(selected_updates)
            selected.emit_media_status(terminal)
            assert wait_for(lambda: any(s.get("idle_reason") == "FINISHED"
                                       for s in selected_updates[before:]), WAIT)
            assert len(events) == 1 and watch.item is None
        finally:
            if unsubscribe_selected is not None:
                unsubscribe_selected()
            if unsubscribe_peer is not None:
                unsubscribe_peer()
            backend.close()

        for receiver in (selected, peer):
            assert wait_for(lambda receiver=receiver: not receiver._clients, WAIT)
            with receiver._lock:
                calls = {(ns, data.get("type")) for ns, data in receiver.calls}
            assert (NS_RECEIVER, "GET_STATUS") in calls
            assert (NS_MEDIA, "GET_STATUS") in calls
            assert calls <= READ_ONLY, calls - READ_ONLY
        with selected._lock:
            assert selected._app_id == APP and selected._media_state == state
            assert selected._content_id == CONTENT and selected._current_time == expected
