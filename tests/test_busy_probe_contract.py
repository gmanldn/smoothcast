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
import media_activity  # noqa: E402
import portal_update_runner  # noqa: E402
import update_admission  # noqa: E402
import update_installed  # noqa: E402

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
