"""Supervisor adapter for the LAN portal (ARCH-04, #692 slice). GTK-free.

``PortalService`` satisfies ``supervisor.Service``: ``start`` builds the portal
through an injected factory (the portal serves from its constructor), ``healthy``
checks the server thread, and ``stop`` shuts it down. The desktop controller
restarts it after its bounded retry backoff.
"""
from __future__ import annotations

import time
from typing import Callable


class RestartBackoff:
    """Bound portal bind/restart retries after repeated service failures."""

    def __init__(self, *, initial_seconds: float = 15.0,
                 max_seconds: float = 300.0, clock=time.monotonic):
        if initial_seconds <= 0 or max_seconds < initial_seconds:
            raise ValueError("restart backoff limits are invalid")
        self._initial = initial_seconds
        self._maximum = max_seconds
        self._clock = clock
        self._failures = 0
        self._retry_at = 0.0

    def ready(self) -> bool:
        """Whether a new portal start may be attempted now."""
        return self._clock() >= self._retry_at

    def failed(self) -> float:
        """Record one failed start and return its bounded retry delay."""
        self._failures += 1
        delay = min(self._maximum, self._initial * (2 ** (self._failures - 1)))
        self._retry_at = self._clock() + delay
        return delay

    def recovered(self) -> None:
        """Clear backoff after a healthy portal has started."""
        self._failures = 0
        self._retry_at = 0.0


class PortalService:
    def __init__(self, factory: Callable[[], object]):
        self._factory = factory
        self.portal: object | None = None

    def start(self) -> None:
        if self.portal is None:
            self.portal = self._factory()

    def healthy(self) -> bool:
        thread = getattr(self.portal, "thread", None)
        return self.portal is not None and bool(thread is None or thread.is_alive())

    def stop(self) -> None:
        portal, self.portal = self.portal, None
        if portal is not None:
            portal.stop()
