"""Front-page update control for the desktop window (#138).

Always visible in the app header. Checks run off the GTK thread at most every
five minutes (one minute while awaiting qualification); a ready candidate is named before the user confirms Upgrade & Restart.
"""
from __future__ import annotations

import error_log
import task_runtime
import time

from gi_lazy import Gtk  # desktop-only namespace, loaded on first use (#961)

CHECK_EVERY_S = 300.0
WAITING_CHECK_EVERY_S = 60.0
# A task whose completion never arrives (runtime shut down, scope revoked, hung worker) must not
# leave the button disabled for ever. The runner bounds its own states; this bounds the UI wait.
CHECK_DEADLINE_S = 200.0
APPLY_DEADLINE_S = 450.0
UPDATE_TOOLTIP = "Check for a verified upgrade, review it, then install and restart."


def should_check(state: str, last_check: float, now: float) -> bool:
    """Only an idle or settled runner is re-checked, and not more often than the interval."""
    interval = WAITING_CHECK_EVERY_S if state == "waiting" else CHECK_EVERY_S
    return state in ("idle", "current", "blocked", "failed", "available", "waiting") and now - last_check >= interval


def label_for(state: str) -> str | None:
    return {"available": "Upgrade available", "blocked": "Retry update check", "updating": "Updating…",
            "restarting": "Restarting…", "failed": "Retry update check", "checking": "Checking…",
            "waiting": "Check Status"}.get(state, "Check for updates")


def available_label(target_version: str | None) -> str:
    if not target_version:
        return "Upgrade available"
    # The full commit remains pinned and verified by the runner. The button is
    # for people, so identify the upgrade by its release version only.
    return f"Upgrade to {_display_version(target_version)}"


def _display_version(target_version: str) -> str:
    """Strip internal build identity from a version shown in GTK copy."""
    return target_version.partition("+g")[0]


def next_badge_text(candidate_label: str | None) -> str | None:
    """The pending "Next" identity line, or None to hide it. Never relabels the running build."""
    return f"Next: {candidate_label}" if candidate_label else None


def update_next_badge(badge, previous: str | None, candidate_label: str | None) -> str | None:
    """Set the Next badge label/visibility only when its text changed; return the shown text.

    The badge is a separate widget from the running-build identity, so this never
    relabels the running build. ``badge`` is any object with set_label/set_visible.
    """
    text = next_badge_text(candidate_label)
    if text == previous:
        return previous
    if badge is not None:
        if text is None:
            badge.set_visible(False)
        else:
            badge.set_label(text)
            badge.set_visible(True)
    return text


class UpdateButton:
    def __init__(self, window: object) -> None:
        self._window = window
        self._last = float("-inf")
        self._pending = False
        self._task_deadline = None
        self._epoch = 0
        self._next_text: str | None = None
        self.button = Gtk.Button(label="Checking update service…", visible=True, sensitive=False)
        self.button.add_css_class("suggested-action")
        self.button.set_tooltip_text(UPDATE_TOOLTIP)
        self.button.connect("clicked", self._clicked)

    def refresh(self) -> None:
        runner = getattr(self._window, "update_runner", None)
        if runner is None:
            self._next_text = update_next_badge(getattr(self._window, "_next_badge", None),
                                                getattr(self, "_next_text", None), None)
            self.button.set_visible(True)
            self.button.set_label("Update unavailable")
            self.button.set_sensitive(False)
            self.button.set_tooltip_text("The update service has not started yet. Try again shortly.")
            return
        snap = runner.snapshot()
        self._next_text = update_next_badge(getattr(self._window, "_next_badge", None),
                                            getattr(self, "_next_text", None),
                                            snap.get("candidate_label"))
        now = time.monotonic()
        if self._pending and self._task_expired(now):
            self._abandon_task("The update did not respond in time. Click to try again.")
        if self._pending:
            self.button.set_sensitive(False)
            return
        if should_check(snap["state"], self._last, now):
            self._start_check(runner)
            return
        state, target_version = snap["state"], snap.get("target_version")
        if state == "available":
            text = available_label(target_version)
        elif state == "waiting" and target_version:
            text = f"Check Status · {_display_version(target_version)}"
        else:
            text = label_for(state)
        self.button.set_visible(text is not None)
        if text:
            self.button.set_label(text)
            self.button.set_sensitive(not self._pending and snap["state"] not in ("checking", "updating", "restarting"))
            tooltip = snap["message"]
            if target_version:
                tooltip = f"{tooltip} Target version: {_display_version(target_version)}"
            self.button.set_tooltip_text(tooltip)

    def _task_expired(self, now: float) -> bool:
        deadline = getattr(self, "_task_deadline", None)
        return deadline is not None and now > deadline

    def _abandon_task(self, message: str) -> None:
        """Forget a task whose completion never came; a late completion is ignored."""
        self._epoch = getattr(self, "_epoch", 0) + 1
        self._task_deadline = None
        self._pending = False
        self._notify(message)

    def _notify(self, message: str) -> None:
        """Visible feedback for a click: tooltip plus a one-button dialog (never silent)."""
        try:
            self.button.set_tooltip_text(message)
            Gtk.AlertDialog(message="SmoothCast update", detail=message, buttons=["OK"],
                            cancel_button=0, default_button=0).choose(self._window, None, lambda *_: None)
        except Exception:  # noqa: BLE001 - feedback must never break the click handler
            error_log.log("Update feedback dialog failed", exc_info=True)

    def _clicked(self, *_args) -> None:
        runner = getattr(self._window, "update_runner", None)
        if runner is None:
            self._notify("The update service has not started yet. Try again shortly.")
            return
        if self._pending and self._task_expired(time.monotonic()):
            self._abandon_task("The previous update step did not respond. Click again to retry.")
            self.refresh()
            return
        if self._pending:
            self._notify("An update step is still in progress. Please wait a moment.")
            return
        snap = runner.snapshot()
        state = snap["state"]
        if state in ("checking", "updating", "restarting"):
            self._notify(snap.get("message") or "An update is already in progress.")
            return
        self.button.set_sensitive(False)
        if state == "available":
            self._confirm_update(runner)
            return
        if state == "blocked" and snap.get("can_stash") and snap.get("dirty_files"):
            self._confirm_stash(runner, snap["dirty_files"])
            return
        self._start_check(runner, manual=True)

    def _confirm_update(self, runner) -> None:
        snap = runner.snapshot()
        raw_target = snap.get("target_version")
        target = _display_version(raw_target) if raw_target else "the latest verified version"
        self._pending = True
        self._last = time.monotonic()
        self.button.set_label("Reviewing update…")
        self.button.set_sensitive(False)
        dialog = Gtk.AlertDialog(
            message=f"Upgrade SmoothCast to {target}?",
            detail=f"SmoothCast will install version {target} and restart. The new version appears after it launches.",
            buttons=["Cancel", "Upgrade & Restart"], cancel_button=0, default_button=0,
        )

        def answered(dlg, result) -> None:
            try:
                choice = dlg.choose_finish(result)
            except Exception:  # noqa: BLE001 - dismiss safely means Cancel
                choice = 0
            if choice == 1:
                self._apply(runner, False)
            else:
                self._pending = False
                self.refresh()

        dialog.choose(self._window, None, answered)

    def _confirm_stash(self, runner, files: list) -> None:
        """Dirty checkout only (#2889): name the files, stash (never discard), then update."""
        self._pending = True
        self._last = time.monotonic()
        self.button.set_label("Reviewing update…")
        shown = ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
        dialog = Gtk.AlertDialog(
            message="Stash your local changes and update?",
            detail=f"These changes will be stashed, not discarded: {shown}. SmoothCast then updates and restarts. "
                   "If the update fails, your changes are restored.",
            buttons=["Cancel", "Stash & Update"], cancel_button=0, default_button=0)

        def answered(dlg, result) -> None:
            try:
                choice = dlg.choose_finish(result)
            except Exception:  # noqa: BLE001 - dismiss safely means Cancel
                choice = 0
            if choice == 1:
                self._apply(runner, False, stash=True)
            else:
                self._pending = False
                self.refresh()

        dialog.choose(self._window, None, answered)

    def _start_check(self, runner, manual: bool = False) -> None:
        self._pending = True
        self._last = time.monotonic()
        self._epoch = epoch = getattr(self, "_epoch", 0) + 1
        self._task_deadline = self._last + CHECK_DEADLINE_S
        self.button.set_label("Checking…")
        self.button.set_sensitive(False)
        rt = task_runtime.shared()

        def complete(_result, error):
            if epoch == self._epoch:
                self._check_done(error, manual)

        # The scope deadline matches the UI deadline; an expired deadline still
        # delivers the runner's result (explicit cancel/shutdown stay silent).
        if rt.submit("network", rt.scope(deadline=CHECK_DEADLINE_S), lambda _s: runner.check(), complete) is None:
            self._check_done(True, manual)

    def _check_done(self, error, manual: bool = False) -> bool:
        # A slow staging operation must not immediately trigger another check.
        self._last = time.monotonic()
        self._pending = False
        self._task_deadline = None
        self.refresh()
        if error:
            self.button.set_tooltip_text("Update check failed. Please retry.")
        if manual:
            runner = getattr(self._window, "update_runner", None)
            snap = runner.snapshot() if runner is not None else {}
            if error:
                self._notify("Update check failed. Please retry.")
            elif snap.get("state") != "available":  # an available upgrade is shown on the button itself
                self._notify(snap.get("message") or "The update check finished.")
        return False

    def _apply(self, runner, confirmed: bool, stash: bool = False) -> None:
        self._pending = True
        self._last = time.monotonic()
        self._epoch = epoch = getattr(self, "_epoch", 0) + 1
        self._task_deadline = self._last + APPLY_DEADLINE_S
        self.button.set_label("Updating…")
        self.button.set_sensitive(False)
        rt = task_runtime.shared()
        self._stash_flow = stash
        failed = {"ok": False, "message": "The update failed."}
        if rt.submit("network", rt.scope(deadline=APPLY_DEADLINE_S), lambda _s: (runner.stash_and_update(confirmed=True, play_confirmed=confirmed) if stash
                                                         else runner.apply(confirmed=confirmed)),
                     lambda result, error: epoch == self._epoch and self._done(
                         failed if error or result is None else result)) is None:
            self._done(failed)

    def _done(self, result: dict) -> bool:
        runner = self._window.update_runner
        if result.get("needs_confirmation"):
            self._task_deadline = None  # waiting on the person, not on a task
            self.button.set_label("Confirm restart…")
            dialog = Gtk.AlertDialog(message="Restart to finish the upgrade?", detail=result["message"],
                                     buttons=["Cancel", "Upgrade & Restart"], cancel_button=0,
                                     default_button=0)

            def answered(dlg, res) -> None:
                try:
                    choice = dlg.choose_finish(res)
                except Exception:  # noqa: BLE001 - a dismissed or failed dialog counts as the default choice
                    choice = 0
                if choice == 1:
                    self._apply(runner, True, stash=getattr(self, '_stash_flow', False))
                else:
                    self._pending = False
                    self.refresh()

            dialog.choose(self._window, None, answered)
        else:
            self._pending = False
            self._task_deadline = None
            self.refresh()
            if not result.get("ok"):
                self._notify(result.get("message", "The update failed."))
        return False
