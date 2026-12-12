"""End-to-end promotion cycle over the real state, cycle and verdict modules.

Fake GitHub IO and a temp directory only: no network, git or subprocess.
"""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import lane_deadlines as ld  # noqa: E402
import promotion_cycle as pc  # noqa: E402
import promotion_state as ps  # noqa: E402

S1, S2, S3, S4, S5 = ("1" * 40, "2" * 40, "3" * 40, "4" * 40, "5" * 40)  # linear, S1 oldest
HISTORY = [S1, S2, S3, S4, S5]
LANES = ("regressions", "verify")


def ancestor(old, new):
    return old in HISTORY and new in HISTORY and HISTORY.index(old) <= HISTORY.index(new)


class Kill(Exception):
    pass


class Refs:
    """Fake git refs; ``kill_after`` raises once, simulating a worker death."""

    def __init__(self, **refs):
        self.refs, self.kill_after, self.creates = dict(refs), None, 0

    def _die(self, point):
        if self.kill_after == point:
            self.kill_after = None
            raise Kill(point)

    def get(self, name):
        return self.refs.get(name)

    def fast_forward(self, name, sha):
        self.refs[name] = sha
        self._die("ff")

    def create(self, name, sha):
        if name in self.refs:
            return False
        self.refs[name] = sha
        self.creates += 1
        self._die("candidate")
        return True


class Decisions(pc.DecisionStore):
    kill_after = None

    def put(self, decision):
        super().put(decision)
        if self.kill_after == "record":
            self.kill_after = None
            raise Kill("record")


class Sim:
    def __init__(self, tmp_path, test=S1, develop=S2):
        self.dir, self.refs, self.develop = tmp_path, Refs(test=test), develop
        self.decisions = Decisions(tmp_path / "decisions.json")
        self.tickets, self.published, self.closed = {}, [], []
        self.restart()

    def restart(self):
        """A new worker process: nothing in memory survives except the files."""
        self.state = ps.PromotionState(ps.FileStore(self.dir / "state.json"),
                                       publish=self.published.append, ticket=self._ticket)

    def _ticket(self, spec, existing):
        number = existing or 100 + len(self.tickets)
        self.tickets[number] = spec
        return number

    def verdict(self, results):
        return ld.promotion_verdict(LANES, {n: r for n, r in results.items()})

    def qualify(self, sha, version, results):
        """One judged cycle; returns the verdict. Red or blocked latches."""
        self.state.request(sha, version)
        verdict = self.verdict(results)
        if verdict != ld.PASS:
            lane = next(n for n in LANES if self.verdict({n: results.get(n)} if n in results else {}) != ld.PASS)
            kind = "test_failure" if verdict == ld.RED else "timeout"
            self.state.record_failure(sha, kind, lane)
        return verdict

    def promote(self, sha, version, previous_version, builds=None, kill=None):
        previous = self.refs.get("test")
        def release(s):
            out = self.state.release(s).resolved_ticket
            if kill == "release":
                raise Kill("release")
            return out
        self.refs.kill_after = kill if kill in ("ff", "candidate") else None
        self.decisions.kill_after = "record" if kill == "record" else None
        return pc.promote(pc.decide(sha, version, previous, previous_version), builds or {},
                          self.refs, self.decisions, ancestor, release)

    def resume(self, *args, **kw):
        self.restart()
        return self.promote(*args, **kw)


GREEN = {"regressions": ("success", True), "verify": ("success", True)}


# --------------------------------------------------------------- scenario 1

def test_green_patch_cycle_promotes_and_creates_no_candidate(tmp_path):
    sim = Sim(tmp_path)
    assert sim.qualify(S2, "2.7.5", GREEN) == ld.PASS
    out = sim.promote(S2, "2.7.5", "2.7.4")
    assert out.confirmed and sim.refs.refs == {"test": S2}
    assert sim.state.status()["state"] == "IDLE"
    plan = pc.reopen(out, S4)
    assert plan.admit == S4 and pc.reopen(out, S2).admit is None


# --------------------------------------------------------------- scenario 2

@pytest.mark.parametrize("kill", ["record", "ff", "candidate", "release"])
def test_major_replays_after_a_kill_at_each_step_and_converges(tmp_path, kill):
    sim = Sim(tmp_path)
    builds = {"linux": "success", "windows": "success"}
    sim.qualify(S2, "3.0.0", GREEN)
    with pytest.raises(Kill):
        sim.promote(S2, "3.0.0", "2.9.9", builds, kill=kill)
    out = sim.resume(S2, "3.0.0", "2.9.9", builds)
    assert out.confirmed and out.decision.previous_tip == S1  # the original decision, replayed
    assert sim.refs.refs == {"test": S2, "Candidate_3.0.0": S2}
    assert sim.refs.creates == 1
    assert sim.state.status()["state"] == "IDLE"
    again = sim.resume(S2, "3.0.0", "2.9.9", builds)  # and once more
    assert again.confirmed and sim.refs.creates == 1


def test_major_without_builds_moves_nothing(tmp_path):
    sim = Sim(tmp_path)
    sim.qualify(S2, "3.0.0", GREEN)
    out = sim.promote(S2, "3.0.0", "2.9.9", {"linux": "failure"})
    assert not out.confirmed and sim.refs.refs == {"test": S1}
    assert sim.state.status()["state"] == "RESERVED"


# --------------------------------------------------------------- scenario 3

def test_red_latch_survives_develop_and_restart_then_recovers(tmp_path):
    sim = Sim(tmp_path)
    red = {"regressions": ("failure", True), "verify": ("success", True)}
    assert sim.qualify(S2, "2.7.5", red) == ld.RED
    ticket = sim.state.status()["blocker"]["ticket"]
    assert ticket is not None and sim.refs.refs == {"test": S1}
    # develop moves and the worker restarts: still held, nothing admitted, one ticket.
    sim.state.observe_develop(S3, "2.7.6")
    sim.restart()
    sim.state.tick()
    assert sim.state.request(S3, "2.7.6").admitted is False
    assert sim.state.status()["state"] == "LATCHED" and len(sim.tickets) == 1
    # recovery attempt 1 (a fix at S3) fails: same ticket, back to the hold.
    latch = pc.latch_from_status(sim.state.status())
    adm = pc.admit_recovery(latch, pc.RecoveryRequest("fix", S3, "owner"), S4, ancestor)
    assert adm.early_lane == "regressions"
    sim.state.begin_recovery(S3, "2.7.6", "owner", "fix")
    sim.state.record_failure(S3, "test_failure", "verify")
    assert sim.state.status()["state"] == "LATCHED" and len(sim.tickets) == 1
    assert sim.state.status()["blocker"]["ticket"] == ticket
    # recovery attempt 2 (a newer fix at S4) succeeds: promotes S4, resolves, reopens on latest develop.
    latch = pc.latch_from_status(sim.state.status())
    with pytest.raises(pc.RecoveryRefused):  # the failed SHA cannot be re-run as a "fix"
        pc.admit_recovery(latch, pc.RecoveryRequest("fix", S3, "owner"), S5, ancestor)
    pc.admit_recovery(latch, pc.RecoveryRequest("fix", S4, "owner"), S5, ancestor)
    sim.state.begin_recovery(S4, "2.7.7", "owner", "fix")
    assert sim.verdict(GREEN) == ld.PASS
    out = sim.promote(S4, "2.7.7", "2.7.4")
    assert out.confirmed and out.resolved_ticket == ticket and sim.refs.refs == {"test": S4}
    assert pc.reopen(out, S5).admit == S5 and sim.state.status()["state"] == "IDLE"


# --------------------------------------------------------------- scenario 4

@pytest.mark.parametrize("results", [
    {"regressions": ("success", True), "verify": ("timed_out", False)},
    {"regressions": ("success", True), "verify": ("success", True, True)},
    {"regressions": ("success", True), "verify": ("cancelled", True)},
    {"regressions": ("success", True)},
])
def test_timed_out_or_missing_lane_never_promotes(tmp_path, results):
    sim = Sim(tmp_path)
    assert sim.qualify(S2, "2.7.5", results) == ld.BLOCKED
    assert sim.state.status()["state"] == "LATCHED" and sim.refs.refs == {"test": S1}
    with pytest.raises(pc.RecoveryRefused):
        pc.reopen(pc.Outcome(False, None), S4)
