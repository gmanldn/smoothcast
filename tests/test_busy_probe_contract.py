"""One contract for every "is it safe to restart?" probe consumer (#3985).

Only an explicit ``False`` answer is proof of idle. ``None``, other falsey values, odd
strings and a raising probe are *unknown*, and unknown must fail closed in every gate
that can authorise an update restart. Offline: no sleeps, network, GUI or services.
"""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import media_activity
import portal_update_runner
import update_admission
import update_installed

TIP = "a" * 40


def _boom():
    raise RuntimeError("probe unavailable")


UNKNOWN = [lambda: None, lambda: 0, lambda: "", lambda: "unknown", _boom]
UNKNOWN_IDS = ["None", "zero", "empty", "string", "raises"]


@pytest.fixture
def gate(monkeypatch):
    shared = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", shared)
    return shared


@pytest.mark.parametrize("probe", UNKNOWN, ids=UNKNOWN_IDS)
def test_installed_runner_apply_never_restarts_on_unknown_busy(probe):
    events = []
    runner = update_installed.InstalledRunner(
        "/app", stage_root="/stage", installed_rev=lambda _r: "b" * 40, latest=lambda: TIP,
        stage=lambda *_: None, spawn_apply=lambda tip, pid: events.append("spawn") or True,
        busy=probe, preserve=lambda: False, intent=(lambda: None, lambda: None),
        quit_app=lambda: events.append("quit"), qualified=lambda _t: True)
    runner.check()
    for confirmed in (False, True):
        assert runner.apply(confirmed=confirmed)["ok"] is False
    assert events == []


@pytest.mark.parametrize("probe", UNKNOWN, ids=UNKNOWN_IDS)
def test_persistent_runner_counts_unknown_busy_as_casting_and_never_quits(gate, probe):
    quits = []
    inner = SimpleNamespace(tip=TIP, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=probe, bounce=lambda tip: True,
        quit_app=lambda: quits.append(1), min_uptime=0)
    assert runner._casting() is True
    runner.apply()
    assert quits == []


@pytest.mark.parametrize("probe", UNKNOWN, ids=UNKNOWN_IDS)
def test_admission_refuses_an_unknown_caller_answer(gate, probe):
    assert gate.reserve(probe) is False
    assert gate.reserve(lambda: False) is True  # the failed attempt left no reservation behind


@pytest.mark.parametrize("probe", UNKNOWN, ids=UNKNOWN_IDS)
def test_admission_refuses_an_unknown_registered_probe(gate, probe):
    class Owner:
        def update_busy(self):
            return probe()
    owner = Owner()
    gate.register_probe(owner.update_busy)
    assert gate.reserve(lambda: False) is False


@pytest.mark.parametrize("probe", UNKNOWN[:1] + UNKNOWN[-1:], ids=["None", "raises"])
def test_viewer_gate_treats_unknown_stream_evidence_as_watching(monkeypatch, probe):
    monkeypatch.setattr(media_activity.shared, "busy", probe)
    server = SimpleNamespace()
    assert portal_update_runner.room_viewers_active(server) is True
    assert portal_update_runner.room_transfers_active(server) is True


@pytest.mark.parametrize("attrs", [
    {"screens": SimpleNamespace(snapshot=_boom)},
    {"screens": SimpleNamespace(snapshot=lambda: ["not a row"])},
    {"link_jobs": SimpleNamespace(snapshot=_boom)},
    {"link_jobs": SimpleNamespace(snapshot=lambda: [None])},
    {"uploads": SimpleNamespace(transfers_active=_boom)},
    {"uploads": SimpleNamespace(transfers_active=lambda: False, room_transfers=_boom)},
], ids=["screens-raise", "screens-row", "jobs-raise", "jobs-row", "uploads-raise", "pending-raise"])
def test_room_transfer_gate_treats_unreadable_registries_as_in_flight(monkeypatch, attrs):
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    assert portal_update_runner.room_transfers_active(SimpleNamespace(**attrs)) is True


@pytest.mark.parametrize("state", [None, "", "unknown", 0, [], "PLAYING", "loading", "playing",
                                   "paused", "buffering"])
def test_screen_activity_requires_explicit_terminal_state(monkeypatch, state):
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    server = SimpleNamespace(screens=SimpleNamespace(snapshot=lambda: [{"state": state}]))
    assert portal_update_runner.room_viewers_active(server) is True
    assert portal_update_runner.room_transfers_active(server) is True


@pytest.mark.parametrize("state", ["idle", "ended", "error"])
def test_terminal_screen_states_allow_idle_when_streams_are_idle(monkeypatch, state):
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    server = SimpleNamespace(screens=SimpleNamespace(snapshot=lambda: [{"state": state}]))
    assert portal_update_runner.room_viewers_active(server) is False
    assert portal_update_runner.room_transfers_active(server) is False


@pytest.mark.parametrize("value", [None, "", {}, (), 0, False])
@pytest.mark.parametrize("source", ["screens", "jobs", "pending"])
def test_empty_invalid_registry_is_not_idle(monkeypatch, source, value):
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    server = SimpleNamespace()
    if source == "screens":
        server.screens = SimpleNamespace(snapshot=lambda: value)
    elif source == "jobs":
        server.link_jobs = SimpleNamespace(snapshot=lambda: value)
    else:
        server.uploads = SimpleNamespace(transfers_active=lambda: False, room_transfers=lambda: value)
    assert portal_update_runner.room_transfers_active(server) is True


@pytest.mark.parametrize("probe", UNKNOWN, ids=UNKNOWN_IDS)
def test_unknown_upload_activity_cannot_admit_restart(monkeypatch, probe):
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    server = SimpleNamespace(uploads=SimpleNamespace(transfers_active=probe, room_transfers=lambda: []))
    assert portal_update_runner.room_transfers_active(server) is True


def test_empty_valid_registries_allow_idle(monkeypatch):
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    server = SimpleNamespace(screens=SimpleNamespace(snapshot=lambda: []),
                             link_jobs=SimpleNamespace(snapshot=lambda: []),
                             uploads=SimpleNamespace(transfers_active=lambda: False, room_transfers=lambda: []))
    assert portal_update_runner.room_transfers_active(server) is False


@pytest.mark.parametrize("probe", UNKNOWN, ids=UNKNOWN_IDS)
def test_daemon_wiring_never_quits_on_unknown_owner_activity(monkeypatch, tmp_path, probe):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    calls, wiring = [], {}
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
    owner = SimpleNamespace(update_busy=probe,
                            reserve_idle_update_shutdown=lambda: calls.append("reserve") or True)
    stop = SimpleNamespace(set=lambda: calls.append("quit"))

    def build(_cfg, **kw):
        wiring.update(kw)
        return SimpleNamespace()

    portal_update_runner.attach_daemon(hosted, owner, stop, {}, root=tmp_path, build=build)
    with pytest.raises(RuntimeError):
        wiring["quit_app"]()
    assert calls == []


@pytest.mark.parametrize("reservation", [None, False, 0, 1, "unknown"])
def test_daemon_wiring_requires_explicit_reservation(monkeypatch, tmp_path, reservation):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    quits, wiring = [], {}
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
    owner = SimpleNamespace(update_busy=lambda: False, reserve_idle_update_shutdown=lambda: reservation)

    def build(_cfg, **kw):
        wiring.update(kw)
        return SimpleNamespace()

    portal_update_runner.attach_daemon(hosted, owner, SimpleNamespace(set=lambda: quits.append(1)),
                                       {}, root=tmp_path, build=build)
    with pytest.raises(RuntimeError):
        wiring["quit_app"]()
    assert not quits
