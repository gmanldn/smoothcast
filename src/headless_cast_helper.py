"""``catt cast`` stand-in for a headless receiver given as ``host:port`` (#2007).

The streamer loads media through a helper subprocess invoked as
``-d NAME cast --stream-type T -l TITLE [--no-subs|-s FILE] URL``. ``catt`` can
only reach port 8009 by name, so the windowless core runs this helper instead:
it connects to the one configured receiver with PyChromecast (the backend's own
library) and sends the same media LOAD. GTK-free.
"""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import sys
import threading
import time

from cast_connect_retry import (CONNECT_DEADLINE_S, CONNECT_WAIT_S, connect_with_one_retry,
                                load_and_await, reply_data, retry_while_connecting)
import frozen_runtime
from media_worker_reservation import canonical_cast_uuid
import paths

DEFAULT_APP = "CC1AD845"
RECEIVER_NAMESPACE = "urn:x-cast:com.google.cast.receiver"
MEDIA_NAMESPACE = "urn:x-cast:com.google.cast.media"
RECOVERY_TIMEOUT = 5.0


def _guard_identity(guard):
    if not isinstance(guard, dict) or set(guard) != {
            "receiver_session_id", "media_session_id", "content_id"}:
        raise ValueError("invalid recovery identity")
    session, media, content = (guard["receiver_session_id"], guard["media_session_id"],
                               guard["content_id"])
    if (not isinstance(session, str) or not 0 < len(session) <= 128
            or type(media) is not int or media <= 0
            or not isinstance(content, str) or not 0 < len(content) <= 4096):
        raise ValueError("invalid recovery identity")
    return session, media, content


def recovery_command(address, device, guard):
    """One immutable, single-use helper route for a prepared recovery LOAD."""
    session, media, content = _guard_identity(guard)
    encoded = json.dumps({"receiver_session_id": session, "media_session_id": media,
                          "content_id": content}, separators=(",", ":"))
    used = False

    def build(args):
        nonlocal used
        if used or args[:3] != ["-d", device, "cast"]:
            raise RuntimeError("recovery LOAD route refused")
        used = True
        return frozen_runtime.cast_helper_command(
            Path(__file__).resolve(), [address, "--sc-recovery-guard", encoded, *args])

    return build


def _request(socket, destination, namespace, payload, deadline):
    """One correlated response, compatible with PyChromecast 13 and 14."""
    ready = threading.Event()
    response = []

    def received(*args):
        response.append(reply_data(args))
        ready.set()

    if deadline <= time.monotonic():
        raise TimeoutError("recovery status budget exhausted")
    socket.send_message(destination, namespace, payload, callback_function=received)
    if not ready.wait(max(0.0, deadline - time.monotonic())):
        raise TimeoutError("recovery response not confirmed")
    if time.monotonic() >= deadline or not response or not isinstance(response[0], dict):
        raise RuntimeError("recovery response not confirmed")
    return response[0]


def _recovery_transport(reply, session):
    """Only the existing, awake, selected default app is eligible."""
    state = reply.get("status")
    if (reply.get("type") != "RECEIVER_STATUS" or not isinstance(state, dict)
            or state.get("isStandBy") is not False or state.get("isActiveInput") is not True):
        raise RuntimeError("receiver power or input not confirmed")
    apps = state.get("applications")
    if not isinstance(apps, list) or len(apps) != 1 or not isinstance(apps[0], dict):
        raise RuntimeError("receiver app not confirmed")
    app = apps[0]
    transport = app.get("transportId")
    if (app.get("appId") != DEFAULT_APP or app.get("sessionId") != session
            or not isinstance(transport, str) or not 0 < len(transport) <= 128):
        raise RuntimeError("receiver session changed")
    return transport


def _failed_media_matches(reply, media, content):
    rows = reply.get("status")
    if reply.get("type") != "MEDIA_STATUS" or not isinstance(rows, list) or len(rows) != 1:
        return False
    row = rows[0]
    return (isinstance(row, dict) and type(row.get("mediaSessionId")) is int
            and row["mediaSessionId"] == media and row.get("playerState") == "IDLE"
            and row.get("idleReason") == "ERROR"
            and isinstance(row.get("media"), dict)
            and row["media"].get("contentId") == content)


def conditional_load(cast, guard, url, title, stream_type):
    """Opt-in recovery transport. No app launch, redirect or automatic send retry.

    Cast V2 lacks an atomic compare-and-LOAD against other senders in the same
    app. This is a fresh observation and pinned destination, not a CAS.
    """
    session, media, content = _guard_identity(guard)
    socket = cast.socket_client
    deadline = time.monotonic() + RECOVERY_TIMEOUT
    receiver = _request(socket, "receiver-0", RECEIVER_NAMESPACE,
                        {"type": "GET_STATUS"}, deadline)
    destination = _recovery_transport(receiver, session)
    status = _request(socket, destination, MEDIA_NAMESPACE, {"type": "GET_STATUS"}, deadline)
    if not _failed_media_matches(status, media, content):
        raise RuntimeError("failed media session no longer confirmed")
    # Recheck the connection's latest state immediately before the only LOAD.
    # Do not use play_media/send_app_message: they may launch or retarget.
    app = cast.status
    current = cast.media_controller.status
    if (socket.destination_id != destination or socket.session_id != session
            or MEDIA_NAMESPACE not in socket.app_namespaces
            or getattr(app, "app_id", None) != DEFAULT_APP
            or getattr(app, "session_id", None) != session
            or getattr(app, "is_stand_by", None) is not False
            or getattr(app, "is_active_input", None) is not True
            or getattr(current, "media_session_id", None) != media
            or getattr(current, "content_id", None) != content
            or getattr(current, "player_state", None) != "IDLE"
            or getattr(current, "idle_reason", None) != "ERROR"):
        raise RuntimeError("receiver changed before recovery LOAD")
    payload = {"type": "LOAD", "sessionId": session, "autoplay": True,
               "currentTime": 0, "media": {
                   "contentId": url, "contentType": "application/vnd.apple.mpegurl",
                   "streamType": stream_type, "metadata": {"metadataType": 0, "title": title}}}
    reply = _request(socket, destination, MEDIA_NAMESPACE, payload, deadline)
    rows = reply.get("status")
    if (reply.get("type") != "MEDIA_STATUS" or not isinstance(rows, list)
            or len(rows) != 1 or not isinstance(rows[0], dict)
            or not isinstance(rows[0].get("media"), dict)
            or rows[0]["media"].get("contentId") != url
            or rows[0].get("playerState") not in {"BUFFERING", "PLAYING", "PAUSED"}):
        raise RuntimeError("recovery LOAD acknowledgement uncertain")


def parse(argv: list[str]) -> tuple[str, str, str]:
    """Return (url, title, stream_type) from catt-style cast arguments."""
    if len(argv) < 4 or argv[0] != "-d" or argv[2] != "cast":
        raise ValueError("usage: -d DEVICE cast [--stream-type T] [-l TITLE] URL")
    rest, title, stream_type, url = argv[3:], "SmoothCast", "BUFFERED", ""
    index = 0
    while index < len(rest):
        option = rest[index]
        if option in ("--stream-type", "-l", "-s", "--seek-to") and index + 1 < len(rest):
            if option == "--stream-type":
                stream_type = rest[index + 1].upper()
            elif option == "-l":
                title = rest[index + 1]
            index += 2
        elif option.startswith("-"):
            index += 1  # e.g. --no-subs
        else:
            url, index = option, index + 1
    if not url:
        raise ValueError("no media URL")
    return url, title, stream_type


def start_time(argv: list[str]) -> dict:
    """The ``--seek-to`` second as a LOAD argument, or nothing."""
    if "--seek-to" not in argv[:-1]:
        return {}
    return {"current_time": max(0.0, float(argv[argv.index("--seek-to") + 1]))}


def verify_target_uuid(host: str, expected: str) -> None:
    """Read the actual device UUID, never infer identity from address or name."""
    from pychromecast.dial import get_device_info

    info = get_device_info(host, timeout=2.0)
    if (info is None or not getattr(info, "uuid", None)
            or canonical_cast_uuid(str(info.uuid)) != canonical_cast_uuid(expected)):
        raise PermissionError("Cast target identity changed")


def cast_from_host(pychromecast, host: str, port: int, name: str):
    """``get_chromecast_from_host`` with the cast type filled in, so nothing probes (#9013).

    An empty type makes PyChromecast's constructor ask the device over HTTP first,
    for up to 30 s, spending the window the connect retry needs.
    """
    port = port or 8009
    models = pychromecast.models
    host_info = getattr(models, "HostServiceInfo", None)
    services: object
    if host_info is not None:  # PyChromecast 14
        services = {host_info(host, port)}
    else:  # PyChromecast 13
        services = [getattr(models, "ServiceInfo")(pychromecast.const.SERVICE_TYPE_HOST, (host, port))]
    info = models.CastInfo(services, None, "SmoothCast receiver", name, host, port,
                           "cast" if port == 8009 else "group", None)
    return pychromecast.get_chromecast_from_cast_info(
        info, None, tries=1, retry_wait=0.2, timeout=CONNECT_WAIT_S)


def main(argv: list[str]) -> int:
    try:
        address, args = argv[0], argv[1:]
        guard = None
        target = None
        if args[:1] == ["--sc-target-uuid"]:
            target = canonical_cast_uuid(args[1])
            args = args[2:]
        if paths.media_worker_id() is not None and target is None:
            raise PermissionError("scoped Cast helper requires target UUID")
        if args[:1] == ["--sc-recovery-guard"]:
            guard = json.loads(args[1])
            _guard_identity(guard)
            args = args[2:]
        host, _, port = address.rpartition(":")
        url, title, stream_type = parse(args)
        if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            try:
                ip = ipaddress.ip_address(host.strip("[]"))
                if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                    ip = ip.ipv4_mapped
                allowed = ip.is_loopback
            except ValueError:
                allowed = False
            if not allowed:
                raise PermissionError("test context refuses non-loopback Cast receiver")
        if target is not None:
            if guard is not None:
                raise PermissionError("scoped recovery LOAD is not qualified")
            verify_target_uuid(host, target)
        import pychromecast
        from pychromecast.error import NotConnected
        cast, lost = connect_with_one_retry(
            lambda: cast_from_host(pychromecast, host, int(port), address))
        if guard is not None:
            conditional_load(cast, guard, url, title, stream_type)
            return 0
        def start_app():
            if target is not None:
                verify_target_uuid(host, target)
            return cast.start_app(DEFAULT_APP)

        # A second connection attempt spends from the same window the streamer allows.
        retry_while_connecting(start_app, not_connected=NotConnected,
                               deadline_s=max(0.0, CONNECT_DEADLINE_S - lost))
        controller = cast.media_controller
        content_type = "application/vnd.apple.mpegurl" if ".m3u8" in url else "video/mp4"

        def load(callback_function):
            # Until the app is up, PyChromecast defers the LOAD to its socket thread,
            # where a reconnect's NotConnected is only logged and the LOAD is lost (#9746).
            if (getattr(cast.status, "app_id", None) != DEFAULT_APP
                    or MEDIA_NAMESPACE not in cast.socket_client.app_namespaces):
                raise NotConnected("the media receiver app is not ready")
            if target is not None:
                verify_target_uuid(host, target)
            return controller.play_media(url, content_type, title=title, stream_type=stream_type,
                                         callback_function=callback_function, **start_time(args))

        load_and_await(load, controller, not_connected=NotConnected)
        return 0
    except Exception as exc:  # noqa: BLE001 - the helper's contract is an exit status plus one line
        print(f"headless cast helper failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
