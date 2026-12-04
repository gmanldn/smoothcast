"""Desktop host controls for the shared room: eject a guest, end all access."""
from __future__ import annotations

from gi_lazy import Adw, Gtk  # desktop dialogs only, loaded on first use (#2007)

import peer_discovery_ui
import portal_host_core
from ui_async import Async


class PortalHostController:
    """Composition replacement for PortalHostMixin (#691); state and widgets stay on the window."""

    def __init__(self, window) -> None:
        self.w = window
        self._activity_flight = None

    def _sync_host_setting_widgets(self, key: str, value: object) -> None:
        """Keep visible in-player controls in step with a web host setting."""
        w = self.w
        widgets = {
            "quality": ("quality_dropdown", "choice"),
            "audio": ("audio_dropdown", "choice"),
            "audio_loudness": ("loudness_dropdown", "choice"),
            "audio_gain": ("gain_spin", "number"),
            "music_autogain": ("music_autogain_switch", "boolean"),
            "rotation": ("rotation_dropdown", "choice"),
            "direct": ("direct_switch", "boolean"),
            "keep_streaming": ("keep_switch", "boolean"),
            "burn_subs": ("burn_switch", "boolean"),
            "subs": ("subs_dropdown", "choice"),
            "autonext": ("autonext_switch", "boolean"),
        }
        target = getattr(w, widgets.get(key, ("", ""))[0], None)
        if target is None:
            return
        kind = widgets[key][1]
        if key == "autonext":
            target.set_active(value)
            return
        old_syncing = getattr(w, "_syncing", False)
        w._syncing = True
        try:
            if kind == "boolean":
                target.set_active(value)
            elif kind == "number":
                target.set_value(float(value))
            else:
                import preference_choices
                target.set_selected(preference_choices.selected_index(key, value))
        finally:
            w._syncing = old_syncing

    def _attach_update_runner(self) -> None:
        """Give the portal and the front page one shared one-click updater (#711)."""
        portal_host_core.attach_update_runner(self.w)

    def _portal_timing(self) -> tuple[float | None, float]:
        """Position and total runtime for guests; external media uses the receiver's own length."""
        return portal_host_core.portal_timing(self.w)

    def _shutdown_plan(self):
        """The one ordered, deadline-bounded shutdown plan for this window (#465)."""
        return portal_host_core.shutdown_plan_for(self.w)

    def _finish_shutdown(self) -> None:
        """Record that this exit completed; the next start counts it as clean."""
        portal_host_core.finish_shutdown(self.w)

    def _stop_house_services(self, *, keep_fingerprint: bool = False) -> None:
        """Stop the library indexer and mesh-library threads; safe to call twice."""
        portal_host_core.stop_house_services(self.w, keep_fingerprint=keep_fingerprint)

    def _ensure_library_indexer(self, folders=None) -> None:
        """Start the shared-library indexer once folders exist (#408)."""
        portal_host_core.ensure_library_indexer(self.w, folders)

    def _ensure_mesh_library(self, indexer, current) -> None:
        """House-wide search: replicas of peers' shared libraries (#411, #412)."""
        portal_host_core.ensure_mesh_library(self.w, indexer, current)

    def _library_handles(self):
        return portal_host_core.library_handles(self.w)

    def _library_busy(self) -> bool:
        return portal_host_core.library_busy(self.w)

    def on_library_folders_changed(self, folders) -> None:
        self._ensure_library_indexer(folders)

    def _portal_revoke_selected(self, *_args) -> None:
        """Only the local desktop host may eject an identified room guest."""
        w = self.w
        ids = getattr(w, "portal_guest_ids", ())
        dropdown = getattr(w, "portal_guest_dropdown", None)
        selected = dropdown.get_selected() if dropdown is not None else len(ids)
        outcome = portal_host_core.revoke_selected_guest(w, selected)
        if outcome == "no_selection":
            w.toast("No guest is selected", error=True)
        elif outcome == "revoked":
            w.toast("Guest access revoked; playback continues")
            self._refresh_portal_activity()
        else:
            w.toast("That guest has already left")

    def _portal_confirm_end_access(self, *_args) -> None:
        """Confirmation prevents accidental all-room ejection."""
        w = self.w
        if getattr(w, "_portal", None) is None:
            w.toast("The shared room is not running", error=True)
            return
        dialog = Adw.MessageDialog.new(
            w, "Sign everyone out?",
            "Every connected browser will be signed out and the room PIN "
            "will change. The current film, queue and receiver keep playing.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("end", "Sign out")
        dialog.set_response_appearance("end", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect(
            "response", lambda _dialog, response:
            self._portal_end_guest_access() if response == "end" else None)
        dialog.present()

    def _portal_end_guest_access(self) -> None:
        w = self.w
        pin = portal_host_core.end_guest_access(w)
        if pin is None:
            return
        w.portal_pin_label.set_text(pin)
        self._refresh_portal_activity()
        w.toast("Everyone signed out. New room PIN ready; playback continues.")

    def _sync_room_lock(self) -> None:
        """Show the lock state on the host button; the policy read stays off GTK."""
        w = self.w
        button = getattr(w, "portal_lock_button", None)
        server = getattr(getattr(w, "_portal", None), "server", None)
        if button is None or server is None:
            return
        portal_host_core.read_room_lock(
            server, lambda locked: self._show_room_lock(server, locked))

    def _show_room_lock(self, server, locked) -> None:
        w = self.w
        button = getattr(w, "portal_lock_button", None)
        current = getattr(getattr(w, "_portal", None), "server", None)
        if button is None or current is not server or getattr(w, "_closing", False):
            return
        text = "Unlock room" if locked else "Lock room"
        if button.get_label() != text:
            button.set_label(text)

    def _portal_toggle_lock(self, *_args) -> None:
        """Host-only lock/unlock through the shared module, not HTTP (#2887, #2882)."""
        w = self.w
        server = getattr(getattr(w, "_portal", None), "server", None)
        button = getattr(w, "portal_lock_button", None)
        if server is None:
            w.toast("The shared room is not running", error=True)
            return
        if button is not None:
            button.set_sensitive(False)

        def done(locked):
            if button is not None:
                button.set_sensitive(True)
            self._show_room_lock(server, locked)
            w.toast("Room locked: new guests are refused" if locked
                    else "Room unlocked: new guests can join")

        def failed(_message=None):
            if button is not None:
                button.set_sensitive(True)
            w.toast("Could not change the room lock. Try again.", error=True)

        if not portal_host_core.toggle_room_lock(server, done, failed):
            failed()

    def _sync_portal_guest_roster(self, participants) -> None:
        """Refresh labels without moving a selection to a different guest."""
        w = self.w
        dropdown = getattr(w, "portal_guest_dropdown", None)
        if dropdown is None:
            return
        view = portal_host_core.guest_roster(participants)
        roster, ids, online_names = view.roster, view.ids, view.online_names
        prior = getattr(w, "portal_guest_ids", ())
        if ids == prior and roster == getattr(w, "_portal_guest_roster", None):
            if online_names != getattr(w, "portal_guest_online_names", None):
                w.portal_guest_online_names = online_names
                update_glance = getattr(w, "_sync_room_glance", None)
                if callable(update_glance):
                    update_glance()
            return
        selected = dropdown.get_selected()
        chosen = prior[selected] if 0 <= selected < len(prior) else None
        w.portal_guest_ids = ids
        w._portal_guest_roster = roster
        w.portal_guest_online_names = online_names
        dropdown.set_model(Gtk.StringList.new(
            [name for _, name in roster] or ["No guests connected"]))
        index = portal_host_core.roster_selection(ids, prior, chosen)
        dropdown.set_selected(Gtk.INVALID_LIST_POSITION if index is None else index)
        dropdown.set_sensitive(bool(ids))
        w.portal_revoke_button.set_sensitive(bool(ids))
        update_glance = getattr(w, "_sync_room_glance", None)
        if callable(update_glance):
            update_glance()

    def _refresh_portal_activity(self) -> bool:
        """Show what LAN clients are sending or casting, refreshed every second."""
        w = self.w
        label = getattr(w, "portal_activity_label", None)
        if label is None or getattr(w, "_closing", False):
            w._portal_activity_timer = None
            return False
        refresh_qr = getattr(w, "_refresh_portal_qr", None)
        if refresh_qr is not None:
            refresh_qr()
        # A portal request may own any of these snapshot locks. Never wait
        # on them from GTK; keep the previous display while one read is pending.
        if self._activity_flight is not None:
            return True
        portal = getattr(w, "_portal", None)
        if portal is None:
            self._apply_portal_activity(([], {}, [], [], False))
            return True
        token = object()
        self._activity_flight = token

        def work():
            return portal_host_core.collect_activity(portal)

        def clear(_message=None):
            if self._activity_flight is token:
                self._activity_flight = None

        def done(result):
            if self._activity_flight is not token:
                return
            clear()
            if not getattr(w, "_closing", False) and getattr(w, "_portal", None) is portal:
                self._apply_portal_activity(result)

        # Use the bounded background domain, not receiver transport/status.
        # Rejection is explicit; retry on the next timer without losing state.
        if not Async.run(work, done=done, failed=clear, domain="background"):
            clear()
        return True

    def _apply_portal_activity(self, result) -> None:
        """Render detached observations on GTK, never read portal snapshots."""
        w = self.w
        label = getattr(w, "portal_activity_label", None)
        if label is None or getattr(w, "_closing", False):
            return
        view = portal_host_core.activity_view(result)
        participants, peer_list, screen_rows = view.participants, view.peers, view.screens
        self._sync_portal_guest_roster(participants)
        self._sync_room_lock()
        if label.get_text() != view.text:
            label.set_text(view.text)
        peer_discovery_ui.refresh_peer_links(w, peer_list, available=view.available)
        portal_host_core.apply_activity_effects(w, view)
        import cast_mesh
        try:
            import mesh_ui
            mesh_ui.refresh(w)
        except Exception:  # noqa: BLE001 - UI refresh must not block mesh publication
            pass
        cast_mesh.push_clients(w, people=participants, screens=screen_rows)
