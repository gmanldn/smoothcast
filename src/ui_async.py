"""Bounded background work whose callbacks run on the UI owner. GTK-free (#2007).

``Async`` submits work to domain-specific worker pools (``async_jobs``) and
delivers ``done``/``failed`` through the owner's dispatcher. The desktop wires
its GLib dispatcher in ``cast_widgets``; a headless owner configures its own.
Importing this module starts no thread and does no I/O.
"""
from __future__ import annotations

import threading

import async_jobs
import error_log
import task_runtime

_dispatcher = None


def configure(dispatcher) -> None:
    """Install the owner's coalescing dispatcher before any work is submitted."""
    global _dispatcher
    _dispatcher = dispatcher


def _owner():
    if _dispatcher is None:
        raise RuntimeError("ui_async is not configured with an owner dispatcher")
    return _dispatcher


def _log_job_error(message, *, exc_info=False):
    error_log.log(error_log.site_tag("ui_async") + str(message), exc_info=exc_info,
                  code="runtime.background_job_failed")


class Async:
    """Owner-facing adapter for bounded, domain-specific background work."""

    _domains: async_jobs.WorkDomains | None = None
    _lock = threading.Lock()

    @classmethod
    def run(cls, work, done=None, failed=None, *, domain="background", valid=None):
        # The singleton is lazy: importing widgets or running a GUI smoke test
        # neither starts network I/O nor creates background threads.
        with cls._lock:
            if cls._domains is None:
                cls._domains = async_jobs.WorkDomains(
                    _owner(), on_error=_log_job_error,
                )
            domains = cls._domains
        return domains.submit(
            work, done=done, failed=failed, domain=domain, valid=valid,
        )

    @classmethod
    def shutdown(cls):
        """Cancel pending jobs and runtime tasks, then suppress late owner callbacks."""
        with cls._lock:
            domains = cls._domains
        if domains is not None:
            domains.shutdown()
        runtime = task_runtime.shared()
        if not runtime.shutdown(budget=0.75):
            error_log.log("Task runtime did not stop within its shutdown budget", exc_info=False,
                          code="runtime.shutdown_budget_missed")
        if _dispatcher is not None:
            _dispatcher.shutdown()
