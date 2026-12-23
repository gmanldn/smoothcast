"""Supervisor adapter for the LAN portal (ARCH-04, #692 slice). GTK-free.

``PortalService`` satisfies ``supervisor.Service``: ``start`` builds the portal
through an injected factory (the portal serves from its constructor), ``healthy``
checks the server thread, and ``stop`` shuts it down. The desktop controller
restarts it after its bounded retry backoff.
"""
from __future__ import annotations

import os
import threading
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
        delay = min(self._maximum, self._initial * (2 ** min(self._failures - 1, 32)))  # a huge exponent overflows float
        self._retry_at = self._clock() + delay
        return delay

    def recovered(self) -> None:
        """Clear backoff after a healthy portal has started."""
        self._failures = 0
        self._retry_at = 0.0


class PortalService:
    def __init__(self, factory: Callable[[], object], *, search_prepare=None,
                 log=None, prefetch_inputs: dict | None = None):
        self._factory = factory
        self._prefetch_inputs = prefetch_inputs  # next_source/playback/consent; None = no prefetch
        self._prefetch = None
        self._search_prepare = search_prepare
        self._log = log or print
        self._lock = threading.Lock()
        self.portal: object | None = None

    def start(self) -> None:
        with self._lock:
            if self.portal is not None:
                return
            current = self.portal = self._factory()
            self._prefetch = self._make_prefetch(current)
        self._start_search(current)

    def _make_prefetch(self, current):
        """Room-owned next-item prefetch; its loop starts only while the host setting is on."""
        inputs = self._prefetch_inputs
        server = getattr(current, "server", None)
        if inputs is None or server is None:
            return None
        from prefetch_loop import PrefetchLoop
        return PrefetchLoop(
            jobs=lambda: getattr(server, "link_jobs", None), owner=server.host_session_key,
            disk_root=lambda: server.uploads.root, **inputs)

    def prefetch_sync(self) -> None:
        """Re-read the host setting: start or stop the prefetch loop. Cheap; never blocks."""
        loop = self._prefetch
        if loop is not None and getattr(self.portal, "server", None) is not None \
                and self.portal.server.link_jobs is not None:
            loop.sync()

    def _start_search(self, current) -> None:
        """Room-owned qualification; neither a GTK loop nor a window is required."""
        prepare = self._search_prepare
        if prepare is None and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            return
        server = getattr(current, "server", None)
        provider = getattr(server, "link_readiness_provider", None)
        if provider is None or not provider.kinds:
            return
        if prepare is None:
            from link_setup import prepare_room
            prepare = prepare_room

        def work(scope):
            try:
                _ok, message = prepare(provider)
                self._report("SmoothCast external search: " + message)
                if not scope.cancelled:
                    self._publish_search(current, provider, scope)
            except Exception as exc:  # noqa: BLE001 - optional search must not stop room service
                self._report("SmoothCast external search setup failed: " + type(exc).__name__)

        current._runtime.spawn_daemon("room-search-qualification", current._server_scope, work)

    def _report(self, message: str) -> None:
        try:
            self._log(message)
        except BrokenPipeError:
            pass

    def _publish_search(self, current, provider, scope) -> None:
        import link_acquisition

        server = current.server
        # Serialize publication with service retirement. Disk/journal work
        # remains on the qualification worker, never the GUI thread.
        with self._lock:
            if (self.portal is not current or scope.cancelled or server.stopping.is_set()
                    or server.link_jobs is not None):
                return
            if not (provider.search_available() or provider.magnet_search_available()
                    or any(provider.capabilities().values())):
                return

            def deliver(owner, path, cast=None):
                server.dispatch("queue_add", {"path": str(path), "name": path.name,
                                             "_portal_source": "link", **({"_portal_link_cast": cast} if cast else {}),
                                             "_portal_auth_key": owner})

            jobs = link_acquisition.LinkJobs(
                server.uploads.root / "link-acquisitions", provider, deliver,
                server.session_key_active)
            if scope.cancelled or server.stopping.is_set():
                jobs.close()
                return
            server.link_jobs = jobs
        self.prefetch_sync()

    def healthy(self) -> bool:
        current = self.portal
        thread = getattr(current, "thread", None)
        return current is not None and bool(thread is None or thread.is_alive())

    def stop(self) -> None:
        with self._lock:
            portal, self.portal = self.portal, None
            loop, self._prefetch = self._prefetch, None
        if loop is not None:
            loop.close()  # cancels its speculative job before the room goes away
        if portal is not None:
            portal.stop()
