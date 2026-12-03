"""MPRIS2 media-player integration for Linux desktops (#266).

Publishes SmoothCast on the session bus as ``org.mpris.MediaPlayer2.smoothcast``
so GNOME/KDE media widgets and media keys (play/pause, next, previous, seek)
control playback without focusing the window.

The module is import-safe under pytest: the Gio/GLib import is lazy, so the
logic and its tests stay GTK- and gi-free. The pure layer maps a controller to
plain Python property values; ``GioBus`` is the only part that touches Gio and
converts those values to ``GLib.Variant`` on the wire. ``WindowAdapter`` maps a
``MainWindow`` onto the controller protocol.
"""
from __future__ import annotations

import pathlib
import platform

import state_labels
from mpris_service import (  # noqa: F401 - re-exported: the pure layer lives in mpris_service
    BUS_NAME, DEFAULT_TRACK, INTROSPECTION_XML, OBJECT_PATH, PLAYER_INTERFACE,
    PROPERTIES_INTERFACE, ROOT_INTERFACE, MprisService, MprisSnapshot,
    _METADATA_FIELDS, _METADATA_TYPES, _SCALAR_PROPERTIES, _metadata_changed,
    _params_tuple, _scalar_value, _track_id, metadata_dict, player_values,
    root_values,
)


def _gio():
    """Import Gio/GLib lazily so importing this module never pulls in gi."""
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    return Gio, GLib


def _to_variant(GLib, signature: str, value):
    if signature == "a{sv}":
        return GLib.Variant("a{sv}", {
            key: _to_variant(GLib, _METADATA_TYPES[key], item)
            for key, item in dict(value).items()
        })
    if signature == "as":
        return GLib.Variant("as", list(value))
    if signature == "b":
        return GLib.Variant("b", bool(value))
    if signature == "d":
        return GLib.Variant("d", float(value))
    if signature == "x":
        return GLib.Variant("x", int(value))
    if signature == "o":
        return GLib.Variant("o", str(value))
    return GLib.Variant("s", str(value))


class GioBus:
    """The production MPRIS bus: a real ``org.freedesktop.DBus`` connection."""

    def __init__(self, connection) -> None:
        self._connection = connection
        self._owner_id: int | None = None
        self._types: dict[tuple[str, str], str] = {}

    def publish(self, service: MprisService) -> None:
        Gio, _GLib = _gio()
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
        for interface in node.interfaces:
            for prop in interface.properties:
                self._types[(interface.name, prop.name)] = prop.signature

        def on_call(_conn, _sender, _path, interface, method, params, invocation):
            service.invoke(interface, method, params)
            invocation.return_value(None)

        def on_get(_conn, _sender, _path, interface, prop):
            value = service.property_value(interface, prop)
            signature = self._types.get((interface, prop))
            if value is None or signature is None:
                return None
            return _to_variant(_GLib, signature, value)

        for interface in node.interfaces:
            self._connection.register_object(
                OBJECT_PATH, interface, on_call, on_get, None)
        self._owner_id = Gio.bus_own_name_on_connection(
            self._connection, BUS_NAME, Gio.BusNameOwnerFlags.NONE, None, None)

    def emit_properties_changed(self, interface: str, changed: dict) -> None:
        _Gio, GLib = _gio()
        payload = {
            name: _to_variant(GLib, self._types[(interface, name)], value)
            for name, value in changed.items()
        }
        self._connection.emit_signal(
            None, OBJECT_PATH, PROPERTIES_INTERFACE, "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (interface, payload, [])))

    def close(self) -> None:
        if self._owner_id is not None:
            Gio, _GLib = _gio()
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = None


class WindowAdapter:
    """Map a ``MainWindow`` onto the controller protocol (duck-typed)."""

    def __init__(self, window) -> None:
        self._window = window

    def _owned(self) -> bool:
        window = self._window
        return bool(getattr(window, "now_playing", None)) and not bool(
            getattr(window, "external", False))

    def snapshot(self) -> MprisSnapshot:
        window = self._window
        path = getattr(window, "now_playing", None)
        if not self._owned() or not path:
            return MprisSnapshot()
        tracker = window.tracker
        duration = float(getattr(tracker, "duration", 0.0) or 0.0)
        media = getattr(window, "media", None)
        if not duration and media is not None:
            duration = float(getattr(media, "duration", 0.0) or 0.0)
        position = tracker.value()
        position = float(position) if isinstance(position, (int, float)) else 0.0
        queue = list(getattr(window, "queue", []) or [])
        index = queue.index(path) if path in queue else None
        return MprisSnapshot(
            playback_status=self._status(),
            title=pathlib.Path(path).stem,
            track_id=_track_id(path),
            length_us=int(max(0.0, duration) * 1_000_000),
            position_us=int(max(0.0, position) * 1_000_000),
            can_play=True,
            can_pause=True,
            can_go_next=index is not None and index + 1 < len(queue),
            # Previous always works: at the first track it restarts at 0 s.
            can_go_previous=True,
            can_seek=duration > 0 and bool(getattr(tracker, "known", False)),
            can_control=not bool(getattr(window, "busy", False)),
        )

    def _status(self) -> str:
        state = getattr(self._window, "device_state", "IDLE")
        if state in ("PLAYING", "BUFFERING", "PAUSED"):
            return state_labels.present(state).mpris
        tracker = self._window.tracker
        if getattr(tracker, "known", False):
            return "Playing" if getattr(tracker, "playing", False) else "Paused"
        return "Stopped"

    def play(self) -> None:
        if self._owned() and self.snapshot().playback_status != "Playing":
            self._window.toggle_play()

    def pause(self) -> None:
        if self._owned() and self.snapshot().playback_status == "Playing":
            self._window.toggle_play()

    def play_pause(self) -> None:
        if self._owned():
            self._window.toggle_play()

    def stop(self) -> None:
        if self._owned():
            self._window.action_stop()

    def next(self) -> None:
        if self._owned() and self.snapshot().can_go_next:
            self._window.on_next()

    def previous(self) -> None:
        if self._owned():
            self._window.on_prev()

    def seek(self, offset_us: int) -> None:
        if not (self._owned() and self.snapshot().can_seek):
            return
        position = self._window.tracker.value() or 0.0
        self._window.seek_to(max(0.0, position + offset_us / 1_000_000))

    def set_position(self, track_id: str, position_us: int) -> None:
        if self._owned() and track_id == _track_id(self._window.now_playing):
            self._window.seek_to(max(0.0, position_us / 1_000_000))

    def raise_window(self) -> None:
        try:
            self._window.present()
        except Exception:  # noqa: BLE001 - raising the window is best-effort
            pass

    def quit_app(self) -> None:
        app = getattr(self._window, "app", None)
        if app is not None:
            app.quit()


def start(window, connection=None):
    """Publish MPRIS2 for *window*; return the service, or None if unavailable.

    Best-effort: a missing session bus, a non-Linux OS or a bus error must
    never prevent the application from running.
    """
    if platform.system() != "Linux":
        return None  # MPRIS2 is a Linux/desktop-bus feature (#266, optional per OS).
    try:
        Gio, _GLib = _gio()
        connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if connection is None:
            return None
        service = MprisService(GioBus(connection), WindowAdapter(window))
        service.publish()
        return service
    except Exception:  # noqa: BLE001 - MPRIS is optional; its absence is not an error
        return None
