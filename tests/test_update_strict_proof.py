"""Activation requires positive boolean evidence, never a truthy receipt."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update as updater

OLD, NEW = "a" * 40, "b" * 40


@pytest.fixture
def cycle(tmp_path, monkeypatch):
    effects = []
    for name in ("retire_old_releases", "prune", "record_verdict", "_precheck_record"):
        monkeypatch.setattr(updater, name, lambda *a, **kw: None)
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *a: False)
    monkeypatch.setattr(updater, "_precheck_fresh", lambda *a: False)
    monkeypatch.setattr(updater, "playback_handoff_blocks", lambda *a: False)

    def run(*, primaries=0, **changes):
        options = dict(
            stage_root=tmp_path / "stage", tip_fn=lambda: NEW,
            facts=lambda _: {"running_commit": OLD, "primaries": primaries,
                             "playback": False, "transfers": False},
            stage_fn=lambda *a: effects.append("stage") or tmp_path / "candidate",
            probe_fn=lambda _: True, verdict_fn=lambda _: True,
            validate_fn=lambda *_: True, ownership_fn=lambda _: True,
            flip=lambda *_: pytest.fail("unexpected running primary flip"),
            apply=lambda *_: effects.append("start") or True,
            settle_fn=lambda *_: effects.append("settle") or True,
            log=lambda _: None,
        )
        return updater.run_once(tmp_path / "installed", **(options | changes))

    return run, effects


@pytest.mark.parametrize("primaries", [0, 1])
@pytest.mark.parametrize("field", ["probe_fn", "verdict_fn", "validate_fn"])
@pytest.mark.parametrize("answer", [1, "false", {"ok": False}, [False], None])
def test_malformed_proof_never_activates(cycle, primaries, field, answer):
    run, effects = cycle
    assert run(primaries=primaries, **{field: lambda *a: answer}) == "wait"
    assert effects == ["stage"]


@pytest.mark.parametrize("value", [None, 0, 1, "", "false", []])
def test_malformed_ci_policy_does_not_even_stage(cycle, value):
    run, effects = cycle
    assert run(require_ci=value) == "wait"
    assert effects == []


@pytest.mark.parametrize("primaries", [0, 1])
def test_validator_exception_never_activates(cycle, primaries):
    run, effects = cycle

    def broken(*args):
        raise OSError("validation unavailable")

    assert run(primaries=primaries, validate_fn=broken) == "wait"
    assert effects == ["stage"]


@pytest.mark.parametrize("require_ci", [True, False])
@pytest.mark.parametrize("primaries,expected", [(0, "start"), (1, "settle")])
def test_explicit_success_keeps_supported_paths(cycle, require_ci, primaries, expected):
    run, effects = cycle
    assert run(primaries=primaries, require_ci=require_ci) == expected
    assert effects == ["stage", expected]


@pytest.mark.parametrize("proof", [1, "false", {"ok": False}, [False], None])
@pytest.mark.parametrize("scope", [None, "none"])
def test_pure_gate_requires_boolean_qualification(proof, scope):
    action, _ = updater.decide_flip(installed=True, enabled=True, running_commit=OLD,
                                    staged_commit=NEW, primaries=0, playback=False,
                                    handoff_ok=False, transfers=False, qualified=proof,
                                    restart_scope=scope, scope_against=OLD)
    assert action == "wait"
