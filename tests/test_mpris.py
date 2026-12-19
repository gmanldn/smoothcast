"""MPRIS2 service contracts (issue #266) on the GTK-free ``mpris_service`` (#2007).

The desktop ``WindowAdapter``/``GioBus`` and their GLib live-bus round trip went with
the window. The daemon binds the same service through ``mpris_host_adapter.HostAdapter``
(``tests/test_mpris_host_adapter.py``, owner mapping) and ``tests/test_mpris_service.py``
(command dispatch, guards, real session bus). This file keeps the service-level
properties: publish, refresh, metadata and property reads. No gi, no receiver.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import mpris_service as mpris  # noqa: E402

_TRACK = mpris._track_id("/media/Film.mkv")


class _Commands:
    def __init__(self):
        self.calls: list = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


class _State:
    def __init__(self, **overrides):
        self.value = mpris.MprisSnapshot(**{
            "playback_status": "Playing", "title": "Film", "track_id": _TRACK,
            "length_us": 120_000_000, "position_us": 42_000_000, "can_play": True,
            "can_pause": True, "can_go_next": True, "can_go_previous": True,
            "can_seek": True, "can_control": True, **overrides})

    def snapshot(self):
        return self.value


class _FakeBus:
    def __init__(self):
        self.published: list = []
        self.emitted: list = []

    def publish(self, service):
        self.published.append(service)

    def emit_properties_changed(self, interface, changed):
        self.emitted.append((interface, dict(changed)))


def _service(state=None, commands=None, bus=None):
    state, commands, bus = state or _State(), commands or _Commands(), bus or _FakeBus()
    controller = mpris.PortController(mpris.Ports(state, commands))
    return mpris.MprisService(bus, controller), state, commands, bus


class SnapshotTests(unittest.TestCase):
    def test_metadata_dict_has_mpris_and_xesam_keys(self):
        snap = mpris.MprisSnapshot(title="Film", track_id="/org/mpris/MediaPlayer2/Track/x",
                                   length_us=120_000_000, artist="")
        data = mpris.metadata_dict(snap)
        self.assertEqual(data["xesam:title"], "Film")
        self.assertEqual(data["mpris:length"], 120_000_000)
        self.assertEqual(data["mpris:trackid"], "/org/mpris/MediaPlayer2/Track/x")
        self.assertEqual(data["xesam:artist"], [])


class ServiceTests(unittest.TestCase):
    def test_publish_emits_every_player_property_once(self):
        service, _state, _commands, bus = _service()
        service.publish()
        self.assertEqual(bus.published, [service])
        self.assertEqual(len(bus.emitted), 1)
        interface, changed = bus.emitted[0]
        self.assertEqual(interface, mpris.PLAYER_INTERFACE)
        self.assertEqual(changed["PlaybackStatus"], "Playing")
        self.assertIn("Metadata", changed)

    def test_refresh_emits_only_on_change(self):
        service, state, _commands, bus = _service()
        service.publish()
        bus.emitted.clear()
        service.refresh()  # unchanged
        self.assertEqual(bus.emitted, [])
        state.value = mpris.MprisSnapshot(**{**state.value.__dict__, "playback_status": "Paused"})
        service.refresh()
        self.assertEqual(len(bus.emitted), 1)
        self.assertEqual(bus.emitted[0][1]["PlaybackStatus"], "Paused")

    def test_invoke_maps_transport_commands(self):
        service, _state, commands, _bus = _service()
        service.invoke(mpris.PLAYER_INTERFACE, "PlayPause", None)
        service.invoke(mpris.PLAYER_INTERFACE, "Next", None)
        service.invoke(mpris.PLAYER_INTERFACE, "Previous", None)
        service.invoke(mpris.PLAYER_INTERFACE, "Stop", None)
        service.invoke(mpris.PLAYER_INTERFACE, "Seek", (-2_000_000,))
        service.invoke(mpris.PLAYER_INTERFACE, "SetPosition", (_TRACK, 10_000_000))
        self.assertEqual(commands.calls, [("play_pause",), ("next",), ("previous",), ("stop",),
                                          ("seek_to", 40.0), ("seek_to", 10.0)])

    def test_play_and_pause_are_conditional_on_status(self):
        service, _state, commands, _bus = _service()
        service.invoke(mpris.PLAYER_INTERFACE, "Play", None)
        self.assertEqual(commands.calls, [])  # already playing
        service.invoke(mpris.PLAYER_INTERFACE, "Pause", None)
        self.assertEqual(commands.calls, [("pause",)])
        service, _state, commands, _bus = _service(_State(playback_status="Paused"))
        service.invoke(mpris.PLAYER_INTERFACE, "Play", None)
        self.assertEqual(commands.calls, [("play",)])

    def test_set_position_for_other_track_is_ignored(self):
        service, _state, commands, _bus = _service()
        service.invoke(mpris.PLAYER_INTERFACE, "SetPosition", (mpris.DEFAULT_TRACK, 10_000_000))
        self.assertEqual(commands.calls, [])

    def test_a_snapshot_that_cannot_seek_ignores_seek_and_set_position(self):
        service, _state, commands, _bus = _service(_State(can_seek=False))
        service.invoke(mpris.PLAYER_INTERFACE, "Seek", (1_000_000,))
        service.invoke(mpris.PLAYER_INTERFACE, "SetPosition", (_TRACK, 10_000_000))
        self.assertEqual(commands.calls, [])

    def test_root_commands_never_raise_a_window_or_quit_the_daemon(self):
        service, _state, commands, _bus = _service()
        service.invoke(mpris.ROOT_INTERFACE, "Raise", None)
        service.invoke(mpris.ROOT_INTERFACE, "Quit", None)
        self.assertEqual(commands.calls, [])

    def test_property_value_reads_root_and_player(self):
        service, *_ = _service()
        self.assertEqual(service.property_value(mpris.ROOT_INTERFACE, "Identity"), "SmoothCast")
        self.assertEqual(service.property_value(mpris.PLAYER_INTERFACE, "Position"), 42_000_000)
        self.assertIsNone(service.property_value("org.example.Nope", "X"))


def test_track_id_survives_non_utf8_filename():
    bad = mpris._track_id("/media/\udcff.mkv")
    assert bad.startswith("/org/mpris/MediaPlayer2/Track/")
    bad.encode("ascii")  # a valid D-Bus object path must be plain ASCII
    assert bad != mpris._track_id("/media/ok.mkv")


if __name__ == "__main__":
    unittest.main()
