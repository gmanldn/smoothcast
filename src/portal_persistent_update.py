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
                 clock=time.monotonic, min_uptime=MIN_UPTIME_S, prepare=None, settle=None, baseline=None,
                 restart_required=None, release_bounce=None):
        self.runner, self.enabled = runner, enabled
        self._bounce, self._busy, self._quit = bounce, busy, quit_app
        # Staging, verification and the release export run here, while the previous
        # generation still serves, so the restart window only switches (#4070).
        self._prepare, self._prepared, self._baseline = prepare, None, baseline
        self._settle, self._advance_lock = settle, threading.Lock()
        self._restart_required, self._release_bounce = restart_required, release_bounce
        self._restart_proven_tip = None
        self._step_diagnostic_failed = False
        # A click during a cast arms the restart for when casting stops (#3987).
        self._restarting = self._armed = False
        self._clock, self._min_uptime = clock, min_uptime
        self._started, self._refuse = clock(), update_admission.RefusalLog(clock)  # last refusal (#4081)

    def _casting(self) -> bool:
        """Playback, a transfer or a watched session is live; an unreadable probe counts as busy."""
        if self._busy is None:
            return False
        try:
            return self._busy() is not False
        except Exception:  # noqa: BLE001 - never report idle when unsure
            return True

    def _needs_restart(self, snapshot):
        # A positive live-code proof overrides an advisory scope for this
        # candidate only. Display this evidence without doing I/O in GET.
        return (snapshot.get("restart_scope") != "none"
                or (self._restart_proven_tip is not None
                    and self._restart_proven_tip == getattr(self.runner, "tip", None)))

    def snapshot(self):
        result = dict(self.runner.snapshot())
        result["step_diagnostic_failed"] = self._step_diagnostic_failed
        # The supervisor activates a stage only across a service bounce, so
        # only an explicit "none" scope means it can apply without one (#3987).
        needs_restart = self._needs_restart(result)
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
                          prepare_blocked=update_admission.prepare_refusal.reason,
                          auto_restart=(self._bounce is not None and self._busy is not None
                                        and self._quit is not None),
                          message=self._deferred_message(casting, needs_restart))
        else:
            result.update(needs_restart=False, casting=False)
        return result

    def _deferred_message(self, casting, needs_restart):
        if not needs_restart:
            return "Applying without restarting when local verification and settlement finish."
        reason = self._refuse.reason
        if reason in ("restart_unproven", "not_wired", "candidate_changed", "no_candidate"):
            return {
                "restart_unproven": "Waiting for proof that this update requires a safe restart.",
                "not_wired": "Automatic restart is unavailable; check the registered installation.",
                "candidate_changed": "Update candidate changed; checking the new build.",
                "no_candidate": "Waiting for a verified update candidate.",
            }[reason]
        if casting:
            return "Waiting for active room work to finish; playback is not interrupted."
        return {
            "uptime": "Waiting for the minimum two-minute interval between restarts.",
            "prepare_refused": "Update preparation is incomplete; local verification will retry.",
            "prepare_busy": "Room activity has changed; preparation will retry.",
            "admission_busy": "Waiting for active room work to finish.",
            "admission_changed": "Room activity changed; checking restart safety again.",
            "claim_refused": "Waiting for the update supervisor to admit a restart.",
            "preparation_stale": "Prepared build changed; repeating local verification.",
            "settlement_pending": "Waiting for verified update settlement.",
            "bounce_error": "Restart could not be requested; retrying safely.",
        }.get(reason, "Update ready; checking that a restart is safe.")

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

    def _ready_tip(self, tip) -> bool:
        return (bool(tip) and self.enabled() and not self._restarting
                and self.runner.snapshot().get("state") == "available"
                and self.runner.tip == tip)

    def _advance(self) -> bool:
        """With the operation lock held, settle or bounce the same candidate."""
        self._restart_proven_tip = None
        tip = getattr(self.runner, "tip", None)
        if not tip and self.runner.snapshot().get("state") == "available":
            return self._refuse("no_candidate")
        if not self._ready_tip(tip):
            return False
        settlement_failed = False
        try:
            if self._settle is not None and self._settle(tip) is True:
                return True
        except Exception as exc:  # noqa: BLE001 - settlement is not restart authority
            settlement_failed = True
            self._step_diagnostic_failed = not update_admission.log_failure("update_settle", exc)
        try:
            if not self._ready_tip(tip):
                return self._refuse("candidate_changed")
            advisory_none = self.runner.snapshot().get("restart_scope") == "none"
            proof_key = update_admission.prepared_key(tip, self._baseline)
            # Advisory classification must not veto fresh proof against the
            # actual live generation. No positive proof: preserve the fence.
            if self._restart_required is None:
                if settlement_failed:
                    return self._refuse("restart_unproven")
                if advisory_none:
                    return self._refuse("settlement_pending")
            elif self._restart_required(tip) is not True:
                return self._refuse("settlement_pending" if advisory_none else "restart_unproven")
            elif (not self._ready_tip(tip)
                  or proof_key != update_admission.prepared_key(tip, self._baseline)):
                return self._refuse("candidate_changed")
            else:
                self._restart_proven_tip = tip
        except Exception as exc:  # noqa: BLE001 - failed proof cannot authorise restart
            self._step_diagnostic_failed = not update_admission.log_failure("update_settle", exc)
            return self._refuse("restart_unproven")
        self._try_bounce(tip, proof_key)
        return False

    def _prepare_ahead(self, tip) -> bool:
        """Run the pre-bounce work once per candidate and baseline; never while casting, never raising."""
        key = update_admission.prepared_key(tip, self._baseline)
        if self._prepare is None or self._prepared == key:
            return True
        if not tip or self._casting():  # idle-only: preparation must not compete with playback
            return self._refuse("no_candidate" if not tip else "prepare_busy")
        try:
            if self._prepare(tip) is True:
                self._prepared = key
                return True
        except Exception as exc:  # noqa: BLE001 - an unprepared candidate is simply not bounced
            self._step_diagnostic_failed = not update_admission.log_failure("update_prepare", exc)
        return self._refuse("prepare_refused")

    def _preparation_current(self, tip, proof_key) -> bool:
        return (self._ready_tip(tip)
                and proof_key == update_admission.prepared_key(tip, self._baseline)
                and (self._prepare is None or self._prepared == proof_key))

    def _try_bounce(self, tip, proof_key):
        if self._bounce is None or self._busy is None or self._quit is None:
            return self._refuse("not_wired")
        if (not self._ready_tip(tip)
                or proof_key != update_admission.prepared_key(tip, self._baseline)):
            return self._refuse("candidate_changed")
        if not self._prepare_ahead(tip):
            return
        if not self._preparation_current(tip, proof_key):
            return self._refuse("preparation_stale")
        if self._clock() - self._started < self._min_uptime:
            return self._refuse("uptime")
        if not update_admission.shared.reserve(self._casting):
            return self._refuse("admission_busy")
        claimed = False
        try:
            if self._casting() or not self._preparation_current(tip, proof_key):
                return self._refuse("admission_changed")
            if not self._bounce(tip):
                return self._refuse("claim_refused")
            claimed = True
            if self._casting() or not self._preparation_current(tip, proof_key):
                return self._refuse("admission_changed")
            self._refuse.reason, self._restarting = None, True
            self._quit()
        except Exception:  # noqa: BLE001 - do not force an unsafe or failed bounce
            self._restarting = False
            return self._refuse("bounce_error")
        finally:
            if not self._restarting:
                try:
                    if claimed and self._release_bounce is not None:
                        self._release_bounce(tip)
                except OSError as exc:
                    self._step_diagnostic_failed = not update_admission.log_failure("update_release_claim", exc)
                finally:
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
            needs_restart = self._needs_restart(self.runner.snapshot())
            self._armed = needs_restart
            return {"ok": True, "restarted": False, "armed": self._armed,
                    "message": self._deferred_message(self._casting(), needs_restart)}
        finally:
            self._advance_lock.release()
