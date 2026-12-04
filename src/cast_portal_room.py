"""Room portal QR/link presentation, house-service bounce and status bridge.

Extracted from ``cast_portal.py`` unchanged so that module stays within its
INV-011 read budget; ``PortalRoomController`` drives the ``MainWindow``.
"""
from __future__ import annotations

import portal_commands
import portal_room_core
from settings import RoomSettings
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gi.repository import Gtk


class PortalRoomController:
    """Composition replacement for PortalRoomMixin (#691); state and widgets stay on the window."""

    def __init__(self, window, glib=None, save=None) -> None:
        self.w = window
        if save is None:
            save = portal_room_core.default_save
        if glib is None:
            from gi.repository import GLib

            glib = GLib
        self.save = save
        self.glib = glib

    def _show_portal_qr(self, url: str | None) -> None:
        w = self.w
        picture = w.portal_qr_picture
        texture = None
        if url is not None:
            from gi.repository import Gdk

            png = portal_room_core.qr_png_or_none(url)
            try:
                if png is None:
                    raise ValueError("no QR")
                texture = Gdk.Texture.new_from_bytes(self.glib.Bytes.new(png))
            except (ValueError, self.glib.Error):
                w.portal_status_label.set_text("QR unavailable. Use Copy link to join.")
        picture.set_paintable(texture)
        w.portal_qr_button.set_sensitive(texture is not None)

    def _copy_portal_link(self, _button: Gtk.Button) -> None:
        w = self.w
        current = w._portal
        if current is None:
            return
        w.get_clipboard().set(portal_room_core.join_link(current))
        w.toast("Room link copied")

    def _refresh_portal_qr(self) -> None:
        """Repaint the room QR/link when the stable entry name changes (e.g. mesh primary)."""
        w = self.w
        current = w._portal
        if current is None:
            return
        url = current.join_url()
        if url == getattr(w, "_portal_qr_url", None):
            return
        w._portal_qr_url = url
        w.portal_url_label.set_text(url)
        w._set_room_join_link(url)
        self._show_portal_qr(url)
    def reload_house_services(self) -> None:
        """Restart the room, mesh, library indexer and heartbeat in place."""
        portal_room_core.reload_house_services(self.w)

    def _sync_portal_activity_timer(self) -> None:
        """Room UI refreshes once per second only when the window is mapped."""
        w = self.w
        if (w._closing or w._portal is None
                or not getattr(w, "_timers_enabled", False)):
            return
        period = portal_room_core.activity_period_ms(w.get_mapped())
        current = getattr(w, "_portal_activity_timer", None)
        if current is not None and period == getattr(w, "_portal_activity_period", None):
            return
        if current is not None:
            self.glib.source_remove(current)
        w._portal_activity_period = period
        w._portal_activity_timer = self.glib.timeout_add(period, w._refresh_portal_activity)

    def _portal_apply_music_autogain(self, value: bool) -> str:
        return portal_room_core.apply_music_autogain(self.w, value, save=self.save)

    def _portal_apply_command(self, envelope: portal_commands.MutationEnvelope):
        """Reject stale commands before GTK dispatch, then run one mutation."""
        return portal_room_core.apply_command(self.w, envelope)

    def _rename_portal_room(self, value: object) -> None:
        """Rename the existing room without restarting its services."""
        portal_room_core.rename_room(self.w, value, save=self.save)

    def _publish_portal_status(self) -> None:
        """Publish status for HTTP threads; only the room-name label is a widget."""
        w = self.w
        from portal_room import clean_room_name

        label = getattr(w, "portal_room_name_label", None)
        name = clean_room_name(RoomSettings.from_config(w.cfg).name)
        if label is not None and label.get_text() != name:
            label.set_text(name)
        portal_room_core.publish_status(w)

    def _portal_upload_target(self) -> dict:
        """Read selection/status only; never perform network I/O here."""
        return portal_room_core.upload_target(self.w)
