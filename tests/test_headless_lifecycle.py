"""The daemon's exit through lifecycle_core.shutdown (#3284, #2007)."""
from __future__ import annotations

import sys

import pytest

import headless_lifecycle
import headless_owner
import paths
import shutdown_plan


@pytest.fixture(autouse=True)
def isolated_shutdown_state(tmp_path, monkeypatch):
    """Use the native state selector even in tests which write the ledger indirectly."""
    xdg, roaming = tmp_path / "xdg", tmp_path / "roaming"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "legacy-cache"))
    expected = (roaming if sys.platform == "win32" else xdg) / paths.APP_DIR
    assert paths.state_dir() == expected
    ledger = shutdown_plan.ShutdownLedger()
    assert ledger.path == expected / "shutdown.json"
    assert not ledger.path.exists()
    assert ledger._legacy_path == tmp_path / "legacy-cache" / "smoothcast" / "shutdown.json"
    assert not ledger._legacy_path.exists()
    return ledger


class Rx:
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def load(self, media):
        self.calls.append("load")
        return True

    def stop(self):
        self.calls.append("stop")
        return True

    pause = resume = lambda self: True
    seek = set_volume = lambda self, _value: True


def _playing():
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx)
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"] is True
    return owner, rx


def _run(owner, **kwargs):
    events: list[str] = []
    host = headless_lifecycle.shutdown(
        owner, save_state=lambda: events.append("save"),
        stop_core=lambda: events.append("core"), **kwargs)
    return host, events


def test_signal_stops_the_live_cast_releases_the_receiver_and_saves_state():
    owner, rx = _playing()
    host, events = _run(owner, reason="signal")
    assert rx.calls == ["load", "stop"]
    playback = owner.room.snapshot()["playback"]
    assert playback["owner"] is None and playback["status"] == "idle"
    assert events.count("save") == 1 and "core" in events
    assert host.session is None and not host._shutdown_refused


def test_a_close_without_consent_never_stops_a_live_cast():
    owner, rx = _playing()
    host, events = _run(owner, reason="close")  # default confirm port never agrees
    assert rx.calls == ["load"]
    assert host._shutdown_refused == "live_cast"
    assert owner.room.snapshot()["playback"]["owner"] == headless_owner.OWNER_ID
    assert events == []  # nothing was torn down


def test_a_close_with_consent_stops_the_cast():
    owner, rx = _playing()
    _run(owner, reason="close", confirm=lambda _prompt: True)
    assert rx.calls == ["load", "stop"]


def test_idle_signal_exit_saves_state_and_sends_nothing_to_the_receiver():
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx)
    host, events = _run(owner, reason="signal")
    assert rx.calls == [] and events.count("save") == 1


@pytest.mark.parametrize("bound", [False, True], ids=["discovered", "bound"])
def test_signal_exit_leaves_an_external_cast_playing(bound):
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx if bound else None)
    owner.external_port = lambda _name: rx
    owner.external.observe(rx.name, {
        "player_state": "PLAYING", "display_name": "YouTube",
        "content_id": "external-video", "current_time": 12,
    }, ours=False)
    assert owner.external.active(rx.name)
    assert owner.room.snapshot()["playback"]["owner"] is None

    host, events = _run(owner, reason="signal")

    assert host.complete and host.session is None
    assert events.count("save") == 1 and "core" in events
    assert rx.calls == []
    assert owner.external.active(rx.name)


def test_no_receiver_attached_still_runs_the_plan():
    host, events = _run(headless_owner.HeadlessOwner(), reason="signal")
    assert host.session is None and events.count("save") == 1 and "core" in events


def test_a_finished_daemon_exit_is_recorded_clean_in_the_shutdown_ledger(tmp_path, monkeypatch):
    ledger = shutdown_plan.ShutdownLedger()
    assert ledger.begin() == "none"
    owner, _rx = _playing()
    host, _events = _run(owner, reason="signal")
    data = ledger._read()
    assert data["state"] == "clean"
    # finish_shutdown reports this exit's own plan (the one that ran the steps), not a fresh one.
    assert host._shutdown_plan_obj is host._plan and host._plan.report()["steps"]
    assert isinstance(data["last_ms"], float) and data["last_ms"] > 0
    assert ledger.begin() == "clean"


def test_a_failed_shutdown_sequence_leaves_the_run_unclean(tmp_path, monkeypatch):
    import lifecycle_core
    ledger = shutdown_plan.ShutdownLedger()
    ledger.begin()

    def boom(*_a, **_k):
        raise RuntimeError("sequence failed")
    monkeypatch.setattr(lifecycle_core, "shutdown", boom)
    owner, _rx = _playing()
    _run(owner, reason="signal")
    assert ledger.begin() == "unclean"


def test_signal_fences_new_commands_and_discards_undispatched_load():
    work = []
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx, spawn=work.append)
    assert owner.handle("play", {"media": "a"})["accepted"]
    owner.begin_shutdown()
    assert owner.handle("play", {"media": "b"})["reason"] == "closing"
    assert owner.handle("queue.add", {"media": "b"})["reason"] == "closing"
    assert owner.step(1)["reason"] == "closing"
    work.pop()()
    assert owner.stop_for_shutdown(0)
    assert rx.calls == []
    assert owner.snapshot()["playback"]["owner"] is None


def test_shutdown_discards_replacement_but_stops_previously_dispatched_cast():
    work = []
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx, spawn=work.append)
    owner.handle("play", {"media": "a"})
    work.pop()()
    owner.handle("play", {"media": "b"})
    owner.begin_shutdown()
    work.pop()()
    assert owner.stop_for_shutdown(0)
    assert rx.calls == ["load", "stop"]


def test_refused_receiver_stop_leaves_shutdown_ledger_unclean(tmp_path, monkeypatch):
    ledger = shutdown_plan.ShutdownLedger()
    ledger.begin()
    owner, rx = _playing()
    rx.stop = lambda: False
    host, _events = _run(owner, reason="signal")
    assert not host.complete and ledger.begin() == "unclean"


def test_deferred_clean_record_only_written_after_explicit_finalisation(tmp_path, monkeypatch):
    ledger = shutdown_plan.ShutdownLedger()
    ledger.begin()
    owner, _rx = _playing()
    host, _events = _run(owner, reason="signal", defer_ledger=True)
    assert host.complete and ledger._read()["state"] == "running"
    host.record_clean()
    assert ledger._read()["state"] == "clean"


def test_shutdown_signals_inflight_preparation_without_waiting_for_load():
    import threading

    started, cancelled = threading.Event(), threading.Event()

    class Cancellable(Rx):
        def load(self, media):
            self.calls.append("load")
            started.set()
            return cancelled.wait(3)

        def cancel_load(self):
            cancelled.set()

    work = []
    rx = Cancellable()
    owner = headless_owner.HeadlessOwner(port=rx, spawn=work.append)
    owner.handle("play", {"media": "a"})
    thread = threading.Thread(target=work.pop())
    thread.start()
    try:
        assert started.wait(2)
        owner.begin_shutdown()
        assert cancelled.is_set()
        assert owner.stop_for_shutdown(2)
    finally:
        cancelled.set()
        thread.join(4)
    assert not thread.is_alive()
    assert rx.calls == ["load", "stop"]


def test_clean_exit_is_recorded_before_the_singleton_is_released(tmp_path, monkeypatch):
    """A successor that claims the core the moment the server closes must see 'clean'."""
    import sc_core_steps
    ledger = shutdown_plan.ShutdownLedger()
    ledger.begin()
    owner, _rx = _playing()
    seen = []

    class Server:
        def close(self):
            seen.append(ledger.begin())  # the successor's start-up classification

    class Core:
        def stop(self):
            pass

    class Checkpoint:
        def save(self):
            pass

    monkeypatch.setattr(sc_core_steps.daemon_launch, "clear_endpoint", lambda: None)
    monkeypatch.setattr(sc_core_steps.mpris_service, "stop", lambda: None)
    sc_core_steps.shutdown(owner, [], Server(), Core(), Checkpoint())
    assert seen == ["clean"]


def test_failed_exit_save_is_reported_not_passed_as_saved(capsys):
    owner = headless_owner.HeadlessOwner()
    headless_lifecycle.shutdown(owner, save_state=lambda: False, stop_core=lambda: None,
                                reason="signal")
    assert "Queue checkpoint was not saved at exit" in capsys.readouterr().err


def test_successful_exit_save_stays_quiet(capsys):
    owner = headless_owner.HeadlessOwner()
    headless_lifecycle.shutdown(owner, save_state=lambda: True, stop_core=lambda: None,
                                reason="signal")
    assert "not saved at exit" not in capsys.readouterr().err
