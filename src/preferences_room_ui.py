"""Shared-room preferences group (host-editable room name, guest access, port).

Split from ``preferences_ui`` to keep that module within its read budget (#706).
"""
from __future__ import annotations

from gi_lazy import Adw, Gtk  # desktop-only namespaces, loaded on first use (#961)

import join_slate_ui
from config_persistence import save_config
from portal_room import clean_room_name
from settings import RoomSettings


class RoomPreferencesMixin:
    def _build_room_preferences(self, playback) -> None:
        room = self._group(playback, "Playback", "Shared room")
        self.room_name_row = Adw.EntryRow(title="Room name", show_apply_button=True)
        self._saved_room_name = clean_room_name(RoomSettings.from_config(self.owner.cfg).name)
        self.room_name_row.set_text(self._saved_room_name)
        self.room_name_row.connect("apply", self._apply_room_name)
        room.add(self.room_name_row)

        self._switch(room, "portal_screens", "Let room browsers play the queue",
                     "Paired phones and TVs can act as screens or speakers.")
        join_slate_ui.add_switch(self, room)
        self._switch(room, "house_pin_enabled", "Require a house PIN to join",
                     "Only needed if people you don't trust use your Wi-Fi. Applies the next time the room restarts.")
        self._switch(room, "portal_link_youtube", "Let guests acquire YouTube links",
                     "Authorised single videos only. Requires yt-dlp, FFprobe and an isolated "
                     "host worker. Takes effect after a room restart.")
        self._switch(room, "portal_link_magnet", "Let guests acquire BitTorrent magnets",
                     "Authorised public torrents only. Requires aria2c, FFprobe and an isolated "
                     "host worker with restricted network access. Takes effect after a room restart.")
        self._switch(room, "external_duration_lookup", "Look up external video duration",
                     "Sends the exact public YouTube video ID to the isolated metadata worker. "
                     "On by default; disable to avoid sending public video IDs. Never sends private URLs or file paths.")
        self._switch(room, "external_title_duration_lookup", "Estimate external film and episode duration",
                     "When duration is missing, sends the receiver's recognised title and year "
                     "or season/episode to Apple iTunes or TVmaze (tvmaze.com/api). "
                     "On by default; disable to keep recognised titles off external metadata services. No private URLs or paths. Results are estimates.")
        self._build_link_setup_row(room)
        room_port_row = Adw.ActionRow(
            title="Room remote port",
            subtitle="High-range port used by phone links and QR codes. Change takes effect on the next launch.",
        )
        self.portal_port_spin = Gtk.SpinButton.new_with_range(49152, 65535, 1)
        self.portal_port_spin.set_numeric(True)
        self.portal_port_spin.update_property([Gtk.AccessibleProperty.LABEL], ["Room remote port"])
        room_port_row.add_suffix(self.portal_port_spin)
        room_port_row.set_activatable_widget(self.portal_port_spin)
        self.portal_port_spin.connect("value-changed", self._change_portal_port)
        room.add(room_port_row)
        self._build_storage_row(room)

    def _apply_room_name(self, row) -> None:
        name = clean_room_name(row.get_text())
        row.set_text(name)
        self._saved_room_name = name
        if RoomSettings.from_config(self.owner.cfg).name != name:
            self.owner.cfg["room_name"] = name
            save_config(self.owner.cfg)
            self.owner._publish_portal_status()
            self.owner.toast("Room name updated")

    def _build_storage_row(self, group) -> None:
        """Buffering/upload storage folder: show the current path, choose or reset (#767)."""
        self.storage_row = Adw.ActionRow(
            title="Buffering & upload storage",
            subtitle="Where the room keeps guest uploads and progressive-cast buffers.",
        )
        self.storage_row.set_use_markup(False)  # shows a user-chosen path
        choose = Gtk.Button(label="Choose folder…")
        choose.set_valign(Gtk.Align.CENTER)
        choose.connect("clicked", lambda _button: self._choose_storage_folder())
        self.storage_row.add_suffix(choose)
        reset = Gtk.Button(label="Reset to default")
        reset.set_valign(Gtk.Align.CENTER)
        reset.connect("clicked", lambda _button: self._reset_storage_folder())
        self.storage_row.add_suffix(reset)
        group.add(self.storage_row)
        self._show_storage_folder()

    def _storage_app_root(self):
        from pathlib import Path

        return Path(__file__).resolve().parents[1]

    def _show_storage_folder(self) -> None:
        import paths
        import storage_folder

        root = storage_folder.configured(self._storage_app_root())
        if root is None:
            root = paths.cache_dir()
        self.storage_row.set_subtitle(f"Current: {root / 'portal-uploads'}")

    def _choose_storage_folder(self) -> None:
        dialog = Gtk.FileDialog(title="Choose buffering & upload storage folder")
        dialog.select_folder(self, None, self._storage_folder_chosen)

    def _storage_folder_chosen(self, dialog, result) -> None:
        try:
            chosen = dialog.select_folder_finish(result)
        except Exception:  # noqa: BLE001 - cancelled dialog or portal failure: keep the old folder
            return
        path = chosen.get_path() if chosen is not None else None
        if path:
            self._apply_storage_folder(path)

    def _apply_storage_folder(self, requested) -> None:
        """Validate and persist *requested*; a rejected choice keeps the current folder."""
        import storage_folder

        choice = storage_folder.choose(requested, app_root=self._storage_app_root())
        if not choice.ok:
            self.owner.toast(choice.reason, error=True)
            return
        self.owner.cfg[storage_folder.CONFIG_KEY] = str(choice.folder.parent)
        save_config(self.owner.cfg)
        self._show_storage_folder()
        self.owner.toast(choice.warning or "Storage folder updated")

    def _reset_storage_folder(self) -> None:
        import storage_folder

        if storage_folder.CONFIG_KEY in self.owner.cfg:
            self.owner.cfg.pop(storage_folder.CONFIG_KEY, None)
            save_config(self.owner.cfg)
            self._show_storage_folder()
            self.owner.toast("Storage folder reset to default")
