"""Updates-group row for Preferences: running build, channel and Check now (#579).

Split from ``preferences_ui`` to keep it small. Read-only: nothing here installs
or restarts; the network check runs off the GTK thread via ``update_facts``.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk

_ROOT = Path(__file__).resolve().parent.parent


class UpdatePreferencesMixin:
    def _build_update_row(self, group) -> None:
        self.update_status_row = Adw.ActionRow(title="Current version", subtitle="")
        self.update_status_row.set_subtitle_lines(0)
        self.update_check_button = Gtk.Button(label="Check now", valign=Gtk.Align.CENTER)
        self.update_check_button.set_tooltip_text(
            "Contacts the update source once, read-only. Nothing is installed or restarted.")
        self.update_check_button.connect("clicked", lambda _b: self._check_updates_now())
        self.update_cancel_button = Gtk.Button(label="Cancel", valign=Gtk.Align.CENTER, visible=False)
        self.update_cancel_button.set_tooltip_text("Stop waiting for the update check. Nothing is changed.")
        self.update_cancel_button.connect("clicked", lambda _b: self._cancel_update_check())
        self.update_install_button = Gtk.Button(label="Update and restart", valign=Gtk.Align.CENTER,
                                                visible=False)
        self.update_install_button.add_css_class("suggested-action")
        self.update_install_button.connect("clicked", lambda _b: self._install_update())
        self.update_status_row.add_suffix(self.update_cancel_button)
        self.update_status_row.add_suffix(self.update_install_button)
        self.update_status_row.add_suffix(self.update_check_button)
        group.add(self.update_status_row)
        self.auto_stage_row = Adw.SwitchRow(
            title="Automatically stage installed updates",
            subtitle=("Off by default. When enabled, installed Linux builds stage develop updates "
                      "and switch only when playback is safe."),
        )
        self.auto_stage_row.set_visible(self._auto_stage_timer_installed())
        self.auto_stage_row.connect(
            "notify::active", lambda row, _pspec: self._set_auto_staging(row.get_active()))
        group.add(self.auto_stage_row)
        self._build_release_notes_row(group)

    @staticmethod
    def _auto_stage_timer_installed() -> bool:
        """Show consent only where bootstrap installed its Linux systemd timer."""
        if not sys.platform.startswith("linux"):
            return False
        try:
            unit_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
            unit_dir = unit_root / "systemd" / "user"
            timer = unit_dir / "smoothcast-update.timer"
            enabled = unit_dir / "default.target.wants" / timer.name
            return timer.is_file() and enabled.exists()
        except OSError:
            return False

    def _set_auto_staging(self, enabled: bool) -> None:
        if self._syncing or not self._auto_stage_timer_installed():
            return
        cfg = self.owner.cfg
        if cfg.get("update_channel", "develop") != "develop":
            self.auto_stage_row.set_active(False)
            return
        cfg["auto_update_installed"] = bool(enabled)
        from cast_widgets import save_config
        save_config(cfg)

    def _sync_auto_staging(self, cfg: dict) -> None:
        enabled = cfg.get("auto_update_installed") is True
        develop = cfg.get("update_channel", "develop") == "develop"
        self.auto_stage_row.set_active(enabled and develop)
        self.auto_stage_row.set_sensitive(develop)
        if not develop:
            self.auto_stage_row.set_subtitle(
                "Automatic staging currently follows develop. Select develop to enable it.")
        elif enabled:
            self.auto_stage_row.set_subtitle(
                "On. Installed Linux builds stage develop updates and switch only when playback is safe.")
        else:
            self.auto_stage_row.set_subtitle(
                "Off by default. When enabled, installed Linux builds stage develop updates "
                "and switch only when playback is safe.")

    def _build_release_notes_row(self, group) -> None:
        """Collapsed "What's new" list from the local changelog; offline, read once on build."""
        import update_release_notes
        notes = update_release_notes.load(_ROOT)
        if not notes:
            return
        row = Adw.ExpanderRow(title="What's new", subtitle="Recent changes in this build")
        for note in notes:
            item = Adw.ActionRow(title=GLib.markup_escape_text(note))
            item.set_title_lines(0)
            row.add_row(item)
        group.add(row)

    def _check_updates_now(self) -> None:
        import task_runtime
        import update_facts
        scope = task_runtime.shared().scope(deadline=60.0)
        self._update_check_scope = scope
        self.update_check_button.set_sensitive(False)
        self.update_cancel_button.set_visible(True)
        self.update_status_row.set_subtitle("Checking for updates… playback is not interrupted.")

        def done(text: str) -> bool:
            if self._update_check_scope is not scope:  # cancelled: ignore the late result
                return False
            self._update_check_scope = None
            self.update_status_row.set_subtitle(text)
            self.update_check_button.set_sensitive(True)
            self.update_cancel_button.set_visible(False)
            return False

        runner = getattr(self.owner, "update_runner", None)
        if runner is not None:        # the live updater: check, stage ahead, offer the install (#138)
            def run_check(_scope) -> str:
                return runner.check()["message"]

            def finished(text, error) -> None:
                GLib.idle_add(done, "The update check failed. Please try again." if error else text)
                GLib.idle_add(self._show_install, runner.snapshot()["can_update"])
            if task_runtime.shared().submit("network", scope, run_check, finished) is None:
                GLib.idle_add(done, "The update check could not start. Please try again.")
            return
        try:
            started = update_facts.start_check(
                dict(self.owner.cfg), _ROOT, lambda text: GLib.idle_add(done, text), scope
            )
            if not started:
                GLib.idle_add(done, "The update check could not start. Please try again.")
        except Exception:  # noqa: BLE001 - a rejected background task must leave retry available
            GLib.idle_add(done, "The update check could not start. Please try again.")

    def _show_install(self, can_update: bool) -> bool:
        self.update_install_button.set_visible(bool(can_update))
        return False

    def _install_update(self) -> None:
        """Same confirmed, playback-aware flow as the front-page button."""
        front = getattr(self.owner, "_update_button", None)
        if front is not None:
            self.update_install_button.set_sensitive(False)
            front._clicked()

    def _cancel_update_check(self) -> None:
        scope = getattr(self, "_update_check_scope", None)
        if scope is None:
            return
        self._update_check_scope = None
        scope.cancel()
        self.update_status_row.set_subtitle("Update check cancelled. Nothing was changed.")
        self.update_check_button.set_sensitive(True)
        self.update_cancel_button.set_visible(False)

    def _sync_update_status(self, cfg: dict) -> None:
        """Offline, read-only: running build and channel, never a check result."""
        self._sync_auto_staging(cfg)
        try:
            import update_facts
            import update_status
            status = update_status.describe(update_facts.facts_for_preferences(cfg, root=_ROOT))
            self.update_status_row.set_title(status.running_line)
            self.update_status_row.set_subtitle(
                f"{status.headline}. {status.detail} {status.channel_line}.")
        except Exception:  # noqa: BLE001 - fall back to a plain subtitle
            self.update_status_row.set_subtitle("Version details are unavailable.")
