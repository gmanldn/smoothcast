"""Authorised aggregate external counters, split from flow_ring (#8096)."""
from __future__ import annotations

import threading

# External counters are intentionally separate from owned media flows: a byte
# rate is not proof of a streaming provider, programme, or playback state.
COUNTER_MAX = (1 << 64) - 1
COUNTER_MIN_S = 0.25
COUNTER_TTL_S = 5.0


class AggregateCounterWindow:
    """One short-lived, explicitly authorised aggregate counter source.

    No socket, identity, history or payload. The permission owner must create
    a new instance after authorisation and close it on revocation or source
    replacement. The caller must not share it across devices or counter epochs.
    """

    def __init__(self, *, authorised: bool) -> None:
        self._lock = threading.Lock()
        self._closed = authorised is not True
        self._baseline: tuple[float, int] | None = None
        self._rate: float | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._baseline = None
            self._rate = None

    def invalidate(self) -> None:
        """Forget an interrupted counter epoch without reopening a closed window."""
        with self._lock:
            self._baseline = None
            self._rate = None

    def sample(self, total_bytes: int, *, now: float) -> bool:
        """Accept a cumulative byte count on the local monotonic clock."""
        if (type(total_bytes) is not int or not 0 <= total_bytes <= COUNTER_MAX
                or type(now) not in (int, float) or not 0 <= now <= COUNTER_MAX):
            return False
        with self._lock:
            if self._closed:
                return False
            previous = self._baseline
            if previous is not None:
                elapsed = now - previous[0]
                if elapsed <= 0:
                    return False
                if total_bytes < previous[1] or elapsed >= COUNTER_TTL_S:
                    self._rate = None  # reset/wrap or a gap: no valid rate
                elif elapsed < COUNTER_MIN_S:
                    return False  # retain baseline; avoid oversampling
                else:
                    self._rate = (total_bytes - previous[1]) * 8 / elapsed
            self._baseline = (now, total_bytes)
            return True

    def snapshot(self, *, now: float) -> dict | None:
        """A fresh measured rate only; unknown is different from zero."""
        if type(now) not in (int, float) or not 0 <= now <= COUNTER_MAX:
            return None
        with self._lock:
            if (self._closed or self._baseline is None or self._rate is None
                    or not 0 <= now - self._baseline[0] < COUNTER_TTL_S):
                return None
            return {"bits_per_s": self._rate, "provenance": "aggregate_counter",
                    "playback_confirmed": False}


COUNTER_GRANT_TTL_S = 300.0
MAX_COUNTER_SOURCES = 32


class AggregateCounterRegistry:
    """Host-local grant owner for explicitly enrolled aggregate sources.

    The trusted caller verifies device-user and network-admin consent and
    authenticates the adapter before enrolment. The returned object is an
    in-process capability for that adapter, never a remote credential. A new
    enrolment rotates it and discards the old counter epoch. No I/O or storage.
    Call prune on the host's maintenance cadence to retire unused grants.
    """

    def __init__(self, clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._grants: dict[str, tuple[object, float, AggregateCounterWindow]] = {}
        self._closed = False

    @staticmethod
    def _valid_device(device: object) -> bool:
        return (isinstance(device, str) and 0 < len(device) <= 128
                and device.isprintable() and bool(device.strip()))

    def _retire(self, device: str) -> None:
        grant = self._grants.pop(device, None)
        if grant is not None:
            grant[2].close()

    def _live(self, device: str, now: float):
        grant = self._grants.get(device)
        if grant is not None and not 0 <= now - grant[1] < COUNTER_GRANT_TTL_S:
            self._retire(device)
            return None
        return grant

    def enrol(self, device: str, *, device_consent: bool, network_consent: bool) -> object | None:
        """Trusted host only: pass an opaque device identity, not an address."""
        if not self._valid_device(device):
            return None
        with self._lock:
            self._retire(device)
            if self._closed or device_consent is not True or network_consent is not True:
                return None
            now = self._clock()
            for existing in tuple(self._grants):
                self._live(existing, now)
            if not 0 <= now <= COUNTER_MAX or len(self._grants) >= MAX_COUNTER_SOURCES:
                return None
            capability = object()
            self._grants[device] = (capability, now, AggregateCounterWindow(authorised=True))
            return capability

    def authorised(self, device: str, capability: object) -> bool:
        """Check a live grant before any adapter I/O."""
        if not self._valid_device(device):
            return False
        with self._lock:
            grant = self._live(device, self._clock())
            return grant is not None and grant[0] is capability

    def invalidate(self, device: str, capability: object) -> bool:
        """Clear only the matching live epoch, never a replacement grant."""
        if not self._valid_device(device):
            return False
        with self._lock:
            grant = self._live(device, self._clock())
            if grant is None or grant[0] is not capability:
                return False
            grant[2].invalidate()
            return True

    def sample(self, device: str, capability: object, total_bytes: int) -> bool:
        if not self._valid_device(device):
            return False
        with self._lock:
            now = self._clock()
            grant = self._live(device, now)
            return (grant is not None and grant[0] is capability
                    and grant[2].sample(total_bytes, now=now))

    def snapshot(self, device: str) -> dict | None:
        """Host-local read only; not a shared-room visibility decision."""
        if not self._valid_device(device):
            return None
        with self._lock:
            now = self._clock()
            grant = self._live(device, now)
            return None if grant is None else grant[2].snapshot(now=now)

    def revoke(self, device: str) -> None:
        if self._valid_device(device):
            with self._lock:
                self._retire(device)

    def prune(self) -> None:
        with self._lock:
            now = self._clock()
            for device in tuple(self._grants):
                self._live(device, now)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for device in tuple(self._grants):
                self._retire(device)
