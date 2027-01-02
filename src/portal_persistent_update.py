"""Automatic staging and activation for a supervisor-owned room."""
from __future__ import annotations

import threading
import time

import update_admission
import update_plain_words


class PersistentStageRunner:
    """Stage while running; request a voluntary idle exit for the supervisor.

    The supervisor alone holds installation locks and activates the stage.
    """

    service_owned = True
    # Owner ruling 2026-12-05: at most one update bounce per 2 minutes. The claim
    # receipt spaces claims; this spaces a bounce from the daemon's own start, so a
    # freshly restarted service always stays up at least this long.
    MIN_UPTIME_S = 120.0
    # Owner ruling 2026-12-24 (#9009): an open page holds the restart, but not for ever.
    # Live playback and transfers are a separate fence and are never overridden.
    PAGE_HOLD_LIMIT_S = 3600.0

    def __init__(self, runner, enabled, *, bounce=None, busy=None, quit_app=None,
                 clock=time.monotonic, min_uptime=MIN_UPTIME_S, prepare=None, settle=None, baseline=None,
                 restart_required=None, release_bounce=None, page_open=None,
                 bounce_asked=None, grouped=None):
        self.runner, self.enabled = runner, enabled
        self._bounce, self._busy, self._quit = bounce, busy, quit_app
        # Updates install themselves together, at most every 30 minutes; a press does not wait (#10845).
        self._bounce_asked, self._grouped = bounce_asked, grouped
        # Staging, verification and the release export run here, while the previous
        # generation still serves, so the restart window only switches (#4070).
        self._prepare, self._prepared, self._baseline = prepare, None, baseline
        self._settle, self._advance_lock = settle, threading.Lock()
        self._restart_required, self._release_bounce = restart_required, release_bounce
        self._restart_proven_tip = None
        self._proven_key = None  # candidate and baseline of the last positive restart proof
        self._step_diagnostic_failed = False
        # A click during a cast arms the restart for when casting stops (#3987).
        self._restarting = self._armed = False
        # Idle time already held for an open page. A newer tip does not reset it: develop moves too often.
        self._page_open, self._held_s, self._expiry_logged = page_open, 0.0, False
        self._hold_checked, self._hold_idle = None, False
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

    def _page_seen_closed(self) -> bool:
        """Seen closed ends the hold: a page opened later gets its own full one."""
        try:
            if self._page_open() is not False:
                return False
        except Exception as exc:  # noqa: BLE001 - never report closed when unsure
            self._step_diagnostic_failed = not update_admission.log_failure("update_page_probe", exc)
            return False
        self._hold_checked, self._held_s, self._expiry_logged = None, 0.0, False
        return True

    def _count_hold(self) -> None:
        """Only idle time uses up the hold: playback and transfers pause it (#9045).

        A gap between two checks counts when nothing was live at its start."""
        now = self._clock()
        if self._hold_checked is not None and self._hold_idle:
            self._held_s += now - self._hold_checked
        self._hold_checked, self._hold_idle = now, not self._casting()

    def _page_holds(self) -> bool:
        """An open web page defers the restart up to the limit; an unreadable probe counts as open."""
        if self._page_open is None:
            return False
        if self._page_seen_closed():
            return False
        self._count_hold()
        if self._held_s < self.PAGE_HOLD_LIMIT_S:
            return True
        if not self._expiry_logged:
            self._expiry_logged = update_admission.log_hold_expired()
        return False

    def _waits_for_group(self, tip) -> bool:
        """An unreadable record never holds an update back."""
        try:
            return self._grouped is not None and self._grouped(tip) is True
        except Exception as exc:  # noqa: BLE001 - grouping is a courtesy, not a safety fence
            self._step_diagnostic_failed = not update_admission.log_failure("update_grouping", exc)
            return False

    def _needs_restart(self, snapshot):
        # A positive live-code proof overrides an advisory scope for this
        # candidate only. Display this evidence without doing I/O in GET.
        shown = getattr(self.runner, "shown_tip", None) or getattr(self.runner, "tip", None)
        return (snapshot.get("restart_scope") != "none"
                or (self._restart_proven_tip is not None and self._restart_proven_tip == shown))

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
        return update_plain_words.deferred(self._refuse.reason, casting=casting, needs_restart=needs_restart)

    def check(self):
        if not self._advance_lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self._hold_checked is not None:
                self._count_hold()  # also when discovery fails and nothing advances
            if self.enabled() and not self._restarting:
                answer = self.runner.check()
                # A candidate kept through a failed discovery is shown, never acted on:
                # the supervisor would refuse it offline and the bounce would be wasted.
                if not (isinstance(answer, dict) and answer.get("discovery_failed") is True):
                    self._advance()
            return self.snapshot()
        finally:
            self._advance_lock.release()

    def _ready_tip(self, tip) -> bool:
        if not tip or not self.enabled() or self._restarting:
            return False
        # The previous available answer may be retained solely for display.
        # Neither an explicit click nor a later admission recheck may turn it
        # into activation authority before discovery has succeeded again.
        snapshot = self.runner.snapshot()
        return (snapshot.get("state") == "available"
                and snapshot.get("discovery_failed") is not True
                and snapshot.get("rechecking") is not True
                and self.runner.tip == tip)

    def _advance(self, *, asked: bool = False) -> bool:
        """With the operation lock held, settle or bounce the same candidate."""
        self._restart_proven_tip = None
        if self._hold_checked is not None:
            # A cast or a newer build can stop this check before the page fence below.
            self._page_seen_closed()
        tip = getattr(self.runner, "tip", None)
        if not tip and self.runner.snapshot().get("state") == "available":
            return self._refuse("no_candidate")
        if not self._ready_tip(tip):
            return False
        if self._proven_while_busy(tip):
            self._restart_proven_tip = tip
            return self._refuse("admission_busy" if self._prepare is None or self._prepared == self._proven_key
                                else "prepare_busy")
        settlement_failed = False
        try:
            if self._settle is not None and self._settle(tip) is True:
                self._hold_checked, self._held_s = None, 0.0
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
                self._restart_proven_tip, self._proven_key = tip, proof_key
        except Exception as exc:  # noqa: BLE001 - failed proof cannot authorise restart
            self._step_diagnostic_failed = not update_admission.log_failure("update_settle", exc)
            return self._refuse("restart_unproven")
        asked = asked or self._armed
        if asked or not self._waits_for_group(tip):
            self._try_bounce(tip, proof_key, asked)
        elif self._prepare_ahead(tip):  # ready for a press
            self._page_holds()  # an open page's hour runs meanwhile
            self._refuse("grouped")
        return False

    def _proven_while_busy(self, tip) -> bool:
        """This restart is already known to be needed and cannot happen yet, so do not
        compare both builds again beside a film (#10730). An idle check always does."""
        return (self._proven_key is not None and self._proven_key[0] == tip and self._casting()
                and self._proven_key == update_admission.prepared_key(tip, self._baseline))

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

    def _try_bounce(self, tip, proof_key, asked):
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
        # A click asks for the restart, so only the automatic one waits for pages to close.
        if not asked and self._page_holds():
            return self._refuse("page_open")
        gate = update_admission.shared
        if not gate.reserve(self._casting):
            return self._refuse("admission_busy")
        claimed = False
        try:
            if self._casting() or not self._preparation_current(tip, proof_key):
                return self._refuse("admission_changed")
            if ((asked and self._bounce_asked) or self._bounce)(tip) is not True:
                return self._refuse("claim_refused")
            claimed = True
            if not self._preparation_current(tip, proof_key) or not gate.revalidate(self._casting):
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
                    gate.release()

    def apply(self, *, confirmed=False):
        """A click asks for the same gated bounce now; it never overrides a live cast (#3987, #3989)."""
        if not self._advance_lock.acquire(blocking=False):
            # The running check reads the armed press when it reaches the bounce (#9095).
            shown = self.snapshot()
            if shown.get("state") == "deferred" and shown.get("needs_restart") is True:
                self._armed = True
                return {"ok": True, "restarted": False, "armed": True,
                        "message": "Restart requested. It follows the update check."}
            return {"ok": True, "restarted": False, "message": "Update check already in progress."}
        try:
            ready = self.enabled() and self.runner.snapshot().get("state") == "available"
            if ready and not self._restarting and self._advance(asked=True):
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
