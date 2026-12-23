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

from cast_connect_retry import retry_while_connecting
from media_worker_reservation import canonical_cast_uuid
import paths

DEFAULT_APP = "CC1AD845"
RECEIVER_NAMESPACE = "urn:x-cast:com.google.cast.receiver"
MEDIA_NAMESPACE = "urn:x-cast:com.google.cast.media"
RECOVERY_TIMEOUT = 5.0
LOAD_REPLY_TIMEOUT = 10.0
REFUSED_REPLIES = frozenset({"LOAD_FAILED", "INVALID_REQUEST", "ERROR"})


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
        return [sys.executable, str(Path(__file__).resolve()), address,
                "--sc-recovery-guard", encoded, *args]

    return build


def _reply_data(args):
    """Reply payload from a request callback: 13 passes (data), 14 (success, data)."""
    if len(args) == 1:
        return args[0]
    return args[1] if len(args) == 2 and args[0] is True else None


def _request(socket, destination, namespace, payload, deadline):
    """One correlated response, compatible with PyChromecast 13 and 14."""
    ready = threading.Event()
    response = []

    def received(*args):
        response.append(_reply_data(args))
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
        if option in ("--stream-type", "-l", "-s") and index + 1 < len(rest):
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


def verify_target_uuid(host: str, expected: str) -> None:
    """Read the actual device UUID, never infer identity from address or name."""
    from pychromecast.dial import get_device_info

    info = get_device_info(host, timeout=2.0)
    if (info is None or not getattr(info, "uuid", None)
            or canonical_cast_uuid(str(info.uuid)) != canonical_cast_uuid(expected)):
        raise PermissionError("Cast target identity changed")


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
        cast = pychromecast.get_chromecast_from_host(
            (host, int(port), None, "SmoothCast receiver", address), tries=1, retry_wait=0.2, timeout=5)
        from pychromecast.error import NotConnected
        cast.wait(timeout=5)
        if guard is not None:
            conditional_load(cast, guard, url, title, stream_type)
            return 0
        def start_app():
            if target is not None:
                verify_target_uuid(host, target)
            return cast.start_app(DEFAULT_APP)

        retry_while_connecting(start_app, not_connected=NotConnected)
        controller = cast.media_controller
        content_type = "application/vnd.apple.mpegurl" if ".m3u8" in url else "video/mp4"
        answered = threading.Event()
        replies = []

        def loaded(*args):
            data = _reply_data(args)
            if isinstance(data, dict):  # an unsent attempt reports no payload
                replies.append(data)
                answered.set()

        def load():
            if target is not None:
                verify_target_uuid(host, target)
            return controller.play_media(url, content_type, title=title, stream_type=stream_type,
                                         callback_function=loaded)

        retry_while_connecting(load, not_connected=NotConnected)
        deadline = time.monotonic() + LOAD_REPLY_TIMEOUT
        # The receiver's answer to this LOAD: an explicit refusal fails the helper now, so the
        # streamer need not wait out its confirmation window (#4858). Silence stays a success.
        if answered.wait(LOAD_REPLY_TIMEOUT) and replies[0].get("type") in REFUSED_REPLIES:
            raise RuntimeError(f"receiver refused the LOAD ({replies[0]['type']})")
        controller.block_until_active(timeout=max(0.0, deadline - time.monotonic()))
        return 0
    except Exception as exc:  # noqa: BLE001 - the helper's contract is an exit status plus one line
        print(f"headless cast helper failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
