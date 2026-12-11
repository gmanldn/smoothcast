"""Latest-wins, serialized, retried library-indexer re-point (split from portal_host_folders)."""
from __future__ import annotations

import threading

import error_log


def _report(failed: bool) -> None:
    """Tell the Folders panel whether the indexer is up (#5579); imported late to avoid a cycle."""
    import portal_host_folders
    portal_host_folders.report_indexer(failed)


class Repoint:
    """Latest-wins, serialized indexer re-point off the reply path (#3466, #3756).

    First attach imports the sqlite/search stack and starts the indexer; on the
    owner thread that outlasted the 4 s command wait and showed a false 503.
    """

    RETRIES = 2

    def __init__(self) -> None:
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
        # drain that never starts (closed runtime, expired deadline) frees the slot.
        if runtime.submit("disk", runtime.scope(deadline=300.0), lambda _scope: target(),
                          lambda _r, error: error and owner._abandon(error)) is None:
            owner._abandon(RuntimeError("task runtime is closed"))

    def _abandon(self, error: BaseException) -> None:
        with self._lock:
            self._pending, self._running = None, False
        _report(True)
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
                _report(False)
            except Exception:  # noqa: BLE001 - retry transient failures; latest edit wins
                retries += 1
                with self._lock:
                    superseded = self._pending is not None
                if not superseded and retries <= self.RETRIES:
                    continue
                if not superseded:
                    _report(True)
                    error_log.log(error_log.site_tag("library_repoint")
                                  + "Library indexer re-point failed after a folder change",
                                  exc_info=True, code="runtime.background_job_failed")
            job = None
