"""Virtual hardware lab: passive observation over native TLS CASTV2.

The fake profiles model capabilities, not certified hardware. Real sender
and backend code run against isolated loopback sockets; no LAN discovery.
"""
from itertools import product
from types import SimpleNamespace
import uuid

import pychromecast
import pytest

from fakecast import FakeCastReceiver
from fakecast.profiles import PROFILES
from fakecast.receiver import NS_CONNECTION, NS_HEARTBEAT, NS_MEDIA, NS_RECEIVER
from pychromecast_backend import PyChromecastBackend
from test_fakecast_protocol import wait_for


PROFILE_IDS = (
    "generic", "chromecast-gen1", "chromecast-gen2", "chromecast-gen3",
    "chromecast-ultra", "chromecast-with-google-tv", "google-tv-streamer",
)
READ_ONLY = {
    (NS_CONNECTION, "CONNECT"), (NS_CONNECTION, "CLOSE"),
    (NS_HEARTBEAT, "PING"), (NS_HEARTBEAT, "PONG"),
    (NS_RECEIVER, "GET_STATUS"), (NS_MEDIA, "GET_STATUS"),
}
FOREIGN_APP = "233637DE"
FOREIGN_MEDIA = "http://127.0.0.1/external-synthetic.mp4"


def test_native_cast_matrix_covers_all_profiles():
    assert set(PROFILE_IDS) == set(PROFILES)
    assert len(PROFILE_IDS) == len(set(PROFILE_IDS))


@pytest.mark.parametrize(
    "profile,state", list(product(PROFILE_IDS, ("IDLE", "PLAYING", "PAUSED"))),
)
def test_native_cast_passive_observation_never_claims_receiver(profile, state):
    with FakeCastReceiver(profile=profile, advertise=False) as receiver:
        active = state != "IDLE"
        with receiver._lock:
            receiver._app_id = FOREIGN_APP if active else None
            receiver._media_state = state
            receiver._content_id = FOREIGN_MEDIA
            receiver._current_time = 37.0 if active else 0.0
            receiver._duration = 180.0
        identifier = uuid.uuid4()
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, identifier, profile, "Virtual Cast"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates = []
        try:
            devices = backend.scan(timeout=0)
            assert len(devices) == 1
            assert devices[0].host == "127.0.0.1"
            assert devices[0].model == profile
            cast.wait(timeout=2)
            unsubscribe = backend.subscribe("Virtual Cast", updates.append)
            assert unsubscribe is not None
            backend._refresh_status(str(identifier))
            if active:
                assert wait_for(lambda: any(
                    status.get("app_id") == FOREIGN_APP
                    and status.get("content_id") == FOREIGN_MEDIA
                    and status.get("player_state") == state
                    and status.get("current_time") == 37.0
                    and status.get("duration") == 180.0
                    for status in updates
                )), updates
                # A foreign sender moves its playhead. Re-observe, never issue SEEK.
                with receiver._lock:
                    receiver._current_time = 52.0
                backend._refresh_status(str(identifier))
                assert wait_for(lambda: any(
                    status.get("content_id") == FOREIGN_MEDIA
                    and status.get("player_state") == state
                    and status.get("current_time") == 52.0
                    for status in updates
                )), updates
            else:
                assert wait_for(lambda: any(
                    status.get("app_id") == ""
                    and status.get("player_state") in {"UNKNOWN", "IDLE"}
                    for status in updates
                )), updates
            unsubscribe()
        finally:
            backend.close()
        # An allowlist, not a subset of forbidden commands. Unexpected
        # namespaces or mutation types fail even if the fake ignores them.
        # close() returns before the receiver has read the sender's last frames.
        # The fake drains every buffered frame before it drops a client, so no
        # connected client means every teardown frame it received is recorded.
        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            calls = list(receiver.calls)
        observed = {(namespace, data.get("type")) for namespace, data in calls}
        assert (NS_RECEIVER, "GET_STATUS") in observed
        if active:
            assert (NS_MEDIA, "GET_STATUS") in observed
        assert observed <= READ_ONLY, observed - READ_ONLY
        with receiver._lock:
            assert receiver._app_id == (FOREIGN_APP if active else None)
            assert receiver._media_state == state
            assert receiver._content_id == FOREIGN_MEDIA
            assert receiver._current_time == (52.0 if active else 0.0)
