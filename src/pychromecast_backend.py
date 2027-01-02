"""Persistent Google Cast connections backed by PyChromecast.

This adapter is opt-in while the protocol-level parity suite is being built.
It owns discovery, receiver connections and push-driven media status; callers
remain GTK-free and marshal listener callbacks onto their own UI loop.
"""
from __future__ import annotations

import inspect
import re
import mimetypes
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, cast
from urllib.parse import unquote, urlsplit

import errors
import error_log
from cast_contract import (
    CastError, COMMAND_TIMEOUT_MESSAGE, Device, NO_DEVICE_MESSAGE,
    log_backend_failure, stop_media, validate_manual_target,
)
from progress_model import ReceiverInfo


StatusListener = Callable[[ReceiverInfo], None]

# MediaController.update_status() can implicitly LAUNCH its supporting app
# when the receiver has no media namespace. Observation must never do that.
_MEDIA_NAMESPACE = "urn:x-cast:com.google.cast.media"


def _library_error() -> type[Exception]:
    from pychromecast.error import PyChromecastError  # lazy: keeps the library off the import path
    return PyChromecastError


def _request_passive_media_status(receiver: Any) -> None:
    """Read the existing app only; never fall back to a launch-capable controller."""
    socket = receiver.socket_client
    if _MEDIA_NAMESPACE in socket.app_namespaces:
        # send_app_message rechecks the namespace and never launches an app,
        # including when the app disappears between the two checks.
        socket.send_app_message(_MEDIA_NAMESPACE, {"type": "GET_STATUS"})



def _fail(code: str) -> tuple[bool, str]:
    """Failure result carrying reviewed catalogue copy; records the code (#521)."""
    errors.record(code)
    return False, errors.CATALOGUE[code].message


def _media_call(method: Callable[..., Any], *args: Any, timeout: float,
                **kwargs: Any) -> Any:
    """Call Cast APIs across PyChromecast 13 and 14 timeout signatures."""
    if "timeout" in inspect.signature(method).parameters:
        kwargs["timeout"] = timeout
    return method(*args, **kwargs)


_METADATA_TEXT = ("title", "subtitle", "artist", "seriesTitle", "albumName")
_METADATA_INT = ("season", "episode", "seasonNumber", "episodeNumber", "width", "height")
# Explicit units only; generic "size", "bitrate" and customData are ambiguous.
_METADATA_FACTS = {
    "size_bytes": ("sizeBytes", 2**53 - 1),
    "bitrate_bps": ("bitrateBps", 10**10),
    "frame_rate": ("frameRate", 1000),
    "sample_rate_hz": ("sampleRateHz", 10**6),
    "audio_channels": ("audioChannels", 256),
}
_METADATA_CODECS = {"video_codec": "videoCodec", "audio_codec": "audioCodec"}


def _metadata_summary(metadata: object) -> dict:
    """The small, typed subset of Cast media metadata external playback shows (#3920):
    text labels, episode/size integers and bounded artwork alternatives."""
    if not isinstance(metadata, dict):
        return {}
    summary: dict = {}
    for key in _METADATA_TEXT:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            summary[key] = value.strip()[:256]
    for key in _METADATA_INT:
        value = metadata.get(key)
        if type(value) is int and 0 <= value <= 100_000:
            summary[key] = value
    for key, (alias, maximum) in _METADATA_FACTS.items():
        value = metadata.get(key, metadata.get(alias))
        if isinstance(value, (int, float)) and type(value) in (int, float) and 0 < value <= maximum:
            summary[key] = value
    for key, alias in _METADATA_CODECS.items():
        value = metadata.get(key, metadata.get(alias))
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", value):
            summary[key] = value
    # Cast MovieMediaMetadata explicitly identifies the film release date.
    # Do not interpret an episode's originalAirdate as a movie release.
    release = metadata.get("releaseDate")
    if (type(metadata.get("metadataType")) is int and metadata["metadataType"] == 1
            and isinstance(release, str)
            and re.fullmatch(r"(?:19[2-9]|20[0-4])\d(?:-\d{2}-\d{2})?", release)):
        summary["metadataType"] = 1
        summary["releaseDate"] = release
    images = metadata.get("images")
    if isinstance(images, list):
        from external_art_policy import canonical_external_art

        candidates: list[dict[str, str]] = []
        seen = set()
        for image in images[:8]:
            url = image.get("url") if isinstance(image, dict) else None
            if not isinstance(url, str) or not url.startswith(("https://", "http://")) or len(url) > 2048:
                continue
            canonical = canonical_external_art(url)
            # Keep the legacy first candidate for presentation compatibility.
            # Only allowlisted, canonical URLs may be added as alternatives.
            candidate = (canonical or url) if not candidates else canonical
            if candidate and candidate not in seen:
                candidates.append({"url": candidate})
                seen.add(candidate)
        if candidates:
            summary["images"] = candidates
    return summary


def _unattenuate_stream(media: Any, key: str, timeout: float) -> None:
    """Return this stream's own volume (``level`` to 1.0) or mute (``muted`` off) to
    neutral, so only the TV's volume decides what is heard. Best effort: the TV's
    command already succeeded, so a session that cannot or will not answer is left.

    The request must name the media session, or the receiver ignores it."""
    status = getattr(media, "status", None)
    session = getattr(status, "media_session_id", None)
    supported, current, neutral = (
        ("supports_stream_mute", "volume_muted", False) if key == "muted"
        else ("supports_stream_volume", "volume_level", 1.0))
    if (session is None or getattr(status, supported, False) is not True
            or getattr(status, current, neutral) == neutral):
        return
    done = threading.Event()
    try:
        media.send_message(
            {"type": "SET_VOLUME", "mediaSessionId": session, "volume": {key: neutral}},
            inc_session_id=True, callback_function=lambda *_result: done.set())
        done.wait(timeout)
    except Exception:  # noqa: BLE001 - the TV volume is already set; do not fail the command
        error_log.log("Could not reset the Cast stream volume", exc_info=True)


def _cast_options(args: tuple[str, ...]) -> tuple[str, str, str]:
    """Read the catt-style ``cast`` flags the streamer sends: URL, stream type, title.

    ``--stream-type live`` must reach the receiver as LIVE (a live HLS encode is
    not a seekable BUFFERED file) and ``-l`` carries the title shown on screen.
    """
    url, stream_type, title = "", "BUFFERED", ""
    items = list(args)
    index = 0
    while index < len(items):
        arg = items[index]
        if arg == "--stream-type" and index + 1 < len(items):
            stream_type = "LIVE" if items[index + 1].lower() == "live" else "BUFFERED"
            index += 2
        elif arg == "-l" and index + 1 < len(items):
            title = items[index + 1]
            index += 2
        elif arg == "-s" and index + 1 < len(items):
            index += 2   # receiver subtitle sidecar: not carried by this transport
        else:
            if arg.startswith(("http://", "https://")):
                url = arg
            index += 1
    return url, stream_type, title


class _MediaStatusListener:
    def __init__(self, backend: PyChromecastBackend, identifier: str, cast: Any):
        self.backend = backend
        self.identifier = identifier
        self.cast = cast
        controller = getattr(cast, "media_controller", None)
        self._seen = getattr(controller, "status", None)
        self._applied = getattr(self._seen, "last_updated", None)

    def new_media_status(self, status: Any) -> None:
        # An empty MEDIA_STATUS (no media session) is notified without being
        # applied: ``last_updated`` stands still and the old playback remains (#8664).
        # Only a received message notifies the same status object twice: a dropped
        # channel always replaces it with a new, blank one, which is no answer. After
        # that an empty answer leaves the blank as it is: UNKNOWN, never applied (#10658).
        applied = getattr(status, "last_updated", None)
        # Identity, not equality: two applied updates can share one clock tick.
        ended = (status is self._seen and applied is self._applied
                 and str(getattr(status, "player_state", "")) in (
                     ("UNKNOWN",) if applied is None else ("PLAYING", "PAUSED", "BUFFERING")))
        self._seen, self._applied = status, applied
        with self.backend._lock:
            if (self.backend._closed
                    or self.backend._casts.get(self.identifier) is not self.cast
                    or self.backend._connection_state.get(self.identifier, "CONNECTED") != "CONNECTED"):
                return
            cast_status = getattr(self.cast, "status", None)
            if ended or (cast_status is not None and hasattr(cast_status, "app_id")
                         and cast_status.app_id in (None, "")):
                # A late media event cannot resurrect an exited app.
                self.backend._awaiting_media_status.add(self.identifier)
            else:
                self.backend._awaiting_media_status.discard(self.identifier)
        # Keep the running app id on media-status publishes too (#420).
        snapshot = self.backend._status_dict(None if ended else status, cast_status)
        if ended:
            snapshot["media_absent"] = True
            snapshot["status_stamp"] = time.time()
        self.backend._publish(self.identifier, snapshot, connection=self.cast)

    def load_media_failed(self, _queue_item_id: int, error_code: int) -> None:
        self.backend._publish(
            self.identifier,
            {"player_state": "IDLE", "idle_reason": "ERROR", "error_code": error_code},
            connection=self.cast,
        )


class _ConnectionListener:
    def __init__(self, backend: PyChromecastBackend, identifier: str, cast: Any):
        self.backend = backend
        self.identifier = identifier
        self.cast = cast

    def new_connection_status(self, status: Any) -> None:
        self.backend._connection_changed(self.identifier, status, self.cast)


class _CastStatusListener:
    def __init__(self, backend: PyChromecastBackend, identifier: str, cast: Any):
        self.backend = backend
        self.identifier = identifier
        self.cast = cast

    def new_cast_status(self, status: Any) -> None:
        with self.backend._lock:
            if (self.backend._closed
                    or self.backend._casts.get(self.identifier) is not self.cast
                    or self.backend._connection_state.get(self.identifier, "CONNECTED") != "CONNECTED"):
                return
            previous = self.backend._status.get(self.identifier, {})
            app = getattr(status, "app_id", None)
            session = getattr(status, "session_id", None)
            old_app = previous.get("app_id")
            old_session = previous.get("receiver_session_id")
            # Direct app replacement need not emit an intermediate IDLE/app-exit.
            # The controller cache belongs to the previous receiver session,
            # even when the new app happens to have the same app ID.
            replaced = (
                isinstance(app, str) and bool(app)
                and isinstance(old_app, str) and app != old_app
            ) or (
                isinstance(session, str) and 0 < len(session) <= 128
                and isinstance(old_session, str) and bool(old_session)
                and session != old_session
            )
            if replaced or (hasattr(status, "app_id") and app in (None, "")):
                self.backend._awaiting_media_status.add(self.identifier)
            awaiting_media = self.identifier in self.backend._awaiting_media_status
        cast = self.cast
        assert cast is not None  # a listener only exists for an admitted connection
        media_status = cast.media_controller.status if not awaiting_media else None
        self.backend._publish(
            self.identifier, self.backend._status_dict(media_status, status),
            connection=self.cast,
        )
        if replaced:
            # Ask the existing app for fresh evidence. Never launch an app
            # merely to discover its playback, and never hold the registry lock.
            try:
                _request_passive_media_status(cast)
            except Exception:  # noqa: BLE001 - status request is optional
                error_log.log("Cast replacement status request failed", exc_info=True,
                              code="cast.passive_status_failed")


@dataclass
class _ManualConnectAttempt:
    done: bool = False
    device: Device | None = None
    error: str | None = None


class PyChromecastBackend:
    """Manage long-lived PyChromecast connections and map SmoothCast commands."""

    supports_push_status = True

    def __init__(
        self,
        *,
        discover: Callable[..., Any] | None = None,
        connect_from_host: Callable[..., Any] | None = None,
    ) -> None:
        if discover is None or connect_from_host is None:
            try:
                import pychromecast
            except ImportError as exc:
                raise CastError("PyChromecast is not installed in this environment") from exc
            discover = discover or pychromecast.get_chromecasts
            connect_from_host = connect_from_host or pychromecast.get_chromecast_from_host
        try:
            from pychromecast.error import RequestTimeout
        except ImportError:
            self._request_timeout_errors: tuple[type[BaseException], ...] = ()
        else:
            self._request_timeout_errors = (RequestTimeout,)

        self._discover = discover
        self._connect_from_host = connect_from_host
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._browser: Any | None = None
        self._casts: dict[str, Any] = {}
        self._devices: dict[str, Device] = {}
        self._media_listeners: dict[str, _MediaStatusListener] = {}
        self._cast_status_listeners: dict[str, _CastStatusListener] = {}
        self._connection_listeners: dict[str, _ConnectionListener] = {}
        self._status: dict[str, ReceiverInfo] = {}
        self._awaiting_media_status: set[str] = set()
        self._subscribers: dict[str, set[StatusListener]] = {}
        self._connection_state: dict[str, str] = {}
        self._passive_evidence: dict[str, tuple[Any, float]] = {}
        self._status_refreshing: set[str] = set()
        self._manual_connects: dict[tuple[str, int], _ManualConnectAttempt] = {}
        self._discovering = False
        self._closed = False

    def scan(self, timeout: float = 30) -> list[Device]:
        """Start one ongoing mDNS browser and return discovered receivers.

        A cold call waits up to ``timeout`` for discovery. Once the persistent
        browser has known receivers, later calls return the current snapshot
        immediately while discovery continues in the background. PyChromecast
        maintains receiver connection threads.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        start_discovery = False
        with self._changed:
            if self._closed:
                raise CastError("Cast backend is closed")
            if self._browser is not None and self._devices:
                return sorted(self._devices.values(), key=lambda item: item.name.casefold())
            while self._browser is None and self._discovering and timeout > 0 and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._changed.wait(remaining)
            if self._closed:
                raise CastError("Cast backend is closed")
            if self._browser is None and not self._discovering:
                self._discovering = True
                start_discovery = True

        if start_discovery:
            try:
                browser = self._discover(
                    blocking=False,
                    callback=self._discovered,
                    tries=None,
                    retry_wait=5,
                    timeout=max(1.0, min(timeout, 15.0)),
                )
            except Exception as exc:  # noqa: BLE001 - third-party discovery failure is re-raised as a coded CastError
                with self._changed:
                    self._discovering = False
                    self._changed.notify_all()
                raise errors.coded(
                    CastError(f"Google Cast discovery failed: {exc}"), "discovery.failed"
                ) from exc
            with self._changed:
                self._discovering = False
                closed = self._closed
                if not closed:
                    self._browser = browser
                self._changed.notify_all()
            if closed:
                try:
                    browser.stop_discovery()
                except Exception:  # noqa: BLE001 - late discovery teardown is best-effort
                    error_log.log("Late Cast discovery teardown failed", exc_info=True, code="cast.discovery_teardown_failed")
                raise CastError("Cast backend is closed")

        with self._changed:
            while timeout > 0 and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._changed.wait(remaining)
            return sorted(self._devices.values(), key=lambda item: item.name.casefold())

    def _discovered(self, cast: Any) -> None:
        try:
            self._register(cast)
        except Exception:  # noqa: BLE001 - a malformed mDNS record must not kill zeroconf's thread
            # A malformed or stale mDNS record must not kill zeroconf's thread.
            return

    def _register(self, cast: Any) -> str:
        cast_info = cast.cast_info
        identifier = str(cast_info.uuid)
        admitted = False
        registration_error = None
        with self._changed:
            if self._casts.get(identifier) is cast:
                return identifier
            if not self._closed and identifier not in self._casts:
                endpoint_device = next(
                    (device for device in self._devices.values()
                     if device.host == cast_info.host and device.port == cast_info.port),
                    None,
                )
                if endpoint_device is None:
                    try:
                        self._admit_locked(cast, cast_info, identifier)
                        admitted = True
                    except Exception as exc:  # noqa: BLE001 - roll back partial third-party registration
                        registration_error = exc
                        for table in (self._casts, self._devices, self._media_listeners,
                                      self._cast_status_listeners, self._connection_listeners,
                                      self._status, self._connection_state, self._subscribers,
                                      self._passive_evidence):
                            table.pop(identifier, None)
                        self._awaiting_media_status.discard(identifier)
                        self._status_refreshing.discard(identifier)
                        self._changed.notify_all()
                else:
                    identifier = endpoint_device.uuid

        if admitted:
            # A new receiver's socket may be slow to accept a status request.
            # Never hold the shared registry lock during that request.
            try:
                _request_passive_media_status(cast)
            except _library_error():
                pass  # connecting or just closed (#5608): status is requested again on connect
            except Exception:  # noqa: BLE001 - the initial status request is optional
                error_log.log("Initial Cast status request failed", exc_info=True, code="cast.passive_status_failed")
            return identifier

        # A rejected connection can wait on its socket thread. Keep unrelated
        # receiver status and commands free to acquire the registry lock.
        try:
            cast.disconnect(timeout=1)
        except Exception:  # noqa: BLE001 - best-effort disconnect of rejected connection
            error_log.log("Disconnect of rejected Cast connection failed", exc_info=True, code="cast.receiver_disconnect_failed")
        if registration_error is not None:
            raise registration_error
        return identifier

    def _admit_locked(self, cast: Any, cast_info: Any, identifier: str) -> None:
        name = cast_info.friendly_name or cast_info.host
        self._casts[identifier] = cast
        self._devices[identifier] = Device(
            name=name,
            host=cast_info.host,
            port=cast_info.port,
            model=cast_info.model_name or "",
            manufacturer=cast_info.manufacturer or "",
            uuid=identifier,
        )
        media_listener = _MediaStatusListener(self, identifier, cast)
        cast_status_listener = _CastStatusListener(self, identifier, cast)
        connection_listener = _ConnectionListener(self, identifier, cast)
        self._media_listeners[identifier] = media_listener
        self._cast_status_listeners[identifier] = cast_status_listener
        self._connection_listeners[identifier] = connection_listener
        cast.media_controller.register_status_listener(media_listener)
        cast.register_status_listener(cast_status_listener)
        cast.register_connection_listener(connection_listener)
        self._changed.notify_all()

    def connect_manual(self, address: str, *, port: int = 8009) -> Device:
        """Connect directly to a user-selected private IPv4 Cast target."""
        host = validate_manual_target(address)
        endpoint = (host, port)
        with self._changed:
            if self._closed:
                raise CastError("Cast backend is closed")
            existing = next((d for d in self._devices.values()
                             if d.host == host and d.port == port), None)
            if existing is not None:
                return existing
            attempt = self._manual_connects.get(endpoint)
            if attempt is None:
                attempt = _ManualConnectAttempt()
                self._manual_connects[endpoint] = attempt
                owner = True
            else:
                owner = False
            if not owner:
                while not attempt.done and not self._closed:
                    self._changed.wait()
                if attempt.error is not None:
                    raise CastError(attempt.error)
                if attempt.device is not None:
                    return attempt.device
                raise CastError("Cast backend is closed")

        identifier = uuid.uuid5(uuid.NAMESPACE_URL, f"smoothcast-cast:{host}:{port}")
        try:
            cast = self._connect_from_host(
                (host, port, identifier, None, host),
                tries=None,
                retry_wait=5,
            )
            registered_identifier = self._register(cast)
        except Exception as exc:  # noqa: BLE001 - third-party connect failure is re-raised as CastError
            failure = CastError(f"Cannot connect to Google Cast receiver {host}:{port}: {exc}")
            with self._changed:
                attempt.error = str(failure)
                attempt.done = True
                if self._manual_connects.get(endpoint) is attempt:
                    self._manual_connects.pop(endpoint, None)
                self._changed.notify_all()
            raise failure from exc

        with self._changed:
            device = self._devices.get(registered_identifier)
            if self._closed or device is None:
                attempt.error = "Cast backend is closed" if self._closed else "Cast receiver was not registered"
            else:
                attempt.device = device
            attempt.done = True
            if self._manual_connects.get(endpoint) is attempt:
                self._manual_connects.pop(endpoint, None)
            self._changed.notify_all()
            if attempt.error is not None or device is None:
                raise CastError(attempt.error or "Cast receiver was not registered")
            return device

    def _resolve(self, target: str, *, allow_connect: bool = True) -> tuple[str | None, str | None]:
        value = target.strip()
        if not value:
            return None, NO_DEVICE_MESSAGE
        with self._lock:
            if self._closed:
                return None, "Cast backend is closed"
            matches = [
                identifier
                for identifier, device in self._devices.items()
                if value in {identifier, device.name, device.host}
            ]
        matches = list(dict.fromkeys(matches))
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, "Several Google Cast receivers have that name; select one by address."
        if not allow_connect:
            return None, "Receiver is not connected."
        try:
            manual = self.connect_manual(value)
        except ValueError:
            return None, "Receiver is not connected. Scan the network or enter a private LAN IPv4 address."
        except CastError:
            log_backend_failure("Google Cast receiver connection failed", exc_info=True)
            return None, "Could not connect to the receiver. Check its power and network connection."
        return manual.uuid, None

    def info(self, device: str, timeout: float = 8) -> ReceiverInfo | None:
        identifier, error = self._resolve(device)
        if identifier is None:
            return None
        cached = self._cached_status(identifier)
        if cached is not None:
            return cached or None
        with self._lock:
            # Once connection events are available, never reconstruct state
            # from media-controller objects cached before a disconnect.
            if identifier in self._connection_state or self._closed:
                return None
            cast = self._casts.get(identifier)
        if cast is None:
            return None
        try:
            media_status = cast.media_controller.status
            cast_status = cast.status
            snapshot = self._status_dict(media_status, cast_status)
        except Exception:  # noqa: BLE001 - status read falls back to the cached status
            return self._cached_status(identifier) or None
        self._publish(identifier, snapshot, connection=cast)
        # Publication may reject an observation raced by a disconnect or close.
        # Return only the accepted cache, never the discarded local snapshot.
        return self._cached_status(identifier) or None

    def command(self, device: str, *args: str, timeout: float = 12) -> tuple[bool, str]:
        if not args:
            return False, "No Cast command was provided."
        identifier, error = self._resolve(device)
        if identifier is None:
            return False, error or NO_DEVICE_MESSAGE
        with self._lock:
            if self._closed or self._connection_state.get(identifier, "CONNECTED") != "CONNECTED":
                return _fail("cast.not_connected")
            cast = self._casts.get(identifier)
        if cast is None:
            return _fail("cast.not_connected")

        media = cast.media_controller
        action = args[0].lower()
        try:
            if action == "play":
                _media_call(media.play, timeout=timeout)
            elif action == "pause":
                _media_call(media.pause, timeout=timeout)
            elif action == "play_toggle":
                status = self.info(device, timeout=timeout) or {}
                state = status.get("player_state")
                if state in {"PLAYING", "BUFFERING"}:
                    _media_call(media.pause, timeout=timeout)
                elif state == "PAUSED":
                    _media_call(media.play, timeout=timeout)
                else:
                    # Never guess a toggle direction from an unknown state.
                    return _fail("cast.status_unavailable")
            elif action == "stop":
                stop_media(lambda: _media_call(media.stop, timeout=timeout), lambda: media.status)
            elif action == "seek" and len(args) > 1:
                _media_call(media.seek, float(args[1]), timeout=timeout)
            elif action == "volume" and len(args) > 1:
                level = max(0.0, min(1.0, float(args[1]) / 100.0))
                _media_call(cast.set_volume, level, timeout=timeout)  # the TV's own volume
                _unattenuate_stream(media, "level", timeout)
                _unattenuate_stream(media, "muted", timeout)
            elif action == "volumemute" and len(args) > 1:
                muted = args[1].lower() == "true"
                _media_call(cast.set_volume_muted, muted, timeout=timeout)
                _unattenuate_stream(media, "muted", timeout)
            elif action == "subs":
                if len(args) > 1 and args[1] == "-n":
                    _media_call(media.disable_subtitle, timeout=timeout)
                else:
                    status = media.status
                    tracks = getattr(status, "subtitle_tracks", {}) or {}
                    track_ids = sorted(int(track_id) for track_id in tracks if str(track_id).isdigit())
                    if not track_ids:
                        return _fail("cast.no_subtitle_track")
                    _media_call(media.enable_subtitle, track_ids[0], timeout=timeout)
            elif action == "cast":
                url, stream_type, requested_title = _cast_options(args[1:])
                if not url:
                    return _fail("media.url_invalid")
                parsed = urlsplit(url)
                content_type = mimetypes.guess_type(parsed.path)[0] or ""
                if parsed.path.lower().endswith(".m3u8"):
                    # Keep the HLS playlist MIME stable across OS-specific
                    # mimetypes databases (notably macOS' x-mpegurl alias).
                    content_type = "application/vnd.apple.mpegurl"
                if not content_type:
                    return _fail("media.type_unsupported")
                title = requested_title or PurePosixPath(unquote(parsed.path)).name or "SmoothCast media"
                media_info = None
                if parsed.path.endswith("-fmp4.m3u8"):
                    # Cast defaults unspecified HLS segment formats to TS.
                    # Declare both tracks so the default receiver parses the
                    # experimental CMAF playlist correctly (#246).
                    media_info = {
                        "hlsSegmentFormat": "fmp4",
                        "hlsVideoSegmentFormat": "fmp4",
                    }
                options: dict[str, Any] = {"title": title, "stream_type": stream_type}
                if media_info is not None:
                    options["media_info"] = media_info
                _media_call(media.play_media, url, content_type, timeout=timeout, **options)
            else:
                return False, f"Unsupported Google Cast command: {action}"
        except (TypeError, ValueError):
            return _fail("cast.command_invalid")
        except Exception as exc:  # noqa: BLE001 - classify receiver transport failures at this boundary
            log_backend_failure("Google Cast receiver command failed", exc_info=True)
            if self._request_timeout_errors and isinstance(exc, self._request_timeout_errors):
                errors.record("cast.receiver_offline")
                return False, COMMAND_TIMEOUT_MESSAGE
            return _fail("cast.command_failed")
        return True, ""

    def subscribe(
        self, device: str, listener: StatusListener,
    ) -> Callable[[], None] | None:
        # watch_status is called on GTK's main context. A new manual-IP
        # connection must happen in the fallback status worker, never here.
        identifier, _error = self._resolve(device, allow_connect=False)
        if identifier is None:
            return None
        with self._lock:
            if self._closed:
                return None
            subscribers = self._subscribers.setdefault(identifier, set())
            subscribers.add(listener)
            current = self._status.get(identifier)
        if current is not None:
            listener(cast(ReceiverInfo, dict(current)))

        def unsubscribe() -> None:
            with self._lock:
                self._subscribers.get(identifier, set()).discard(listener)

        return unsubscribe

    def request_media_status(self, device: str) -> None:
        """Ask a connected receiver's running app where it is; the answer is pushed (#10650)."""
        identifier, _error = self._resolve(device, allow_connect=False)
        if identifier is None:
            return
        with self._lock:
            receiver = self._casts.get(identifier)
            if (self._closed or receiver is None
                    or self._connection_state.get(identifier, "CONNECTED") != "CONNECTED"):
                return
        _request_passive_media_status(receiver)

    def _status_dict(self, media_status: Any, cast_status: Any | None = None) -> ReceiverInfo:
        if media_status is None and cast_status is None:
            return {"player_state": "UNKNOWN"}
        status: ReceiverInfo = {}
        # Receiver-level evidence of no running app invalidates the media
        # controller's previous session cache. It does not prove FINISHED.
        if (cast_status is not None and hasattr(cast_status, "app_id")
                and cast_status.app_id in (None, "")):
            media_status = None
        if media_status is not None:
            for field in (
                "player_state", "current_time", "duration", "content_id",
                "idle_reason", "media_session_id",
            ):
                value = getattr(media_status, field, None)
                if value is not None:
                    status[field] = value
            applied = getattr(media_status, "last_updated", None)
            if isinstance(applied, datetime):
                status["status_stamp"] = applied.timestamp()  # equal on redelivery
            rate = getattr(media_status, "playback_rate", None)
            if type(rate) in (int, float):
                status["playback_rate"] = float(cast(float, rate))
            metadata = getattr(media_status, "media_metadata", {}) or {}
            title = metadata.get("title") if isinstance(metadata, dict) else None
            if title:
                status["title"] = str(title)
            # Facts about media another sender started (#3920): emitted only when the
            # receiver reported them with the expected type, so absent stays unknown.
            stream_type = getattr(media_status, "stream_type", None)
            if isinstance(stream_type, str) and stream_type:
                status["stream_type"] = stream_type[:64]
            content_type = getattr(media_status, "content_type", None)
            if isinstance(content_type, str) and content_type:
                status["content_type"] = content_type[:64]
            commands = getattr(media_status, "supported_media_commands", None)
            if type(commands) is int and commands >= 0:
                status["supported_media_commands"] = commands
            described = _metadata_summary(metadata)
            # Canonical source facts feed the runtime hint and passive harvester.
            if "width" in described:
                status["width"] = described["width"]
            if "height" in described:
                status["height"] = described["height"]
            if "size_bytes" in described:
                status["size_bytes"] = described["size_bytes"]
            if "bitrate_bps" in described:
                status["bitrate_bps"] = described["bitrate_bps"]
            if "frame_rate" in described:
                status["frame_rate"] = described["frame_rate"]
            if "sample_rate_hz" in described:
                status["sample_rate_hz"] = described["sample_rate_hz"]
            if "audio_channels" in described:
                status["audio_channels"] = described["audio_channels"]
            if "video_codec" in described:
                status["video_codec"] = described["video_codec"]
            if "audio_codec" in described:
                status["audio_codec"] = described["audio_codec"]
            if set(described) - {"title"} or (described and str(getattr(cast_status, "display_name", "")).strip().casefold() == "chrome mirroring"):
                # Preserve explicitly reported media title separately from the mirror app label.
                status["media_metadata"] = described
        elif cast_status is not None:
            # Receiver app status alone cannot distinguish an idle receiver
            # from an active media app whose media snapshot has not arrived.
            status["player_state"] = "UNKNOWN"
            status["media_absent"] = False  # receiver-only update, not an empty MEDIA_STATUS
        if cast_status is not None:
            # Receiver-level facts let callers prove the TV is on its backdrop
            # before showing anything unprompted (#420); absent means unknown.
            if hasattr(cast_status, "app_id"):
                status["app_id"] = cast_status.app_id
            stand_by = getattr(cast_status, "is_stand_by", None)
            if isinstance(stand_by, bool):
                status["is_stand_by"] = stand_by
            active_input = getattr(cast_status, "is_active_input", None)
            if isinstance(active_input, bool):
                status["is_active_input"] = active_input
            level = getattr(cast_status, "volume_level", None)
            muted = getattr(cast_status, "volume_muted", None)
            # Volume and mute are the TV's own, never the stream's and never a
            # default: unknown stays absent so no control shows a made-up level.
            if level is not None:
                status["volume_level"] = level
            if muted is not None:
                status["volume_muted"] = bool(muted)
            # Real CastStatus always has app_id (None = no app). A status without
            # the attribute stays "unknown" so idle-slate checks fail closed (#420).
            if hasattr(cast_status, "app_id"):
                app_id = cast_status.app_id
                status["app_id"] = app_id if isinstance(app_id, str) else ""
            receiver_session = getattr(cast_status, "session_id", None)
            if isinstance(receiver_session, str) and 0 < len(receiver_session) <= 128:
                status["receiver_session_id"] = receiver_session
            display_name = getattr(cast_status, "display_name", None)
            if isinstance(display_name, str) and display_name.strip():
                status["display_name"] = display_name.strip()[:80]
            status_text = getattr(cast_status, "status_text", None)
            if isinstance(status_text, str) and status_text.strip():
                status["status_text"] = status_text.strip()[:256]
            # A TV in standby or on another input must not be woken or switched.
            stand_by = getattr(cast_status, "is_stand_by", None)
            if isinstance(stand_by, bool):
                status["is_stand_by"] = stand_by
            active_input = getattr(cast_status, "is_active_input", None)
            if isinstance(active_input, bool):
                status["is_active_input"] = active_input
        return status

    def _publish(self, identifier: str, status: ReceiverInfo, *,
                 connection: Any | None = None) -> None:
        with self._lock:
            if (self._closed
                    or (connection is not None and self._casts.get(identifier) is not connection)
                    or (status and self._connection_state.get(identifier, "CONNECTED") != "CONNECTED")):
                return
            if status and connection is not None and self._connection_state.get(identifier) == "CONNECTED":
                self._passive_evidence[identifier] = (connection, time.monotonic())
            self._status[identifier] = cast(ReceiverInfo, dict(status))
            listeners = tuple(self._subscribers.get(identifier, ()))
        for listener in listeners:
            with self._lock:
                if (self._closed
                        or (connection is not None and self._casts.get(identifier) is not connection)
                        or listener not in self._subscribers.get(identifier, ())):
                    continue
            try:
                listener(cast(ReceiverInfo, dict(status)))
            except Exception:  # noqa: BLE001 - one bad listener must not stop the others
                continue

    def passive_reachable(self, host: str, port: int) -> bool:
        """Fresh accepted status on the same connected endpoint; no socket I/O."""
        with self._lock:
            if self._closed:
                return False
            now = time.monotonic()
            return any(
                device.host == host and device.port == port
                and self._connection_state.get(identifier) == "CONNECTED"
                and (evidence := self._passive_evidence.get(identifier)) is not None
                and self._casts.get(identifier) is evidence[0]
                and 0 <= now - evidence[1] <= 30.0
                for identifier, device in self._devices.items())

    def _cached_status(self, identifier: str) -> ReceiverInfo | None:
        with self._lock:
            status = self._status.get(identifier)
            return cast(ReceiverInfo, dict(status)) if status is not None else None

    def _connection_changed(self, identifier: str, status: Any,
                            connection: Any | None = None) -> None:
        value = str(getattr(status, "status", status)).upper()
        with self._lock:
            if (self._closed or (connection is not None
                                 and self._casts.get(identifier) is not connection)):
                return
            previously = self._connection_state.get(identifier)
            self._connection_state[identifier] = value
            if value != "CONNECTED":
                # Empty status is explicit unavailability, not IDLE or proof
                # of completion. Discard all previously cached media evidence.
                self._status[identifier] = {}
                self._passive_evidence.pop(identifier, None)
                self._awaiting_media_status.add(identifier)
        if value != "CONNECTED":
            self._publish(identifier, {}, connection=connection)
        elif previously != "CONNECTED":
            # The receiver came back online. PyChromecast only emits media-status
            # events on change, so a receiver that reconnects while still playing
            # the same content fires no new event and would otherwise appear to
            # stop reporting playback. Re-observe the current status so the device
            # keeps reporting playback instead of going silent.
            self._refresh_status(identifier, connection=connection)

    def _refresh_status(self, identifier: str, *, connection: Any | None = None) -> None:
        """Request fresh receiver and media status after a reconnect."""
        with self._lock:
            if (self._closed or identifier not in self._casts
                    or (connection is not None and self._casts.get(identifier) is not connection)
                    or identifier in self._status_refreshing):
                return
            cast = self._casts.get(identifier)
            if cast is None:  # a vanished connection has nothing to refresh
                return
            self._status_refreshing.add(identifier)
        # Never republish controller objects cached before the disconnect:
        # they may describe media that is no longer playing. The fresh replies
        # arrive through the registered status listeners.
        try:
            for request in (
                lambda: cast.socket_client.receiver_controller.update_status(),
                lambda: _request_passive_media_status(cast),
            ):
                try:
                    request()
                except Exception:  # noqa: BLE001 - a refresh request is best-effort
                    continue
        finally:
            with self._lock:
                self._status_refreshing.discard(identifier)

    def close(self) -> None:
        with self._changed:
            if self._closed:
                return
            self._closed = True
            self._status.clear()
            self._passive_evidence.clear()
            self._subscribers.clear()
            browser = self._browser
            casts = tuple(self._casts.values())
            self._browser = None
            self._changed.notify_all()
        for chromecast in casts:
            try:
                chromecast.disconnect(timeout=2)
            except Exception:  # noqa: BLE001 - best-effort disconnect on close
                error_log.log("Cast receiver disconnect on close failed", exc_info=True,
                              code="cast.receiver_disconnect_failed")
        if browser is not None:
            try:
                browser.stop_discovery()
            except Exception:  # noqa: BLE001 - best-effort stop on close
                error_log.log("Cast discovery stop on close failed", exc_info=True, code="cast.discovery_teardown_failed")
