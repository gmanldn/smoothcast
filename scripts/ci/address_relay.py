#!/usr/bin/env python3
"""Runs in a Windows container: one address in the place of an outside computer (#10889).

    address_relay.py ADDRESS HOST

The container takes ADDRESS and passes on what reaches its port 443 to the same port of HOST. So the
checks reach their stand-in the way they would reach a site, and no address of the machine itself is used.
"""
from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time

PORT = 443
TAKE = ("$at = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' } | Select-Object -First 1; "
        "New-NetIPAddress -InterfaceIndex $at.InterfaceIndex -IPAddress %s -PrefixLength 32 -SkipAsSource $true "
        "-PolicyStore ActiveStore -ErrorAction Stop")


def copy(source: socket.socket, target: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            target.sendall(data)
    except OSError:
        pass
    for sock in (source, target):  # one side ended: so does the other
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def serve(client: socket.socket, host: str) -> None:
    with client:
        try:
            upstream = socket.create_connection((host, PORT), 10)
        except OSError:
            return
        with upstream:
            upstream.settimeout(None)
            back = threading.Thread(target=copy, args=(upstream, client), daemon=True)
            back.start()
            copy(client, upstream)
            back.join()


def packets(address: str, host: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as incoming, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as outgoing:
        incoming.bind((address, PORT))
        while True:
            try:
                outgoing.sendto(incoming.recv(2048), (host, PORT))
            except OSError:  # Windows reports an earlier packet that nobody took
                continue


def listening(address: str, seconds: float = 30.0) -> socket.socket:
    """A new address is not usable at once."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return socket.create_server((address, PORT))
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def main() -> int:
    address, host = sys.argv[1:]
    subprocess.run(["powershell", "-NoProfile", "-Command", TAKE % address], check=True, timeout=120)
    server = listening(address)
    threading.Thread(target=packets, args=(address, host), daemon=True).start()
    print("ready", flush=True)
    while True:
        client, _ = server.accept()
        threading.Thread(target=serve, args=(client, host), daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
