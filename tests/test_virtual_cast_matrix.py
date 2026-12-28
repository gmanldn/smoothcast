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
from fakecast.receiver import (
    MEDIA_SRC_NOT_SUPPORTED, NS_CONNECTION, NS_HEARTBEAT, NS_MEDIA, NS_RECEIVER,
)
from pychromecast_backend import PyChromecastBackend
from test_fakecast_protocol import wait_for


PROFILE_IDS = (
    "generic", "chromecast-gen1", "chromecast-gen2", "chromecast-gen3",
    "chromecast-ultra", "chromecast-with-google-tv", "nest-hub", "nest-hub-max",
    "google-tv-streamer",
)
READ_ONLY = {
    (NS_CONNECTION, "CONNECT"), (NS_CONNECTION, "CLOSE"),
    (NS_HEARTBEAT, "PING"), (NS_HEARTBEAT, "PONG"),
    (NS_RECEIVER, "GET_STATUS"), (NS_MEDIA, "GET_STATUS"),
}
FOREIGN_APP = "233637DE"
FOREIGN_MEDIA = "http://127.0.0.1/external-synthetic.mp4"

def await_connected(cast):
    """Block until the socket client is connected; Chromecast.wait() returns silently on timeout.

    A loaded runner can take well over 2 s to connect, and an unchecked wait then surfaces as
    an unrelated NotConnected on the first command.
    """
    cast.wait(timeout=30)
    assert cast.socket_client.is_connected, "cast never connected to the fake receiver"


def launch_and_wait(cast, app_id):
    """Start an app and wait until the receiver reports it running.

    play_media sends its own LAUNCH when the client has not yet seen the app, so a
    slow runner would add a second state-changing call (#6100).
    """
    cast.start_app(app_id)
    assert wait_for(lambda: cast.app_id == app_id), "receiver never reported the app"



def play_when_connected(cast, *args, attempts=3, **kwargs):
    """play_media, waiting out a socket reconnect (NotConnected) on a loaded runner.

    The client may reconnect after the app launch; the command was never sent, so
    waiting for the connection and sending it again is safe and bounded.
    """
    for attempt in range(attempts):
        try:
            return cast.media_controller.play_media(*args, **kwargs)
        except pychromecast.error.NotConnected:
            if attempt == attempts - 1:
                raise
            await_connected(cast)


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
            await_connected(cast)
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


def test_native_cast_observes_external_session_without_taking_control():
    with FakeCastReceiver(profile="chromecast-with-google-tv", advertise=False) as receiver:
        observer_cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "Observer"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(observer_cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates = []
        unsubscribe = None
        external_cast = None
        try:
            assert [device.name for device in backend.scan(timeout=0)] == ["Observer"]
            await_connected(observer_cast)
            unsubscribe = backend.subscribe("Observer", updates.append)
            assert unsubscribe is not None
            identifier = str(observer_cast.uuid)

            external_cast = pychromecast.get_chromecast_from_host(
                (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "External"),
                tries=1, retry_wait=.1, timeout=1,
            )
            await_connected(external_cast)
            launch_and_wait(external_cast, "CC1AD845")
            play_when_connected(external_cast, 
                FOREIGN_MEDIA, "video/mp4", title="External synthetic session",
            )

            assert wait_for(lambda: any(
                status.get("app_id") == "CC1AD845"
                and status.get("content_id") == FOREIGN_MEDIA
                and status.get("player_state") == "PLAYING"
                for status in updates
            )), updates

            # Refreshing through the live native connection remains observational.
            before = len(receiver.calls)
            backend._refresh_status(identifier)
            assert wait_for(lambda: any(
                namespace == NS_RECEIVER and data.get("type") == "GET_STATUS"
                for namespace, data in receiver.calls[before:]
            )), receiver.calls[before:]
            with receiver._lock:
                assert receiver._app_id == "CC1AD845"
                assert receiver._media_state == "PLAYING"
                assert receiver._content_id == FOREIGN_MEDIA
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()
            if external_cast is not None:
                external_cast.disconnect(timeout=1)

        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            calls = list(receiver.calls)
        observed = [(namespace, data.get("type")) for namespace, data in calls]
        expected_changes = [
            (NS_RECEIVER, "LAUNCH"),
            (NS_MEDIA, "LOAD"),
        ]
        assert [call for call in observed if call not in READ_ONLY] == expected_changes


# The verdict crosses a TLS socket and a status thread; wait_for's 3s default flaked on a loaded
# CI host (Python 3.10 lane). A longer bound costs nothing when the verdict is prompt.
LOAD_VERDICT_WAIT = 45.0


def _diagnosis(receiver, updates):
    """Untruncated evidence for a missing LOAD verdict (#7530): pytest elides long lists."""
    with receiver._lock:
        calls = [(ns, d.get("type")) for ns, d in receiver.calls]
        state = (receiver._app_id, receiver._media_state, receiver._content_id)
    return f"no LOAD verdict; receiver state={state} calls={calls} updates={updates!r}"


@pytest.mark.parametrize("profile", PROFILE_IDS)
def test_native_cast_load_acceptance_matches_every_profile(profile):
    with FakeCastReceiver(profile=profile, advertise=False) as receiver:
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "Virtual Cast"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates = []
        unsubscribe = None
        try:
            assert [device.name for device in backend.scan(timeout=0)] == ["Virtual Cast"]
            await_connected(cast)
            unsubscribe = backend.subscribe("Virtual Cast", updates.append)
            # play_media sends its own LAUNCH when the app is unseen; on a loaded runner
            # that second state-changing call raced the verdict (#7492).
            launch_and_wait(cast, "CC1AD845")
            play_when_connected(cast, 
                "http://127.0.0.1/profile-synthetic.mp4", "video/mp4",
                title="Profile synthetic media",
                media_info={"customData": {"fakeStream": {
                    "codec": "unsupported", "profile": "none", "level": "99.0",
                    "width": 7680, "height": 4320, "fps": 120,
                }}},
            )

            if profile == "generic":
                assert wait_for(lambda: any(
                    status.get("content_id") == "http://127.0.0.1/profile-synthetic.mp4"
                    and status.get("player_state") == "PLAYING"
                    for status in updates
                ), LOAD_VERDICT_WAIT), _diagnosis(receiver, updates)
            else:
                assert wait_for(lambda: any(
                    status.get("error_code") == MEDIA_SRC_NOT_SUPPORTED
                    and status.get("idle_reason") == "ERROR"
                    for status in updates
                ), LOAD_VERDICT_WAIT), _diagnosis(receiver, updates)
            with receiver._lock:
                assert receiver._media_state == ("PLAYING" if profile == "generic" else "IDLE")
                assert receiver._content_id == (
                    "http://127.0.0.1/profile-synthetic.mp4"
                    if profile == "generic" else "http://127.0.0.1/fake.mp4"
                )
                assert receiver._current_time == 0.0
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()

        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            calls = list(receiver.calls)
        observed = [(namespace, data.get("type")) for namespace, data in calls]
        expected_changes = [
            (NS_RECEIVER, "LAUNCH"),
            (NS_MEDIA, "LOAD"),
        ]
        assert [call for call in observed if call not in READ_ONLY] == expected_changes


def test_native_cast_recovers_after_stale_media_session_event():
    with FakeCastReceiver(profile="chromecast-with-google-tv", advertise=False) as receiver:
        with receiver._lock:
            receiver._media_session_id = 2
        observer_cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "Observer"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(observer_cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates = []
        unsubscribe = None
        external_cast = None
        media_url = "http://127.0.0.1/current-synthetic.mp4"
        try:
            assert [device.name for device in backend.scan(timeout=0)] == ["Observer"]
            await_connected(observer_cast)
            unsubscribe = backend.subscribe("Observer", updates.append)
            assert unsubscribe is not None

            external_cast = pychromecast.get_chromecast_from_host(
                (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "External"),
                tries=1, retry_wait=.1, timeout=1,
            )
            await_connected(external_cast)
            launch_and_wait(external_cast, "CC1AD845")
            play_when_connected(external_cast, 
                media_url, "video/mp4", title="Current synthetic session",
            )
            assert wait_for(lambda: any(
                status.get("media_session_id") == 2
                and status.get("content_id") == media_url
                and status.get("player_state") == "PLAYING"
                for status in updates
            )), updates

            # The receiver returns the prior media session id after a later
            # status request; the next fresh observation must restore the live id.
            with receiver._lock:
                receiver.stale_media_session = True
            external_cast.media_controller.update_status()
            assert wait_for(lambda: any(
                status.get("media_session_id") == 1
                and status.get("content_id") == media_url
                for status in updates
            )), updates

            with receiver._lock:
                receiver.stale_media_session = False
            before = len(updates)
            backend._refresh_status(str(observer_cast.uuid))
            assert wait_for(lambda: any(
                status.get("media_session_id") == 2
                and status.get("content_id") == media_url
                and status.get("player_state") == "PLAYING"
                for status in updates[before:]
            )), updates[before:]
            current = backend.info("Observer") or {}
            assert current.get("media_session_id") == 2
            assert current.get("content_id") == media_url
            assert current.get("player_state") == "PLAYING"
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()
            if external_cast is not None:
                external_cast.disconnect(timeout=1)

        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            calls = list(receiver.calls)
        observed = [(namespace, data.get("type")) for namespace, data in calls]
        expected_changes = [
            (NS_RECEIVER, "LAUNCH"),
            (NS_MEDIA, "LOAD"),
        ]
        assert [call for call in observed if call not in READ_ONLY] == expected_changes


def test_native_cast_recovers_after_delayed_prior_content_status():
    with FakeCastReceiver(profile="chromecast-with-google-tv", advertise=False) as receiver:
        with receiver._lock:
            receiver._media_session_id = 2
        observer_cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "Observer"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(observer_cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates = []
        unsubscribe = None
        external_cast = None
        current_url = "http://127.0.0.1/current-generation-synthetic.mp4"
        prior_url = "http://127.0.0.1/prior-generation-synthetic.mp4"
        try:
            assert [device.name for device in backend.scan(timeout=0)] == ["Observer"]
            await_connected(observer_cast)
            unsubscribe = backend.subscribe("Observer", updates.append)
            assert unsubscribe is not None

            external_cast = pychromecast.get_chromecast_from_host(
                (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "External"),
                tries=1, retry_wait=.1, timeout=1,
            )
            await_connected(external_cast)
            launch_and_wait(external_cast, "CC1AD845")
            play_when_connected(external_cast, 
                current_url, "video/mp4", title="Current generation synthetic media",
            )
            assert wait_for(lambda: any(
                status.get("media_session_id") == 2
                and status.get("content_id") == current_url
                and status.get("player_state") == "PLAYING"
                for status in updates
            )), updates
            with receiver._lock:
                receiver._current_time = 52.0

            # A delayed event from the prior session arrives after current content.
            before = len(updates)
            receiver.emit_media_status({
                "currentTime": 19.0,
                "media": {
                    "contentId": prior_url,
                    "contentType": "video/mp4",
                    "duration": 180.0,
                    "streamType": "BUFFERED",
                },
                "mediaSessionId": 1,
                "playerState": "PLAYING",
                "supportedMediaCommands": 15,
                "volume": {"level": 0.5, "muted": False},
            })
            assert wait_for(lambda: any(
                status.get("media_session_id") == 1
                and status.get("content_id") == prior_url
                and status.get("current_time") == 19.0
                for status in updates[before:]
            )), updates[before:]
            # info() lands just after the update callback, so wait for it (CI load race).
            assert wait_for(lambda: (backend.info("Observer") or {}).get("media_session_id") == 1
                            and (backend.info("Observer") or {}).get("content_id") == prior_url), \
                backend.info("Observer")

            # Refresh reads the fake's current session, not the delayed event.
            before = len(updates)
            backend._refresh_status(str(observer_cast.uuid))
            assert wait_for(lambda: any(
                status.get("media_session_id") == 2
                and status.get("content_id") == current_url
                and status.get("current_time") == 52.0
                and status.get("player_state") == "PLAYING"
                for status in updates[before:]
            )), updates[before:]
            current = backend.info("Observer") or {}
            assert current.get("media_session_id") == 2
            assert current.get("content_id") == current_url
            assert current.get("current_time") == 52.0
            assert current.get("player_state") == "PLAYING"
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()
            if external_cast is not None:
                external_cast.disconnect(timeout=1)

        assert wait_for(lambda: not receiver._clients), "sender still connected"
        with receiver._lock:
            calls = list(receiver.calls)
            assert receiver._media_session_id == 2
            assert receiver._content_id == current_url
            assert receiver._current_time == 52.0
            assert receiver._media_state == "PLAYING"
        observed = [(namespace, data.get("type")) for namespace, data in calls]
        expected_changes = [
            (NS_RECEIVER, "LAUNCH"),
            (NS_MEDIA, "LOAD"),
        ]
        assert [call for call in observed if call not in READ_ONLY] == expected_changes


def test_native_cast_observes_seek_capability_change_and_recovers():
    with FakeCastReceiver(profile="chromecast-with-google-tv", advertise=False) as receiver:
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "Observer"),
            tries=1, retry_wait=.1, timeout=1,
        )

        def discover(*, callback, **_kwargs):
            callback(cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        updates = []
        unsubscribe = None
        media_url = "http://127.0.0.1/capability-change-synthetic.mp4"
        try:
            assert [device.name for device in backend.scan(timeout=0)] == ["Observer"]
            await_connected(cast)
            unsubscribe = backend.subscribe("Observer", updates.append)
            assert unsubscribe is not None
            play_when_connected(cast, 
                media_url, "video/mp4", title="Capability change synthetic media",
            )
            assert wait_for(lambda: any(
                status.get("content_id") == media_url
                and status.get("player_state") == "PLAYING"
                and status.get("supported_media_commands") == 15
                for status in updates
            ), LOAD_VERDICT_WAIT), updates

            # The active renderer loses SEEK while the same session is playing.
            with receiver._lock:
                receiver.unsupported_seek = True
            before = len(updates)
            backend._refresh_status(str(cast.uuid))
            assert wait_for(lambda: any(
                status.get("media_session_id") == 1
                and status.get("supported_media_commands") == 11
                for status in updates[before:]
            ), LOAD_VERDICT_WAIT), updates[before:]

            # Record the receiver's explicit refusal and unchanged playhead.
            assert backend.command("Observer", "seek", "42", timeout=3) == (True, "")
            assert wait_for(lambda: any(
                status.get("media_session_id") == 1
                and status.get("idle_reason") == "ERROR"
                and status.get("current_time") == 0.0
                and status.get("supported_media_commands") == 11
                for status in updates[before:]
            ), LOAD_VERDICT_WAIT), updates[before:]
            with receiver._lock:
                assert receiver._current_time == 0.0
                assert receiver._media_state == "PLAYING"

            # Restore the advertised capability; status and subsequent seek recover.
            with receiver._lock:
                receiver.unsupported_seek = False
            before = len(updates)
            backend._refresh_status(str(cast.uuid))
            assert wait_for(lambda: any(
                status.get("media_session_id") == 1
                and status.get("content_id") == media_url
                and status.get("player_state") == "PLAYING"
                and status.get("supported_media_commands") == 15
                for status in updates[before:]
            ), LOAD_VERDICT_WAIT), updates[before:]
            assert backend.command("Observer", "seek", "42", timeout=3) == (True, "")
            assert wait_for(lambda: any(
                status.get("media_session_id") == 1
                and status.get("content_id") == media_url
                and status.get("player_state") == "PLAYING"
                and status.get("current_time") == 42.0
                and status.get("supported_media_commands") == 15
                for status in updates[before:]
            ), LOAD_VERDICT_WAIT), updates[before:]
        finally:
            if unsubscribe is not None:
                unsubscribe()
            backend.close()

        assert wait_for(lambda: not receiver._clients, LOAD_VERDICT_WAIT), "sender still connected"
        with receiver._lock:
            calls = list(receiver.calls)
            assert receiver._media_state == "PLAYING"
            assert receiver._current_time == 42.0
        observed = [(namespace, data.get("type")) for namespace, data in calls]
        expected_changes = [
            (NS_RECEIVER, "LAUNCH"),
            (NS_MEDIA, "LOAD"),
            (NS_MEDIA, "SEEK"),
            (NS_MEDIA, "SEEK"),
        ]
        assert [call for call in observed if call not in READ_ONLY] == expected_changes


def test_a_slow_launch_report_still_means_one_launch_call():
    with FakeCastReceiver(profile="chromecast-with-google-tv", advertise=False) as receiver:
        receiver.delay_command("LAUNCH", 0.4)
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), receiver.profile, "External"),
            tries=1, retry_wait=.1, timeout=1,
        )
        try:
            await_connected(cast)
            launch_and_wait(cast, "CC1AD845")
            play_when_connected(cast, "http://127.0.0.1/slow.mp4", "video/mp4")
            assert wait_for(lambda: any(data.get("type") == "LOAD" for _ns, data in receiver.calls))
        finally:
            cast.disconnect(timeout=1)
        with receiver._lock:
            launches = [data for _ns, data in receiver.calls if data.get("type") == "LAUNCH"]
        assert len(launches) == 1
