"""GTK-free MPRIS2 service for the headless daemon (#2007, step 8).

The pure layer (snapshot, track ids, metadata, property values, method
dispatch) is shared with the native ``mpris`` module, which re-exports it. The
D-Bus transport is injected: ``DbusFastBus`` talks to the session bus through
the optional ``dbus-fast`` package, imported lazily and only on Linux. With no
library, no session bus or another owner of the name, ``start`` logs once and
returns ``None``; it never starts a bus, blocks the caller or raises.

The daemon supplies two ports (see ``Ports``): a command port that calls the
same playback commands the portal uses, and a state provider that reads the
published status snapshot. Nothing here imports ``gi`` or GLib.
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import platform
import queue
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Protocol

import error_log
import state_labels
import task_runtime
from smoothcast_assets import APP_ID, APP_NAME

if TYPE_CHECKING:
    import asyncio

BUS_NAME = "org.mpris.MediaPlayer2.smoothcast"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
ROOT_INTERFACE = "org.mpris.MediaPlayer2"
PLAYER_INTERFACE = "org.mpris.MediaPlayer2.Player"
PROPERTIES_INTERFACE = "org.freedesktop.DBus.Properties"
DEFAULT_TRACK = "/org/mpris/MediaPlayer2/Track/0"

INTROSPECTION_XML = f"""
<node>
  <interface name="{ROOT_INTERFACE}">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
    <property name="SupportedUriSchemes" type="as" access="read"/>
    <property name="SupportedMimeTypes" type="as" access="read"/>
  </interface>
  <interface name="{PLAYER_INTERFACE}">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek"><arg name="Offset" type="x" direction="in"/></method>
    <method name="SetPosition">
      <arg name="TrackId" type="o" direction="in"/>
      <arg name="Position" type="x" direction="in"/>
    </method>
    <method name="OpenUri"><arg name="Uri" type="s" direction="in"/></method>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="LoopStatus" type="s" access="read"/>
    <property name="Rate" type="d" access="read"/>
    <property name="Shuffle" type="b" access="read"/>
    <property name="Metadata" type="a{{sv}}" access="read"/>
    <property name="Volume" type="d" access="read"/>
    <property name="Position" type="x" access="read"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>
"""

# Scalar snapshot fields worth a PropertiesChanged signal. Position is
# deliberately excluded: MPRIS says clients poll it, and a cast advances it
# every tick, which would flood the bus.
_SCALAR_PROPERTIES = {
    "playback_status": "PlaybackStatus",
    "volume": "Volume",
    "can_play": "CanPlay",
    "can_pause": "CanPause",
    "can_go_next": "CanGoNext",
    "can_go_previous": "CanGoPrevious",
    "can_seek": "CanSeek",
    "can_control": "CanControl",
}
_METADATA_FIELDS = ("title", "artist", "album", "track_id", "length_us", "art_url")
# D-Bus signatures for the ``a{sv}`` metadata payload.
_METADATA_TYPES = {
    "mpris:trackid": "o", "mpris:length": "x", "xesam:title": "s",
    "xesam:artist": "as", "xesam:album": "s", "mpris:artUrl": "s",
}


@dataclass(frozen=True)
class MprisSnapshot:
    """A frozen view of what the player should report right now."""

    playback_status: str = "Stopped"
    title: str = ""
    artist: str = ""
    album: str = ""
    track_id: str = ""
    length_us: int = 0
    position_us: int = 0
    art_url: str = ""
    volume: float = 1.0
    can_play: bool = False
    can_pause: bool = False
    can_go_next: bool = False
    can_go_previous: bool = False
    can_seek: bool = False
    can_control: bool = False


def _track_id(path: str) -> str:
    """A stable MPRIS track id (a valid object path) for a media file."""
    if not path:
        return DEFAULT_TRACK
    return "/org/mpris/MediaPlayer2/Track/" + hashlib.sha1(
        pathlib.Path(path).as_posix().encode("utf-8", "surrogatepass")).hexdigest()


def metadata_dict(snapshot: MprisSnapshot) -> dict[str, object]:
    return {
        "mpris:trackid": snapshot.track_id or DEFAULT_TRACK,
        "mpris:length": max(0, int(snapshot.length_us)),
        "xesam:title": snapshot.title,
        "xesam:artist": [snapshot.artist] if snapshot.artist else [],
        "xesam:album": snapshot.album,
        "mpris:artUrl": snapshot.art_url,
    }


def _scalar_value(prop: str, snapshot: MprisSnapshot) -> object:
    if prop == "PlaybackStatus":
        return snapshot.playback_status
    if prop == "Volume":
        return float(snapshot.volume)
    for field, name in _SCALAR_PROPERTIES.items():
        if name == prop:
            return bool(getattr(snapshot, field))
    raise KeyError(prop)


def root_values(can_raise: bool = True, can_quit: bool = True) -> dict[str, object]:
    return {
        "CanQuit": can_quit,
        "CanRaise": can_raise,
        "HasTrackList": False,
        "Identity": APP_NAME,
        "DesktopEntry": APP_ID,
        "SupportedUriSchemes": [],
        "SupportedMimeTypes": [],
    }


def player_values(snapshot: MprisSnapshot) -> dict[str, object]:
    values: dict[str, object] = {
        "PlaybackStatus": snapshot.playback_status,
        "LoopStatus": "None",
        "Rate": 1.0,
        "Shuffle": False,
        "Metadata": metadata_dict(snapshot),
        "Volume": float(snapshot.volume),
        "Position": max(0, int(snapshot.position_us)),
        "MinimumRate": 1.0,
        "MaximumRate": 1.0,
    }
    for field, name in _SCALAR_PROPERTIES.items():
        values.setdefault(name, _scalar_value(name, snapshot))
    return values


def _metadata_changed(new: MprisSnapshot, old: MprisSnapshot) -> bool:
    return any(getattr(new, field) != getattr(old, field) for field in _METADATA_FIELDS)


def _params_tuple(params) -> tuple:
    if params is None:
        return ()
    unpack = getattr(params, "unpack", None)
    return tuple(unpack()) if callable(unpack) else tuple(params)


class MprisService:
    """Serialize a controller onto MPRIS2 properties, methods and signals."""

    def __init__(self, bus, controller, marshal=None, root=None) -> None:
        self._bus = bus
        self._root = root if root is not None else root_values()
        self._controller = controller
        # MPRIS calls arrive on the D-Bus dispatch thread; commands that touch
        # GTK must run on the main loop. The default is a direct call (tests).
        self._marshal = marshal or (lambda command: command())
        self._last = MprisSnapshot()

    def publish(self) -> None:
        self._bus.publish(self)
        self.refresh(force=True)

    def refresh(self, force: bool = False) -> None:
        snapshot = self._controller.snapshot()
        if force:
            self._last = snapshot
            self._bus.emit_properties_changed(PLAYER_INTERFACE, player_values(snapshot))
            return
        changed: dict[str, object] = {}
        for field, prop in _SCALAR_PROPERTIES.items():
            if getattr(snapshot, field) != getattr(self._last, field):
                changed[prop] = _scalar_value(prop, snapshot)
        if _metadata_changed(snapshot, self._last):
            changed["Metadata"] = metadata_dict(snapshot)
        self._last = snapshot
        if changed:
            self._bus.emit_properties_changed(PLAYER_INTERFACE, changed)

    def property_value(self, interface: str, name: str):
        snapshot = self._controller.snapshot()
        if interface == ROOT_INTERFACE:
            return self._root.get(name)
        if interface == PLAYER_INTERFACE:
            return player_values(snapshot).get(name)
        return None

    def invoke(self, interface: str, method: str, params=None) -> None:
        if interface == ROOT_INTERFACE:
            if method == "Raise":
                self._marshal(self._controller.raise_window)
            elif method == "Quit":
                self._marshal(self._controller.quit_app)
            return
        if interface != PLAYER_INTERFACE:
            return
        simple = {
            "Play": self._controller.play,
            "Pause": self._controller.pause,
            "PlayPause": self._controller.play_pause,
            "Stop": self._controller.stop,
            "Next": self._controller.next,
            "Previous": self._controller.previous,
        }
        if method in simple:
            self._marshal(simple[method])
        elif method == "Seek":
            values = _params_tuple(params)
            offset = values[0] if values else 0
            self._marshal(lambda: self._controller.seek(int(offset)))
        elif method == "SetPosition":
            track_id, position = _params_tuple(params)
            self._marshal(lambda: self._controller.set_position(str(track_id), int(position)))
        # OpenUri and unknown methods are accepted and ignored: the player does
        # not stream arbitrary URIs, and a spurious client must not break it.




# --- Ports -----------------------------------------------------------------


class CommandPort(Protocol):
    """Playback commands; the daemon routes these to the portal command path."""

    def play(self) -> None: ...
    def pause(self) -> None: ...
    def play_pause(self) -> None: ...
    def stop(self) -> None: ...
    def next(self) -> None: ...
    def previous(self) -> None: ...
    def seek_to(self, seconds: float) -> None: ...


class StatePort(Protocol):
    """Reads the current player state; must be cheap and thread-safe."""

    def snapshot(self) -> MprisSnapshot: ...


@dataclass(frozen=True)
class Ports:
    state: StatePort
    commands: CommandPort
    # Interval (s) for the bus thread's own change polling; no GLib timer needed.
    refresh_interval: float = 1.0


class PortController:
    """Controller protocol over the two ports (same guards as ``WindowAdapter``)."""

    def __init__(self, ports: Ports) -> None:
        self._state = ports.state
        self._commands = ports.commands

    def snapshot(self) -> MprisSnapshot:
        return self._state.snapshot()

    def play(self) -> None:
        if self.snapshot().playback_status != "Playing":
            self._commands.play()

    def pause(self) -> None:
        if self.snapshot().playback_status == "Playing":
            self._commands.pause()

    def play_pause(self) -> None:
        self._commands.play_pause()

    def stop(self) -> None:
        self._commands.stop()

    def next(self) -> None:
        if self.snapshot().can_go_next:
            self._commands.next()

    def previous(self) -> None:
        self._commands.previous()

    def seek(self, offset_us: int) -> None:
        snapshot = self.snapshot()
        if snapshot.can_seek:
            self._commands.seek_to(max(0.0, (snapshot.position_us + offset_us) / 1_000_000))

    def set_position(self, track_id: str, position_us: int) -> None:
        snapshot = self.snapshot()
        if snapshot.can_seek and track_id == (snapshot.track_id or DEFAULT_TRACK):
            self._commands.seek_to(max(0.0, position_us / 1_000_000))

    def raise_window(self) -> None:
        """No window in the daemon (``CanRaise`` is false)."""

    def quit_app(self) -> None:
        """The daemon is not quit from a media widget (``CanQuit`` is false)."""


class PortalCommands:
    """``CommandPort`` over a ``send(action, payload)`` callable.

    ``send`` is the daemon's own portal command seam (``portal_dispatch`` /
    ``HeadlessOwner``); action names match ``portal_commands``.
    """

    def __init__(self, send: Callable[[str, dict], object]) -> None:
        self._send = send

    def play(self) -> None:
        self._send("play_pause", {})

    def pause(self) -> None:
        self._send("play_pause", {})

    def play_pause(self) -> None:
        self._send("play_pause", {})

    def stop(self) -> None:
        self._send("stop", {})

    def next(self) -> None:
        self._send("next", {})

    def previous(self) -> None:
        self._send("previous", {})

    def seek_to(self, seconds: float) -> None:
        self._send("seek", {"value": float(seconds)})


class StatusState:
    """``StatePort`` over the published portal status document (a dict or None)."""

    def __init__(self, read_status: Callable[[], dict | None]) -> None:
        self._read = read_status

    def snapshot(self) -> MprisSnapshot:
        try:
            status = self._read()
        except Exception:  # noqa: BLE001 - a bad provider must not break the bus
            return MprisSnapshot()
        return snapshot_from_status(status)


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if value == value and abs(value) != float("inf") else 0.0


def snapshot_from_status(status: dict | None) -> MprisSnapshot:
    """Map the portal ``status`` document onto an MPRIS snapshot.

    The document carries no file path, so the track id hashes the title and
    duration: stable while a track plays, different when the track changes.
    """
    if not isinstance(status, dict) or not status.get("active"):
        return MprisSnapshot()
    state = str(status.get("state") or "IDLE")
    label = state_labels.STATES.get(state)
    playback = label.mpris if label is not None else "Stopped"
    title = str(status.get("title") or "")
    duration = max(0.0, _number(status.get("duration")))
    queue = status.get("queue")
    seekable = bool(status.get("can_seek")) and duration > 0
    return MprisSnapshot(
        playback_status=playback,
        title=title,
        track_id=_track_id(f"track:{title}:{duration:.3f}"),
        length_us=int(duration * 1_000_000),
        position_us=int(max(0.0, _number(status.get("position"))) * 1_000_000),
        volume=min(1.0, max(0.0, _number(status.get("volume")) / 100.0)),
        can_play=bool(status.get("can_play_pause")),
        can_pause=bool(status.get("can_play_pause")),
        can_go_next=isinstance(queue, list) and len(queue) > 1,
        can_go_previous=True,
        can_seek=seekable,
        can_control=not bool(status.get("busy")),
    )


# --- Wire encoding -----------------------------------------------------------


def wire_text(value: object) -> str:
    """A D-Bus-safe string: no lone surrogates (non-UTF-8 paths) and no NUL."""
    text = str(value).encode("utf-8", "replace").decode("utf-8")
    return text.replace("\x00", "")


def _wire(value):
    if isinstance(value, str):
        return wire_text(value)
    if isinstance(value, list):
        return [_wire(item) for item in value]
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    return value


# --- dbus-fast transport -----------------------------------------------------

_LOG = "mpris.unavailable"


def _session_bus_present() -> bool:
    """Whether a session bus is configured; never starts one."""
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return True
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return bool(runtime and os.path.exists(os.path.join(runtime, "bus")))


def _note(message: str) -> None:
    # log_throttled never raises, so logging cannot break the daemon.
    error_log.log_throttled(_LOG, message, code=_LOG, interval=3600.0)


def _build_interfaces(dbus_fast, service: "MprisService", types: dict, post):
    """Define the two ``ServiceInterface`` classes (needs dbus-fast, so lazy)."""
    from dbus_fast import Variant
    from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

    def variant(sig: str, value):
        if sig == "a{sv}":
            return Variant(sig, {k: variant(_METADATA_TYPES[k], v)
                                 for k, v in _wire(dict(value)).items()})
        if sig == "as":
            return Variant(sig, [wire_text(v) for v in value])
        if sig == "b":
            return Variant(sig, bool(value))
        if sig == "d":
            return Variant(sig, float(value))
        if sig == "x":
            return Variant(sig, int(value))
        if sig == "o":
            return Variant(sig, str(value))
        return Variant(sig, wire_text(value))

    def plain(sig: str, value):
        return variant(sig, value).value

    def getter(interface: str, name: str, sig: str):
        def get(self):  # noqa: ANN001
            return plain(sig, service.property_value(interface, name))
        return get

    def make(interface: str, node_xml_name: str, methods: dict):
        namespace: dict = dict(methods)
        for (iface, prop), sig in types.items():
            if iface != interface:
                continue
            fn = getter(iface, prop, sig)
            fn.__name__ = prop
            fn.__annotations__ = {"return": sig}
            namespace[prop] = dbus_property(PropertyAccess.READ)(fn)
        return type(node_xml_name, (ServiceInterface,), {
            "__init__": lambda self: ServiceInterface.__init__(self, interface),
            **namespace})

    def call(name: str, interface: str):
        def handler(self):  # noqa: ANN001
            post(lambda: service.invoke(interface, name, None))
        handler.__name__ = name
        handler.__annotations__ = {"return": None}
        return method()(handler)

    def seek(self, Offset):  # noqa: ANN001
        post(lambda: service.invoke(PLAYER_INTERFACE, "Seek", (int(Offset),)))

    def set_position(self, TrackId, Position):  # noqa: ANN001
        post(lambda: service.invoke(
            PLAYER_INTERFACE, "SetPosition", (str(TrackId), int(Position))))

    def open_uri(self, Uri):  # noqa: ANN001
        """Accepted and ignored: the player does not stream arbitrary URIs."""

    seek.__annotations__ = {"Offset": "x", "return": None}
    set_position.__annotations__ = {"TrackId": "o", "Position": "x", "return": None}
    open_uri.__annotations__ = {"Uri": "s", "return": None}
    root = make(ROOT_INTERFACE, "MprisRoot", {
        "Raise": call("Raise", ROOT_INTERFACE), "Quit": call("Quit", ROOT_INTERFACE)})
    player_methods = {name: call(name, PLAYER_INTERFACE) for name in (
        "Play", "Pause", "PlayPause", "Stop", "Next", "Previous")}
    player_methods["Seek"] = method(name="Seek")(seek)
    player_methods["SetPosition"] = method(name="SetPosition")(set_position)
    player_methods["OpenUri"] = method(name="OpenUri")(open_uri)
    player = make(PLAYER_INTERFACE, "MprisPlayer", player_methods)
    return root(), player(), plain


def _property_types() -> dict[tuple[str, str], str]:
    import re
    types: dict[tuple[str, str], str] = {}
    interface = ""
    for line in INTROSPECTION_XML.splitlines():
        found = re.search(r'<interface name="([^"]+)"', line)
        if found:
            interface = found.group(1)
        prop = re.search(r'<property name="(\w+)" type="([^"]+)"', line)
        if prop:
            types[(interface, prop.group(1))] = prop.group(2)
    return types


class DbusFastBus:
    """Session-bus backend on a private thread and asyncio loop (dbus-fast).

    ``publish`` returns at once; connecting happens on the thread. Any failure
    (library missing, no bus, name already owned) logs once and ends the thread.
    """

    def __init__(self, *, poll_interval: float = 1.0, connect=None) -> None:
        self._poll = max(0.2, float(poll_interval))
        self._connect = connect  # test seam: async () -> bus-like object
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        # Commands run in order on one runtime-owned worker (#696), never on the bus loop.
        self._commands: queue.SimpleQueue | None = None
        self._scope: task_runtime.Scope | None = None
        self._interfaces: dict[str, Any] = {}
        self._plain: Callable[[str, Any], Any] | None = None
        self.connected = threading.Event()
        self.failed = threading.Event()

    def submit(self, command: Callable[[], None]) -> None:
        """Run a command off the bus loop, in order, so a slow one never stalls D-Bus."""
        commands = self._commands
        if commands is not None:
            commands.put(command)

    def _drain(self, scope: task_runtime.Scope) -> None:
        commands = self._commands
        while commands is not None and not scope.cancelled:
            try:
                command = commands.get(timeout=0.2)
            except queue.Empty:
                continue
            if command is None or scope.cancelled:
                return
            try:
                command()
            except Exception:  # noqa: BLE001 - a refused command is not a bus failure
                error_log.log_throttled("mpris.command", "MPRIS command failed",
                                        code="runtime.mpris_command_failed")

    def publish(self, service: MprisService) -> None:
        if self._thread is not None:
            return
        runtime = task_runtime.shared()
        self._scope = scope = runtime.scope()
        self._commands = queue.SimpleQueue()
        runtime.spawn_daemon("mpris-cmd", scope, self._drain, thread_name="mpris-cmd")
        self._thread = runtime.spawn_daemon("mpris-bus", scope, lambda _scope: self._run(service),
                                            thread_name="mpris-bus")
        if self._thread is None:  # runtime already shut down: nothing to publish on
            self.failed.set()

    def emit_properties_changed(self, interface: str, changed: dict) -> None:
        loop, iface, plain = self._loop, self._interfaces.get(interface), self._plain
        if loop is None or iface is None or plain is None or not self.connected.is_set():
            return
        types = _property_types()
        try:
            payload = {name: plain(types[(interface, name)], value)
                       for name, value in changed.items()}
            iface.emit_properties_changed(payload)
        except Exception:  # noqa: BLE001 - a signal failure must not stop the loop
            error_log.log_throttled("mpris.emit", "MPRIS signal failed", code="runtime.mpris_emit_failed")

    def close(self) -> None:
        loop, stop = self._loop, self._stop
        if loop is not None and stop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop.set)
            except RuntimeError:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(2.0)
        if self._commands is not None:
            self._commands.put(None)  # pending commands are dropped, as on shutdown before
        if self._scope is not None:
            self._scope.cancel()
        self._thread = None

    def _run(self, service: MprisService) -> None:
        import asyncio  # loaded on the bus thread, not at daemon import (#5590)
        try:
            asyncio.run(self._main(service))
        except Exception:  # noqa: BLE001 - never let the bus thread raise
            self.failed.set()
            _note("MPRIS unavailable: session bus error; media keys disabled")
        finally:
            self.connected.clear()

    async def _open(self):
        if self._connect is not None:
            return await self._connect()
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus
        return await MessageBus(bus_type=BusType.SESSION).connect()

    async def _main(self, service: MprisService) -> None:
        import asyncio
        import dbus_fast  # ImportError is handled by the caller as unavailable
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        bus = await self._open()
        try:
            def post(command):
                self.submit(command)
            root, player, plain = _build_interfaces(
                dbus_fast, service, _property_types(), post)
            self._interfaces = {ROOT_INTERFACE: root, PLAYER_INTERFACE: player}
            self._plain = plain
            bus.export(OBJECT_PATH, root)
            bus.export(OBJECT_PATH, player)
            from dbus_fast import NameFlag, RequestNameReply
            reply = await bus.request_name(BUS_NAME, NameFlag.DO_NOT_QUEUE)
            if reply != RequestNameReply.PRIMARY_OWNER:
                self.failed.set()
                _note("MPRIS name is owned by another SmoothCast; media keys disabled here")
                return
            self.connected.set()
            service.refresh(force=True)
            while True:
                try:
                    await asyncio.wait_for(self._stop.wait(), self._poll)
                    break
                except asyncio.TimeoutError:
                    try:
                        service.refresh()
                    except Exception:  # noqa: BLE001 - a bad snapshot must not end the loop
                        error_log.log_throttled("mpris.refresh", "MPRIS refresh failed",
                                                code="runtime.mpris_refresh_failed")
        finally:
            self.connected.clear()
            try:
                bus.disconnect()
            except Exception:  # noqa: BLE001 - closing a dead connection is harmless
                error_log.log_throttled("mpris.disconnect", "MPRIS bus disconnect failed",
                                        code="runtime.mpris_close_failed")


# --- Public start/stop -------------------------------------------------------

_LOCK = threading.Lock()
_ACTIVE: tuple[MprisService, Any] | None = None


def available(*, system: str | None = None) -> bool:
    """True when this process could publish: Linux, dbus-fast, a session bus."""
    if (system or platform.system()) != "Linux" or not _session_bus_present():
        return False
    try:
        import importlib.util
        return importlib.util.find_spec("dbus_fast") is not None
    except (ImportError, ValueError):
        return False


def start(ports: Ports, *, bus=None) -> MprisService | None:
    """Publish MPRIS2 for the daemon and return at once, or return ``None``.

    Idempotent: a second call returns the running service. ``bus`` is a test
    seam (any object with ``publish``/``emit_properties_changed``/``close``).
    Without it the dbus-fast backend is used only when ``available()``; otherwise
    one log line is written and the daemon carries on without MPRIS.
    """
    global _ACTIVE
    with _LOCK:
        if _ACTIVE is not None:
            return _ACTIVE[0]
        try:
            if bus is None:
                if not available():
                    _note("MPRIS disabled: needs Linux, a session bus and the optional dbus-fast")
                    return None
                bus = DbusFastBus(poll_interval=ports.refresh_interval)
            marshal = getattr(bus, "submit", None)
            service = MprisService(
                bus, PortController(ports), marshal=marshal,
                root=root_values(can_raise=False, can_quit=False))
            service.publish()
        except Exception:  # noqa: BLE001 - MPRIS is optional; never crash the daemon
            _note("MPRIS disabled: could not start the D-Bus service")
            return None
        _ACTIVE = (service, bus)
        return service


def stop() -> None:
    """Withdraw from the bus and join the transport thread; safe to call twice."""
    global _ACTIVE
    with _LOCK:
        active, _ACTIVE = _ACTIVE, None
    if active is None:
        return
    try:
        active[1].close()
    except Exception:  # noqa: BLE001 - shutdown must finish
        error_log.log_throttled("mpris.stop", "MPRIS transport did not close cleanly",
                                code="runtime.mpris_close_failed")
