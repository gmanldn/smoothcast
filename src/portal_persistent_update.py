"""Automatic staging and activation for a supervisor-owned room."""
from __future__ import annotations

import threading
import time

import update_admission


class PersistentStageRunner:
    """Stage while running; request a voluntary idle exit for the supervisor.

    The supervisor alone holds installation locks and activates the stage.
    """

    service_owned = True
    # Owner ruling 2026-12-05: at most one update bounce per 2 minutes. The claim
    # receipt spaces claims; this spaces a bounce from the daemon's own start, so a
    # freshly restarted service always stays up at least this long.
    MIN_UPTIME_S = 120.0

    def __init__(self, runner, enabled, *, bounce=None, busy=None, quit_app=None,
                 clock=time.monotonic, min_uptime=MIN_UPTIME_S, prepare=None, settle=None):
        self.runner, self.enabled = runner, enabled
        self._bounce, self._busy, self._quit = bounce, busy, quit_app
        # Staging, verification and the release export run here, while the previous
        # generation still serves, so the restart window only switches (#4070).
        self._prepare, self._prepared = prepare, None
        self._settle, self._advance_lock = settle, threading.Lock()
        self._restarting = False
        # A click during a cast arms the restart for when casting stops (#3987).
        self._armed = False
        self._clock, self._min_uptime = clock, min_uptime
        self._started, self._refuse = clock(), update_admission.RefusalLog(clock)  # last refusal (#4081)

    def _casting(self) -> bool:
        """Playback, a transfer or a watched session is live; an unreadable probe counts as busy."""
        if self._busy is None:
            return False
        try:
            return bool(self._busy())
        except Exception:  # noqa: BLE001 - never report idle when unsure
            return True

    def snapshot(self):
        result = dict(self.runner.snapshot())
        # The supervisor activates a stage only across a service bounce, so
        # only an explicit "none" scope means it can apply without one (#3987).
        needs_restart = result.get("restart_scope") != "none"
        if self._restarting:
            result.update(state="restarting", message="Restarting for the verified update.", can_update=False,
                          needs_restart=True, casting=False)
        elif not self.enabled():
            result.update(state="paused", message="Enable automatic installed updates in Settings.",
                          can_update=False, target_version=None, candidate_label=None, behind=0,
                          needs_restart=False, casting=False)
        elif result.get("state") == "available":
            casting = self._casting()
            result.update(state="deferred", can_update=False, needs_restart=needs_restart, casting=casting,
                          restart_armed=self._armed, bounce_blocked=self._refuse.reason,
                          auto_restart=(self._bounce is not None and self._busy is not None
                                        and self._quit is not None),
                          message=("Restarts when casting and transfers finish; casting is never interrupted."
                                   if casting else "Restarts automatically in a moment."))
        else:
            result.update(needs_restart=False, casting=False)
        return result

    def check(self):
        if not self._advance_lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self.enabled() and not self._restarting:
                self.runner.check()
                self._advance()
            return self.snapshot()
        finally:
            self._advance_lock.release()

    def _advance(self) -> bool:
        """With the operation lock held, settle or bounce the same candidate."""
        if self._restarting or not self.enabled() or self.runner.snapshot().get("state") != "available":
            return False
        tip = self.runner.tip
        if self._settle is not None and tip:
            try:
                if self._settle(tip) is True:
                    return True
            except Exception as exc:  # noqa: BLE001 - unavailable proof keeps the existing idle gate
                update_admission.log_failure("update_settle", exc)
        self._try_bounce(tip)
        return False

    def _prepare_ahead(self, tip) -> bool:
        """Run the pre-bounce work once per candidate; never while casting, never raising."""
        if self._prepare is None or self._prepared == tip:
            return True
        if not tip or self._casting():  # idle-only: preparation must not compete with playback
            return self._refuse("no_candidate" if not tip else "prepare_busy")
        try:
            if self._prepare(tip) is True:
                self._prepared = tip
                return True
        except Exception as exc:  # noqa: BLE001 - an unprepared candidate is simply not bounced
            import error_log
            error_log.log_throttled("update_prepare", f"Update preparation failed ({type(exc).__name__})",
                                    code="app.update_prepare_failed")
        return self._refuse("prepare_refused")

    def _try_bounce(self, tip):
        if self._bounce is None or self._busy is None or self._quit is None:
            return self._refuse("not_wired")
        # Prepare first (old daemon still serving), even before the uptime gate.
        if not self._prepare_ahead(tip):
            return
        if self._clock() - self._started < self._min_uptime:
            return self._refuse("uptime")  # too soon after this service started; a later check retries
        if not update_admission.shared.reserve(self._busy):
            return self._refuse("admission_busy")
        try:
            if self.enabled() and tip and (self._bounce(tip) or self._refuse("claim_refused")):
                self._refuse.reason, self._restarting = None, True
                self._quit()
                return  # admission remains closed until process exit
        except Exception:  # noqa: BLE001 - do not force an unsafe or failed bounce
            self._restarting = self._refuse("bounce_error")
        update_admission.shared.release()

    def apply(self, *, confirmed=False):
        """A click asks for the same gated bounce now; it never overrides a live cast (#3987, #3989)."""
        if not self._advance_lock.acquire(blocking=False):
            return {"ok": True, "restarted": False, "message": "Update check already in progress."}
        try:
            ready = self.enabled() and self.runner.snapshot().get("state") == "available"
            if ready and not self._restarting and self._advance():
                return {"ok": True, "restarted": False, "message": "Update applied without restarting."}
            if self._restarting:
                return {"ok": True, "restarted": True, "message": "Restarting SmoothCast for the update…"}
            # While casting is still in-process (#3989 open) a click never bounces the
            # daemon: it arms the restart, which the next idle check performs.
            if not ready:
                return {"ok": False, "restarted": False, "message": "No prepared update is waiting for a restart."}
            self._armed = True
            return {"ok": True, "restarted": False, "armed": True,
                    "message": ("Restart armed: it happens automatically when casting stops."
                                if self._casting() else "Restart armed: it happens automatically in a moment.")}
        finally:
            self._advance_lock.release()
