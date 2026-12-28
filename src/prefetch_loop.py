"""Start/stop wiring for the speculative next-item prefetch (#8193, slice 4). GTK-free.

``PrefetchLoop`` runs a slow-cadence daemon on the shared task runtime, only while the host
setting is on. Each step gathers injected inputs (next not-yet-local queue item, playback feed,
free disk, in-flight count, clock), asks ``PrefetchScheduler.tick`` and, on a start decision,
calls ``LinkJobs.submit_speculative``. It cancels speculative work when the setting turns off,
the room closes, the item becomes current or leaves the queue, or playback stalls. With the
setting off no thread is ever started.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable

import error_log
import settings_catalog
import task_runtime
import torrent_bandwidth
from prefetch_scheduler import PrefetchScheduler

SETTING_KEY = "prefetch_next_item"
PERIOD_SECONDS = 15.0
TERMINAL_STAGES = frozenset({"ready", "failed", "cancelled", "delivery_uncertain"})


def host_consent(settings_map) -> bool:
    """The host-only opt-in; anything but a real True is off, and so is a control not offered (#10280)."""
    return SETTING_KEY in settings_catalog.HOST_CONTROLS and settings_map.get(SETTING_KEY) is True


def next_remote_item(queue, current, provenance, exists=os.path.exists):
    """First queue item after *current* that is not yet local and carries a prefetch link.

    Returns ``(item_id, link)`` or None. The link comes from queue provenance
    (``prefetch_link``); nothing records one yet, so this stays inert until a producer does.
    """
    items = list(queue)
    start = items.index(current) + 1 if current in items else 0
    for path in items[start:]:
        link = (provenance.get(path) or {}).get("prefetch_link")
        if isinstance(link, str) and link and not exists(path):
            return path, link
    return None


class PrefetchLoop:
    def __init__(self, *, jobs: Callable[[], object], owner: Callable[[], str | None],
                 next_source: Callable[[], tuple[str, str] | None],
                 playback: Callable[[], object], consent: Callable[[], bool],
                 disk_root: Callable[[], object],
                 disk_usage: Callable[[object], object] = shutil.disk_usage,
                 runtime=None, clock: Callable[[], float] = time.monotonic,
                 period: float = PERIOD_SECONDS, scheduler: PrefetchScheduler | None = None) -> None:
        self._jobs, self._owner, self._next_source = jobs, owner, next_source
        self._playback, self._consent, self._disk_root = playback, consent, disk_root
        self._disk_usage, self._runtime, self._clock = disk_usage, runtime, clock
        self._period = period
        self.scheduler = scheduler or PrefetchScheduler()
        self._lock = threading.Lock()
        self._scope = None
        self._closed = False
        self._active: str | None = None

    @property
    def running(self) -> bool:
        return self._scope is not None

    def sync(self) -> None:
        """Start the loop when the setting is on; stop it (and cancel work) when it is off."""
        try:
            want = self._consent() is True
        except Exception:  # noqa: BLE001 - an unreadable setting means off
            want = False
        with self._lock:
            if self._closed:
                want = False
            if want and self._scope is None:
                runtime = self._runtime or task_runtime.shared()
                scope = runtime.scope()
                if runtime.spawn_daemon("prefetch-next-item", scope, self._run,
                                        thread_name="prefetch-next-item") is not None:
                    self._scope = scope
            elif not want and self._scope is not None:
                self._scope.cancel()
                self._scope = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.sync()

    def _run(self, scope) -> None:
        try:
            while not scope.wait(self._period):
                self.step()
        finally:
            self._cancel()  # off, room closed or runtime shutdown: no speculative job outlives the loop

    def _cancel(self) -> None:
        jobs = self._jobs()
        self._active = None
        if jobs is not None:
            jobs.cancel_speculative()

    def _free_disk(self) -> int:
        return int(self._disk_usage(self._disk_root()).free)

    @staticmethod
    def _stalled(state) -> bool:
        if not state:
            return True
        try:
            return torrent_bandwidth.next_throttled(float(state["buffer_s"]), bool(state.get("was_throttled")))
        except (KeyError, TypeError, ValueError):
            return True

    def step(self) -> None:
        """One scheduling pass; never raises."""
        try:
            self._step()
        except Exception:  # noqa: BLE001 - a prefetch fault must never reach playback
            error_log.log_throttled("prefetch.step", error_log.site_tag("prefetch_step") + "Next-item prefetch step failed",
                                    code="runtime.background_job_failed")

    def _step(self) -> None:
        jobs = self._jobs()
        if jobs is None:
            return
        if self._consent() is not True:
            if self._active is not None:
                self._cancel()
            return
        found = self._next_source()
        item = found[0] if found else None
        state = self._playback()
        inflight = sum(row.get("stage") not in TERMINAL_STAGES for row in jobs.snapshot())
        if self._active is not None and (item != self._active or self._stalled(state) or inflight == 0):
            if inflight:
                self._cancel()
            self._active = None
        decision = self.scheduler.tick(next_item=item, playback=lambda: state, free_disk=self._free_disk,
                                       inflight=inflight, now=self._clock(), consent=True)
        if not decision.start or found is None:
            return
        owner = self._owner()
        job = None
        if owner:
            try:
                job = jobs.submit_speculative(owner, found[1], decision.budget_bytes)
            except Exception:  # noqa: BLE001 - a refused prefetch is retried, never raised
                job = None
        if job:
            self._active = item
        else:
            self.scheduler.tried.discard(item)  # lane busy or refused: eligible again after cooldown
