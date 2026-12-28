"""Latest-wins, serialized, retried library-indexer re-point (split from portal_host_folders)."""
from __future__ import annotations

import threading
from typing import Callable

import error_log


class Repoint:
    """Latest-wins, serialized indexer re-point off the reply path (#3466, #3756).

    First attach imports the sqlite/search stack and starts the indexer; on the
    owner thread that outlasted the 4 s command wait and showed a false 503.
    """

    RETRIES = 2

    def __init__(self, report: Callable[[bool], None]) -> None:
        self._report = report
        self._lock = threading.Lock()
        self._pending: tuple | None = None
        self._running = False

    def submit(self, notify, folders, *, spawn=None) -> None:
        with self._lock:
            self._pending = (notify, folders)
            if self._running:
                return
            self._running = True
        (spawn or self._spawn)(self._drain)

    @staticmethod
    def _spawn(target) -> None:
        import task_runtime
        runtime, owner = task_runtime.shared(), target.__self__
        # One drain at a time (_running), on the bounded shared "disk" pool with a deadline; a
        # drain that does not finish (closed runtime, shutdown, expired deadline) frees the slot.
        finished: list[bool] = []
        future = runtime.submit("disk", runtime.scope(deadline=300.0),
                                lambda _scope: finished.append(target()))
        if future is None:
            owner._abandon(RuntimeError("task runtime is closed"))
            return
        # Not submit's on_done: it is skipped for a cancelled scope, and never runs for a
        # future that shutdown cancels while still queued (#9066).
        future.add_done_callback(
            lambda _f: finished or owner._abandon(RuntimeError("drain was cancelled or failed")))

    def _abandon(self, error: BaseException) -> None:
        with self._lock:
            self._pending, self._running = None, False
        self._report(True)
        error_log.log(error_log.site_tag("library_repoint_abandoned")
                      + f"Library indexer re-point did not run: {error}", code="runtime.background_job_failed")

    def _drain(self) -> None:
        job = None
        retries = 0
        while True:
            with self._lock:
                if self._pending is not None:
                    job, self._pending = self._pending, None
                    retries = 0
                if job is None:
                    self._running = False
                    return
            try:
                job[0](job[1])
                self._report(False)
            except Exception:  # noqa: BLE001 - retry transient failures; latest edit wins
                retries += 1
                with self._lock:
                    superseded = self._pending is not None
                if not superseded and retries <= self.RETRIES:
                    continue
                if not superseded:
                    self._report(True)
                    error_log.log(error_log.site_tag("library_repoint")
                                  + "Library indexer re-point failed after a folder change",
                                  exc_info=True, code="runtime.background_job_failed")
            job = None
