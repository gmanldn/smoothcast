"""Recovery admission, exact-SHA promotion and MAJOR candidate refs.

Pure decisions over fake refs and a fake decision store. No network or git.
"""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import promotion_cycle as pc  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40
ORDER = [A, B, C]


def ancestor(old, new):
    return old in ORDER and new in ORDER and ORDER.index(old) <= ORDER.index(new)


class FakeRefs:
    def __init__(self, **refs):
        self.refs = dict(refs)
        self.log = []

    def get(self, name):
        return self.refs.get(name)

    def fast_forward(self, name, sha):
        self.log.append(("ff", name, sha))
        self.refs[name] = sha

    def create(self, name, sha):
        self.log.append(("create", name, sha))
        if name in self.refs:
            return False
        self.refs[name] = sha
        return True


class FakeStore:
    def __init__(self, refs=None):
        self.records, self.refs = {}, refs

    def get(self, sha):
        return self.records.get(sha)

    def put(self, decision):
        # The record must land while test still names the previous tip.
        if self.refs is not None:
            assert self.refs.get("test") == decision.previous_tip
        self.records[decision.sha] = decision


def decision(version="2.8.0", previous="2.7.9"):
    return pc.decide(A, version, B, previous)


# ------------------------------------------------------------- candidates

@pytest.mark.parametrize("new,old,expected", [
    ("2.7.5", "2.7.4", None), ("2.8.0", "2.7.9", None), ("3.0.0", "2.9.9", "Candidate_3.0.0"),
])
def test_only_a_major_transition_names_a_candidate(new, old, expected):
    assert pc.decide(A, new, B, old).candidate == expected


def test_candidate_creation_is_create_only_and_replay_safe():
    refs = FakeRefs()
    assert pc.ensure_candidate(refs, "Candidate_3.0.0", A) == "created"
    assert pc.ensure_candidate(refs, "Candidate_3.0.0", A) == "exists"
    assert [e[0] for e in refs.log] == ["create", "create"] and refs.refs["Candidate_3.0.0"] == A


def test_conflicting_candidate_is_never_moved():
    refs = FakeRefs()
    refs.refs["Candidate_3.0.0"] = B
    with pytest.raises(pc.CandidateConflict):
        pc.ensure_candidate(refs, "Candidate_3.0.0", A)
    assert refs.refs["Candidate_3.0.0"] == B


# -------------------------------------------------------------- promotion

def test_previous_tip_is_recorded_before_test_moves():
    refs = FakeRefs(test=B)
    store = FakeStore(refs)
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, refs, store)
    assert out.confirmed and store.records[A].previous_tip == B and refs.refs["test"] == A


def test_patch_and_minor_create_no_candidate():
    for version, old in (("2.7.5", "2.7.4"), ("2.8.0", "2.7.9")):
        refs = FakeRefs(test=B)
        out = pc.promote(pc.decide(A, version, B, old), {}, refs, FakeStore())
        assert out.confirmed and out.candidate is None
        assert all(e[0] == "ff" for e in refs.log)


def test_major_requires_every_required_build_before_any_ref_moves():
    refs = FakeRefs(test=B)
    store = FakeStore()
    d = pc.decide(A, "3.0.0", B, "2.9.9")
    for builds in ({}, {"linux": "success", "windows": "failure"}, {"linux": "skipped"}):
        out = pc.promote(d, builds, refs, store)
        assert not out.confirmed and "build" in out.reason
    assert refs.log == [] and store.records == {}


def test_major_with_builds_creates_exactly_one_candidate_at_the_sha():
    refs = FakeRefs(test=B)
    out = pc.promote(pc.decide(A, "3.0.0", B, "2.9.9"), {"linux": "success", "mac": "success"},
                     refs, FakeStore())
    assert out.confirmed and out.candidate == "Candidate_3.0.0"
    assert refs.refs == {"test": A, "Candidate_3.0.0": A}


def test_replay_after_partial_failure_reuses_recorded_decision_and_is_idempotent():
    refs = FakeRefs(test=B)
    store = FakeStore()
    d = pc.decide(A, "3.0.0", B, "2.9.9")
    builds = {"linux": "success"}
    pc.promote(d, builds, refs, store)
    # Replay after test moved: the previous tip is now A, but the record wins.
    replayed = pc.decide(A, "3.0.0", A, "3.0.0")
    assert replayed.candidate is None
    out = pc.promote(replayed, builds, refs, store)
    assert out.confirmed and out.decision.candidate == "Candidate_3.0.0"
    assert out.decision.previous_tip == B
    assert [e for e in refs.log if e[0] == "ff"] == [("ff", "test", A)]


def test_replay_creates_missing_candidate_when_test_already_moved():
    refs = FakeRefs(test=A)
    store = FakeStore()
    store.records[A] = pc.decide(A, "3.0.0", B, "2.9.9")
    out = pc.promote(pc.decide(A, "3.0.0", A, "3.0.0"), {"linux": "success"}, refs, store)
    assert out.confirmed and refs.refs["Candidate_3.0.0"] == A


def test_conflicting_candidate_blocks_reopening():
    refs = FakeRefs(test=B)
    refs.refs["Candidate_3.0.0"] = C
    out = pc.promote(pc.decide(A, "3.0.0", B, "2.9.9"), {"linux": "success"}, refs, FakeStore())
    assert not out.confirmed and out.needs_recovery and refs.refs["Candidate_3.0.0"] == C


def test_non_fast_forward_is_refused():
    refs = FakeRefs(test=C)
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, refs, FakeStore(), is_ancestor=ancestor)
    assert not out.confirmed and refs.log == []


def test_readback_mismatch_is_not_confirmed():
    class Lying(FakeRefs):
        def fast_forward(self, name, sha):
            self.log.append(("ff", name, sha))
    refs = Lying(test=B)
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, refs, FakeStore())
    assert not out.confirmed


# --------------------------------------------------------------- recovery

def latch(**kw):
    base = dict(sha=B, version="2.7.4", lane="regressions", ticket=77, attempts=0, active=False)
    base.update(kw)
    return pc.Latch(**base)


def test_code_fix_pins_a_later_develop_snapshot_and_runs_failed_lane_first():
    adm = pc.admit_recovery(latch(), pc.RecoveryRequest("fix", C, "owner"), C, ancestor)
    assert adm.sha == C and adm.early_lane == "regressions" and adm.full_verdict_required


def test_fix_must_descend_from_failed_sha_and_be_on_develop():
    for sha in (B, A, "d" * 40):
        with pytest.raises(pc.RecoveryRefused):
            pc.admit_recovery(latch(), pc.RecoveryRequest("fix", sha, "owner"), C, ancestor)


def test_infrastructure_retry_is_same_sha_once_and_needs_confirmation():
    ok = pc.RecoveryRequest("infrastructure", B, "owner", infrastructure_confirmed=True)
    assert pc.admit_recovery(latch(), ok, C, ancestor).sha == B
    with pytest.raises(pc.RecoveryRefused):
        pc.admit_recovery(latch(), pc.RecoveryRequest("infrastructure", B, "owner"), C, ancestor)
    with pytest.raises(pc.RecoveryRefused):
        pc.admit_recovery(latch(), pc.RecoveryRequest("infrastructure", C, "owner",
                                                      infrastructure_confirmed=True), C, ancestor)


def test_unauthorised_second_or_concurrent_attempt_is_refused():
    req = pc.RecoveryRequest("fix", C, "owner")
    with pytest.raises(pc.RecoveryRefused):
        pc.admit_recovery(latch(active=True), req, C, ancestor)
    with pytest.raises(pc.RecoveryRefused):
        pc.admit_recovery(latch(), pc.RecoveryRequest("fix", C, ""), C, ancestor)


def test_failed_recovery_keeps_the_same_ticket_and_holds_again():
    adm = pc.admit_recovery(latch(), pc.RecoveryRequest("fix", C, "owner"), C, ancestor)
    started = pc.start_recovery(latch(), adm)
    assert started.active
    failed = pc.fail_recovery(started, lane="verify", run="https://example/run/1")
    assert failed.ticket == 77 and failed.sha == C and failed.lane == "verify"
    assert not failed.active and failed.attempts == 1
    # A second attempt needs fresh explicit authorisation, never an automatic one.
    with pytest.raises(pc.RecoveryRefused):
        pc.admit_recovery(failed, pc.RecoveryRequest("fix", C, ""), C, ancestor)


# ----------------------------------------------------------------- reopen

def test_reopen_requires_confirmed_promotion():
    refs = FakeRefs(test=B)
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, FakeRefs(test=C), FakeStore(), is_ancestor=ancestor)
    with pytest.raises(pc.RecoveryRefused):
        pc.reopen(out, latch(), C)
    del refs


def test_reopen_resolves_blocker_releases_and_admits_changed_develop():
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, FakeRefs(test=B), FakeStore())
    plan = pc.reopen(out, latch(), C)
    assert plan.resolve_blocker == 77 and plan.release_reservation and plan.admit == C


def test_reopen_waits_when_develop_has_not_advanced_and_skips_resolve_without_blocker():
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, FakeRefs(test=B), FakeStore())
    plan = pc.reopen(out, None, A)
    assert plan.resolve_blocker is None and plan.release_reservation and plan.admit is None


def test_conflicting_candidate_does_not_reopen():
    refs = FakeRefs(test=B)
    refs.refs["Candidate_3.0.0"] = C
    out = pc.promote(pc.decide(A, "3.0.0", B, "2.9.9"), {"linux": "success"}, refs, FakeStore())
    with pytest.raises(pc.RecoveryRefused):
        pc.reopen(out, latch(), C)
