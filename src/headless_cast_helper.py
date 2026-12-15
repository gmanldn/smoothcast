"""``catt cast`` stand-in for a headless receiver given as ``host:port`` (#2007).

The streamer loads media through a helper subprocess invoked as
``-d NAME cast --stream-type T -l TITLE [--no-subs|-s FILE] URL``. ``catt`` can
only reach port 8009 by name, so the windowless core runs this helper instead:
it connects to the one configured receiver with PyChromecast (the backend's own
library) and sends the same media LOAD. GTK-free.
"""
from __future__ import annotations

import ipaddress
import os
import sys

DEFAULT_APP = "CC1AD845"
CONNECT_DEADLINE_S = 20.0  # under the streamer's 30 s catt-style confirmation
CONNECT_POLL_S = 0.2


def retry_while_connecting(call, *, not_connected, deadline_s=CONNECT_DEADLINE_S,
                           clock=None, sleep=None):
    """Run ``call`` again while PyChromecast says the socket is (re)connecting.

    ``cast.wait`` returns on the first status, but the client can still drop into
    a reconnect before the next send; that raises ``NotConnected`` ("is
    connecting...") and used to fail the whole LOAD. Bounded by ``deadline_s``;
    any other error, or the deadline, still propagates as one clear failure.
    """
    import time
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    deadline = clock() + deadline_s
    while True:
        try:
            return call()
        except not_connected:
            if clock() >= deadline:
                raise
            sleep(CONNECT_POLL_S)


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


def main(argv: list[str]) -> int:
    try:
        address, args = argv[0], argv[1:]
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
        import pychromecast
        cast = pychromecast.get_chromecast_from_host(
            (host, int(port), None, "SmoothCast receiver", address), tries=1, retry_wait=0.2, timeout=5)
        from pychromecast.error import NotConnected
        cast.wait(timeout=5)
        retry_while_connecting(lambda: cast.start_app(DEFAULT_APP), not_connected=NotConnected)
        controller = cast.media_controller
        content_type = "application/vnd.apple.mpegurl" if ".m3u8" in url else "video/mp4"
        retry_while_connecting(
            lambda: controller.play_media(url, content_type, title=title, stream_type=stream_type),
            not_connected=NotConnected)
        controller.block_until_active(timeout=10)
        return 0
    except Exception as exc:  # noqa: BLE001 - the helper's contract is an exit status plus one line
        print(f"headless cast helper failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
