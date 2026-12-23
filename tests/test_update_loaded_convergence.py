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


@pytest.mark.parametrize("advisory", ["core", "none"])
def test_flat_update_automatically_recovers_proof_and_requests_one_safe_restart(
        tmp_path, monkeypatch, advisory):
    """Exercise real manifest, selected identity, proof, preparation and claim.

    No service or receiver is started. Only remote ancestry, health/export and
    the final process-exit boundary are simulated.
    """
    import json
    import managed_generations as mg
    import version

    installed, cache = tmp_path / "install", tmp_path / "cache"
    stage = cache / TIP[:12]
    for root, revision, value in ((installed, OLD, 1), (stage, TIP, 2)):
        (root / "src").mkdir(parents=True)
        (root / "src" / ".smoothcast-build").write_text(revision + "\n", encoding="ascii")
        (root / "src" / "live.py").write_text(f"value = {value}\n", encoding="utf-8")
    (cache / "staged.json").write_text(json.dumps({"commit": TIP}), encoding="utf-8")
    history = installed / "releases" / ("d" * 40)
    history.mkdir(parents=True)
    (history / "retired.py").write_bytes(b"x" * 2048)
    damaged = installed / "src" / "unreadable.py"
    damaged.write_bytes(b"x" * 2048)
    monkeypatch.setattr(mg, "MAX_FILE_BYTES", 1024)
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    monkeypatch.setattr(updater, "managed_running_commit", lambda _: None)
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    monkeypatch.setattr(update_admission, "prepare_refusal", update_admission.RefusalLog())
    state = {"busy": False, "enabled": True, "health": False}
    monkeypatch.setattr(updater, "setting_enabled", lambda _: state["enabled"])
    monkeypatch.setattr(updater, "validate_staged",
                        lambda path, tip, previous: (path, tip, previous) == (stage, TIP, OLD))
    monkeypatch.setattr(updater, "health_probe", lambda *a, **kw: state["health"])
    exports, exits = [], []
    monkeypatch.setattr(updater, "prepare_generation",
                        lambda root, path, tip, **kw: exports.append((root, path, tip)) or True)
    monkeypatch.setattr(managed_activation, "verify_release",
                        lambda root, tip: None)
    now = [1000.0]
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": advisory})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: state["enabled"], clock=lambda: now[0],
        baseline=lambda: updater.selected_revision(installed),
        busy=lambda: state["busy"], settle=lambda _: False,
        restart_required=lambda tip: updater.service_restart_proof(installed, stage, tip),
        prepare=lambda tip: updater.prepare_service_candidate(installed, cache, tip),
        bounce=lambda tip: updater.claim_service_bounce(installed, cache, tip),
        quit_app=lambda: exits.append(TIP))
    receipt = cache / "service-bounce.json"
    now[0] += 121

    # Actual oversized live source cannot supply proof; never blindly bounce.
    runner.check()
    assert runner.snapshot()["bounce_blocked"] == (
        "restart_unproven" if advisory == "core" else "settlement_pending")
    assert not exits and not exports and not receipt.exists()

    # Remove the real obstruction; retained release must not prevent recovery.
    damaged.unlink()
    state["busy"] = True
    runner.check()
    assert runner.snapshot()["bounce_blocked"] == "prepare_busy"
    assert not exits and not exports and not receipt.exists()
    state["busy"] = False
    runner.check()
    assert runner.snapshot()["prepare_blocked"] == "health_probe"
    assert not exits and not exports and not receipt.exists()

    # Consent remains mandatory even after a positive proof.
    state["enabled"], state["health"] = False, True
    assert runner.check()["state"] == "paused"
    assert not exits and not exports and not receipt.exists()
    state["enabled"] = True
    assert runner.check()["state"] == "restarting"
    assert exports == [(installed, stage, TIP)] and exits == [TIP]
    assert json.loads(receipt.read_text(encoding="utf-8"))["commit"] == TIP
    prepared = json.loads((cache / updater.PREPARED_RECEIPT).read_text(encoding="utf-8"))
    assert (prepared["from"], prepared["commit"]) == (OLD, TIP)
    for _ in range(3):
        assert runner.check()["state"] == "restarting"
    assert exits == [TIP] and len(exports) == 1
    assert version.RUNNING_REVISION == OLD  # only the supervisor may activate


@pytest.mark.parametrize("proof", [True, False, None])
@pytest.mark.parametrize("busy", [True, False])
def test_failed_settlement_cannot_strand_independently_proven_restart(
        monkeypatch, proof, busy):
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})
    proofs, claims, exits, prepared = [], [], [], []
    activity = [busy]

    def settle(_tip):
        raise OSError("settlement read temporarily unavailable")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: activity[0],
        baseline=lambda: OLD, settle=settle,
        restart_required=lambda tip: proofs.append(tip) or proof,
        prepare=lambda tip: prepared.append(tip) or True,
        bounce=lambda tip: claims.append(tip) or True,
        quit_app=lambda: exits.append(TIP))
    runner.check()
    assert proofs == [TIP]
    expected = [TIP] if proof is True and not busy else []
    assert claims == exits == prepared == expected
    if busy:
        activity[0] = False
        runner.check()
        expected = [TIP] if proof is True else []
        assert claims == exits == prepared == expected
    if proof is not True:
        assert runner.snapshot()["bounce_blocked"] == "restart_unproven"


def test_failed_settlement_cannot_authorise_restart_without_independent_proof(monkeypatch):
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})

    def settle(_tip):
        raise OSError("settlement unavailable")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: False,
        settle=settle, bounce=lambda _: pytest.fail("no independent proof"),
        quit_app=lambda: pytest.fail("no independent proof"))
    assert runner.check()["bounce_blocked"] == "restart_unproven"


def test_failed_settlement_rechecks_candidate_before_proof(monkeypatch):
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})

    def settle(_tip):
        inner.tip = OLD
        raise OSError("candidate changed")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: False, settle=settle,
        restart_required=lambda _: pytest.fail("candidate changed"),
        bounce=lambda _: pytest.fail("candidate changed"),
        quit_app=lambda: pytest.fail("candidate changed"))
    assert runner.check()["bounce_blocked"] == "candidate_changed"


def test_failed_settlement_diagnostic_cannot_block_verified_idle_restart(monkeypatch):
    import error_log
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})
    exits = []

    def unavailable(*_args, **_kwargs):
        raise OSError("diagnostic or settlement unavailable")

    monkeypatch.setattr(error_log, "log_throttled", unavailable)
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: False,
        baseline=lambda: OLD, settle=unavailable,
        restart_required=lambda _: True, prepare=lambda _: True,
        bounce=lambda _: True, quit_app=lambda: exits.append(TIP))
    assert runner.check()["state"] == "restarting"
    assert exits == [TIP]


@pytest.mark.parametrize("change", ["enabled", "baseline", "candidate", "busy"])
def test_claim_cannot_authorize_exit_after_admission_changes(monkeypatch, change):
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    initial = dict(enabled=True, baseline=OLD, candidate=TIP, busy=False)
    state = dict(initial)
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})
    claims, exits = [], []
    changed = dict(enabled=False, baseline=TIP, candidate=OLD, busy=True)

    def claim(tip):
        claims.append(tip)
        if state == initial and not recovered[0]:
            state[change] = changed[change]
            inner.tip = state["candidate"]
        return True

    recovered = [False]
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: state["enabled"], min_uptime=0,
        busy=lambda: state["busy"], baseline=lambda: state["baseline"],
        settle=lambda _: False, restart_required=lambda _: True,
        prepare=lambda _: True, bounce=claim, release_bounce=claims.remove,
        quit_app=lambda: exits.append(TIP))
    runner.check()
    assert not exits and not claims
    assert gate.reserve(lambda: False)
    gate.release()
    state.update(initial)
    inner.tip = TIP
    recovered[0] = True
    assert runner.check()["state"] == "restarting"
    assert exits == claims == [TIP]
    runner.check()
    assert exits == claims == [TIP]


def test_failed_claim_cleanup_still_releases_gate_and_recovers(monkeypatch):
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    monkeypatch.setattr(update_admission, "log_failure", lambda *a, **k: True)
    busy, exits, cleanup = [False], [], [True]
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "core"})

    def claim(_tip):
        if cleanup[0]:
            busy[0] = True  # admission changes while the claim receipt is written
        return True

    def release(_tip):
        if cleanup[0]:
            raise OSError("claim cleanup failed")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, min_uptime=0, busy=lambda: busy[0],
        baseline=lambda: OLD, settle=lambda _: False,
        restart_required=lambda _: True, prepare=lambda _: True,
        bounce=claim, release_bounce=release, quit_app=lambda: exits.append(TIP))
    runner.check()
    assert not exits
    assert gate.reserve(lambda: False), "gate leaked after failed claim cleanup"
    gate.release()
    busy[0], cleanup[0] = False, False
    assert runner.check()["state"] == "restarting"
    assert exits == [TIP]
