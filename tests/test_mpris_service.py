"""GTK-free MPRIS service for the headless daemon (#2007, step 8).

Hermetic: a fake bus and fake ports, with ``gi`` blocked in a subprocess probe.
One real-bus test runs only when dbus-fast and ``dbus-run-session`` exist.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import site
import subprocess
import sys
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import mpris_service as ms  # noqa: E402


class FakeBus:
    def __init__(self):
        self.published = None
        self.emitted = []
        self.closed = False

    def publish(self, service):
        self.published = service

    def emit_properties_changed(self, interface, changed):
        self.emitted.append((interface, changed))

    def close(self):
        self.closed = True


class FakeCommands:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


class FakeState:
    def __init__(self, **fields):
        self.value = ms.MprisSnapshot(**{
            "playback_status": "Playing", "title": "Film", "track_id": ms._track_id("/m/Film.mkv"),
            "length_us": 100_000_000, "position_us": 10_000_000, "can_play": True,
            "can_pause": True, "can_go_next": True, "can_go_previous": True,
            "can_seek": True, "can_control": True, **fields})

    def snapshot(self):
        return self.value


@pytest.fixture(autouse=True)
def _clean():
    ms.stop()
    yield
    ms.stop()


def _start(state=None, commands=None):
    state, commands, bus = state or FakeState(), commands or FakeCommands(), FakeBus()
    service = ms.start(ms.Ports(state, commands), bus=bus)
    return service, state, commands, bus


def test_methods_dispatch_to_the_command_port():
    service, state, commands, bus = _start()
    for method in ("PlayPause", "Stop", "Next", "Previous", "Pause"):
        service.invoke(ms.PLAYER_INTERFACE, method)
    service.invoke(ms.PLAYER_INTERFACE, "Play")  # already playing: ignored
    service.invoke(ms.PLAYER_INTERFACE, "Seek", (5_000_000,))
    service.invoke(ms.PLAYER_INTERFACE, "SetPosition", (state.value.track_id, 40_000_000))
    service.invoke(ms.PLAYER_INTERFACE, "SetPosition", ("/other/track", 1))  # wrong track
    service.invoke(ms.PLAYER_INTERFACE, "OpenUri", ("file:///x",))  # accepted, ignored
    service.invoke(ms.ROOT_INTERFACE, "Quit")
    assert commands.calls == [
        ("play_pause",), ("stop",), ("next",), ("previous",), ("pause",),
        ("seek_to", 15.0), ("seek_to", 40.0)]


def test_guards_follow_the_snapshot():
    service, *_ = _start(FakeState(playback_status="Paused", can_go_next=False, can_seek=False))
    commands = service._controller._commands
    for method in ("Pause", "Next"):
        service.invoke(ms.PLAYER_INTERFACE, method)
    service.invoke(ms.PLAYER_INTERFACE, "Seek", (1,))
    service.invoke(ms.PLAYER_INTERFACE, "Play")
    assert commands.calls == [("play",)]


def test_root_interface_reports_no_window_and_no_quit():
    service, *_ = _start()
    assert service.property_value(ms.ROOT_INTERFACE, "CanRaise") is False
    assert service.property_value(ms.ROOT_INTERFACE, "CanQuit") is False
    assert service.property_value(ms.PLAYER_INTERFACE, "Volume") == 1.0


def test_metadata_for_non_utf8_path_is_stable_and_wire_safe():
    # The wire contract accepts malformed text regardless of the host's native
    # filesystem codec (Windows uses surrogatepass, not POSIX surrogateescape).
    raw = b"/m/caf\xe9 \xff.mkv".decode("utf-8", "surrogateescape")
    assert "\udce9" in raw and "\udcff" in raw
    first, second = ms._track_id(raw), ms._track_id(raw)
    assert first == second and first != ms._track_id("/m/other.mkv")
    assert first.startswith("/org/mpris/MediaPlayer2/Track/") and first.isascii()
    title = Path(raw).stem + "\x00"
    meta = ms.metadata_dict(ms.MprisSnapshot(title=title, track_id=first))
    clean = ms.wire_text(meta["xesam:title"])
    clean.encode("utf-8")  # must not raise
    assert "\x00" not in clean and "\udcff" not in clean


def test_refresh_emits_only_changes():
    service, state, _commands, bus = _start()
    assert bus.emitted[0][0] == ms.PLAYER_INTERFACE and "Metadata" in bus.emitted[0][1]
    bus.emitted.clear()
    state.value = ms.MprisSnapshot(**{**state.value.__dict__, "playback_status": "Paused"})
    service.refresh()
    assert bus.emitted == [(ms.PLAYER_INTERFACE, {"PlaybackStatus": "Paused"})]


def test_start_is_idempotent_and_stop_closes_the_bus():
    service, state, commands, bus = _start()
    assert ms.start(ms.Ports(state, commands), bus=FakeBus()) is service
    ms.stop()
    ms.stop()
    assert bus.closed


def test_status_document_maps_to_a_snapshot():
    status = {"active": True, "state": "BUFFERING", "title": "Show", "duration": 60.5,
              "position": 3.25, "volume": 40, "can_play_pause": True, "can_seek": True,
              "queue": [{}, {}], "busy": False}
    snap = ms.snapshot_from_status(status)
    assert (snap.playback_status, snap.length_us, snap.position_us) == ("Playing", 60_500_000, 3_250_000)
    assert snap.volume == 0.4 and snap.can_go_next and snap.can_seek
    assert snap.track_id == ms.snapshot_from_status(dict(status, position=9)).track_id
    assert ms.snapshot_from_status(None) == ms.MprisSnapshot()
    assert ms.snapshot_from_status({"active": False}) == ms.MprisSnapshot()
    hostile = ms.snapshot_from_status(dict(status, duration=float("inf"), position="x", volume=1e9))
    assert hostile.length_us == 0 and hostile.position_us == 0 and hostile.volume == 1.0
    assert not hostile.can_seek


def test_portal_commands_use_portal_action_names():
    sent = []
    port = ms.PortalCommands(lambda action, payload: sent.append((action, payload)))
    port.play_pause()
    port.stop()
    port.next()
    port.previous()
    port.seek_to(12)
    assert sent == [("play_pause", {}), ("stop", {}), ("next", {}), ("previous", {}),
                    ("seek", {"value": 12.0})]
    assert ms.StatusState(lambda: 1 / 0).snapshot() == ms.MprisSnapshot()


def test_no_bus_degrades_to_a_logged_noop(monkeypatch):
    logged = []
    monkeypatch.setattr(ms.error_log, "log_throttled", lambda *a, **k: logged.append(a))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/nonexistent")
    assert ms.start(ms.Ports(FakeState(), FakeCommands())) is None
    assert len(logged) == 1
    ms.stop()


def test_off_linux_is_a_noop(monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent")
    for system in ("Darwin", "Windows"):
        assert ms.available(system=system) is False


def test_transport_failure_never_raises_or_blocks(monkeypatch):
    async def boom():
        raise OSError("no bus")
    monkeypatch.setattr(ms.error_log, "log_throttled", lambda *a, **k: None)
    bus = ms.DbusFastBus(connect=boom)
    service = ms.start(ms.Ports(FakeState(), FakeCommands()), bus=bus)
    assert service is not None  # returns at once; the thread fails quietly
    assert bus.failed.wait(10)
    ms.stop()
    assert not bus.connected.is_set()


def test_module_imports_without_gi_or_dbus_fast():
    probe = textwrap.dedent('''
        import sys
        class Block:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in {"gi", "dbus_fast", "cast_control", "cast_ui"}:
                    raise ImportError("blocked " + name)
        sys.meta_path.insert(0, Block())
        sys.path.insert(0, sys.argv[1])
        import mpris_service as m
        class P:
            def snapshot(self): return m.MprisSnapshot()
            def __getattr__(self, n): return lambda *a: None
        import os
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"
        print(m.start(m.Ports(P(), P())))
        print("gi" in sys.modules)
    ''')
    out = subprocess.run([sys.executable, "-c", probe, str(ROOT / "src")],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["None", "False"]


@pytest.mark.skipif(shutil.which("dbus-run-session") is None, reason="needs dbus-run-session")
def test_real_session_bus_round_trip():
    pytest.importorskip("dbus_fast")
    script = textwrap.dedent('''
        import asyncio, sys, json
        sys.path.insert(0, sys.argv[1])
        import mpris_service as m
        calls = []
        class C:
            def __getattr__(s, n): return lambda *a: calls.append(n)
        class S:
            def snapshot(s): return m.MprisSnapshot(playback_status="Playing", title="T\\udcff",
                track_id=m._track_id("/a/\\udcff.mkv"), can_control=True)
        assert m.start(m.Ports(S(), C(), refresh_interval=0.3)) is not None
        from dbus_fast.aio import MessageBus
        from dbus_fast import BusType
        async def main():
            for _ in range(80):
                if m._ACTIVE[1].connected.is_set(): break
                await asyncio.sleep(0.05)
            b = await MessageBus(bus_type=BusType.SESSION).connect()
            n, p = "org.mpris.MediaPlayer2.smoothcast", "/org/mpris/MediaPlayer2"
            o = b.get_proxy_object(n, p, await b.introspect(n, p))
            pl = o.get_interface("org.mpris.MediaPlayer2.Player")
            status = await pl.get_playback_status()
            await pl.call_play_pause()
            for _ in range(80):
                if calls: break
                await asyncio.sleep(0.05)
            b.disconnect()
            return status
        status = asyncio.run(main())
        m.stop()
        print(json.dumps([status, calls]))
    ''')
    env = dict(os.environ)
    if site.ENABLE_USER_SITE and site.USER_BASE:  # conftest isolates HOME, hiding a user-site dbus-fast
        env.setdefault("PYTHONUSERBASE", site.USER_BASE)
    out = subprocess.run(["dbus-run-session", "--", sys.executable, "-c", script, str(ROOT / "src")],
                         capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.splitlines()[-1]) == ["Playing", ["play_pause"]]
