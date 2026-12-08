"""Selected release is not necessarily the running release (#4248)."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update as updater
import managed_activation
import portal_update_runner
import update_admission

OLD, TIP = "a" * 40, "b" * 40


@pytest.fixture
def selected_world(monkeypatch, tmp_path):
    state = dict(proof=True, enabled=True, pending=None, blocked=False, stage=TIP)
    monkeypatch.setattr(updater, "selected_revision", lambda _: TIP)
    monkeypatch.setattr(updater, "managed_running_commit", lambda _: TIP)
    monkeypatch.setattr(updater, "setting_enabled", lambda _: state["enabled"])
    monkeypatch.setattr(updater, "service_restart_proof", lambda *a: state["proof"])
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *a: state["blocked"])
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": state["stage"]})
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: state["pending"])
    now = [1000]
    monkeypatch.setattr(updater.time, "time", lambda: now[0])
    return state, now, tmp_path


def test_already_selected_but_not_loaded_claim_is_bounded(selected_world):
    state, now, root = selected_world
    assert updater.claim_service_bounce(root, root, TIP)
    assert not updater.claim_service_bounce(root, root, TIP)
    now[0] += 599
    assert not updater.claim_service_bounce(root, root, TIP)
    now[0] += 1
    assert updater.claim_service_bounce(root, root, TIP)
    state["proof"] = False
    now[0] += 600
    assert not updater.claim_service_bounce(root, root, TIP)


@pytest.mark.parametrize("key,value", [("proof", False), ("enabled", False),
                                      ("pending", {}), ("blocked", True),
                                      ("stage", OLD)])
def test_selected_recovery_cannot_bypass_normal_restart_fences(selected_world, key, value):
    state, _, root = selected_world
    state[key] = value
    assert not updater.claim_service_bounce(root, root, TIP)
    assert not (root / "service-bounce.json").exists()


def test_loaded_identity_recovery_waits_for_idle_then_requests_one_restart(selected_world, monkeypatch):
    _, now, root = selected_world
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    activity = [True]
    quits = []
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, clock=lambda: now[0],
        busy=lambda: activity[0], baseline=lambda: TIP,
        settle=lambda _: False, restart_required=lambda _: True,
        prepare=lambda _: True,
        bounce=lambda tip: updater.claim_service_bounce(root, root, tip),
        quit_app=lambda: quits.append(TIP))
    now[0] += 121
    runner.check()
    assert not quits and not (root / "service-bounce.json").exists()
    activity[0] = False
    runner.check()
    runner.check()
    assert quits == [TIP]
    assert runner.snapshot()["state"] == "restarting"

@pytest.mark.parametrize("proof", [True, False, None])
def test_advisory_none_cannot_veto_live_proof_or_authorise_unproved_restart(monkeypatch, proof):
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    busy = [True]
    quits, claims, proofs = [], [], []
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "none"})

    def restart_required(tip):
        proofs.append(tip)
        return proof

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: busy[0],
        baseline=lambda: TIP, settle=lambda _: False,
        restart_required=restart_required, prepare=lambda _: True,
        bounce=lambda tip: claims.append(tip) or True,
        quit_app=lambda: quits.append(TIP))
    runner.check()
    assert proofs == [TIP]
    assert runner.snapshot()["needs_restart"] is (proof is True)
    result = runner.apply()
    assert result["restarted"] is False and result["armed"] is (proof is True)
    assert not quits and not claims
    busy[0] = False
    runner.check()
    assert quits == ([TIP] if proof is True else [])
    assert claims == ([TIP] if proof is True else [])
    if proof is not True:
        assert runner.snapshot()["bounce_blocked"] == "settlement_pending"


def test_live_proof_cannot_be_reused_after_candidate_changes(monkeypatch):
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "none"})

    def proof(tip):
        inner.tip = OLD
        return True

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: False,
        settle=lambda _: False, restart_required=proof,
        bounce=lambda _: pytest.fail("stale proof cannot bounce"),
        quit_app=lambda: pytest.fail("stale proof cannot quit"))
    runner.check()
    assert runner.snapshot()["bounce_blocked"] == "candidate_changed"
    assert runner.snapshot()["needs_restart"] is False
