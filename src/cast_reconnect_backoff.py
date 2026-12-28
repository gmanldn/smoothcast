"""Exponential reconnect backoff with jitter for the in-process Cast backend (#202).

Pure policy: no sleeping, sockets or globals. The caller asks ``next_delay()`` after each failed
connect and waits that long; it calls ``connected()`` when a link is up. The sequence only resets
once a link has stayed up for ``stable_after`` seconds, so a receiver that accepts and drops
immediately cannot pin the retry rate at the minimum. Clock and rng are injected for tests.
"""
from __future__ import annotations

import random
import time


class Backoff:
    def __init__(self, *, base: float = 1.0, factor: float = 2.0, cap: float = 60.0, jitter: float = 0.5,
                 stable_after: float = 30.0, clock=time.monotonic, rng=None) -> None:
        if not base > 0 or factor < 1 or cap < base or not 0 <= jitter <= 1 or stable_after < 0:
            raise ValueError("invalid backoff settings")
        self.base, self.factor, self.cap, self.jitter, self.stable_after = base, factor, cap, jitter, stable_after
        self._clock = clock
        self._rng = rng if rng is not None else random.Random()
        self.attempt = 0
        self._up_since: float | None = None

    def connected(self) -> None:
        """A link is up now; remember when so a brief flap does not erase the history."""
        self._up_since = self._clock()

    def next_delay(self) -> float:
        """Seconds to wait before the next connect attempt."""
        if self._up_since is not None:
            if self._clock() - self._up_since >= self.stable_after:
                self.attempt = 0
            self._up_since = None
        try:
            nominal = min(self.cap, self.base * self.factor ** self.attempt)
        except OverflowError:
            nominal = self.cap
        self.attempt += 1
        # Subtract up to ``jitter`` of the nominal delay: never above the cap, never below the band.
        return nominal * (1.0 - self.jitter * self._rng.random())
