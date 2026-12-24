"""Manual update admission needs explicit evidence before touching the installation."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update as updater

TIP, OLD = "a" * 40, "b" * 40


@pytest.fixture
def manual(tmp_path, monkeypatch):
    effects, phases = [], []
    stage = tmp_path / "stage"
    (stage / TIP[:12]).mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "checkout_refresh",
                        SimpleNamespace(installed_revision=lambda _: OLD))
    monkeypatch.setitem(sys.modules, "paths", SimpleNamespace(cache_dir=lambda: tmp_path))
    monkeypatch.setattr(updater, "record_verdict", lambda *args: None)
    monkeypatch.setattr(updater, "snapshot_install",
                        lambda *a, **kw: effects.append("snapshot") or tmp_path / "rollback")
    monkeypatch.setattr(updater, "_launch_after_install",
                        lambda *a, **kw: effects.append("launch") or a[4])

    def run(**changes):
        options = dict(stage_root=stage, verdict_fn=lambda _: True,
                       probe_fn=lambda _: True, validate_fn=lambda *_: True,
                       wait_pid=42, alive=lambda _: False, primaries=lambda: [],
                       ready=lambda: effects.append("ready"),
                       install=lambda *a: effects.append("install") or True,
                       log=lambda _: None, outcome=phases.append)
        return updater.apply_staged(tmp_path / "app", TIP, **(options | changes))

    return run, effects, phases


@pytest.mark.parametrize("answer", [1, "false", {"ok": False}, [False], None, False])
@pytest.mark.parametrize("field,phase", [("verdict_fn", "qualification_refused"),
                                         ("probe_fn", "health_refused"),
                                         ("validate_fn", "revision_refused")])
def test_malformed_proof_never_requests_exit_or_install(manual, field, phase, answer):
    run, effects, phases = manual
    assert run(**{field: lambda *a: answer}) is False
    assert effects == [] and phases[-1] == phase


@pytest.mark.parametrize("policy", [None, 0, 1, "", "false", []])
def test_invalid_qualification_policy_refuses_before_preparation(manual, policy):
    run, effects, phases = manual
    assert run(require_ci=policy) is False
    assert effects == [] and phases[-1] == "qualification_refused"


def test_validator_exception_refuses_before_preparation(manual):
    run, effects, phases = manual

    def broken(*args):
        raise OSError("validation unavailable")

    assert run(validate_fn=broken) is False
    assert effects == [] and phases[-1] == "revision_refused"


@pytest.mark.parametrize("answer", [None, False, 0, "", {}, (), [43]])
def test_process_inventory_must_be_an_explicit_empty_list(manual, answer):
    run, effects, phases = manual
    assert run(primaries=lambda: answer) is False
    assert effects == ["snapshot", "ready"] and phases[-1] == "primary_present"


@pytest.mark.parametrize("require_ci", [True, False])
def test_valid_manual_update_keeps_recovery_and_launch_contract(manual, require_ci):
    run, effects, phases = manual
    assert run(require_ci=require_ci) is True
    assert effects == ["snapshot", "ready", "install", "launch"]
    assert phases[-1] == "confirmed"
