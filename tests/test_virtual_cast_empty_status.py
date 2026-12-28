"""Empty CASTV2 media snapshots during live playback: native loopback regression.

The wire fault is a genuine empty status array, not an IDLE message and not
a direct invocation of the production listener. See #9599 and #8664.
"""
from itertools import product
from types import SimpleNamespace
import uuid

import pychromecast
import pytest

from fakecast import FakeCastReceiver
from fakecast.receiver import NS_MEDIA, NS_RECEIVER
from pychromecast_backend import PyChromecastBackend
from receiver_watch import ReceiverWatch
from test_fakecast_protocol import wait_for
from test_virtual_cast_matrix import READ_ONLY, await_connected


PROFILES = ("chromecast-gen2", "chromecast-with-google-tv", "nest-hub")
CONTENT = "http://127.0.0.1/synthetic-active.mp4"
APP = "CC1AD845"
WAIT = 30.0


@pytest.mark.parametrize("profile,state", list(product(PROFILES, ("PLAYING", "PAUSED"))))
def test_empty_media_status_never_finishes_or_claims_active_session(profile, state):
    with FakeCastReceiver(profile=profile, advertise=False) as receiver:
        with receiver._lock:
            receiver._app_id = APP
            receiver._media_state = state
            receiver._content_id = CONTENT
            receiver._current_time = 37.25
            receiver._duration = 180.0
        identifier = uuid.uuid4()
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, identifier, profile, "Empty status fixture"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates, events = [], []
        watch = ReceiverWatch(events.append)
        unsubscribe = None

        def observe(status):
            watch.feed(status)
            updates.append(status)

        def matching(status, position):
            return (status.get("app_id") == APP
                    and status.get("content_id") == CONTENT
                    and status.get("player_state") == state
                    and status.get("current_time") == position)

        def unknown(status):
            return (status.get("app_id") == APP
                    and status.get("player_state") == "UNKNOWN"
                    and not status.get("content_id")
                    and "current_time" not in status
                    and "idle_reason" not in status)

        try:
            assert backend.scan(timeout=0)
            await_connected(cast)
            unsubscribe = backend.subscribe("Empty status fixture", observe)
            assert unsubscribe is not None
            backend._refresh_status(str(identifier))
            assert wait_for(lambda: any(matching(s, 37.25) for s in updates), WAIT), updates
            watch.arm("fixture", generation=1, require_content_identity=True)
            assert watch.bind_content(CONTENT, generation=1)
            # Explicit new status after arming, before injecting any anomaly.
            before = len(updates)
            with receiver._lock:
                receiver._current_time = 38.5
            backend._refresh_status(str(identifier))
            assert wait_for(lambda: any(matching(s, 38.5) for s in updates[before:]), WAIT)
            # Two consecutive empty arrays with the receiver app still running.
            for _ in range(2):
                before = len(updates)
                receiver.emit_empty_media_status()
                assert wait_for(lambda start=before: any(unknown(s) for s in updates[start:]), WAIT), updates[before:]
                assert not events and watch.item == "fixture"

            # Receiver-only refresh must not resurrect the cached media status.
            before = len(updates)
            cast.socket_client.receiver_controller.update_status()
            assert wait_for(lambda: any(unknown(s) for s in updates[before:]), WAIT), updates[before:]
            assert not any(s.get("content_id") for s in updates[before:])
            assert not events and watch.item == "fixture"

            # The real app was still playing/paused; a fresh media reply restores it.
            with receiver._lock:
                receiver._current_time = 52.75 if state == "PLAYING" else 38.5
                position = receiver._current_time
            before = len(updates)
            backend._refresh_status(str(identifier))
            assert wait_for(lambda: any(matching(s, position) for s in updates[before:]), WAIT)
            assert not events and watch.item == "fixture"
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()
        assert wait_for(lambda: not receiver._clients, WAIT)
        with receiver._lock:
            calls = {(ns, data.get("type")) for ns, data in receiver.calls}
            assert receiver._app_id == APP and receiver._media_state == state
            assert receiver._content_id == CONTENT
            assert receiver._current_time == position
        assert (NS_MEDIA, "GET_STATUS") in calls and (NS_RECEIVER, "GET_STATUS") in calls
        assert calls <= READ_ONLY, calls - READ_ONLY
