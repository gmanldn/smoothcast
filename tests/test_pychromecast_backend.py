"""GTK-free tests for the persistent Google Cast adapter."""
from __future__ import annotations

import datetime
import sys
import uuid
import os
import subprocess
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, "src")

import castctl
from pychromecast_backend import PyChromecastBackend, _media_call


def test_media_call_forwards_supported_timeout_and_preserves_other_keywords():
    observed = []

    def current_api(url, *, timeout=10, **options):
        observed.append((url, timeout, options))

    def older_api(url, *, title):
        observed.append((url, title))

    _media_call(current_api, "media-url", timeout=3, title="Film")
    _media_call(older_api, "media-url", timeout=3, title="Film")
    assert observed == [
        ("media-url", 3, {"title": "Film"}),
        ("media-url", "Film"),
    ]


class FakeMediaController:
    def __init__(self):
        self.status = SimpleNamespace(
            player_state="PLAYING",
            current_time=12.5,
            duration=120.0,
            content_id="http://192.168.1.5/movie.mp4",
            idle_reason=None,
            media_session_id=7,
            volume_level=0.6,
            volume_muted=False,
            media_metadata={"title": "Film"},
            subtitle_tracks={3: {"type": "TEXT"}},
        )
        self.listener = None
        self.calls = []

    def register_status_listener(self, listener):
        self.listener = listener

    def update_status(self):
        self.calls.append(("update_status",))

    def play(self, timeout=10.0):
        self.calls.append(("play", timeout))

    def pause(self, timeout=10.0):
        self.calls.append(("pause", timeout))

    def stop(self, timeout=10.0):
        self.calls.append(("stop", timeout))

    def seek(self, position, timeout=10.0):
        self.calls.append(("seek", position, timeout))

    def enable_subtitle(self, track_id, timeout=10.0):
        self.calls.append(("enable_subtitle", track_id, timeout))

    def disable_subtitle(self, timeout=10.0):
        self.calls.append(("disable_subtitle", timeout))

    def play_media(self, url, content_type, **kwargs):
        self.calls.append(("play_media", url, content_type, kwargs))


class FakeCast:
    def __init__(self, *, name="Living Room", host="192.168.1.25", identifier=None):
        self.cast_info = SimpleNamespace(
            uuid=identifier or uuid.uuid4(),
            friendly_name=name,
            host=host,
            port=8009,
            model_name="Chromecast",
            manufacturer="Google",
        )
        self.uuid = self.cast_info.uuid
        self.media_controller = FakeMediaController()
        self.status = SimpleNamespace(volume_level=0.6, volume_muted=False)
        self.status_listener = None
        self.connection_listener = None
        self.disconnected = []
        self.volume_calls = []
        self.receiver_calls = []
        self.socket_client = SimpleNamespace(
            receiver_controller=SimpleNamespace(update_status=lambda: self.receiver_calls.append("update_status")),
            app_namespaces=["urn:x-cast:com.google.cast.media"],
            send_app_message=self.send_app_message)

    def send_app_message(self, namespace, data):
        assert namespace in self.socket_client.app_namespaces
        assert data == {"type": "GET_STATUS"}
        self.media_controller.update_status()

    def register_connection_listener(self, listener):
        self.connection_listener = listener

    def register_status_listener(self, listener):
        self.status_listener = listener

    def set_volume(self, level, timeout=10.0):
        self.volume_calls.append((level, timeout))

    def set_volume_muted(self, muted, timeout=10.0):
        self.volume_calls.append(("mute", muted, timeout))

    def disconnect(self, timeout=2):
        self.disconnected.append(timeout)


class FakeBrowser:
    def __init__(self):
        self.stopped = False

    def stop_discovery(self):
        self.stopped = True


def discovered_backend(casts):
    browser = FakeBrowser()

    def discover(*, callback, **_kwargs):
        for cast in casts:
            callback(cast)
        return browser

    backend = PyChromecastBackend(discover=discover, connect_from_host=mock.Mock())
    return backend, browser


@pytest.mark.parametrize("namespaces", [[], ["urn:x-cast:com.google.cast.youtube"]])
def test_passive_startup_and_reconnect_never_launch_an_app(namespaces):
    receiver = FakeCast()
    receiver.socket_client.app_namespaces = namespaces
    receiver.media_controller.update_status = mock.Mock(side_effect=AssertionError("would launch receiver"))
    receiver.socket_client.send_app_message = mock.Mock()
    backend, _ = discovered_backend([receiver])
    try:
        backend.scan(timeout=0)
        backend.subscribe("Living Room", lambda status: None)
        for _ in range(3):
            receiver.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
            receiver.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
        assert receiver.receiver_calls == ["update_status"] * 3
        receiver.socket_client.send_app_message.assert_not_called()
        receiver.media_controller.update_status.assert_not_called()
    finally:
        backend.close()


def test_passive_refresh_does_not_launch_when_media_namespace_disappears():
    receiver = FakeCast()
    receiver.media_controller.update_status = mock.Mock(side_effect=AssertionError("would launch receiver"))
    def raced(namespace, data):
        assert namespace == "urn:x-cast:com.google.cast.media"
        assert data == {"type": "GET_STATUS"}
        receiver.socket_client.app_namespaces = []
        raise RuntimeError("app exited")
    receiver.socket_client.send_app_message = mock.Mock(side_effect=raced)
    backend, _ = discovered_backend([receiver])
    try:
        backend.scan(timeout=0)
        receiver.socket_client.send_app_message.assert_called_once()
        receiver.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
        receiver.media_controller.update_status.assert_not_called()
        assert receiver.receiver_calls == ["update_status"]
        assert receiver.socket_client.send_app_message.call_count == 1
    finally:
        backend.close()


@pytest.mark.parametrize("same_uuid", [True, False])
def test_duplicate_disconnect_does_not_block_another_receivers_status(same_uuid):
    retained = FakeCast()
    other = FakeCast(name="Kitchen", host="192.168.1.26")
    backend, _ = discovered_backend([retained, other])
    backend.scan(timeout=0)
    assert backend.info("Kitchen")["player_state"] == "PLAYING"
    duplicate = FakeCast(identifier=retained.uuid if same_uuid else None)
    assert backend._register(retained) == str(retained.uuid)
    assert retained.disconnected == []

    disconnect_entered = threading.Event()
    allow_disconnect = threading.Event()
    read_finished = threading.Event()
    observed = []

    def disconnect(timeout):
        duplicate.disconnected.append(timeout)
        disconnect_entered.set()
        allow_disconnect.wait(5)

    def read_status():
        observed.append(backend.info("Kitchen"))
        read_finished.set()

    duplicate.disconnect = disconnect
    register = threading.Thread(target=backend._discovered, args=(duplicate,))
    reader = threading.Thread(target=read_status)
    register.start()
    try:
        assert disconnect_entered.wait(2)
        reader.start()
        assert read_finished.wait(1), "the registry is locked during disconnect"
        assert observed[0]["player_state"] == "PLAYING"
    finally:
        allow_disconnect.set()
        register.join(2)
        if reader.ident is not None:
            reader.join(2)

    assert duplicate.disconnected == [1]
    assert retained.disconnected == other.disconnected == []
    backend.close()


def test_slow_initial_status_request_does_not_lock_other_receivers():
    existing = FakeCast()
    backend, _ = discovered_backend([existing])
    backend.scan(timeout=0)
    assert backend.info("Living Room")["player_state"] == "PLAYING"
    newcomer = FakeCast(name="Kitchen", host="192.168.1.26")
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    observed = []

    def slow_request():
        newcomer.media_controller.calls.append(("update_status",))
        entered.set()
        release.wait(5)

    def read_existing():
        observed.append(backend.info("Living Room"))
        finished.set()

    newcomer.media_controller.update_status = slow_request
    register = threading.Thread(target=backend._discovered, args=(newcomer,))
    reader = threading.Thread(target=read_existing)
    register.start()
    try:
        assert entered.wait(2)
        reader.start()
        assert finished.wait(1), "initial status request held the registry lock"
        assert observed[0]["player_state"] == "PLAYING"
    finally:
        release.set()
        register.join(2)
        if reader.ident is not None:
            reader.join(2)
        backend.close()
    assert newcomer.media_controller.calls.count(("update_status",)) == 1


def test_cold_discovery_callback_status_request_does_not_lock_other_receivers():
    existing = FakeCast(name="Living Room", host="192.168.1.25")
    newcomer = FakeCast(name="Kitchen", host="192.168.1.26")
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    observed = []

    def slow_request():
        entered.set()
        release.wait(5)

    newcomer.media_controller.update_status = slow_request
    browser = FakeBrowser()

    def discover(*, callback, **_kwargs):
        callback(newcomer)
        return browser

    backend = PyChromecastBackend(discover=discover, connect_from_host=mock.Mock())
    backend._register(existing)
    scanner = threading.Thread(target=lambda: backend.scan(timeout=0))
    reader = threading.Thread(
        target=lambda: (observed.append(backend.info("Living Room")), finished.set())
    )
    scanner.start()
    try:
        assert entered.wait(2)
        reader.start()
        assert finished.wait(1), "cold discovery held the registry during initial status I/O"
        assert observed[0]["player_state"] == "PLAYING"
    finally:
        release.set()
        scanner.join(2)
        if reader.ident is not None:
            reader.join(2)
        backend.close()


def test_scan_keeps_one_browser_and_returns_device_identity():
    cast = FakeCast()
    backend, browser = discovered_backend([cast])

    assert backend.scan(timeout=0) == [
        castctl.Device("Living Room", "192.168.1.25", 8009, "Chromecast", "Google", str(cast.uuid))
    ]
    assert backend.scan(timeout=0) == [
        castctl.Device("Living Room", "192.168.1.25", 8009, "Chromecast", "Google", str(cast.uuid))
    ]
    assert cast.media_controller.listener is not None
    backend.close()
    assert browser.stopped
    assert cast.disconnected == [2]


def test_warm_scan_returns_snapshot_without_waiting_and_sees_later_advertisements():
    # One host:port is one device, so each fake TV needs its own address.
    first = FakeCast(name="Den", host="192.168.1.31")
    second = FakeCast(name="Lounge", host="192.168.1.32")
    third = FakeCast(name="Bedroom", host="192.168.1.33")
    browser = FakeBrowser()
    callbacks = []
    discover_calls = []

    def discover(*, callback, **_kwargs):
        discover_calls.append(1)
        callbacks.append(callback)
        callback(first)
        callback(second)
        return browser

    backend = PyChromecastBackend(discover=discover, connect_from_host=mock.Mock())
    try:
        initial = backend.scan(timeout=0)
        assert len(initial) == 2
        backend._changed.wait = mock.Mock(side_effect=AssertionError("warm scan must not wait"))

        assert backend.scan(timeout=30) == initial
        callbacks[0](third)
        updated = backend.scan(timeout=30)

        assert len(updated) == 3 and {device.name for device in updated} == {"Den", "Lounge", "Bedroom"}
        assert discover_calls == [1]
        backend._changed.wait.assert_not_called()
    finally:
        backend.close()


def test_cold_scan_still_collects_late_advertisements_and_closed_scan_fails():
    first = FakeCast(name="Den", host="192.168.1.31")
    second = FakeCast(name="Lounge", host="192.168.1.32")
    browser = FakeBrowser()
    callbacks = []

    def discover(*, callback, **_kwargs):
        callbacks.append(callback)
        callback(first)

        def advertise_later():
            time.sleep(0.01)
            callback(second)

        threading.Thread(target=advertise_later, daemon=True).start()
        return browser

    backend = PyChromecastBackend(discover=discover, connect_from_host=mock.Mock())
    assert len(backend.scan(timeout=0.5)) == 2
    backend.close()
    with pytest.raises(castctl.CastError, match="backend is closed"):
        backend.scan(timeout=30)


def test_status_commands_and_direct_media_use_the_persistent_cast():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)

    status = backend.info("Living Room")
    assert status == {
        "player_state": "PLAYING",
        "current_time": 12.5,
        "duration": 120.0,
        "content_id": "http://192.168.1.5/movie.mp4",
        "media_session_id": 7,
        "title": "Film",
        "volume_level": 0.6,
        "volume_muted": False,
    }
    assert backend.info("Living Room") == status
    assert cast.media_controller.calls.count(("update_status",)) == 1
    assert backend.command("Living Room", "pause") == (True, "")
    assert backend.command("Living Room", "seek", "60.5") == (True, "")
    assert backend.command("Living Room", "volume", "75") == (True, "")
    assert backend.command("Living Room", "volumemute", "true") == (True, "")
    assert backend.command("Living Room", "subs") == (True, "")
    assert backend.command("Living Room", "subs", "-n") == (True, "")
    assert backend.command(
        "Living Room", "cast", "--no-subs", "http://192.168.1.5/movie.mp4"
    ) == (True, "")

    assert cast.media_controller.calls == [
        ("update_status",),
        ("pause", 12),
        ("seek", 60.5, 12),
        ("enable_subtitle", 3, 12),
        ("disable_subtitle", 12),
        (
            "play_media",
            "http://192.168.1.5/movie.mp4",
            "video/mp4",
            {"title": "movie.mp4", "stream_type": "BUFFERED"},
        ),
    ]
    assert cast.volume_calls == [(0.75, 12), ("mute", True, 12)]
    backend.close()


def test_selected_pychromecast_transport_commands_do_not_spawn_catt():
    """Keep command/load calls on the long-lived connection, not the CLI path."""
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    commands = (
        ("play",), ("pause",), ("seek", "30"), ("stop",),
        ("volume", "50"), ("volumemute", "true"), ("subs",),
        ("subs", "-n"), ("cast", "--no-subs", "http://192.168.1.5/movie.mp4"),
    )
    try:
        with mock.patch.object(castctl, "_run", side_effect=AssertionError("catt subprocess used")):
            with mock.patch.object(castctl, "_backend", backend):
                for command in commands:
                    assert castctl.command("Living Room", *command) == (True, "")
    finally:
        backend.close()


def test_timed_out_cast_load_is_not_reissued():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    url = "http://192.168.1.5/movie-" + "a" * 32 + ".m3u8"
    load_attempts = []

    def timed_out_load(media_url, content_type, **_options):
        load_attempts.append((media_url, content_type))
        raise TimeoutError("receiver acknowledgement timed out")

    cast.media_controller.play_media = timed_out_load
    backend._request_timeout_errors = (TimeoutError,)
    try:
        with mock.patch("pychromecast_backend.log_backend_failure"):
            assert backend.command("Living Room", "cast", url) == (
                False, castctl.COMMAND_TIMEOUT_MESSAGE,
            )
        assert load_attempts == [(url, "application/vnd.apple.mpegurl")]
    finally:
        backend.close()


def test_receiver_exception_details_stay_out_of_command_results():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    try:
        with mock.patch("pychromecast_backend.log_backend_failure") as log:
            cast.media_controller.pause = mock.Mock(side_effect=OSError("/private/media/film.mkv"))
            assert backend.command("Living Room", "pause") == (
                False, "The receiver command failed. Check the receiver connection and try again.",
            )
            log.assert_called_once_with("Google Cast receiver command failed", exc_info=True)
    finally:
        backend.close()


def test_fmp4_hls_cast_declares_segment_formats_to_receiver():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)

    assert backend.command(
        "Living Room", "cast",
        "http://192.168.1.5/movie-" + "a" * 32 + "-fmp4.m3u8",
    ) == (True, "")
    assert cast.media_controller.calls[-1] == (
        "play_media",
        "http://192.168.1.5/movie-" + "a" * 32 + "-fmp4.m3u8",
        "application/vnd.apple.mpegurl",
        {
            "title": "movie-" + "a" * 32 + "-fmp4.m3u8",
            "stream_type": "BUFFERED",
            "media_info": {
                "hlsSegmentFormat": "fmp4",
                "hlsVideoSegmentFormat": "fmp4",
            },
        },
    )
    backend.close()


def test_streamer_cast_flags_set_live_stream_type_and_title():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    url = "http://192.168.1.5/live.m3u8"

    assert backend.command("Living Room", "cast", "--stream-type", "live",
                           "-l", "My Film", url) == (True, "")
    assert cast.media_controller.calls[-1] == (
        "play_media", url, "application/vnd.apple.mpegurl",
        {"title": "My Film", "stream_type": "LIVE"})
    assert backend.command("Living Room", "cast", "--stream-type", "buffered",
                           "-l", "http://not-the-url", url) == (True, "")
    assert cast.media_controller.calls[-1][3] == {
        "title": "http://not-the-url", "stream_type": "BUFFERED"}
    backend.close()


def test_status_push_reaches_subscriber_and_unsubscribe_stops_delivery():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    updates = []
    unsubscribe = backend.subscribe("Living Room", updates.append)
    status = SimpleNamespace(
        player_state="PAUSED",
        current_time=15.0,
        duration=120.0,
        content_id="http://192.168.1.5/movie.mp4",
        idle_reason=None,
        media_session_id=7,
        volume_level=0.6,
        volume_muted=False,
        media_metadata={"title": "Film"},
    )

    cast.media_controller.listener.new_media_status(status)
    cast.status_listener.new_cast_status(
        SimpleNamespace(volume_level=0.3, volume_muted=True)
    )
    unsubscribe()
    status.player_state = "PLAYING"
    cast.media_controller.listener.new_media_status(status)

    assert len(updates) == 2
    assert updates[0]["player_state"] == "PAUSED"
    assert updates[0]["current_time"] == 15.0
    assert updates[1]["volume_level"] == 0.3
    assert updates[1]["volume_muted"] is True
    backend.close()


def test_unsubscribed_listener_is_skipped_mid_delivery_and_unsubscribe_is_idempotent():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)

    class Consumer:
        def __init__(self):
            self.updates = []
            self.on_update = None

        def __call__(self, status):
            self.updates.append(status)
            if self.on_update is not None:
                self.on_update()

    first, removed = Consumer(), Consumer()
    stop_first = backend.subscribe("Living Room", first)
    stop_removed = backend.subscribe("Living Room", removed)
    assert stop_first is not None and stop_removed is not None
    first.updates.clear()
    removed.updates.clear()

    # Choose the first listener from the actual publication snapshot so it
    # deterministically removes the listener that would otherwise run next.
    identifier = str(cast.uuid)
    snapshot = tuple(backend._subscribers[identifier])
    assert set(snapshot) == {first, removed}
    publisher, target = snapshot[0], snapshot[1]
    unsubscribe = {first: stop_first, removed: stop_removed}
    publisher.on_update = unsubscribe[target]
    removed_listener = target
    remaining_listener = publisher

    status = cast.media_controller.status
    status.current_time = 20.0
    cast.media_controller.listener.new_media_status(status)
    assert [item["current_time"] for item in remaining_listener.updates] == [20.0]
    assert removed_listener.updates == []

    # The still-subscribed consumer gets one copy of the next event.
    status.current_time = 21.0
    cast.media_controller.listener.new_media_status(status)
    assert [item["current_time"] for item in remaining_listener.updates] == [20.0, 21.0]
    assert removed_listener.updates == []

    unsubscribe[target]()
    unsubscribe[target]()
    unsubscribe[remaining_listener]()
    status.current_time = 22.0
    cast.media_controller.listener.new_media_status(status)
    assert [item["current_time"] for item in remaining_listener.updates] == [20.0, 21.0]
    assert removed_listener.updates == []
    backend.close()


def test_pychromecast_backend_advertises_push_status():
    backend, _browser = discovered_backend([])
    assert backend.supports_push_status
    assert backend.subscribe("not discovered", lambda _status: None) is None
    backend.close()


def test_duplicate_friendly_names_are_rejected_and_manual_targets_are_private():
    first = FakeCast(host="192.168.1.25")
    second = FakeCast(host="192.168.1.26")
    backend, _browser = discovered_backend([first, second])
    backend.scan(timeout=0)

    ok, message = backend.command("Living Room", "pause")
    assert not ok
    assert "Several Google Cast receivers" in message
    assert backend.command("8.8.8.8", "pause")[0] is False
    backend.close()


def test_manual_private_ip_connection_uses_one_persistent_connection():
    factory = mock.Mock(
        side_effect=lambda host, **_kwargs: FakeCast(
            name=host[0], host=host[0], identifier=host[2]
        )
    )
    backend = PyChromecastBackend(discover=mock.Mock(return_value=FakeBrowser()),
                                  connect_from_host=factory)

    assert backend.command("192.168.1.30", "pause") == (True, "")
    assert backend.command("192.168.1.30", "stop") == (True, "")
    factory.assert_called_once()
    backend.close()


def test_simultaneous_manual_connects_share_only_the_same_endpoint():
    entered, release = threading.Event(), threading.Event()
    factory_calls = []

    def connect(endpoint, **_kwargs):
        factory_calls.append(endpoint)
        entered.set()
        assert release.wait(2)
        cast = FakeCast(name=f"{endpoint[0]}:{endpoint[1]}", host=endpoint[0], identifier=endpoint[2])
        cast.cast_info.port = endpoint[1]
        return cast

    backend = PyChromecastBackend(discover=mock.Mock(return_value=FakeBrowser()),
                                  connect_from_host=connect)
    wait_entered = threading.Event()
    original_wait = backend._changed.wait

    def observed_wait(timeout=None):
        wait_entered.set()
        return original_wait(timeout)

    backend._changed.wait = observed_wait
    start = threading.Barrier(3)
    results, failures = [], []

    def caller(port):
        start.wait()
        try:
            results.append(backend.connect_manual("192.168.1.44", port=port))
        except Exception as exc:  # pragma: no cover - captured for assertion below
            failures.append(exc)

    threads = [threading.Thread(target=caller, args=(8009,)) for _ in range(2)]
    for thread in threads:
        thread.start()
    start.wait()
    try:
        assert entered.wait(2)
        assert wait_entered.wait(2), "the second caller did not join the in-flight attempt"
    finally:
        release.set()
    for thread in threads:
        thread.join(2)

    assert all(not thread.is_alive() for thread in threads)
    assert failures == [] and len(results) == 2 and results[0] == results[1]
    assert len(factory_calls) == 1

    other_port = backend.connect_manual("192.168.1.44", port=9000)
    assert other_port.port == 9000
    assert len(factory_calls) == 2 and [endpoint[1] for endpoint in factory_calls] == [8009, 9000]
    backend.close()


def test_failed_manual_connect_wakes_all_waiters_and_can_be_retried():
    entered, release = threading.Event(), threading.Event()
    factory_calls = []

    def connect(endpoint, **_kwargs):
        factory_calls.append(endpoint)
        if len(factory_calls) == 1:
            entered.set()
            assert release.wait(2)
            raise RuntimeError("receiver did not answer")
        return FakeCast(host=endpoint[0], identifier=endpoint[2])

    backend = PyChromecastBackend(discover=mock.Mock(return_value=FakeBrowser()),
                                  connect_from_host=connect)
    wait_entered = threading.Event()
    original_wait = backend._changed.wait

    def observed_wait(timeout=None):
        wait_entered.set()
        return original_wait(timeout)

    backend._changed.wait = observed_wait
    start = threading.Barrier(3)
    results, failures = [], []

    def caller():
        start.wait()
        try:
            results.append(backend.connect_manual("192.168.1.45"))
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=caller) for _ in range(2)]
    for thread in threads:
        thread.start()
    start.wait()
    try:
        assert entered.wait(2)
        assert wait_entered.wait(2), "the second caller did not join the in-flight attempt"
    finally:
        release.set()
    for thread in threads:
        thread.join(2)

    assert all(not thread.is_alive() for thread in threads)
    assert results == [] and len(failures) == 2
    assert all("Cannot connect to Google Cast receiver 192.168.1.45:8009" in str(exc)
               for exc in failures)
    recovered = backend.connect_manual("192.168.1.45")
    assert recovered.host == "192.168.1.45" and len(factory_calls) == 2
    backend.close()


def test_manual_connect_waiters_are_released_when_backend_closes():
    entered, release = threading.Event(), threading.Event()
    casts = []

    def connect(endpoint, **_kwargs):
        entered.set()
        assert release.wait(2)
        cast = FakeCast(host=endpoint[0], identifier=endpoint[2])
        casts.append(cast)
        return cast

    backend = PyChromecastBackend(discover=mock.Mock(return_value=FakeBrowser()),
                                  connect_from_host=connect)
    wait_entered = threading.Event()
    original_wait = backend._changed.wait

    def observed_wait(timeout=None):
        wait_entered.set()
        return original_wait(timeout)

    backend._changed.wait = observed_wait
    start = threading.Barrier(3)
    failures = []

    def caller():
        start.wait()
        try:
            backend.connect_manual("192.168.1.46")
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=caller) for _ in range(2)]
    for thread in threads:
        thread.start()
    start.wait()
    assert entered.wait(2)
    assert wait_entered.wait(2), "the second caller did not join the in-flight attempt"
    backend.close()
    release.set()
    for thread in threads:
        thread.join(2)

    assert all(not thread.is_alive() for thread in threads)
    assert len(failures) == 2 and all("backend is closed" in str(exc) for exc in failures)
    assert casts and casts[0].disconnected == [1]


def test_backend_selection_is_explicit_and_catt_remains_the_fallback():
    fake_library = types.ModuleType("pychromecast")
    fake_library.get_chromecasts = mock.Mock()
    fake_library.get_chromecast_from_host = mock.Mock()
    with mock.patch.dict(sys.modules, {"pychromecast": fake_library}):
        castctl.configure_backend("pychromecast")
        assert isinstance(castctl._backend, PyChromecastBackend)
    castctl.configure_backend("catt")
    assert isinstance(castctl._backend, castctl.CattBackend)
    with mock.patch.dict("os.environ", {"SMOOTHCAST_CAST_BACKEND": "unknown"}):
        with pytest.raises(ValueError, match="must be 'catt' or 'pychromecast'"):
            castctl.configure_backend()


def test_environment_flag_selects_backend_during_fresh_import():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path("src").resolve())
    env["SMOOTHCAST_CAST_BACKEND"] = "pychromecast"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys,types; p=types.ModuleType('pychromecast'); "
            "p.get_chromecasts=lambda **kw: None; "
            "p.get_chromecast_from_host=lambda *args,**kw: None; "
            "sys.modules['pychromecast']=p; import castctl; "
            "from pychromecast_backend import PyChromecastBackend; "
            "assert isinstance(castctl._backend, PyChromecastBackend)",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_running_app_id_is_reported_and_unknown_stays_absent():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    updates = []
    backend.subscribe("Living Room", updates.append)
    media = SimpleNamespace(player_state="IDLE", content_id=None, idle_reason=None)

    cast.status = SimpleNamespace(volume_level=0.6, volume_muted=False, app_id=None)
    cast.media_controller.listener.new_media_status(media)
    cast.status = SimpleNamespace(volume_level=0.6, volume_muted=False, app_id="233637DE")
    cast.status_listener.new_cast_status(cast.status)
    cast.status = SimpleNamespace(volume_level=0.6, volume_muted=False)
    cast.media_controller.listener.new_media_status(media)

    assert updates[0]["app_id"] == ""          # no app running
    assert updates[1]["app_id"] == "233637DE"  # someone else's app
    assert "app_id" not in updates[2]          # cannot tell: fail closed
    backend.close()


def test_status_dict_exposes_standby_and_input_only_when_the_receiver_reports_them():
    backend, _browser = discovered_backend([])
    reported = SimpleNamespace(app_id="", is_stand_by=True, is_active_input=False,
                               volume_level=0.5, volume_muted=False)
    status = backend._status_dict(None, reported)
    assert status["is_stand_by"] is True and status["is_active_input"] is False
    bare = backend._status_dict(None, SimpleNamespace(app_id="", volume_level=0.5, volume_muted=False))
    assert "is_stand_by" not in bare and "is_active_input" not in bare
    backend.close()


@pytest.mark.parametrize("args, code", [
    (("cast", "not-a-url"), "media.url_invalid"),
    (("cast", "http://192.168.1.5/stream"), "media.type_unsupported"),
    (("seek", "not-a-number"), "cast.command_invalid"),
])
def test_command_failures_carry_catalogue_code_and_copy(args, code):
    """#521: each failure returns the reviewed catalogue copy and records its code."""
    import errors

    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    try:
        errors.reset_recent()
        assert backend.command("Living Room", *args) == (False, errors.CATALOGUE[code].message)
        assert [entry["code"] for entry in errors.recent()][-1] == code
    finally:
        backend.close()


def test_no_selectable_subtitle_track_and_unknown_receiver_codes():
    import errors

    cast = FakeCast()
    cast.media_controller.status.subtitle_tracks = {}
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    try:
        errors.reset_recent()
        assert backend.command("Living Room", "subs") == (
            False, errors.CATALOGUE["cast.no_subtitle_track"].message)
        assert errors.recent()[-1]["code"] == "cast.no_subtitle_track"
    finally:
        backend.close()


def test_receiver_failure_message_is_catalogued_and_unchanged():
    import errors

    assert errors.CATALOGUE["cast.command_failed"].message == (
        "The receiver command failed. Check the receiver connection and try again.")

def test_disconnect_invalidates_status_and_reconnect_requires_fresh_observation():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    updates = []
    backend.subscribe("Living Room", updates.append)
    assert backend.info("Living Room")["player_state"] == "PLAYING"
    cast.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
    assert backend.info("Living Room") is None
    assert updates[-1] == {}
    # Media events arriving while disconnected are not current evidence.
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room") is None
    cast.receiver_calls.clear()
    cast.media_controller.calls.clear()   # only requests made by the reconnect count
    cast.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
    # The receiver is asked for fresh status; the object cached before the
    # disconnect is never republished as if it were current.
    assert backend.info("Living Room") is None
    assert updates[-1] == {}
    assert cast.receiver_calls == ["update_status"]
    assert cast.media_controller.calls == [("update_status",)]
    # The receiver's fresh reply is what makes it report again.
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room")["player_state"] == "PLAYING"
    cast.media_controller.status.player_state = "PAUSED"
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room")["player_state"] == "PAUSED"
    assert updates[-1]["player_state"] == "PAUSED"
    backend.close()
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room") is None


def test_receiver_status_during_reconnect_does_not_republish_stale_media_snapshot():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    updates = []
    backend.subscribe("Living Room", updates.append)
    reconnect(cast)

    # A receiver callback can arrive before the requested fresh media reply.
    # It must not pair new receiver data with the controller's stale PLAYING cache.
    cast.status = SimpleNamespace(
        volume_level=0.4, volume_muted=True, app_id="233637DE"
    )
    cast.status_listener.new_cast_status(cast.status)

    current = backend.info("Living Room")
    assert current["player_state"] == "UNKNOWN"
    assert "content_id" not in current
    assert current["volume_level"] == 0.4 and current["volume_muted"] is True
    assert current["app_id"] == "233637DE"
    assert not any(item.get("player_state") == "PLAYING" for item in updates[1:])

    cast.media_controller.status.player_state = "IDLE"
    cast.media_controller.status.idle_reason = "FINISHED"
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room")["player_state"] == "IDLE"
    backend.close()


def reconnect(cast):
    cast.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
    cast.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))


def test_stale_playing_snapshot_is_never_reported_after_the_media_ended_during_the_outage():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    seen = []
    backend.subscribe("Living Room", seen.append)
    assert backend.info("Living Room")["player_state"] == "PLAYING"
    # The TV finished the film while SmoothCast was disconnected, but the
    # controller object still holds the old PLAYING status.
    reconnect(cast)
    assert cast.media_controller.status.player_state == "PLAYING"  # stale cache
    assert backend.info("Living Room") is None
    assert not any(item.get("player_state") == "PLAYING" for item in seen[1:])
    # The fresh receiver reply says it is idle.
    cast.media_controller.status.player_state = "IDLE"
    cast.media_controller.status.idle_reason = "FINISHED"
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room")["player_state"] == "IDLE"
    assert [item.get("player_state") for item in seen[1:] if item] == ["IDLE"]
    backend.close()


def test_failed_refresh_request_neither_raises_nor_invents_a_status():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    assert backend.info("Living Room")["player_state"] == "PLAYING"

    def broken(*_args, **_kwargs):
        raise OSError("socket closed")

    cast.media_controller.update_status = broken
    cast.socket_client.receiver_controller.update_status = broken
    reconnect(cast)                      # must not raise
    assert backend.info("Living Room") is None
    cast.media_controller.listener.new_media_status(cast.media_controller.status)
    assert backend.info("Living Room")["player_state"] == "PLAYING"
    backend.close()


def test_status_is_requested_once_per_reconnect_not_on_every_connected_event():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    cast.receiver_calls.clear()
    cast.media_controller.calls.clear()   # drop the request made at registration
    connected = SimpleNamespace(status="CONNECTED")
    cast.connection_listener.new_connection_status(connected)   # first sight
    assert cast.receiver_calls == ["update_status"]
    cast.connection_listener.new_connection_status(connected)   # already connected
    cast.connection_listener.new_connection_status(connected)
    assert cast.receiver_calls == ["update_status"]
    assert cast.media_controller.calls == [("update_status",)]
    reconnect(cast)
    reconnect(cast)
    assert cast.receiver_calls == ["update_status"] * 3
    assert cast.media_controller.calls == [("update_status",)] * 3
    backend.close()
    cast.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
    cast.connection_listener.new_connection_status(connected)
    assert len(cast.receiver_calls) == 3  # a closed backend asks for nothing


def test_status_subscription_never_connects_a_manual_target_on_ui_context():
    factory = mock.Mock(
        side_effect=lambda host, **_kwargs: FakeCast(
            name=host[0], host=host[0], identifier=host[2]
        )
    )
    backend = PyChromecastBackend(discover=mock.Mock(return_value=FakeBrowser()),
                                  connect_from_host=factory)
    updates = []
    assert backend.subscribe("192.168.1.30", updates.append) is None
    factory.assert_not_called()
    # The existing asynchronous polling fallback establishes the connection.
    assert backend.info("192.168.1.30")["player_state"] == "PLAYING"
    unsubscribe = backend.subscribe("192.168.1.30", updates.append)
    assert unsubscribe is not None and updates[-1]["player_state"] == "PLAYING"
    factory.assert_called_once()
    unsubscribe()
    backend.close()
    assert backend.subscribe("192.168.1.30", updates.append) is None
    assert backend.info("192.168.1.30") is None
    factory.assert_called_once()


@pytest.mark.parametrize("state,expected", [
    ("PLAYING", "pause"),
    ("BUFFERING", "pause"),
    ("PAUSED", "play"),
    ("UNKNOWN", None),
    ("IDLE", None),
    (None, None),
])
def test_toggle_requires_known_receiver_playback_state(state, expected):
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    try:
        if state is None:
            cast.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
        else:
            cast.media_controller.status.player_state = state
            cast.media_controller.listener.new_media_status(cast.media_controller.status)
        cast.media_controller.calls.clear()
        success, message = backend.command("Living Room", "play_toggle")
        if expected is None:
            import errors
            assert not success
            if state is None:   # connection lost: the receiver is simply not connected
                assert message == "Receiver is not connected. Scan the network and choose it again."
            else:               # connected but no usable state: specific, actionable copy
                assert message == errors.CATALOGUE["cast.status_unavailable"].message
            assert cast.media_controller.calls == []
        else:
            assert success
            assert cast.media_controller.calls == [(expected, 12)]
    finally:
        backend.close()


@pytest.mark.parametrize("event", ["LOST", "close"])
def test_initial_status_read_rejects_observation_invalidated_during_read(event):
    receiver = FakeCast()
    backend, _browser = discovered_backend([receiver])
    backend.scan(timeout=0)
    original = backend._status_dict

    def invalidated(media, status):
        snapshot = original(media, status)
        if event == "close":
            backend.close()
        else:
            receiver.connection_listener.new_connection_status(SimpleNamespace(status=event))
        return snapshot

    try:
        with mock.patch.object(backend, "_status_dict", side_effect=invalidated):
            assert backend.info("Living Room") is None
        assert backend.info("Living Room") is None
    finally:
        backend.close()


def test_explicitly_disconnected_receiver_rejects_commands_until_reconnect():
    receiver = FakeCast()
    backend, _browser = discovered_backend([receiver])
    backend.scan(timeout=0)
    try:
        receiver.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
        receiver.media_controller.calls.clear()
        for action in ("play", "pause", "stop"):
            success, message = backend.command("Living Room", action)
            assert not success and message
        assert receiver.media_controller.calls == []
        receiver.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
        success, _ = backend.command("Living Room", "pause")
        assert success
        assert receiver.media_controller.calls[-1] == ("pause", 12)
    finally:
        backend.close()


def _stream_receiver(reply, *, level=0.3, muted=True):
    """A TV at 90% whose live media session is attenuated and muted on its own."""
    cast = FakeCast()
    cast.status = SimpleNamespace(volume_level=0.9, volume_muted=False, app_id="CC1AD845")
    status = cast.media_controller.status
    status.media_session_id, status.supports_stream_volume, status.supports_stream_mute = 7, True, True
    status.volume_level, status.volume_muted = level, muted
    sent = []

    def send_message(data, *, inc_session_id=False, callback_function=None):
        sent.append(data)
        callback_function(True, reply)

    cast.media_controller.send_message = send_message
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    return cast, backend, sent


def test_volume_sets_the_stream_not_the_receiver_master_when_supported():
    """Owner 2026-12-25 reverses #588: the TV's volume moves; the stream is only
    returned to 1.0 so nothing stays secretly attenuated."""
    cast, backend, sent = _stream_receiver({"type": "MEDIA_STATUS"})
    assert backend.command("Living Room", "volume", "25") == (True, "")
    assert [call[0] for call in cast.volume_calls] == [0.25]
    # A receiver ignores a media command that does not name the media session.
    assert sent == [{"type": "SET_VOLUME", "mediaSessionId": 7, "volume": {"level": 1.0}},
                    {"type": "SET_VOLUME", "mediaSessionId": 7, "volume": {"muted": False}}]
    sent.clear()
    assert backend.command("Living Room", "volumemute", "true") == (True, "")
    assert cast.volume_calls[1][:2] == ("mute", True)
    assert sent == [{"type": "SET_VOLUME", "mediaSessionId": 7, "volume": {"muted": False}}]
    info = backend.info("Living Room")
    assert info["volume_level"] == 0.9 and info["volume_muted"] is False  # the TV's own


def test_volume_and_mute_refused_on_the_stream_still_reach_the_receiver():
    cast, backend, _sent = _stream_receiver({"type": "INVALID_REQUEST"})
    assert backend.command("Living Room", "volume", "25") == (True, "")
    assert backend.command("Living Room", "volumemute", "true") == (True, "")
    assert cast.volume_calls[0][0] == 0.25
    assert cast.volume_calls[1][:2] == ("mute", True)


def test_an_unattenuated_stream_is_left_alone():
    cast, backend, sent = _stream_receiver({"type": "MEDIA_STATUS"}, level=1.0, muted=False)
    assert backend.command("Living Room", "volume", "25") == (True, "")
    assert backend.command("Living Room", "volumemute", "true") == (True, "")
    assert sent == [] and len(cast.volume_calls) == 2


def test_status_never_invents_a_volume_the_tv_has_not_reported():
    """No stream level and no default 100% may stand in for the TV's volume."""
    cast, backend, _sent = _stream_receiver({"type": "MEDIA_STATUS"})
    cast.status = SimpleNamespace(volume_level=None, volume_muted=None, app_id="CC1AD845")
    info = backend.info("Living Room") or {}
    assert "volume_level" not in info and "volume_muted" not in info


def test_volume_falls_back_to_receiver_without_stream_volume():
    cast = FakeCast()
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    backend.command("Living Room", "volume", "40")
    assert cast.volume_calls and cast.volume_calls[0][0] == 0.4


def test_cold_status_refresh_coalesces_per_receiver_and_retries_after_failure():
    """#787: one stalled receiver must not hold other status routes hostage."""
    from concurrent.futures import ThreadPoolExecutor

    a = FakeCast()
    b = FakeCast(name="Kitchen", host="192.168.1.26")
    backend, _ = discovered_backend([a, b])
    backend.scan(timeout=0)
    a.media_controller.calls.clear()
    b.media_controller.calls.clear()
    a.receiver_calls.clear()
    b.receiver_calls.clear()
    entered = threading.Event()
    release = threading.Event()

    def failing_refresh():
        a.receiver_calls.append("update_status")
        entered.set()
        assert release.wait(5), "test failed to release receiver A"
        raise OSError("simulated receiver refresh failure")

    a.socket_client.receiver_controller.update_status = failing_refresh
    try:
        with ThreadPoolExecutor(max_workers=7) as pool:
            first = pool.submit(backend._refresh_status, str(a.uuid))
            try:
                assert entered.wait(2)
                duplicates = [pool.submit(backend._refresh_status, str(a.uuid))
                              for _ in range(5)]
                independent = pool.submit(backend._refresh_status, str(b.uuid))
                for duplicate in duplicates:
                    duplicate.result(timeout=2)
                independent.result(timeout=2)
                assert a.receiver_calls == ["update_status"]
                assert b.receiver_calls == ["update_status"]
                assert b.media_controller.calls == [("update_status",)]
                assert not first.done()
            finally:
                release.set()
            first.result(timeout=2)

        # A failure must retire the in-flight marker, allowing a real retry.
        a.socket_client.receiver_controller.update_status = (
            lambda: a.receiver_calls.append("retry"))
        backend._refresh_status(str(a.uuid))
        assert a.receiver_calls == ["update_status", "retry"]
        assert a.media_controller.calls == [("update_status",), ("update_status",)]
    finally:
        backend.close()


def test_retired_connection_callbacks_cannot_overwrite_replacement():
    """#786: every status channel must be fenced by connection identity."""
    old = FakeCast()
    backend, _ = discovered_backend([old])
    backend.scan(timeout=0)
    identifier = str(old.uuid)
    replacement = FakeCast(identifier=old.uuid)
    replacement.media_controller.status.player_state = "PAUSED"
    replacement.media_controller.status.current_time = 42
    seen = []
    backend.subscribe("Living Room", seen.append)
    try:
        # Explicitly simulate registry replacement, not duplicate discovery.
        with backend._changed:
            backend._admit_locked(replacement, replacement.cast_info, identifier)
        replacement.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
        replacement.media_controller.listener.new_media_status(replacement.media_controller.status)
        current = backend.info("Living Room")
        assert current["player_state"] == "PAUSED" and current["current_time"] == 42
        seen.clear()

        old.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
        old.media_controller.listener.new_media_status(old.media_controller.status)
        old.media_controller.listener.load_media_failed(0, 123)
        old.status_listener.new_cast_status(old.status)
        # Also exercise a callback which started before replacement and reached
        # the publication boundary afterwards.
        backend._publish(identifier, {}, connection=old)
        assert backend.info("Living Room") == current
        assert seen == []
        assert old.receiver_calls == []

        replacement.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
        assert backend.info("Living Room") is None and seen == [{}]
        replacement.receiver_calls.clear()
        replacement.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
        replacement.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))
        assert replacement.receiver_calls == ["update_status"]
        replacement.media_controller.listener.new_media_status(replacement.media_controller.status)
        assert backend.info("Living Room")["player_state"] == "PAUSED"
    finally:
        backend.close()


def test_mirror_title_only_metadata_is_retained():
    media = SimpleNamespace(player_state="PLAYING", media_metadata={"title": "Deadpool (2016)"})
    cast = SimpleNamespace(display_name="Chrome Mirroring")
    status = PyChromecastBackend._status_dict(None, media, cast)
    assert status["media_metadata"] == {"title": "Deadpool (2016)"}


def test_exited_cast_app_cannot_keep_external_playback_busy():
    from headless_external import ExternalPlayback

    cast = FakeCast()
    cast.status.app_id = "233637DE"
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    model = ExternalPlayback()
    try:
        model.observe("tv", backend.info("Living Room"), ours=False)
        assert model.active()
        # App exit arrives before a media status update; the controller
        # still contains the old PLAYING sample.
        cast.status.app_id = None
        cast.status_listener.new_cast_status(cast.status)
        sample = backend.info("Living Room")
        assert sample["player_state"] == "UNKNOWN"
        assert "content_id" not in sample and "title" not in sample
        model.observe("tv", sample, ours=False)
        assert not model.active()
        cast.media_controller.listener.new_media_status(cast.media_controller.status)
        assert backend.info("Living Room")["player_state"] == "UNKNOWN"
        # Launching another app is not evidence that its predecessor resumed.
        cast.status.app_id = "NEW"
        cast.status_listener.new_cast_status(cast.status)
        assert backend.info("Living Room")["player_state"] == "UNKNOWN"
        cast.media_controller.listener.new_media_status(cast.media_controller.status)
        model.observe("tv", backend.info("Living Room"), ours=False)
        assert model.active()
    finally:
        backend.close()


@pytest.mark.parametrize("legacy", [True, False])
def test_receiver_volume_and_mute_after_reconnect_across_timeout_signatures(legacy):
    receiver = FakeCast()
    backend, _ = discovered_backend([receiver])
    calls = []
    if legacy:
        receiver.set_volume = lambda level: calls.append(("level", level))
        receiver.set_volume_muted = lambda muted: calls.append(("mute", muted))
    else:
        receiver.set_volume = lambda level, timeout=10: calls.append(("level", level, timeout))
        receiver.set_volume_muted = lambda muted, timeout=10: calls.append(("mute", muted, timeout))
    try:
        backend.scan(timeout=0)
        ident = str(receiver.uuid)
        backend._connection_changed(ident, "DISCONNECTED", connection=receiver)
        assert backend.command("Living Room", "volumemute", "true", timeout=3)[0] is False
        assert calls == []
        # The receiver restarted with no active media session. Use receiver
        # volume rather than addressing a stale stream session.
        receiver.media_controller.status = SimpleNamespace(media_session_id=None)
        backend._connection_changed(ident, "CONNECTED", connection=receiver)
        assert backend.command("Living Room", "volume", "40", timeout=3) == (True, "")
        assert backend.command("Living Room", "volumemute", "true", timeout=3) == (True, "")
        assert backend.command("Living Room", "volumemute", "false", timeout=3) == (True, "")
        expected = [("level", .4), ("mute", True), ("mute", False)]
        assert calls == (expected if legacy else [(*call, 3) for call in expected])
        assert receiver.media_controller.calls.count(("update_status",)) >= 1
    finally:
        backend.close()


@pytest.mark.parametrize("fault", ["media", "cast", "connection"])
def test_partial_listener_registration_rolls_back_and_can_retry(fault):
    failed = FakeCast()
    healthy = FakeCast(identifier=failed.uuid)
    backend, _ = discovered_backend([])
    target, method = {
        "media": (failed.media_controller, "register_status_listener"),
        "cast": (failed, "register_status_listener"),
        "connection": (failed, "register_connection_listener"),
    }[fault]
    try:
        with mock.patch.object(target, method, side_effect=RuntimeError("listener failed")):
            with pytest.raises(RuntimeError, match="listener failed"):
                backend._register(failed)
        assert failed.disconnected == [1]
        assert not backend._casts and not backend._devices
        assert not backend._media_listeners and not backend._cast_status_listeners
        assert not backend._connection_listeners
        assert backend._register(healthy) == str(healthy.uuid)
        assert backend._casts[str(healthy.uuid)] is healthy
        assert not healthy.disconnected
        assert failed.media_controller.calls == []
        assert all(call[0] == "update_status" for call in healthy.media_controller.calls)
    finally:
        backend.close()


@pytest.mark.parametrize("error_name", ["NotConnected", "PyChromecastStopped", "ChromecastConnectionError"])
def test_initial_status_request_on_a_not_yet_connected_receiver_is_not_a_cleanup_failure(error_name, monkeypatch):
    # #5608: a receiver whose socket is still connecting or has just closed raises a typed
    # connection error on the initial status request. That race is expected (status is
    # refreshed on connect), so it must neither be recorded as a failed cleanup nor block
    # admission of the receiver.
    from pychromecast import error as cast_error

    logged = []
    monkeypatch.setattr("pychromecast_backend.error_log.log",
                        lambda *a, **k: logged.append(k.get("code")))
    cast = FakeCast()
    cast.send_app_message = mock.Mock(side_effect=getattr(cast_error, error_name)("not connected"))
    cast.socket_client.send_app_message = cast.send_app_message
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        assert cast.send_app_message.call_count == 1          # the request really was attempted
        assert backend._casts[str(cast.uuid)] is cast           # and the receiver is still admitted
        assert logged == []
    finally:
        backend.close()


def test_unexpected_initial_status_failure_is_still_recorded(monkeypatch):
    # Negative control: only the typed connection-state race is quiet.
    logged = []
    monkeypatch.setattr("pychromecast_backend.error_log.log",
                        lambda *a, **k: logged.append(k.get("code")))
    cast = FakeCast()
    cast.send_app_message = mock.Mock(side_effect=RuntimeError("bug"))
    cast.socket_client.send_app_message = cast.send_app_message
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        assert logged == ["cast.passive_status_failed"]
        assert str(cast.uuid) in backend._casts
    finally:
        backend.close()

@pytest.fixture
def modern_cast_errors(monkeypatch):
    """Model the v14 error API on v13; use the real classes on v14."""
    import pychromecast.error as cast_errors

    class RequestFailed(cast_errors.PyChromecastError):
        pass

    class RequestTimeout(cast_errors.PyChromecastError):
        pass

    if not hasattr(cast_errors, "RequestFailed"):
        monkeypatch.setattr(cast_errors, "RequestFailed", RequestFailed, raising=False)
    if not hasattr(cast_errors, "RequestTimeout"):
        monkeypatch.setattr(cast_errors, "RequestTimeout", RequestTimeout, raising=False)


def _stop_backend(session_id, stop_error=None):
    from pychromecast.error import RequestFailed
    cast = FakeCast()
    cast.media_controller.status.media_session_id = session_id

    def stop(timeout=10.0):
        cast.media_controller.calls.append(("stop", timeout))
        if stop_error is not None:
            raise stop_error
        if session_id is None:
            raise RequestFailed("stop")  # PyChromecast: no session is active
    cast.media_controller.stop = stop
    backend, _browser = discovered_backend([cast])
    backend.scan(timeout=0)
    return backend, cast


def _codes():
    import errors
    return [entry["code"] for entry in errors.recent()]


@pytest.mark.parametrize("status_gone", [False, True])
def test_stop_without_active_media_session_is_success_and_not_a_failure(status_gone, modern_cast_errors):
    import errors
    errors.reset_recent()
    backend, cast = _stop_backend(None)
    if status_gone:
        cast.media_controller.status = None
    with mock.patch("error_log.log") as log:
        assert backend.command("Living Room", "stop") == (True, "")
    log.assert_not_called()
    assert "cast.command_failed" not in _codes()
    backend.close()


def test_stop_failure_with_active_session_still_reports_failure(modern_cast_errors):
    import errors
    from pychromecast.error import RequestFailed
    errors.reset_recent()
    backend, _cast = _stop_backend(7, RequestFailed("stop"))
    with mock.patch("error_log.log") as log:
        accepted, _message = backend.command("Living Room", "stop")
    assert accepted is False
    log.assert_called_once()
    assert "cast.command_failed" in _codes()
    backend.close()


@pytest.mark.parametrize("action", ["play", "pause"])
def test_other_commands_without_session_still_fail(action, modern_cast_errors):
    from pychromecast.error import RequestFailed
    backend, cast = _stop_backend(None)

    def refuse(timeout=10.0):
        raise RequestFailed(action)
    setattr(cast.media_controller, action, refuse)
    with mock.patch("error_log.log"):
        assert backend.command("Living Room", action)[0] is False
    backend.close()


@pytest.mark.parametrize("status,verdict", [
    (None, True), (SimpleNamespace(media_session_id=None), True), (SimpleNamespace(media_session_id=7), False)])
def test_stop_rejection_verdict_depends_only_on_session_state(status, verdict, modern_cast_errors):
    from cast_stop_verdict import stop_rejection_is_success
    from pychromecast.error import RequestFailed
    assert stop_rejection_is_success(RequestFailed("stop"), status) is verdict


def test_stop_rejection_verdict_ignores_other_errors_even_without_session(modern_cast_errors):
    from cast_stop_verdict import stop_rejection_is_success
    from pychromecast.error import RequestTimeout
    for exc in (RequestTimeout("stop", 1.0), RuntimeError("boom")):
        assert stop_rejection_is_success(exc, None) is False


def test_stop_media_runs_call_once_and_reraises_real_failures():
    from cast_stop_verdict import stop_media
    calls = []
    stop_media(lambda: calls.append(1), lambda: pytest.fail("status read without a failure"))
    assert calls == [1]
    with pytest.raises(RuntimeError):
        stop_media(mock.Mock(side_effect=RuntimeError("x")), lambda: None)


def test_cast_contract_exposes_stop_media_lazily_so_cli_paths_stay_light():
    import cast_contract
    import cast_stop_verdict
    assert cast_contract.stop_media is cast_stop_verdict.stop_media
    with pytest.raises(AttributeError):
        cast_contract.not_a_contract_name
    code = ("import sys; sys.path.insert(0, %r); import cast_contract; "
            "assert 'cast_stop_verdict' not in sys.modules")
    src = str(Path(__file__).resolve().parents[1] / "src")
    assert subprocess.run([sys.executable, "-c", code % src]).returncode == 0


def test_legacy_stop_no_session_returns_normally_without_hiding_other_errors(monkeypatch):
    import pychromecast.error as cast_errors
    from cast_stop_verdict import stop_media, stop_rejection_is_success

    # v13.1.0 returns normally when its media controller has no session.
    monkeypatch.delattr(cast_errors, "RequestFailed", raising=False)
    monkeypatch.delattr(cast_errors, "RequestTimeout", raising=False)
    calls = []
    stop_media(lambda: calls.append("stop"), lambda: pytest.fail("unneeded status read"))
    assert calls == ["stop"]
    failure = cast_errors.NotConnected("disconnected")
    assert not stop_rejection_is_success(failure, None)
    with pytest.raises(cast_errors.NotConnected):
        stop_media(mock.Mock(side_effect=failure), lambda: None)


def test_close_classifies_disconnect_and_discovery_failures_and_continues(monkeypatch):
    logged = []
    monkeypatch.setattr("pychromecast_backend.error_log.log",
                        lambda *a, **kw: logged.append(kw["code"]))
    broken = FakeCast()
    healthy = FakeCast(name="Kitchen", host="192.168.1.26")
    backend, browser = discovered_backend([broken, healthy])
    backend.scan(timeout=0)
    broken.disconnect = mock.Mock(side_effect=RuntimeError("socket failure"))
    browser.stop_discovery = mock.Mock(side_effect=OSError("discovery failure"))

    backend.close()
    backend.close()

    broken.disconnect.assert_called_once_with(timeout=2)
    assert healthy.disconnected == [2]
    browser.stop_discovery.assert_called_once_with()
    assert logged == ["cast.receiver_disconnect_failed", "cast.discovery_teardown_failed"]


def test_rejected_connection_disconnect_has_specific_failure_code(monkeypatch):
    logged = []
    monkeypatch.setattr("pychromecast_backend.error_log.log",
                        lambda *a, **kw: logged.append(kw["code"]))
    retained = FakeCast()
    duplicate = FakeCast(identifier=retained.uuid)
    duplicate.disconnect = mock.Mock(side_effect=RuntimeError("socket failure"))
    backend, _ = discovered_backend([retained])
    try:
        backend.scan(timeout=0)
        assert backend._register(duplicate) == str(retained.uuid)
        duplicate.disconnect.assert_called_once_with(timeout=1)
        assert retained.disconnected == []
        assert backend.info("Living Room")["player_state"] == "PLAYING"
        assert logged == ["cast.receiver_disconnect_failed"]
    finally:
        backend.close()


@pytest.mark.parametrize("change", ["app", "receiver-session"])
@pytest.mark.parametrize("media_namespace", [True, False])
def test_direct_cast_replacement_cannot_inherit_paused_media(change, media_namespace):
    from headless_external import ExternalPlayback

    cast = FakeCast()
    cast.status.app_id = "OLD"
    cast.status.session_id = "session-a"
    cast.status.display_name = "Spotify"
    cast.media_controller.status.player_state = "PAUSED"
    cast.media_controller.status.media_metadata = {"title": "Old episode"}
    backend, _ = discovered_backend([cast])
    model = ExternalPlayback()
    try:
        backend.scan(timeout=0)
        original = backend.info("Living Room")
        model.observe("tv", original, ours=False)
        assert model.active() and model.snapshot()["title"] == "Old episode"
        # A receiver-only update within the SAME paused session is legitimate.
        cast.status.volume_level = 0.4
        cast.status_listener.new_cast_status(cast.status)
        assert backend.info("Living Room")["player_state"] == "PAUSED"
        assert backend.info("Living Room")["title"] == "Old episode"
        cast.media_controller.calls.clear()
        if not media_namespace:
            cast.socket_client.app_namespaces = []
        if change == "app":
            cast.status.app_id = "NEW"
            cast.status.display_name = "New app"
        cast.status.session_id = "session-b" if change == "receiver-session" else "session-a"
        cast.status_listener.new_cast_status(cast.status)
        sample = backend.info("Living Room")
        assert sample["player_state"] == "UNKNOWN"
        assert sample["volume_level"] == 0.4
        assert "content_id" not in sample and "title" not in sample
        model.observe("tv", sample, ours=False)
        assert not model.active() and model.snapshot() is None
        assert cast.media_controller.calls == ([("update_status",)] if media_namespace else [])
        # Repeated app/volume callbacks must not resurrect the stale controller.
        cast.status_listener.new_cast_status(cast.status)
        assert backend.info("Living Room")["player_state"] == "UNKNOWN"
        assert cast.media_controller.calls == ([("update_status",)] if media_namespace else [])
        if media_namespace:
            cast.media_controller.status.player_state = "PLAYING"
            cast.media_controller.status.media_metadata = {"title": "New episode"}
            cast.media_controller.listener.new_media_status(cast.media_controller.status)
            sample = backend.info("Living Room")
            model.observe("tv", sample, ours=False)
            assert model.active() and model.snapshot()["title"] == "New episode"
            assert sample["player_state"] == "PLAYING"
    finally:
        backend.close()


def _real_media_cast():
    """A fake receiver with the installed library's own media controller (no socket)."""
    media = pytest.importorskip("pychromecast.controllers.media")
    cast = FakeCast()
    cast.status.app_id, cast.status.session_id, cast.status.display_name = "APP", "s", "Spotify"
    controller = cast.media_controller = media.MediaController()
    controller.send_message = mock.Mock()  # nothing reaches a receiver

    def reply(*status):
        controller.receive_message(None, {"type": "MEDIA_STATUS", "status": list(status)})

    return cast, controller, reply


_PAUSED_EPISODE = {"mediaSessionId": 1, "playerState": "PAUSED", "currentTime": 90,
                   "media": {"contentId": "episode", "metadata": {"title": "Old episode"}}}


def test_empty_media_status_reply_retires_a_paused_external_episode():
    # A receiver with no media session answers an empty list, which the library
    # leaves unapplied while still notifying listeners with the old status (#8664).
    from headless_external import ExternalPlayback

    cast, _controller, reply = _real_media_cast()
    backend, _ = discovered_backend([cast])
    model = ExternalPlayback(submit=lambda *_args, **_kwargs: False)  # no lookups
    try:
        backend.scan(timeout=0)
        reply(_PAUSED_EPISODE)
        model.observe("tv", backend.info("Living Room"), ours=False)
        assert model.snapshot()["paused"] is True
        # A confirmed pause and a sparse update of the same session stay visible.
        reply(_PAUSED_EPISODE)
        reply({"mediaSessionId": 1, "playerState": "PAUSED"})
        assert backend.info("Living Room")["title"] == "Old episode"
        reply()
        for _ in range(2):  # later receiver-only reports must not restore it
            sample = backend.info("Living Room")
            assert sample["player_state"] == "UNKNOWN"
            assert "title" not in sample and "content_id" not in sample
            cast.status_listener.new_cast_status(cast.status)
        model.observe("tv", sample, ours=False)
        assert model.snapshot() is None
        reply({"mediaSessionId": 2, "playerState": "PLAYING",
               "media": {"metadata": {"title": "New episode"}}})
        assert backend.info("Living Room")["title"] == "New episode"
    finally:
        backend.close()


def test_empty_media_status_reply_keeps_the_finished_reason():
    cast, _controller, reply = _real_media_cast()
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        reply(_PAUSED_EPISODE)
        reply({"mediaSessionId": 1, "playerState": "IDLE", "idleReason": "FINISHED"})
        reply()
        sample = backend.info("Living Room")
        assert (sample["player_state"], sample["idle_reason"]) == ("IDLE", "FINISHED")
    finally:
        backend.close()


def test_status_updates_within_one_clock_tick_are_both_published():
    # Equal ``last_updated`` values are not an unapplied reply (coarse clocks, #8664).
    media = pytest.importorskip("pychromecast.controllers.media")
    cast, _controller, reply = _real_media_cast()
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        with mock.patch.object(media, "datetime") as clock:
            # A new but equal stamp per reply. PyChromecast 14 calls now(), 13.1.0 utcnow().
            clock.now.side_effect = lambda _zone: datetime.datetime(2026, 1, 1, tzinfo=_zone)
            clock.utcnow.side_effect = lambda: datetime.datetime(2026, 1, 1)
            reply(_PAUSED_EPISODE)
            reply({"mediaSessionId": 1, "playerState": "PLAYING"})
        assert backend.info("Living Room")["player_state"] == "PLAYING"
    finally:
        backend.close()


def _reconnect(cast, controller):
    """What the library does: the channel drops, its status is blanked, the socket returns."""
    cast.connection_listener.new_connection_status(SimpleNamespace(status="LOST"))
    controller.channel_disconnected()
    cast.connection_listener.new_connection_status(SimpleNamespace(status="CONNECTED"))


def test_an_empty_reply_after_a_reconnect_says_there_is_no_media():
    cast, controller, reply = _real_media_cast()
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        reply(_PAUSED_EPISODE)
        _reconnect(cast, controller)
        cast.status_listener.new_cast_status(cast.status)
        assert backend.info("Living Room")["media_absent"] is False  # nothing answered yet
        stamps = []
        for _ in range(3):  # every answer counts on its own, whatever came between
            reply()
            sample = backend.info("Living Room")
            assert (sample["player_state"], sample["media_absent"]) == ("UNKNOWN", True)
            assert sample["app_id"] == "APP" and "content_id" not in sample
            stamps.append(sample["status_stamp"])
            cast.status_listener.new_cast_status(cast.status)
            assert backend.info("Living Room")["media_absent"] is False
        assert stamps == sorted(stamps)
        reply(_PAUSED_EPISODE)
        assert backend.info("Living Room")["title"] == "Old episode"
    finally:
        backend.close()


@pytest.mark.parametrize("before", ["nothing", "playback", "an empty answer"])
def test_the_librarys_own_blank_status_is_not_an_answer(before):
    # A dropped channel notifies a blank status too, while the socket may still be up.
    cast, controller, reply = _real_media_cast()
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        if before == "playback":
            reply(_PAUSED_EPISODE)
        elif before == "an empty answer":
            reply()
        for _ in range(3):
            controller.channel_disconnected()
            sample = backend.info("Living Room")
            assert sample["player_state"] == "UNKNOWN"
            assert sample.get("media_absent") is not True
        _reconnect(cast, controller)
        controller.channel_connected()  # only asks
        assert (backend.info("Living Room") or {}).get("media_absent") is not True
    finally:
        backend.close()


def test_empty_media_reply_is_distinct_from_receiver_only_refresh():
    cast, _controller, reply = _real_media_cast()
    backend, _ = discovered_backend([cast])
    try:
        backend.scan(timeout=0)
        reply(_PAUSED_EPISODE)
        reply()
        empty = backend.info("Living Room")
        assert empty["player_state"] == "UNKNOWN" and empty["media_absent"] is True
        assert isinstance(empty["status_stamp"], float)
        cast.status_listener.new_cast_status(cast.status)
        app_only = backend.info("Living Room")
        assert app_only["player_state"] == "UNKNOWN" and app_only["media_absent"] is False
        assert "status_stamp" not in app_only
        reply()
        assert backend.info("Living Room")["media_absent"] is True
        reply(_PAUSED_EPISODE)
        assert backend.info("Living Room")["player_state"] == "PAUSED"
    finally:
        backend.close()
