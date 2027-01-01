"""Serve the same room over HTTPS as well, with a certificate the owner supplies (#340).

Off unless the host switches it on. Browsers give a page the microphone, among other things, only
over HTTPS or on this computer's own localhost. Plain HTTP stays exactly as it was: this is one more
listener that hands its connections to the room server, so sessions, PIN, limits and routes are shared.

The certificate and key are ``cert.pem`` and ``key.pem`` in ``https`` beside the settings file. Anything
wrong with them keeps the listener shut, with one plain reason; nothing is generated, installed or
bypassed. The room never sends HSTS: browsers apply it to every port of a host, which would shut out
the plain room.
"""
from __future__ import annotations

import functools
import os
import socket
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import error_log
import lan_tls_policy as policy
import paths
import portal_loopback
import task_runtime

DEFAULT_PORT = 8443
# Browsers keep one cookie jar for all ports of a host and never let plain HTTP replace a Secure cookie,
# so sharing the room's cookie name would lock a phone out of the plain room. ``__Host-`` also makes the
# browser refuse this cookie unless HTTPS set it.
COOKIE = "__Host-sc_portal_session"
RECHECK_SECONDS = 60.0       # how soon a renewed certificate is noticed, without a restart
HANDSHAKE_SECONDS = 5.0
LOOKUP_SECONDS = 10.0
_EXPIRED, _NOT_YET = 10, 9   # X509_V_ERR_CERT_HAS_EXPIRED, X509_V_ERR_CERT_NOT_YET_VALID


class Refused(Exception):
    """Why HTTPS is not served, in words for the host."""


@dataclass(frozen=True)
class Certificate:
    context: ssl.SSLContext
    name: str                # the address people open
    names: tuple[str, ...]   # every exact name it covers, lower case
    not_after: float


def folder() -> Path:
    return paths.config_dir() / "https"


def _presented(server: ssl.SSLContext, cert: Path) -> dict[str, Any]:
    """The certificate as a client sees it, from a handshake in memory that trusts exactly this file.

    It proves that the pair works for a server. Python has no public parser for a certificate file.
    """
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.check_hostname = False
    client.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    client.load_verify_locations(cafile=str(cert))
    there, back = ssl.MemoryBIO(), ssl.MemoryBIO()
    ends = [client.wrap_bio(back, there), server.wrap_bio(there, back, server_side=True)]
    for _ in range(10):
        for end in list(ends):
            try:
                end.do_handshake()
                ends.remove(end)
            except ssl.SSLWantReadError:
                pass
            if end not in ends and not end.server_side:
                return end.getpeercert() or {}
    raise Refused("The certificate could not be checked.")


def load(where: Path, address: str, wanted: str = "", now: float | None = None) -> Certificate:
    """The usable pair in *where*, or ``Refused``. *wanted* picks the name when there are several."""
    cert, key = where / "cert.pem", where / "key.pem"
    if not cert.is_file():
        raise Refused(f"Put your certificate and its key in {where} as cert.pem and key.pem.")
    ok, why = policy.key_file_ok(str(key))
    if not ok:
        raise Refused(why)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_alpn_protocols(["http/1.1"])
    try:
        # An empty password, never a prompt: a locked key would wait for typing on a terminal nobody sees.
        context.load_cert_chain(cert, key, password=lambda: "")
    except ssl.SSLError as exc:
        raise Refused("The key does not belong to this certificate." if exc.reason == "KEY_VALUES_MISMATCH" else
                      "The certificate or key can't be used. Both must be PEM files, the key without a password.") from exc
    except OSError as exc:
        raise Refused("The certificate or key can't be read.") from exc
    try:
        facts = _presented(context, cert)
    except ssl.SSLCertVerificationError as exc:
        raise Refused({_EXPIRED: "The certificate has expired. Renew it to keep using HTTPS.",
                       _NOT_YET: "The certificate is not valid yet. Check this computer's clock."}.get(
                           exc.verify_code, "This certificate can't be used for a web address.")) from exc
    except ssl.SSLError as exc:
        raise Refused("This certificate can't be used for a web address.") from exc
    covers = [value.lower() for _kind, value in facts.get("subjectAltName", ())]
    exact = tuple(name for name in covers if "*" not in name)
    name = wanted.strip().lower().rstrip(".") or next(
        (value.lower() for kind, value in facts.get("subjectAltName", ()) if kind == "DNS" and "*" not in value),
        address)
    not_after = float(ssl.cert_time_to_seconds(facts["notAfter"]))
    ok, why = policy.cert_ok(ssl.cert_time_to_seconds(facts["notBefore"]), not_after, covers, name,
                             time.time() if now is None else now)
    if not ok:
        raise Refused(why)
    return Certificate(context, name, tuple(dict.fromkeys((name, *exact))), not_after)


class SecureListener(portal_loopback.LoopbackMirror):
    """One HTTPS socket whose connections the room server serves."""

    def __init__(self, address: tuple[str, int], room: Any, read: Callable[[], Certificate], stamp: Callable[[], object],
                 *, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self._read, self._stamp, self._clock, self._wall = read, stamp, clock, wall
        self._seen = stamp()
        self.certificate = read()
        self._next_check = clock() + RECHECK_SECONDS
        self.renewal_problem = ""
        self.lookup_problem = ""
        super().__init__(address, room)
        self.port = int(self.server_address[1])

    # What the room asks about itself.
    @property
    def url(self) -> str:
        return f"https://{self._shown(self.certificate.name)}/"

    def _shown(self, name: str) -> str:
        return name if self.port == 443 else f"{name}:{self.port}"

    def serves(self, host: str) -> bool:
        return host.lower() in {self._shown(name) for name in self.certificate.names}

    def state(self) -> dict[str, Any]:
        now = self._wall()
        expired = now > self.certificate.not_after
        problem = ("The certificate has expired. Renew it to keep using HTTPS." if expired
                   else self.renewal_problem or self.lookup_problem
                   or policy.expiry_warning(self.certificate.not_after, now))
        return {"on": not expired, "url": None if expired else self.url, "problem": problem}

    # Connections.
    def _current(self) -> ssl.SSLContext | None:
        """The context for a new connection; a renewed pair replaces the old one, a broken one does not."""
        if self._clock() >= self._next_check:
            self._next_check = self._clock() + RECHECK_SECONDS
            seen = self._stamp()
            if seen != self._seen:
                try:
                    self.certificate, self._seen, self.renewal_problem = self._read(), seen, ""
                except Refused as exc:   # half-written by a renewal tool, or wrong: look again next time
                    self.renewal_problem = f"The new certificate was not used. {exc}"
        return self.certificate.context if self._wall() <= self.certificate.not_after else None

    def process_request(self, request: Any, client_address: Any) -> None:
        context = self._current()
        if context is None:
            self.shutdown_request(request)
            return
        try:
            # The handshake waits for the other side, so it belongs to the room's worker (``greet``).
            secure = context.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
        except (OSError, ValueError):    # it hung up already
            self.shutdown_request(request)
            return
        self.room.process_request(secure, client_address)

    @staticmethod
    def carries(connection: object) -> bool:
        return isinstance(connection, ssl.SSLSocket)

    @staticmethod
    def greet(connection: ssl.SSLSocket) -> bool:
        """Finish the handshake; False when the other side is not a browser that accepts us."""
        try:
            connection.settimeout(HANDSHAKE_SECONDS)
            connection.do_handshake()
            return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def farewell(connection: ssl.SSLSocket) -> None:
        """Tell the other side the reply is whole, without waiting for its answer."""
        try:
            connection.settimeout(0)
            connection.unwrap()
        except (OSError, ValueError):
            return


def _stamp(where: Path) -> tuple[object, ...]:
    found: list[object] = []
    for name in ("cert.pem", "key.pem"):
        try:
            info = (where / name).stat()
            found.append((info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            found.append(None)
    return tuple(found)


def _look_up(listener: SecureListener, address: str, _scope: object) -> None:
    """Whether the name leads here from this network: the usual thing missing after a first set-up."""
    name = listener.certificate.name
    try:
        found = {str(entry[4][0]) for entry in socket.getaddrinfo(name, None, socket.AF_INET)}
    except OSError:
        found = set()
    if address not in found:
        listener.lookup_problem = f"{name} does not lead to this computer yet. Its address must be {address}."


def attach(hosted: Any, env: Mapping[str, str]) -> SecureListener | None:
    """Start HTTPS beside the room in *hosted*. A problem is kept for the host and never stops the room."""
    room = hosted.server
    address, where = str(room.server_address[0]), folder()
    port = env.get("SMOOTHCAST_HTTPS_PORT", "").strip()
    number = int(port) if port.isdigit() and int(port) < 65536 else DEFAULT_PORT
    try:
        if address != "127.0.0.1":       # a room only this computer can reach opens nothing new
            ok, why = policy.bind_ok(address)
            if not ok:
                raise Refused(why)
        read = functools.partial(load, where, address, env.get("SMOOTHCAST_HTTPS_NAME", ""))
        try:
            listener = SecureListener((address, number), room, read, functools.partial(_stamp, where))
        except OSError as exc:
            raise Refused(f"HTTPS could not use port {number}: {os.strerror(exc.errno or 0)}.") from exc
        runtime = task_runtime.shared()
        if runtime.spawn_daemon("portal-https", runtime.scope(),
                                lambda _scope: listener.serve_forever(poll_interval=0.1),
                                thread_name="sc-portal-https") is None:
            listener.server_close()
            return None
    except Refused as exc:
        room.secure_problem = str(exc)
        error_log.log(error_log.site_tag("other") + "HTTPS is switched on but not served; the room is unaffected",
                      code="runtime.background_job_failed")
        return None
    room.secure = listener
    runtime.submit("network", runtime.scope(deadline=LOOKUP_SECONDS), functools.partial(_look_up, listener, address))
    return listener


def state(room: Any) -> dict[str, Any]:
    """For the host's settings page."""
    if room.secure is not None:
        return room.secure.state()
    return {"on": False, "url": None, "problem": room.secure_problem}
