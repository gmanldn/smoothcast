"""MPRIS wiring in the sc-core daemon (#2007): fakes only, no bus, no GUI."""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import mpris_service  # noqa: E402
import sc_core_daemon  # noqa: E402


class FakeHost:
    def __init__(self):
        self.calls = []
        self._portal_status = SimpleNamespace(read=lambda: {
            "state": "PLAYING", "title": "Song", "position": 3.0, "active": True})

    def dispatch(self, scheduler):
        return lambda action, payload: self.calls.append((scheduler, action, payload))


def _hosted(host):
    return SimpleNamespace(host=host, scheduler="sched")


def test_start_mpris_wires_status_and_owner_path(monkeypatch):
    seen = {}
    monkeypatch.setattr(mpris_service, "start", lambda ports: seen.setdefault("ports", ports) or object())
    host = FakeHost()
    sc_core_daemon.start_mpris(_hosted(host))
    ports = seen["ports"]
    assert ports.state.snapshot().title == "Song"
    ports.commands.play()
    assert host.calls == [("sched", "play_pause", {})]


def test_start_mpris_swallows_faults(monkeypatch, capsys):
    def boom(ports):
        raise RuntimeError("no bus")
    monkeypatch.setattr(mpris_service, "start", boom)
    assert sc_core_daemon.start_mpris(_hosted(FakeHost())) is None
    assert "MPRIS unavailable" in capsys.readouterr().err


def test_start_returns_none_without_dbus_and_never_blocks(monkeypatch):
    monkeypatch.setattr(mpris_service, "available", lambda: False)
    monkeypatch.setattr(mpris_service, "_ACTIVE", None)
    assert sc_core_daemon.start_mpris(_hosted(FakeHost())) is None


def test_run_starts_mpris_after_portal_and_stops_it_on_shutdown(tmp_path, monkeypatch):
    order = []
    stop = threading.Event()
    portal_host = SimpleNamespace(host=FakeHost(), scheduler="s", publish=lambda: None,
                                  close=lambda: order.append("portal_close"))
    monkeypatch.setattr(sc_core_daemon.headless_portal, "serve", lambda owner, env: portal_host)
    monkeypatch.setattr(sc_core_daemon, "start_mpris", lambda host: order.append("mpris_start"))
    monkeypatch.setattr(mpris_service, "stop", lambda: order.append("mpris_stop"))
    monkeypatch.setattr(sc_core_daemon.sc_core.ScCore, "start",
                        lambda self: (order.append("core_start"), stop.set()))
    assert sc_core_daemon.run(tmp_path / "smoothcast" / "core.sock", stop) == 0
    assert order[:2] == ["mpris_start", "core_start"]
    assert "mpris_stop" in order


def test_run_without_portal_skips_mpris(tmp_path, monkeypatch):
    stop = threading.Event()
    started = []
    monkeypatch.setattr(sc_core_daemon.headless_portal, "serve", lambda owner, env: None)
    monkeypatch.setattr(sc_core_daemon, "start_mpris", lambda host: started.append(host))
    monkeypatch.setattr(sc_core_daemon.sc_core.ScCore, "start", lambda self: stop.set())
    assert sc_core_daemon.run(tmp_path / "smoothcast" / "core.sock", stop) == 0
    assert started == []
