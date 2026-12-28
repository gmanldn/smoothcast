"""Bounded reproducible SOAP jitter for the loopback DLNA lab (#8180)."""
from __future__ import annotations

import hashlib

MAX_JITTER_MS = 50
SOAP_ACTIONS = frozenset({
    "GetProtocolInfo", "SetAVTransportURI", "Play", "Pause", "Stop", "Seek",
    "GetTransportInfo", "GetPositionInfo", "GetVolume", "SetVolume",
    "GetMute", "SetMute",
})


class SoapJitter:
    """Per-action deterministic schedule; caller serialises access."""

    def __init__(self, seed: int = 0, max_ms: int = 0) -> None:
        if type(seed) is not int or not 0 <= seed < 2**64:
            raise ValueError("jitter seed must be an unsigned 64-bit integer")
        if type(max_ms) is not int or not 0 <= max_ms <= MAX_JITTER_MS:
            raise ValueError("jitter maximum must be an integer from 0 to 50 ms")
        self.seed = seed
        self.max_ms = max_ms
        self._counts: dict[str, int] = {}

    def next_delay(self, action: str) -> float:
        if not self.max_ms or action not in SOAP_ACTIONS:
            return 0.0
        ordinal = self._counts.get(action, 0)
        self._counts[action] = ordinal + 1
        material = f"{self.seed}:dlna:{action}:{ordinal}".encode("utf-8")
        sample = int.from_bytes(hashlib.sha256(material).digest()[:8], "big")
        return (sample % (self.max_ms + 1)) / 1000
