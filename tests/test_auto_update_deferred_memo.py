"""A deferred candidate is probed and validated once, not on every timer cycle (#6926)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as A

TIP, RUN = "a" * 40, "b" * 40


class Rec:
    """Recording fake for every boundary the cycle touches."""

    def __init__(self, tmp_path, *, probe=True, valid=True, facts=None):
        self.calls, self.tmp, self.probe, self.valid = [], tmp_path, probe, valid
        self.facts = dict(running_commit=RUN, primaries=2, playback=False,
                          handoff_ok=False, transfers=False)
        self.facts.update(facts or {})
        self.now = 1000.0

    def cycle(self, tip=TIP):
        def stage(root, t):
            self.calls.append("stage")
            return Path(root) / t[:12]

        def probe(_s):
            self.calls.append("probe")
            return self.probe

        def validate(_s, _t):
            self.calls.append("validate")
            return self.valid

        return A.run_once(
            self.tmp, stage_root=self.tmp / "stage", facts=lambda i: dict(self.facts),
            flip=lambda s, t: True, apply=lambda s, t: self.calls.append("apply") or True,
            tip_fn=lambda: self.calls.append("tip") or tip, stage_fn=stage, probe_fn=probe,
            validate_fn=validate, require_ci=False, log=lambda m: None,
            clock=lambda: self.now)

    def count(self, name):
        return self.calls.count(name)


def test_deferred_candidate_is_probed_and_validated_once_across_cycles(tmp_path):
    r = Rec(tmp_path)
    assert [r.cycle() for _ in range(5)] == ["wait"] * 5
    assert (r.count("tip"), r.count("stage"), r.count("probe"), r.count("validate")) == (5, 5, 1, 1)


def test_memo_expires_so_health_is_rechecked(tmp_path):
    r = Rec(tmp_path)
    r.cycle()
    r.now += A.PRECHECK_TTL_S + 1
    r.cycle()
    assert (r.count("probe"), r.count("validate")) == (2, 2)


def test_new_tip_or_new_baseline_invalidates_the_memo(tmp_path):
    r = Rec(tmp_path)
    r.cycle()
    r.cycle(tip="c" * 40)
    r.facts["running_commit"] = "d" * 40
    r.cycle(tip="c" * 40)
    assert (r.count("probe"), r.count("validate")) == (3, 3)


def test_failures_are_never_memoised(tmp_path):
    bad = Rec(tmp_path, probe=False)
    assert [bad.cycle() for _ in range(3)] == ["wait"] * 3
    assert bad.count("probe") == 3
    invalid = Rec(tmp_path / "x", valid=False)
    (tmp_path / "x").mkdir()
    [invalid.cycle() for _ in range(3)]
    assert (invalid.count("probe"), invalid.count("validate")) == (3, 3)


def test_stage_verification_and_live_facts_still_run_every_cycle(tmp_path):
    r = Rec(tmp_path)
    r.cycle()
    r.facts.update(primaries=0)
    assert r.cycle() == "start" and r.count("stage") == 2 and r.count("apply") == 1


def test_forged_or_corrupt_memo_is_ignored(tmp_path):
    r = Rec(tmp_path)
    (tmp_path / "stage").mkdir()
    (tmp_path / "stage" / A.PRECHECK_FILE).write_text("not json")
    r.cycle()
    assert r.count("probe") == 1


def test_playback_handoff_gates_cycle(tmp_path):
    """#8233: with live playback a bound handoff must be COMMITTED before the cycle proceeds."""
    import update_handoff as uh
    assert A.playback_handoff_blocks({"playback": True}) is False  # legacy: no handoff fact
    assert A.playback_handoff_blocks({"playback": False, "handoff": uh.Handoff()}) is False
    for bad in (uh.Handoff(), uh.Handoff(state=uh.READY), uh.Handoff(state=uh.ABORTED), object(), None):
        assert A.playback_handoff_blocks({"playback": True, "handoff": bad}) is True
    assert A.playback_handoff_blocks(
        {"playback": True, "handoff": uh.Handoff(state=uh.COMMITTED)}) is False
    rec = Rec(tmp_path, facts={"primaries": 1, "playback": True, "handoff": uh.Handoff(state=uh.READY)})
    assert rec.cycle() == "wait"
    assert "apply" not in rec.calls
