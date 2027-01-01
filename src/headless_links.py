"""Daemon room acquisition (#3439, #2007), independent of playback.

Owner permissions are captured at room creation. Completed downloads go to
Up Next; only explicit Cast now casts, taking over the TV (#10638). Qualification
runs off-thread; tests skip it unless injected. The journal remains the
single admission and delivery authority across worker refreshes.
"""
from __future__ import annotations

import os
import threading
from functools import partial
from pathlib import Path
from typing import Any, Callable

import mesh_upload_cache
import settings
import link_playback_feed
import task_runtime
from config_defaults import DEFAULTS

KINDS = ("youtube", "magnet")
CLOSE_SECONDS = 4.0  # below the grace a service manager or container gives before it kills


def link_kinds(cfg: dict) -> tuple[str, ...]:
    """The link kinds the owner allows guests to acquire (explicit ``True`` only)."""
    return settings.explicit_link_kinds(cfg, KINDS)


def _start_thread(name: str, target: Callable[[], None]) -> None:
    """A runtime-owned daemon (#696): named, its errors recorded, joined at shutdown."""
    runtime = task_runtime.shared()
    runtime.spawn_daemon(name, runtime.scope(), lambda _scope: target(), thread_name=name)


class DaemonLinks:
    """Attach link acquisition to a bound room server; ``close`` cancels its jobs."""

    def __init__(self, server, uploads_root: Path, cfg: dict, *,
                 provider_factory: Callable | None = None,
                 prepare: Callable | None = None,
                 spawn: Callable[[str, Callable[[], None]], None] = _start_thread,
                 log: Callable[[str], object] = partial(print, flush=True),  # a pipe would hold it until exit
                 playback: Callable[[], object] = lambda: None) -> None:
        self.server = server
        self.root = Path(uploads_root) / "link-acquisitions"
        self.cfg = cfg
        self._factory = provider_factory
        self._prepare = prepare
        self._spawn = spawn
        self._log = log
        self._lock = threading.Lock()
        self._closed = False
        self._catalogue_scope: task_runtime.Scope | None = None
        self._deferred_scope: task_runtime.Scope | None = None
        self._setup_scope: task_runtime.Scope | None = None
        self.provider: Any = None
        # One feed for every provider: it holds the throttle hysteresis (#10113).
        self._playback = link_playback_feed.PlaybackFeed(playback)

    def _new_provider(self, factory: Callable, kinds) -> Any:
        provider = factory(kinds)
        provider.playback_state = self._playback
        return provider

    def attach(self) -> None:
        """Publish the provider and, for allowed kinds, the job store; then qualify search off-thread."""
        try:
            import link_acquisition
            factory = self._factory or link_acquisition.CommandProvider
            provider = self.provider = self._new_provider(factory, link_kinds(self.cfg))
            self.server.link_readiness_provider = provider
            self.server.refresh_link_readiness = self.refresh_readiness
            if provider.kinds:  # before any worker is ready: links wait as visible rows (#10581)
                self._publish()
        except Exception as exc:  # noqa: BLE001 - optional; the room serves without links
            self._report("SmoothCast link acquisition unavailable: " + type(exc).__name__)
            return
        self._start_search(provider)
        self._start_catalogue_maintenance()
        if self._prepare is None:
            import link_auto
            from link_setup import prepare_room
            self._setup_scope = link_auto.start(self, prepare_room, link_acquisition.CommandProvider)

    def _current_catalogue_provider(self):
        with self._lock:
            stopping = getattr(self.server, "stopping", None)
            if self._closed or (stopping is not None and stopping.is_set()):
                return None
            return self.provider

    def _start_catalogue_maintenance(self) -> None:
        if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            return
        with self._lock:
            if (self._closed or self._catalogue_scope is not None
                    or "magnet" not in getattr(self.provider, "kinds", ())):
                return
            runtime = task_runtime.shared()
            scope = runtime.scope()
            self._catalogue_scope = scope
            import catalogue_maintenance
            thread = runtime.spawn_daemon(
                "room-catalogue-maintenance", scope,
                lambda worker_scope: catalogue_maintenance.run(
                    worker_scope, self._current_catalogue_provider, self._report))
            if thread is None:
                scope.cancel()
                self._catalogue_scope = None

    def _start_search(self, provider) -> None:
        prepare = self._prepare
        if prepare is None and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            return
        metadata = any(self.cfg.get(key, DEFAULTS[key]) is True for key in
                       ("external_duration_lookup", "external_title_duration_lookup"))
        if not provider.kinds and not metadata:
            return
        if prepare is None:
            from link_setup import prepare_room
            prepare = partial(prepare_room, metadata=metadata)

        def work() -> None:
            try:
                if "magnet" in provider.kinds:
                    # Every automatic update restarts the room, so this repeats until repaired (#9905).
                    import link_diagnostics
                    notice = link_diagnostics.download_tools_notice()
                    if notice:
                        self._report("SmoothCast: " + notice)
                _ok, message = prepare(provider)
                self._report("SmoothCast external search: " + message)
                self._publish()
            except Exception as exc:  # noqa: BLE001 - optional search must not stop the room
                self._report("SmoothCast external search setup failed: " + type(exc).__name__)

        self._spawn("room-search-qualification", work)

    def _clear_deferred_locked(self) -> None:
        if self._deferred_scope is not None:
            self._deferred_scope.cancel()
            self._deferred_scope = None
        self.server.link_deferred_kinds = frozenset()

    def _defer_rebind_locked(self, jobs, kinds: frozenset) -> bool:
        """One owned waiter, only while an existing acquisition prevents rebind."""
        busy = getattr(jobs, "rebind_busy", None)
        if not kinds or not callable(busy) or not busy():
            return False
        if self._deferred_scope is not None and not self._deferred_scope.cancelled:
            self.server.link_deferred_kinds = kinds
            return True
        runtime = task_runtime.shared()
        scope = runtime.scope()
        self._deferred_scope = scope

        def work(worker_scope):
            try:
                while not worker_scope.wait(2.0):
                    with self._lock:
                        stopping = getattr(self.server, "stopping", None)
                        if (self._deferred_scope is not scope or self._closed
                                or (stopping is not None and stopping.is_set())
                                or self.server.link_jobs is not jobs):
                            return
                        if busy():
                            continue
                        # Release this waiter before retrying: a concurrent
                        # admission may make the journal busy again.
                        self._clear_deferred_locked()
                    self.refresh_readiness()
                    return
            finally:
                with self._lock:
                    if self._deferred_scope is scope:
                        self._clear_deferred_locked()

        thread = runtime.spawn_daemon("room-link-rebind", scope, work,
                                      thread_name="room-link-rebind")
        if thread is None:
            self._clear_deferred_locked()
            return False
        self.server.link_deferred_kinds = kinds
        return True

    def refresh_readiness(self) -> str:
        """Reconnect a newly qualified worker, without replacing a live job journal.

        Returns the actual room state: ``ready`` (downloads admitted),
        ``owner_off`` (no link kind allowed), ``deferred`` (busy journal),
        ``restart_needed``, ``search_only`` or ``unavailable``.
        """
        import link_acquisition
        factory = self._factory or link_acquisition.CommandProvider
        with self._lock:
            stopping = getattr(self.server, "stopping", None)
            if self._closed or (stopping is not None and stopping.is_set()):
                self._clear_deferred_locked()
                return "unavailable"
            kinds = self.provider.kinds if self.provider is not None else link_kinds(self.cfg)
            jobs = self.server.link_jobs
            if jobs is not None:
                if not kinds:
                    self._clear_deferred_locked()
                    return "owner_off"
                live = jobs.capabilities()
                candidate = None if all(live.get(k) for k in kinds) else self._new_provider(factory, kinds)
                fresh = candidate.capabilities() if candidate is not None else {}
                rebind = getattr(jobs, "rebind_idle_provider", None)
                if candidate is not None and callable(rebind) and rebind(candidate):
                    self.provider = self.server.link_readiness_provider = candidate
                    self.server.link_restart_kinds = frozenset()
                    self._clear_deferred_locked()
                    return "ready" if any(fresh.values()) else "search_only"
                # Busy or unavailable journals remain untouched.
                self.server.link_restart_kinds = frozenset(k for k, ok in fresh.items() if ok and not live.get(k))
                if (not any(ok and not fresh.get(k) for k, ok in live.items())
                        and self._defer_rebind_locked(jobs, self.server.link_restart_kinds)):
                    return "deferred"
                self._clear_deferred_locked()
                if any(live.values()):
                    return "ready"
                return "restart_needed" if any(fresh.values()) else "search_only"
            # Re-read executable paths and the newly qualified wrapper. Retain
            # the permissions of this room, not the setup utility's permissions.
            self._clear_deferred_locked()
            provider = self._new_provider(factory, kinds)
            self.provider = self.server.link_readiness_provider = provider
        self._publish()
        if not provider.kinds:
            return "owner_off"
        jobs = self.server.link_jobs
        return "ready" if jobs is not None and any(jobs.capabilities().values()) else "search_only"

    def _publish(self) -> None:
        import link_acquisition
        server = self.server
        with self._lock:
            provider = self.provider
            if self._closed or provider is None or server.link_jobs is not None:
                return
            stopping = getattr(server, "stopping", None)
            if stopping is not None and stopping.is_set():
                return
            # Opening the store reads its journal; it starts no worker and no network traffic.
            if not (provider.kinds or provider.search_available() or provider.magnet_search_available()):
                return

            server.link_jobs = link_acquisition.LinkJobs(
                self.root, provider, mesh_upload_cache.link_delivery(server), server.session_key_active)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._clear_deferred_locked()
            for scope in (self._catalogue_scope, self._setup_scope):
                if scope is not None:
                    scope.cancel()
            jobs = getattr(self.server, "link_jobs", None)
        if jobs is not None:
            jobs.close(wait=CLOSE_SECONDS)  # the process ends next, and would cut the clean-up short

    def _report(self, message: str) -> None:
        try:
            self._log(message)
        except (BrokenPipeError, OSError):
            pass
