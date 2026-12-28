"""Opt-in, read-only aggregate source adapters (#8565).

No sockets carrying media, capture privilege, payloads, scanning or automatic
startup. A trusted host binds an authenticated source to its existing grant;
call poll on a dedicated maintenance worker, never the playback or UI thread.
An interface counter describes that interface, not an individual remote TV.
"""
from __future__ import annotations

from pathlib import Path
import re
import socket
import sys
import threading

from flow_counters import COUNTER_MAX, AggregateCounterRegistry

_SYS_NET = Path("/sys/class/net")


class LinuxInterfaceCounter:
    """Read only the selected local interface's cumulative RX byte count.

    Host/interface scope only, never a per-device or media observation. The
    trusted caller must explicitly enrol that scope before polling this reader.
    """

    def __init__(self, interface: str) -> None:
        if (not isinstance(interface, str) or interface in (".", "..")
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", interface)):
            raise ValueError("invalid interface name")
        self._interface = interface
        self._index: int | None = None
        self._retired = False

    def read(self) -> int | None:
        if sys.platform != "linux" or self._retired:
            return None
        try:
            index = socket.if_nametoindex(self._interface)
            if self._index is not None and self._index != index:
                self._retired = True
                return None
            self._index = index
            with (_SYS_NET / self._interface / "statistics" / "rx_bytes").open("rb") as stream:
                raw = stream.read(33)
            if socket.if_nametoindex(self._interface) != index:
                self._retired = True
                return None
        except OSError:
            return None
        if len(raw) > 32 or not re.fullmatch(rb"[0-9]{1,20}\n?", raw):
            return None
        value = int(raw)
        return value if value <= COUNTER_MAX else None


class CounterPoller:
    """One enrolled source; one read at a time, one per second at most.

    Readers must have bounded I/O and return a current cumulative byte count
    or None. The clock must be the registry's local monotonic clock. A failed
    read clears the rate immediately; a slow or revoked read cannot publish.
    The caller owns scheduling and revocation; no thread or queue is created.
    """

    def __init__(self, registry: AggregateCounterRegistry, source: str, capability: object,
                 read, clock) -> None:
        self._registry, self._source, self._capability = registry, source, capability
        self._read, self._clock = read, clock
        self._lock = threading.Lock()
        self._last: float | None = None
        self._delay = 1.0

    def _unavailable(self) -> str:
        self._delay = 2.0
        return ("unavailable" if self._registry.invalidate(self._source, self._capability)
                else "refused")

    def poll(self) -> str:
        if not self._lock.acquire(blocking=False):
            return "busy"
        try:
            if not self._registry.authorised(self._source, self._capability):
                return "refused"
            now = self._clock()
            if self._last is not None and now < self._last:
                self._last = now
                return self._unavailable()
            if self._last is not None and now - self._last < self._delay:
                return "not_due"
            try:
                count = self._read()
            except OSError:
                count = None
            self._last = self._clock()
            if (not 0 <= self._last - now < 2.0
                    or type(count) is not int or not 0 <= count <= COUNTER_MAX):
                return self._unavailable()
            if not self._registry.sample(self._source, self._capability, count):
                return self._unavailable()
            self._delay = 1.0
            return "sampled"
        finally:
            self._lock.release()
