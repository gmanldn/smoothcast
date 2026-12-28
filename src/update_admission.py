"""Process-local admission barrier for an idle update restart.

Ordinary admissions never hold the mutex during network or disk work.
Reservation is nonblocking, fail-closed, and remains held until exit.
"""
from __future__ import annotations

import functools
import threading
import time
import weakref


def _write_diagnostic(message, *, site=None, **kwargs) -> bool:
    """Keep diagnostic failures out of restart decisions; expose the outcome."""
    try:
        import error_log
        if site is not None:
            message = error_log.site_tag(site) + message
        error_log.log(message, **kwargs)
    except Exception:  # noqa: BLE001 - the logging backend itself may be unavailable
        return False
    return True


class Admission:
    def __init__(self):
        self._lock = threading.Lock()
        self._active = 0
        self._reserved = False
        self._probes = []
        self.diagnostic_failed = False

    def register_probe(self, probe):
        with self._lock:
            self._probes = [ref for ref in self._probes if ref() is not None]
            self._probes.append(weakref.WeakMethod(probe))

    def wrap(self, rejected):
        def decorate(fn):
            @functools.wraps(fn)
            def call(*args, **kwargs):
                with self._lock:
                    admitted = not self._reserved
                    if admitted:
                        self._active += 1
                if not admitted:
                    return rejected()
                try:
                    return fn(*args, **kwargs)
                finally:
                    with self._lock:
                        self._active -= 1
            return call
        return decorate

    def reserve(self, busy) -> bool:
        with self._lock:
            if self._reserved or self._active:
                return False
            self._reserved = True
        admitted = False
        try:
            admitted = self.revalidate(busy)
            return admitted
        finally:
            if not admitted:
                self.release()

    def revalidate(self, busy) -> bool:
        """Recheck all activity under the existing reservation, without holding its mutex."""
        with self._lock:
            if not self._reserved or self._active:
                return False
            registered = self._probes
            probes = [ref() for ref in registered]
        try:
            # A new probe during the check invalidates the sampled idle set.
            idle = busy() is False and all(probe() is False for probe in probes if probe is not None)
            with self._lock:
                return idle and self._reserved and not self._active and self._probes is registered
        except Exception:  # noqa: BLE001 - unknown activity must not permit a restart
            self.diagnostic_failed = not _write_diagnostic(
                "Update admission could not read activity; treating the room as busy",
                site="update_admission", exc_info=True, code="runtime.background_job_failed")
            return False

    def release(self):
        with self._lock:
            self._reserved = False


shared = Admission()


class RefusalLog:
    """Why an update did not bounce (#4081): a stable reason code, logged at most once per
    distinct reason per INTERVAL_S and kept for status. It never changes the decision."""

    INTERVAL_S = 60.0

    def __init__(self, clock=time.monotonic, label="bounce"):
        self.reason, self._clock, self._logged, self._label = None, clock, {}, label
        self.diagnostic_failed = False

    def __call__(self, reason: str) -> bool:
        self.reason = reason
        now, last = self._clock(), self._logged.get(reason)
        if last is None or now - last >= self.INTERVAL_S:
            self._logged[reason] = now
            self.diagnostic_failed = not _write_diagnostic(
                f"Update {self._label} deferred: reason={reason}")
        return False


prepare_refusal = RefusalLog(label="prepare")  # last pre-bounce preparation refusal (#4081)


def prepared_key(tip, baseline):
    """Identity of finished preparation: the candidate and the baseline it was prepared against.

    A baseline that moved after preparation makes the old receipt stale, so the latch must not hold."""
    try:
        return tip, (baseline() if baseline else None)
    except Exception:  # noqa: BLE001 - an unreadable baseline never equals an earlier key, so it forces a fresh attempt
        return tip, object()


def log_hold_expired() -> bool:
    """An open page no longer holds the restart; say so, so the restart is explained."""
    return _write_diagnostic("Update bounce no longer deferred: reason=page_open_limit")


def log_failure(key: str, exc: BaseException) -> bool:
    """Report whether the throttled diagnostic call returned, not durable log storage."""
    try:
        import error_log
        error_log.log_throttled(key, f"Update step failed ({type(exc).__name__})", code="app.update_prepare_failed")
    except Exception:  # noqa: BLE001 - diagnostics must never strand update recovery
        return False
    return True
