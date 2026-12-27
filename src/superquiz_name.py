"""``superquiz.local``: a second house name that serves SuperQuiz and nothing else (#9466).

``entry_name.EntryName`` claims it beside ``smoothcast.local`` and releases it with
that lease; ``entry_redirect`` answers its bare port-80 URL. The room port is shared
with the portal, so ``admit`` confines requests made under this name by ``Host``.
That scopes what the name offers; the portal's own protections are unchanged.
"""
from __future__ import annotations

import re
import socket
import time
from typing import Any, Callable

import error_log

NAME = "superquiz.local"
PREFIX = "/superquiz"
EXPECTED_PORT = 666
PROBE_MS = 1000
RETRY_S = 30.0
_HOST = re.compile(re.escape(NAME) + r"\.?(?::\d{1,5})?")


def is_superquiz_host(host: str) -> bool:
    return _HOST.fullmatch(str(host).strip().lower()) is not None


def admit(handler: Any) -> bool:
    """False once a request under this name that is not SuperQuiz's has been answered."""
    if not is_superquiz_host(handler.headers.get("Host", "")):
        return True
    path = handler._path()
    if handler.command in ("GET", "POST") and (path == PREFIX or path.startswith(PREFIX + "/")):
        return True
    handler.close_connection = True  # any unread request body must not become the next request
    if handler.command in ("GET", "HEAD") and path == "/":
        _, mark, query = handler.path.partition("?")
        handler._send(302, b"", content_type="text/plain; charset=utf-8",
                      extra_headers={"Location": PREFIX + "/" + mark + query})
    else:
        handler._send(404, b"", content_type="text/plain; charset=utf-8")
    return False


def _resolve(zeroconf: Any) -> list[str]:
    """Addresses the LAN already answers for the name (empty when it is free)."""
    try:
        from zeroconf import AddressResolverIPv4
    except ImportError:  # an old zeroconf cannot look a host name up: publish as the house name does
        return []
    resolver = AddressResolverIPv4(f"{NAME}.")
    resolver.request(zeroconf, PROBE_MS)
    return list(resolver.parsed_addresses())


class SuperQuizName:
    """One claim of the name on the entry lease's zeroconf instance; never raises.

    Zeroconf only refuses duplicate *service* names, so the host name is looked up
    first. A name another device answers for is left alone and retried later; there
    is no numbered fallback because nobody would know to type it.
    """

    def __init__(self, bind_ip: str, port: int, *,
                 resolve: Callable[[Any], list[str]] = _resolve,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.bind_ip, self.port = bind_ip, port
        self._resolve, self._clock = resolve, clock
        self._info: Any = None
        self._not_before = 0.0
        self._failure: str | None = None

    @property
    def claimed(self) -> bool:
        return self._info is not None

    def claim(self, zeroconf: Any, make_info: Callable[..., Any]) -> None:
        if self._info is not None or self._clock() < self._not_before:
            return
        try:
            if any(address != self.bind_ip for address in self._resolve(zeroconf)):
                self._fail("conflict", f"another device already answers for {NAME}; it is left alone")
                return
            info = make_info(
                "_http._tcp.local.", f"SuperQuiz ({NAME})._http._tcp.local.",
                addresses=[socket.inet_aton(self.bind_ip)], port=self.port,
                properties={"path": PREFIX + "/"}, server=f"{NAME}.")
            zeroconf.register_service(info)
        except Exception:  # noqa: BLE001 - optional name; the room keeps its other addresses
            self._fail("failed", f"{NAME} could not be published over mDNS")
            return
        self._info, self._failure = info, None
        if self.port != EXPECTED_PORT:
            error_log.log(f"{NAME} is published, but the room is not on port {EXPECTED_PORT}; "
                          "its link uses the port actually bound", code="entry.superquiz_port")

    def _fail(self, reason: str, message: str) -> None:
        self._not_before = self._clock() + RETRY_S
        if self._failure != reason:  # one diagnostic per transition, not per retry
            self._failure = reason
            error_log.log(message, code=f"entry.superquiz_{reason}")

    def withdraw(self, zeroconf: Any) -> None:
        info, self._info = self._info, None
        self._not_before, self._failure = 0.0, None
        if info is None or zeroconf is None:
            return
        try:
            zeroconf.unregister_service(info)
        except Exception:  # noqa: BLE001 - best-effort goodbye
            error_log.log("SuperQuiz name unregister failed", exc_info=True,
                          code="discovery.cleanup_failed")
