"""Jellyfin apps find a server by asking the whole network "Who is JellyfinServer?" on UDP 7359.

This answers them with the room's address, name and id, which is what the server's public page
says anyway. Only home-network addresses get an answer, and few of them, so it cannot be used to
flood anybody. A room that is only on this computer has nobody to tell and never listens.
"""
from __future__ import annotations

import functools
import json
import os
import socket
import sys
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import error_log
import room_presence
import task_runtime

PORT = 7359
QUESTION = b"who is jellyfinserver?"
WINDOW, MOST, MOST_EACH = 5.0, 40, 6            # apps ask two to four times in a row
WAKE = 1.0


class Discovery:
    def __init__(self, listener: socket.socket, describe: Callable[[str], dict[str, Any]], *,
                 allowed: Callable[[str], bool] = room_presence.is_lan_address,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.listener, self._describe, self._allowed, self._clock = listener, describe, allowed, clock
        self._answered: deque[tuple[float, str]] = deque(maxlen=MOST)
        listener.settimeout(WAKE)
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        if runtime.spawn_daemon("tv-apps-discovery", self._scope, self._run, thread_name="sc-tv-apps-find") is None:
            listener.close()

    def close(self) -> None:
        self._scope.cancel()
        self.listener.close()

    def _run(self, scope: task_runtime.Scope) -> None:
        while not scope.cancelled:
            try:
                asked, peer = self.listener.recvfrom(256)
                if asked.strip(b"\0 \r\n").lower() == QUESTION and self._may_answer(peer[0]):
                    self.listener.sendto(json.dumps(self._describe(peer[0])).encode(), peer)
            except TimeoutError:
                continue
            except OSError:                     # closed, or a peer that is already gone
                if scope.wait(WAKE):
                    return

    def _may_answer(self, address: str) -> bool:
        now = self._clock()
        while self._answered and now - self._answered[0][0] > WINDOW:
            self._answered.popleft()
        if (not self._allowed(address) or len(self._answered) >= MOST
                or sum(peer == address for _at, peer in self._answered) >= MOST_EACH):
            return False
        self._answered.append((now, address))
        return True


def describe(service: Any, peer: str) -> dict[str, Any]:
    host, port = service.server.server_address[:2]
    if host == "0.0.0.0":                       # listening everywhere: name the address this app can reach
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((peer, PORT))         # sends nothing; only asks which way it would go
            host = route.getsockname()[0]
    return {"Address": f"http://{host}:{port}", "Id": service.server_id, "Name": service.room_name(),
            "EndpointAddress": None}


def address_to_type(service: Any, peer: str) -> str | None:
    """What to type in an app that did not find the room, or None where no TV could reach it (#10689)."""
    try:                                        # from this computer itself, take the way out to the network
        told = describe(service, peer if room_presence.is_lan_address(peer) else "192.0.2.1")["Address"]
    except OSError:                             # no network at all
        return None
    return told if room_presence.is_lan_address(told.removeprefix("http://").rpartition(":")[0]) else None


def start(service: Any) -> Discovery | None:
    """Listen, or None where there is nobody to tell. A busy port only means apps need the address typed."""
    host = str(service.server.server_address[0])
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1" or not (host == "0.0.0.0" or room_presence.is_lan_address(host)):
        return None
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if sys.platform != "win32":             # there it would let two programs take the port from each other
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("", PORT))               # a broadcast is not delivered to a socket bound to one address
    except OSError:
        listener.close()
        error_log.log(error_log.site_tag("other") + "TV apps cannot find this room by themselves: UDP 7359 is in use")
        return None
    return Discovery(listener, functools.partial(describe, service))
