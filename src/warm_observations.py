"""Bounded measured-observation cache for warm route preparation (#1247 slice 1).

Pure and I/O-free. Reachability, codec capability, capacity and RTT are keyed
by node boot identity, target, interface and source fingerprint, expire after a
bounded TTL, and are explicitly invalidated when the network changes or a
receiver fails. A missing or stale entry is a miss, never a guess; this cache
never asserts readiness and is never a source of authority.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re

DEFAULT_TTL_S = 5.0            # matches the route planner's observation cutoff
MAX_ENTRIES = 256
MAX_TTL_S = 3600.0
MAX_STREAMS = 2**16
MAX_RTT_MS = 2**31
_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_CODEC = re.compile(r"[a-z0-9_.-]{1,32}\Z")


@dataclass(frozen=True)
class Key:
    """Identity of one observation; every field is part of the identity."""

    node_boot: str
    target_id: str
    interface: str
    source_fingerprint: str


@dataclass(frozen=True)
class Measurement:
    """A bounded, already-measured observation; no field is ever estimated."""

    reachable: bool
    codecs: frozenset[str]
    spare_streams: int
    rtt_ms: int


def _valid_key(key: object) -> bool:
    return (isinstance(key, Key)
            and all(isinstance(value, str) and _TOKEN.fullmatch(value) is not None
                    for value in (key.node_boot, key.target_id, key.interface,
                                  key.source_fingerprint)))


def _valid_measurement(measurement: object) -> bool:
    return (isinstance(measurement, Measurement)
            and type(measurement.reachable) is bool
            and isinstance(measurement.codecs, frozenset)
            and len(measurement.codecs) <= 64
            and all(isinstance(codec, str) and _CODEC.fullmatch(codec) is not None
                    for codec in measurement.codecs)
            and type(measurement.spare_streams) is int
            and 0 <= measurement.spare_streams <= MAX_STREAMS
            and type(measurement.rtt_ms) is int
            and 0 <= measurement.rtt_ms <= MAX_RTT_MS)


class ObservationCache:
    """Keyed observations with bounded size and an explicit TTL.

    ``now`` is a caller-supplied monotonic clock, so the cache is deterministic
    and never reads the wall clock itself.
    """

    def __init__(self, *, ttl_s: float = DEFAULT_TTL_S, max_entries: int = MAX_ENTRIES) -> None:
        if not (0 < ttl_s <= MAX_TTL_S) or not (1 <= max_entries <= 4096):
            raise ValueError("invalid cache bounds")
        self._ttl = ttl_s
        self._max = max_entries
        self._entries: dict[Key, tuple[float, Measurement]] = {}

    def put(self, key: Key, measurement: Measurement, *, now: float) -> bool:
        """Store a validated observation, evicting the oldest entry if full."""
        if not _valid_key(key) or not _valid_measurement(measurement):
            return False
        if key not in self._entries and len(self._entries) >= self._max:
            oldest = min(self._entries, key=lambda stored: self._entries[stored][0])
            del self._entries[oldest]
        self._entries[key] = (now, measurement)
        return True

    def get(self, key: Key, *, now: float) -> Measurement | None:
        """Return a fresh observation, or None when it is missing or expired."""
        entry = self._entries.get(key)
        if entry is None or now - entry[0] > self._ttl:
            return None
        return entry[1]

    def invalidate_target(self, target_id: str) -> int:
        """Drop every observation for a receiver that failed or changed owner."""
        return self._drop(lambda key: key.target_id == target_id)

    def invalidate_interface(self, interface: str) -> int:
        """Drop every observation taken over an interface whose network changed."""
        return self._drop(lambda key: key.interface == interface)

    def clear(self) -> int:
        """Drop every observation; returns how many were removed."""
        return self._drop(lambda _key: True)

    def _drop(self, predicate: Callable[[Key], bool]) -> int:
        victims = [key for key in self._entries if predicate(key)]
        for key in victims:
            del self._entries[key]
        return len(victims)

    def __len__(self) -> int:
        return len(self._entries)
