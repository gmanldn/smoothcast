"""Front-page "Update and restart" button for the desktop window (#711).

Always accessible when the shared ``UpdateRunner`` is attached by the portal host. Checks run off the GTK thread at most
every ten minutes; the click asks first when something is playing.
"""
from __future__ import annotations

import task_runtime
import time

from gi.repository import GLib, Gtk

CHECK_EVERY_S = 600.0


def should_check(state: str, last_check: float, now: float) -> bool:
    """Only an idle or settled runner is re-checked, and not more often than the interval."""
    return state in ("idle", "current", "blocked", "failed", "available", "waiting") and now - last_check >= CHECK_EVERY_S


def label_for(state: str) -> str | None:
    return {"available": "Update and restart", "blocked": "Retry update check", "updating": "Updating…",
            "restarting": "Restarting…", "failed": "Retry update check", "checking": "Checking…",
            "waiting": "Check update status"}.get(state, "Check for updates")


class UpdateButton:
    def __init__(self, window: object) -> None:
        self._window = window
        self._last = float("-inf")
        self._pending = False
        self.button = Gtk.Button(label="Check for updates", visible=True)
        self.button.add_css_class("suggested-action")
        self.button.set_tooltip_text("Pull the latest SmoothCast and restart it")
        self.button.connect("clicked", self._clicked)

    def refresh(self) -> None:
        runner = getattr(self._window, "update_runner", None)
        if runner is None:
            self.button.set_visible(False)
            return
        snap = runner.snapshot()
        now = time.monotonic()
        if self._pending:
            self.button.set_sensitive(False)
            return
        if should_check(snap["state"], self._last, now):
            self._start_check(runner)
            return
        text = label_for(snap["state"])
        self.button.set_visible(text is not None)
        if text:
            self.button.set_label(text)
            self.button.set_sensitive(not self._pending and snap["state"] not in ("checking", "updating", "restarting"))
            self.button.set_tooltip_text(snap["message"])

    def _clicked(self, *_args) -> None:
        runner = getattr(self._window, "update_runner", None)
        if runner is None or self._pending:
            return
        state = runner.snapshot()["state"]
        if state in ("checking", "updating", "restarting"):
            return
        self.button.set_sensitive(False)
        if state == "available":
            self._apply(runner, False)
            return
        self._start_check(runner)

    def _start_check(self, runner) -> None:
        self._pending = True
        self._last = time.monotonic()
        self.button.set_label("Checking…")
        self.button.set_sensitive(False)
        rt = task_runtime.shared()

        def complete(_result, error):
            GLib.idle_add(self._check_done, error)

        # The runner owns bounded I/O; an expiring task scope could suppress
        # completion after staging took longer than the UI's former deadline.
        if rt.submit("network", rt.scope(), lambda _s: runner.check(), complete) is None:
            self._check_done(True)

    def _check_done(self, error) -> bool:
        self._pending = False
        self.refresh()
        if error:
            self.button.set_tooltip_text("Update check failed. Please retry.")
        return False

    def _apply(self, runner, confirmed: bool) -> None:
        self._pending = True
        self._last = time.monotonic()
        self.button.set_label("Updating…")
        self.button.set_sensitive(False)
        rt = task_runtime.shared()
        failed = {"ok": False, "message": "The update failed."}
        if rt.submit("network", rt.scope(), lambda _s: runner.apply(confirmed=confirmed),
                     lambda result, error: GLib.idle_add(
                         self._done, failed if error or result is None else result)) is None:
            self._done(failed)

    def _done(self, result: dict) -> bool:
        runner = self._window.update_runner
        if result.get("needs_confirmation"):
            self.button.set_label("Confirm restart…")
            dialog = Gtk.AlertDialog(message="Update and restart now?", detail=result["message"],
                                     buttons=["Cancel", "Update anyway"], cancel_button=0, default_button=0)

            def answered(dlg, res) -> None:
                try:
                    choice = dlg.choose_finish(res)
                except Exception:  # noqa: BLE001 - a dismissed or failed dialog counts as the default choice
                    choice = 0
                if choice == 1:
                    self._apply(runner, True)
                else:
                    self._pending = False
                    self.refresh()

            dialog.choose(self._window, None, answered)
        else:
            self._pending = False
            self.refresh()
            if not result.get("ok"):
                self.button.set_tooltip_text(result.get("message", "The update failed."))
        return False
