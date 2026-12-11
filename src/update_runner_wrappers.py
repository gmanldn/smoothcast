"""Wrapper runners around the update runner (#2007): retryable init and idle-daemon apply.

Split out of portal_update_runner.py (#4123) to keep that module within its complexity budget;
``portal_update_runner`` re-exports both names.
"""
from __future__ import annotations


class RetryableInitRunner:
    """Retry initialization explicitly; a staged marker never authorizes activation."""

    def __init__(self, channel, reason, factory, *, service_owned=False):
        import threading
        self.channel, self.reason, self.factory = channel, reason, factory
        self._runner = None
        self._service_owned = service_owned
        self._lock = threading.Lock()

    @property
    def service_owned(self):
        # This flag only schedules checks; build_runner still enforces actual
        # installation registration and supervisor ownership before staging.
        runner = self._runner
        return self._service_owned if runner is None else getattr(runner, "service_owned", False)

    def snapshot(self):
        runner = self._runner
        if runner is not None:
            return runner.snapshot()
        return {"state": "failed", "message": f"Update service could not start ({self.reason}). Check again.",
                "channel": self.channel, "behind": 0, "can_update": False,
                "target_version": None, "candidate_label": None}

    def check(self):
        if not self._lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self._runner is None:
                result = self.factory()
                if isinstance(result, RetryableInitRunner):
                    self.reason = result.reason
                    return self.snapshot()
                self._runner = result
            return self._runner.check()
        finally:
            self._lock.release()

    def apply(self, *, confirmed=False):
        if self._runner is None:
            return {"ok": False, "message": "Check for updates first; nothing was changed."}
        return self._runner.apply(confirmed=confirmed)


class IdleDaemonRunner:
    """Installed updates only: never interrupt or promise handoff of an active cast."""

    def __init__(self, runner):
        self.runner = runner

    @property
    def service_owned(self):
        return getattr(self.runner, "service_owned", False)

    def snapshot(self):
        return self.runner.snapshot()

    def check(self):
        return self.runner.check()

    def apply(self, *, confirmed=False):
        result = self.runner.apply(confirmed=False)
        if result.get("needs_confirmation"):
            return {"ok": False, "message": "Playback is active, or a download is in progress. Update after it finishes."}
        return result
