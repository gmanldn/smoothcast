"""Recovery admission, exact-SHA promotion and MAJOR candidate refs.

Pure decisions over fake refs and a fake decision store. No network or git.
"""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import promotion_cycle as pc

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


class MemStore:
    def __init__(self):
        self.text = None

    def read(self):
        return self.text

    def write(self, text):
        self.text = text


def latched_state(ticket=77):
    import promotion_state as ps
    state = ps.PromotionState(MemStore(), ticket=lambda spec, existing: existing or ticket)
    state.request(B, "2.7.4")
    state.record_failure(B, "test_failure", "regressions")
    return state


def test_latch_adapter_reads_the_real_state_module():
    state = latched_state()
    got = pc.latch_from_status(state.status())
    assert got == pc.Latch(B, "2.7.4", "regressions", 77, 1, False)
    assert pc.latch_from_status(latched_state().status()) is not None


def test_no_latch_when_not_latched():
    import promotion_state as ps
    assert pc.latch_from_status(ps.PromotionState(MemStore()).status()) is None


def test_failed_recovery_keeps_the_same_ticket_and_holds_again():
    state = latched_state()
    adm = pc.admit_recovery(pc.latch_from_status(state.status()),
                            pc.RecoveryRequest("fix", C, "owner"), C, ancestor)
    state.begin_recovery(adm.sha, "2.7.5", "owner", "fix")
    assert pc.latch_from_status(state.status()).active
    state.record_failure(C, "build_failure", "verify")
    after = pc.latch_from_status(state.status())
    assert after.ticket == 77 and after.sha == C and after.lane == "verify" and not after.active
    # A further attempt needs fresh explicit authorisation, never an automatic one.
    with pytest.raises(pc.RecoveryRefused):
        pc.admit_recovery(after, pc.RecoveryRequest("fix", C, ""), C, ancestor)


# ----------------------------------------------------------------- reopen

def promoted(version="2.7.5", old="2.7.4", release=None, builds=None):
    return pc.promote(pc.decide(A, version, B, old), builds or {}, FakeRefs(test=B), FakeStore(),
                      release=release)


def test_reopen_requires_confirmed_promotion():
    out = pc.promote(pc.decide(A, "2.7.5", B, "2.7.4"), {}, FakeRefs(test=C), FakeStore(), is_ancestor=ancestor)
    with pytest.raises(pc.RecoveryRefused):
        pc.reopen(out, C)


def test_reopen_resolves_blocker_releases_and_admits_changed_develop():
    plan = pc.reopen(promoted(release=lambda sha: 77), C)
    assert plan.resolve_blocker == 77 and plan.release_reservation and plan.admit == C


def test_reopen_waits_when_develop_has_not_advanced_and_skips_resolve_without_blocker():
    plan = pc.reopen(promoted(release=lambda sha: None), A)
    assert plan.resolve_blocker is None and plan.release_reservation and plan.admit is None


def test_conflicting_candidate_does_not_release_or_reopen():
    refs = FakeRefs(test=B)
    refs.refs["Candidate_3.0.0"] = C
    released = []
    out = pc.promote(pc.decide(A, "3.0.0", B, "2.9.9"), {"linux": "success"}, refs, FakeStore(),
                     release=lambda sha: released.append(sha))
    assert released == []
    with pytest.raises(pc.RecoveryRefused):
        pc.reopen(out, C)


def test_release_happens_only_after_test_and_candidate_are_confirmed():
    refs = FakeRefs(test=B)
    seen = []
    pc.promote(pc.decide(A, "3.0.0", B, "2.9.9"), {"linux": "success"}, refs, FakeStore(),
               release=lambda sha: seen.append(dict(refs.refs)))
    assert seen == [{"test": A, "Candidate_3.0.0": A}]


# -------------------------------------------- durable store and real refs

def test_decision_store_survives_a_restart(tmp_path):
    path = tmp_path / "d" / "decisions.json"
    d = pc.decide(A, "3.0.0", B, "2.9.9")
    pc.DecisionStore(path).put(d)
    assert pc.DecisionStore(path).get(A) == d and pc.DecisionStore(path).get(B) is None


def test_prepare_replays_the_recorded_decision(tmp_path):
    store = pc.DecisionStore(tmp_path / "d.json")
    first, _ = pc.prepare(pc.decide(A, "3.0.0", B, "2.9.9"), {"x": "success"}, store)
    again, _ = pc.prepare(pc.decide(A, "3.0.0", A, "3.0.0"), {"x": "success"}, store)
    assert again == first and again.previous_tip == B


class FakeApi:
    def __init__(self):
        self.refs, self.calls = {}, []

    def __call__(self, path, method="GET", payload=None, ok_missing=False):
        self.calls.append((method, path, payload))
        name = path.rsplit("/heads/", 1)[-1]
        if method == "GET":
            return {"object": {"sha": self.refs[name]}} if name in self.refs else None
        if method == "POST":
            name = payload["ref"].removeprefix("refs/heads/")
            if name in self.refs:
                return None
            self.refs[name] = payload["sha"]
            return {"ref": payload["ref"]}
        assert payload["force"] is False
        self.refs[name] = payload["sha"]
        return {}


def test_github_refs_are_create_only_and_never_force():
    api = FakeApi()
    refs = pc.GithubRefs("o/r", api)
    assert refs.create("Candidate_3.0.0", A) and not refs.create("Candidate_3.0.0", B)
    assert refs.get("Candidate_3.0.0") == A
    api.refs["test"] = B
    refs.fast_forward("test", A)
    assert refs.get("test") == A and api.calls[-2][2] == {"sha": A, "force": False}
    assert not any("/main" in call[1] for call in api.calls)
    with pytest.raises(pc.CandidateConflict):
        pc.ensure_candidate(refs, "Candidate_3.0.0", B)


# ------------------------------------------------------------------- CLI

def _cli(capsys, *argv, ancestor_fn=ancestor):
    code = pc.main(list(argv), ancestor=ancestor_fn)
    out = capsys.readouterr().out
    import json
    return code, (json.loads(out) if out.strip() else {})


def _state_file(tmp_path, latched=True, kind="test_failure"):
    import promotion_state as ps
    path = tmp_path / "state.json"
    state = ps.PromotionState(ps.FileStore(path), ticket=lambda spec, existing: existing or 77)
    state.request(B, "2.7.4")
    if latched:
        state.record_failure(B, kind, "regressions")
    return path


def test_cli_recover_admits_one_fix_and_marks_the_state(tmp_path, capsys):
    import promotion_state as ps
    path = _state_file(tmp_path)
    code, out = _cli(capsys, "recover", "--state", str(path), "--mode", "fix", "--sha", C,
                     "--version", "2.7.5", "--authorised-by", "owner", "--develop", C)
    assert code == 0 and out["admitted"] and out["sha"] == C and out["early_lane"] == "regressions"
    assert ps.PromotionState(ps.FileStore(path)).status()["recovery"]["sha"] == C
    code, out = _cli(capsys, "recover", "--state", str(path), "--mode", "fix", "--sha", C,
                     "--version", "2.7.5", "--authorised-by", "owner", "--develop", C)
    assert code == 3 and not out["admitted"] and "already" in out["reason"]


def test_cli_recover_refuses_unauthorised_or_unconfirmed(tmp_path, capsys):
    # An infrastructure retry is only eligible for a timeout, cancel or missing evidence.
    path = _state_file(tmp_path, kind="timeout")
    base = ["recover", "--state", str(path), "--version", "2.7.4", "--develop", C]
    code, out = _cli(capsys, *base, "--mode", "infra_retry", "--sha", B, "--authorised-by", "owner")
    assert code == 3 and "not confirmed" in out["reason"]
    code, out = _cli(capsys, *base, "--mode", "fix", "--sha", B, "--authorised-by", "owner")
    assert code == 3
    code, out = _cli(capsys, *base, "--mode", "infra_retry", "--sha", B, "--authorised-by", "owner",
                     "--confirmed-infrastructure")
    assert code == 0 and out["sha"] == B


def test_cli_recover_refuses_infrastructure_retry_of_a_real_test_failure(tmp_path, capsys):
    """A red test is not infrastructure: confirmation does not make the retry eligible."""
    path = _state_file(tmp_path)  # test_failure
    code, out = _cli(capsys, "recover", "--state", str(path), "--version", "2.7.4", "--develop", C,
                     "--mode", "infra_retry", "--sha", B, "--authorised-by", "owner",
                     "--confirmed-infrastructure")
    assert code == 3 and not out["admitted"]


def test_cli_recover_needs_a_latched_hold(tmp_path, capsys):
    path = _state_file(tmp_path, latched=False)
    code, out = _cli(capsys, "recover", "--state", str(path), "--mode", "fix", "--sha", C,
                     "--version", "2.7.5", "--authorised-by", "owner", "--develop", C)
    assert code == 2 and not out["admitted"]


def _decision_file(tmp_path, version="2.7.5", old="2.7.4"):
    path = tmp_path / "decisions.json"
    pc.DecisionStore(path).put(pc.decide(A, version, B, old))
    return path


def _idle_state(tmp_path):
    import promotion_state as ps
    return tmp_path / "idle.json", ps


def test_cli_reopen_admits_the_changed_develop_sha(tmp_path, capsys):
    decisions = _decision_file(tmp_path)
    code, out = _cli(capsys, "reopen", "--state", str(tmp_path / "none.json"),
                     "--decision-store", str(decisions), "--sha", A, "--test-tip", A,
                     "--develop", C, "--resolved-ticket", "77")
    assert code == 0 and out == {"resolve_blocker": 77, "release_reservation": True, "admit": C}


def test_cli_reopen_waits_when_develop_has_not_advanced(tmp_path, capsys):
    code, out = _cli(capsys, "reopen", "--state", str(tmp_path / "none.json"),
                     "--decision-store", str(_decision_file(tmp_path)), "--sha", A, "--test-tip", A,
                     "--develop", A)
    assert code == 10 and out["admit"] is None and out["release_reservation"]


def test_cli_reopen_refuses_until_test_candidate_and_release_are_confirmed(tmp_path, capsys):
    common = ["reopen", "--state", str(tmp_path / "none.json"), "--sha", A, "--develop", C]
    decisions = _decision_file(tmp_path)
    code, out = _cli(capsys, *common, "--decision-store", str(decisions), "--test-tip", B)
    assert code == 3 and "test" in out["reason"]
    code, out = _cli(capsys, *common, "--decision-store", str(tmp_path / "missing.json"), "--test-tip", A)
    assert code == 3 and "decision" in out["reason"]
    major = _decision_file(tmp_path / "m", "3.0.0", "2.9.9") if (tmp_path / "m").mkdir() is None else None
    code, out = _cli(capsys, *common, "--decision-store", str(major), "--test-tip", A)
    assert code == 3 and "Candidate" in out["reason"]
    code, out = _cli(capsys, *common, "--decision-store", str(major), "--test-tip", A,
                     "--candidate-tip", C)
    assert code == 3 and "Candidate" in out["reason"]
    code, out = _cli(capsys, *common, "--decision-store", str(major), "--test-tip", A,
                     "--candidate-tip", A)
    assert code == 0 and out["admit"] == C


def test_cli_reopen_refuses_while_the_reservation_is_still_held(tmp_path, capsys):
    path = _state_file(tmp_path, latched=False)
    code, out = _cli(capsys, "reopen", "--state", str(path), "--decision-store",
                     str(_decision_file(tmp_path)), "--sha", A, "--test-tip", A, "--develop", C)
    assert code == 3 and "reservation" in out["reason"]


@pytest.mark.parametrize("observed", [None, C])
def test_successful_create_response_is_not_candidate_readback(observed):
    class LyingCreate(FakeRefs):
        def create(self, name, sha):
            self.log.append(("create", name, sha))
            if observed is not None:
                self.refs[name] = observed
            return True

    refs = LyingCreate(test=A)
    released = []
    out = pc.complete(pc.decide(A, "3.0.0", B, "2.9.9"), refs, released.append)
    assert not out.confirmed and out.needs_recovery
    assert released == []
    assert refs.get("Candidate_3.0.0") == observed


@pytest.mark.parametrize("version,previous", [("2.8.0", "2.7.9"), ("3.0.0", "2.9.9")])
@pytest.mark.parametrize("tip", [None, B, C])
def test_stale_or_missing_test_ref_cannot_finalize_or_release(version, previous, tip):
    refs = FakeRefs(test=tip)
    released = []
    out = pc.complete(pc.decide(A, version, B, previous), refs, released.append)
    assert not out.confirmed and out.needs_recovery
    assert refs.log == [] and released == []


def test_test_movement_during_candidate_creation_keeps_gate_closed():
    class MovingTest(FakeRefs):
        def create(self, name, sha):
            created = super().create(name, sha)
            self.refs["test"] = C
            return created

    refs = MovingTest(test=A)
    released = []
    out = pc.complete(pc.decide(A, "3.0.0", B, "2.9.9"), refs, released.append)
    assert not out.confirmed and out.needs_recovery
    assert refs.get("Candidate_3.0.0") == A
    assert refs.get("test") == C and released == []


def test_cli_recover_reclaims_a_slot_held_by_a_run_that_already_ended(tmp_path, capsys):
    """A cancelled run never reports; the next owner dispatch must not be refused for it."""
    import promotion_state as ps
    path = _state_file(tmp_path)
    D = "d" * 40  # the next fix snapshot, after the cancelled attempt on C
    old = "https://github.com/o/r/actions/runs/111"
    new = "https://github.com/o/r/actions/runs/222"
    ps.PromotionState(ps.FileStore(path)).begin_recovery(C, "2.7.5", "owner", "fix", old)
    argv = ["recover", "--state", str(path), "--mode", "fix", "--sha", D, "--version", "2.7.6",
            "--authorised-by", "owner", "--develop", D, "--run-url", new]
    live = pc.main(argv, ancestor=lambda o, n: True, run_ended=lambda url: False)
    capsys.readouterr()
    assert live == 3  # a live attempt keeps its slot
    code = pc.main(argv, ancestor=lambda o, n: True, run_ended=lambda url: url == old)
    out = capsys.readouterr().out
    assert code == 0 and '"admitted": true' in out
    status = ps.PromotionState(ps.FileStore(path)).status()
    assert status["recovery"]["run_url"] == new
    assert status["blocker"]["attempts"] >= 2


def test_run_ended_never_guesses(monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert pc._run_ended("https://github.com/o/r/actions/runs/1") is False
    assert pc._run_ended("") is False
