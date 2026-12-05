"""Verify the browser entry against the room selected by the installer."""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import socket
import sys
from contextlib import closing
from urllib.parse import urlsplit

import lan_guard

ENTRY_HOST = lan_guard.ENTRY_NAME
HTTP_PORT = 80
HTTP_TIMEOUT = 2.0
MAX_CONFIG_BYTES = 4096
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in
                         ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class EntryCheckError(ValueError):
    """A LAN entry check failed and cannot qualify installation."""


def _room_address(url: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(url)
        address = ipaddress.IPv4Address(parsed.hostname or "")
        port = HTTP_PORT if parsed.port is None else parsed.port
    except ValueError as exc:
        raise EntryCheckError("Expected the selected room's private IPv4 HTTP URL.") from exc
    if (parsed.scheme != "http" or parsed.netloc not in {str(address), f"{address}:{port}"}
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment or port == 0
            or not any(address in net for net in PRIVATE_NETWORKS)):
        raise EntryCheckError("Expected the selected room's private IPv4 HTTP URL.")
    return str(address), port


def _is_room_page(response: http.client.HTTPResponse) -> bool:
    return response.status == 200 and response.headers.get_content_type() == "text/html"


def verify(url: str, expected_build: str) -> None:
    """Raise unless the native resolver and default HTTP port reach the selected build.

    Installer callers should run this probe in a subprocess with a wall-clock
    deadline because native name resolution can block independently of HTTP.
    """
    address, port = _room_address(url)
    if not expected_build:
        raise EntryCheckError("Expected the selected room's build identity.")
    try:
        records = socket.getaddrinfo(ENTRY_HOST, HTTP_PORT, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise EntryCheckError(f"{ENTRY_HOST} did not resolve through the native resolver.") from exc
    if {record[4][0] for record in records} != {address}:
        raise EntryCheckError(f"{ENTRY_HOST} does not resolve exclusively to the selected room.")

    # Connect to the verified numeric address and keep the browser Host header.
    # A second lookup or automatic redirect could send checks to a different host.
    expected_target = f"http://{ENTRY_HOST}:{port}/"
    try:
        with closing(http.client.HTTPConnection(address, HTTP_PORT, timeout=HTTP_TIMEOUT)) as entry:
            entry.request("GET", "/", headers={"Host": ENTRY_HOST})
            landing = entry.getresponse()
            if port == HTTP_PORT:
                valid = _is_room_page(landing)
            else:
                valid = (landing.status == 302
                         and landing.headers.get_all("Location") == [expected_target])
            if not valid:
                raise EntryCheckError(f"{ENTRY_HOST} does not open the selected room.")
    except (OSError, http.client.HTTPException) as exc:
        raise EntryCheckError(f"Could not reach {ENTRY_HOST} on TCP port 80.") from exc

    host = ENTRY_HOST if port == HTTP_PORT else f"{ENTRY_HOST}:{port}"
    try:
        if port != HTTP_PORT:
            with closing(http.client.HTTPConnection(address, port, timeout=HTTP_TIMEOUT)) as room:
                room.request("GET", "/", headers={"Host": host})
                if not _is_room_page(room.getresponse()):
                    raise EntryCheckError("The selected room did not serve its browser page.")
        with closing(http.client.HTTPConnection(address, port, timeout=HTTP_TIMEOUT)) as room:
            room.request("GET", "/api/config", headers={"Host": host})
            config = room.getresponse()
            if config.status != 200:
                raise EntryCheckError("The selected room did not serve its public build identity.")
            raw = config.read(MAX_CONFIG_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise EntryCheckError("Could not read the selected room's public build identity.") from exc
    try:
        identity = json.loads(raw) if len(raw) <= MAX_CONFIG_BYTES else None
    except ValueError:
        identity = None
    if not isinstance(identity, dict) or identity.get("build") != expected_build:
        raise EntryCheckError("The selected room did not report the expected build.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the SmoothCast LAN entry after provisioning")
    parser.add_argument("room_url", help="Expected private numeric HTTP room URL")
    parser.add_argument("room_build", help="Expected public room build identity")
    args = parser.parse_args()
    try:
        verify(args.room_url, args.room_build)
    except EntryCheckError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Verified http://{ENTRY_HOST}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
