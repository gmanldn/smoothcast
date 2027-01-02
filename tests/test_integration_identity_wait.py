"""In-place wait for the required check (#5536). No network, git or real sleeping.

The coordinator used to check the exact-head identity once, immediately after
publishing, and hand the head to the next sweep. These cases pin the bounded
wait that replaces it, and that every fence still runs after the wait.
"""
from __future__ import annotations

from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q

BASE, CANDIDATE, MERGED = "a" * 40, "b" * 40, "c" * 40


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        assert seconds > 0
        self.slept.append(seconds)
        self.now += seconds


def verdicts(monkeypatch, *sequence):
    seen = []

    def state(sha):
        assert sha == CANDIDATE
        seen.append(sha)
        return sequence[min(len(seen), len(sequence)) - 1]

    monkeypatch.setattr(q, "hosted_identity_state", state)
    return seen


# -- await_identity ----------------------------------------------------------------------
@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_a_terminal_verdict_returns_at_once_without_sleeping_or_side_work(monkeypatch, verdict):
    seen, clock = verdicts(monkeypatch, verdict), Clock()
    side = []
    assert q.await_identity(CANDIDATE, 90, lambda: side.append(1), clock=clock, sleep=clock.sleep) == verdict
    assert len(seen) == 1 and clock.slept == [] and side == []


def test_without_a_budget_the_single_observation_is_unchanged(monkeypatch):
    seen, clock = verdicts(monkeypatch, "pending", "pass"), Clock()
    assert q.await_identity(CANDIDATE, 0, lambda: pytest.fail("no side work"),
                            clock=clock, sleep=clock.sleep) == "pending"
    assert len(seen) == 1 and clock.slept == []


def test_pending_is_polled_until_the_check_passes(monkeypatch):
    seen, clock = verdicts(monkeypatch, "pending", "pending", "pass"), Clock()
    side = []
    assert q.await_identity(CANDIDATE, 90, lambda: side.append(1), clock=clock, sleep=clock.sleep) == "pass"
    assert side == [1], "advisory work runs once, in the dead time"
    # The initial pending observation does not sleep; each later pending poll gets one interval.
    assert clock.slept == [q.IDENTITY_POLL] * (len(seen) - 1)
    assert len(seen) in (2, 3)


def test_a_failure_seen_while_waiting_ends_the_wait(monkeypatch):
    verdicts(monkeypatch, "pending", "fail")
    clock = Clock()
    assert q.await_identity(CANDIDATE, 90, clock=clock, sleep=clock.sleep) == "fail"
    assert clock.slept == [q.IDENTITY_POLL]


def test_the_wait_is_bounded_and_then_reports_pending(monkeypatch):
    seen, clock = verdicts(monkeypatch, "pending"), Clock()
    assert q.await_identity(CANDIDATE, 10, clock=clock, sleep=clock.sleep) == "pending"
    assert sum(clock.slept) == pytest.approx(10) and max(clock.slept) <= max(q.IDENTITY_POLL_STEPS)
    assert len(seen) == 1 + len(clock.slept)


def _calls_until(monkeypatch, steps, ready_at, steps_cfg):
    """Hosted-state reads used until a verdict that appears *ready_at* seconds in."""
    clock = Clock()
    reads = []

    def state(candidate):
        reads.append(clock())
        return "pass" if clock() >= ready_at else "pending"

    monkeypatch.setattr(q, "hosted_identity_state", state)
    monkeypatch.setattr(q, "IDENTITY_POLL_STEPS", steps_cfg)
    verdict = q.await_identity(CANDIDATE, 90, clock=clock, sleep=clock.sleep)
    return verdict, len(reads), clock.now


def test_backoff_cuts_calls_per_integrated_pr_for_a_small_added_delay(monkeypatch):
    fixed = (3.0,)  # the previous fixed 3 s cadence
    steps = q.IDENTITY_POLL_STEPS
    for ready in (10, 30, 60, 85):
        v0, calls_old, t_old = _calls_until(monkeypatch, None, ready, fixed)
        v1, calls_new, t_new = _calls_until(monkeypatch, None, ready, steps)
        assert v0 == v1 == "pass"
        assert calls_new <= calls_old
        assert t_new - ready <= max(steps) + 1e-9, "added delay bounded by the last step"
    _, old60, _ = _calls_until(monkeypatch, None, 60, fixed)
    _, new60, _ = _calls_until(monkeypatch, None, 60, steps)
    assert new60 <= old60 * 0.7, (old60, new60)


def test_backoff_never_changes_what_counts_as_a_pass(monkeypatch):
    verdicts(monkeypatch, "pending", "pending", "pending", "pending", "fail")
    clock = Clock()
    assert q.await_identity(CANDIDATE, 90, clock=clock, sleep=clock.sleep) == "fail"
    assert clock.slept == list(q.IDENTITY_POLL_STEPS[:4])


def test_slow_or_broken_advisory_work_cannot_decide_or_extend_the_wait(monkeypatch):
    verdicts(monkeypatch, "pending", "pending")
    clock = Clock()

    def slow():
        clock.now += 500
        raise RuntimeError("lookahead exploded")

    assert q.await_identity(CANDIDATE, 90, slow, clock=clock, sleep=clock.sleep) == "pending"
    assert clock.slept == [], "the budget started before the side work"


@pytest.mark.parametrize("advisory_elapsed,expected", [(0, [0, 2]), (1, [0, 2]), (3, [0, 3])])
def test_pending_reads_are_coalesced_without_delaying_the_first_due_poll(
        monkeypatch, advisory_elapsed, expected):
    clock = Clock()
    reads = []

    def state(sha):
        assert sha == CANDIDATE
        reads.append(clock())
        return "pending" if len(reads) == 1 else "pass"

    monkeypatch.setattr(q, "hosted_identity_state", state)

    def advisory():
        clock.now += advisory_elapsed

    assert q.await_identity(CANDIDATE, 90, advisory, clock=clock, sleep=clock.sleep) == "pass"
    assert reads == expected


def test_short_budget_observes_once_at_deadline_without_duplicate_read(monkeypatch):
    clock = Clock()
    seen = verdicts(monkeypatch, "pending")
    assert q.await_identity(CANDIDATE, 0.25, clock=clock, sleep=clock.sleep) == "pending"
    assert len(seen) == 2 and clock.slept == [0.25]


# -- integrate ---------------------------------------------------------------------------
@pytest.fixture
def lane(monkeypatch):
    calls = []
    monkeypatch.setattr(q, "require_lease", lambda holder: calls.append("lease"))
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-7-x", "headRefOid": CANDIDATE})
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: BASE)
    monkeypatch.setattr(q, "remote_base", lambda: calls.append("base") or BASE)
    monkeypatch.setattr(q, "prepare", lambda *args: CANDIDATE)
    monkeypatch.setattr(q, "refresh", lambda: MERGED)
    monkeypatch.setattr(q, "exact_merge_readback", lambda b, c, d: (b, c, d) == (BASE, CANDIDATE, MERGED))
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: None)  # advisory audit; spawns a process
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)
    monkeypatch.setattr(q.time, "sleep", lambda seconds: calls.append(("sleep", seconds)))
    return calls


def test_service_mode_merges_in_the_same_pass_once_the_check_passes(monkeypatch, lane):
    verdicts(monkeypatch, "pending", "pass")
    monkeypatch.setattr(q, "gh", lambda *args: lane.append(args[:2] + args[-2:]))
    side = []
    assert q.integrate(7, True, "holder", wait=90, while_waiting=lambda: side.append(1)) is True
    assert side == [1]
    merge = lane.index(("pr", "merge", "--match-head-commit", CANDIDATE))
    # The base and lease fences run after the wait and before the exact-head merge.
    assert lane[merge - 2:merge] == ["base", "lease"]
    # Real elapsed time can be slightly shorter than the full poll interval.
    assert any(isinstance(e, tuple) and e[0] == "sleep" and e[1] == pytest.approx(q.IDENTITY_POLL, abs=0.5)
               for e in lane[:merge])


def test_review_audit_overlaps_identity_wait_after_publication(monkeypatch, lane):
    events = []
    candidate = "d" * 40
    published = {"head": CANDIDATE}

    def inspect(_number):
        events.append(("inspect", published["head"]))
        return {"headRefName": "sc/issue-7-x", "headRefOid": published["head"], "body": "impact"}

    monkeypatch.setattr(q, "inspect", inspect)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "exact_merge_readback",
                        lambda base, head, current: (base, head, current) == (BASE, candidate, MERGED))

    def git(*args):
        assert args[0] == "push"
        events.append(("publish", candidate))
        published["head"] = candidate

    monkeypatch.setattr(q, "git", git)

    states = iter(["pending", "pass"])

    def identity(sha):
        assert sha == candidate
        events.append("identity")
        return next(states)

    monkeypatch.setattr(q, "hosted_identity_state", identity)
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: events.append("audit"))
    monkeypatch.setattr(q.review_handoff, "report_test_impact",
                        lambda number, head, body: events.append(("impact", number, head, body)))
    monkeypatch.setattr(q, "gh", lambda *args: events.append("merge"))

    assert q.integrate(7, True, "holder", wait=90,
                       while_waiting=lambda: events.append("lookahead")) is True

    publish_at = events.index(("publish", candidate))
    impact_event = ("impact", 7, CANDIDATE, "impact")
    impact_at = events.index(impact_event)
    audit_at = events.index("audit")
    check_at = [i for i, event in enumerate(events) if event == "identity"]
    assert events.count("audit") == 1
    assert events.count(impact_event) == 1
    # Read-only audit and lookahead can now overlap; all complete before mutation.
    assert publish_at < check_at[0] < impact_at < audit_at < events.index("merge")
    assert check_at[0] < events.index("lookahead") < check_at[1] < events.index("merge")


@pytest.mark.parametrize("terminal", ["pass", "fail", "exception"])
def test_review_worker_overlaps_poll_and_joins_before_exit(monkeypatch, lane, terminal):
    started, polled, finished = (threading.Event() for _ in range(3))
    observations = []

    def audit(*_args):
        started.set()
        observations.append(polled.wait(2))
        finished.set()

    def identity(sha):
        assert sha == CANDIDATE
        if not observations and not polled.is_set() and not started.is_set():
            return "pending"
        polled.set()
        if terminal == "exception":
            raise q.LeaseLost("test exceptional exit")
        return terminal

    def lookahead():
        assert started.wait(2)

    def merge(*_args):
        assert finished.is_set()
        observations.append("merge")

    monkeypatch.setattr(q.review_handoff, "report", audit)
    monkeypatch.setattr(q, "hosted_identity_state", identity)
    monkeypatch.setattr(q, "gh", merge)
    if terminal == "pass":
        assert q.integrate(7, True, "holder", wait=90, while_waiting=lookahead)
        assert observations == [True, "merge"]
    else:
        with pytest.raises(q.Refused):
            q.integrate(7, True, "holder", wait=90, while_waiting=lookahead)
        assert observations == [True]
    assert finished.is_set(), "worker must not outlive integration"


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_review_audit_still_runs_for_an_immediate_identity_verdict(monkeypatch, lane, verdict):
    events = []
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: events.append("audit"))
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: events.append("impact"))
    monkeypatch.setattr(q, "hosted_identity_state", lambda _sha: events.append("identity") or verdict)
    monkeypatch.setattr(q, "gh", lambda *args: events.append("merge"))

    if verdict == "pass":
        assert q.integrate(7, True, "holder", wait=90) is True
        assert events == ["identity", "impact", "audit", "merge"]
    else:
        with pytest.raises(q.Refused, match="hosted identity"):
            q.integrate(7, True, "holder", wait=90)
        assert events == ["identity", "impact", "audit"]


def test_review_audit_runs_for_a_zero_budget_pending_identity(monkeypatch, lane):
    events = []
    verdicts(monkeypatch, "pending")
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: events.append("audit"))
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: events.append("impact"))

    assert q.integrate(7, True, "holder", wait=0,
                       while_waiting=lambda: pytest.fail("no wait work without a budget")) is False
    assert events == ["impact", "audit"]


def test_review_audit_error_is_reported_without_becoming_a_gate(monkeypatch, lane, capsys):
    verdicts(monkeypatch, "pass")

    def broken_audit(*_args):
        raise RuntimeError("scanner failed")

    monkeypatch.setattr(q.review_handoff, "report", broken_audit)
    monkeypatch.setattr(q, "gh", lambda *args: lane.append(args[:2] + args[-2:]))

    assert q.integrate(7, True, "holder", wait=90) is True
    assert "Granite review" in capsys.readouterr().out
    assert any(call[:2] == ("pr", "merge") for call in lane if isinstance(call, tuple))


def test_test_impact_audit_error_is_reported_without_becoming_a_gate(monkeypatch, lane, capsys):
    verdicts(monkeypatch, "pass")

    def broken_audit(*_args):
        raise RuntimeError("validator failed")

    monkeypatch.setattr(q.review_handoff, "report_test_impact", broken_audit)
    monkeypatch.setattr(q, "gh", lambda *args: lane.append(args[:2] + args[-2:]))

    assert q.integrate(7, True, "holder", wait=90) is True
    assert "test-impact audit" in capsys.readouterr().out
    assert any(call[:2] == ("pr", "merge") for call in lane if isinstance(call, tuple))


def test_one_shot_callers_still_hand_a_pending_head_to_the_next_sweep(monkeypatch, lane):
    verdicts(monkeypatch, "pending", "pass")
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge attempt"))
    assert q.integrate(7, True, "holder") is False
    assert not [c for c in lane if isinstance(c, tuple) and c[0] == "sleep"]


def test_a_failed_identity_seen_while_waiting_never_merges(monkeypatch, lane):
    verdicts(monkeypatch, "pending", "fail")
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge attempt"))
    with pytest.raises(q.Refused, match="hosted identity"):
        q.integrate(7, True, "holder", wait=90)


def test_develop_advancing_during_the_wait_is_still_a_stale_base(monkeypatch, lane):
    verdicts(monkeypatch, "pending", "pass")
    monkeypatch.setattr(q, "remote_base", lambda: MERGED)
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge attempt"))
    with pytest.raises(q.StaleBase):
        q.integrate(7, True, "holder", wait=90)


def test_a_lease_lost_during_the_wait_stops_before_the_merge(monkeypatch, lane):
    verdicts(monkeypatch, "pending", "pass")
    state = {"waited": False}

    def lease(holder):
        if state["waited"]:
            raise q.LeaseLost("another machine holds the lease")

    monkeypatch.setattr(q, "require_lease", lease)
    monkeypatch.setattr(q.time, "sleep", lambda seconds: state.update(waited=True))
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge attempt"))
    with pytest.raises(q.LeaseLost):
        q.integrate(7, True, "holder", wait=90)


def _refusing(monkeypatch, lane, refusals):
    attempts = []

    def gh(*args):
        attempts.append(args)
        if len(attempts) <= refusals:
            raise q.Refused("gh pr failed (1): not mergeable yet")

    monkeypatch.setattr(q, "gh", gh)
    monkeypatch.setattr(q, "refresh", lambda: BASE if len(attempts) <= refusals else MERGED)
    monkeypatch.setattr(q, "required_check_failures", lambda *args: [])
    return attempts


def test_a_merge_refused_while_github_settles_is_asked_again_in_place(monkeypatch, lane, capsys):
    verdicts(monkeypatch, "pass")
    attempts = _refusing(monkeypatch, lane, refusals=2)
    assert q.integrate(7, True, "holder", wait=90) is True
    assert len(attempts) == 3 and all(a[-2:] == ("--match-head-commit", CANDIDATE) for a in attempts)
    assert lane.count(("sleep", q.MERGE_SETTLE_POLL)) == 2
    assert lane.count("lease") >= 4, "the lease is re-read before every repeated merge request"
    assert "waiting for merge eligibility" not in capsys.readouterr().out


def test_settling_is_bounded_and_then_retains_the_head_as_before(monkeypatch, lane, capsys):
    verdicts(monkeypatch, "pass")
    attempts = _refusing(monkeypatch, lane, refusals=99)
    assert q.integrate(7, True, "holder", wait=90) is False
    assert len(attempts) == 1 + q.MERGE_SETTLE_TRIES
    assert "waiting for merge eligibility; retained " + CANDIDATE[:12] in capsys.readouterr().out


def test_one_shot_callers_ask_for_the_merge_exactly_once(monkeypatch, lane):
    verdicts(monkeypatch, "pass")
    attempts = _refusing(monkeypatch, lane, refusals=99)
    assert q.integrate(7, True, "holder") is False
    assert len(attempts) == 1 and ("sleep", q.MERGE_SETTLE_POLL) not in lane


def test_a_failed_required_check_is_never_retried(monkeypatch, lane):
    verdicts(monkeypatch, "pass")
    attempts = _refusing(monkeypatch, lane, refusals=99)
    monkeypatch.setattr(q, "required_check_failures", lambda *args: ["Fresh develop and release identity"])
    with pytest.raises(q.Refused, match="terminal required checks failed"):
        q.integrate(7, True, "holder", wait=90)
    assert len(attempts) == 1


# -- sweep and service wiring ------------------------------------------------------------
def test_sweep_passes_the_wait_and_the_younger_rows_to_the_lookahead(monkeypatch):
    seen = []

    def integrate(number, apply, holder=None, **extra):
        seen.append((number, extra.get("wait")))
        extra["while_waiting"]()
        return True

    looked = []
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "integrate", integrate)
    monkeypatch.setattr(q, "preflight_waiting", lambda rows: looked.append(list(rows)))
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    assert q.sweep(True, 20, "holder", rows=[1, 2, 3], wait=90)
    assert seen == [(1, 90), (2, 90), (3, 90)]
    assert looked == [[2, 3], [3], []]


def test_sweep_without_a_wait_calls_integrate_exactly_as_before(monkeypatch):
    seen = []
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "integrate", lambda *args, **extra: seen.append((args, extra)) or True)
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    assert q.sweep(True, 20, "holder", rows=[1])
    assert q.sweep(False, 20, None, rows=[1], wait=90)
    assert seen == [((1, True, "holder"), {}), ((1, False, None), {})]


def test_only_the_watching_service_waits():
    source = Path(q.__file__).read_text(encoding="utf-8")
    assert "wait=IDENTITY_WAIT if args.watch else 0.0" in source
    assert 0 < q.IDENTITY_POLL <= 5 and 30 <= q.IDENTITY_WAIT <= 100
    # The in-place wait stays inside one lease lifetime; the lease is re-read afterwards anyway.
    assert q.IDENTITY_WAIT < q.LEASE_TTL


# -- publication readback (#5551) --------------------------------------------------------
HEAD = "d" * 40


def _publishing(monkeypatch, lane, heads):
    """A source head that needs a candidate; the PR API reports *heads* in turn."""
    seen = []

    def inspect(number):
        seen.append(number)
        return {"headRefName": "sc/issue-7-x", "headRefOid": heads[min(len(seen), len(heads)) - 1]}

    monkeypatch.setattr(q, "inspect", inspect)
    monkeypatch.setattr(q, "git", lambda *args, **kw: lane.append(("git", args[0])))
    monkeypatch.setattr(q, "gh", lambda *args: lane.append(args[:2] + args[-2:]))
    return seen


def test_service_mode_polls_a_lagging_publication_readback_and_merges_in_the_same_pass(monkeypatch, lane, capsys):
    verdicts(monkeypatch, "pass")
    # admission, pre-publication check, then two stale readbacks before the new head shows.
    _publishing(monkeypatch, lane, [HEAD, HEAD, HEAD, HEAD, CANDIDATE])
    assert q.integrate(7, True, "holder", wait=90) is True
    assert lane.count(("sleep", q.PUBLISH_SETTLE_POLL)) == 2
    assert ("git", "push") in lane and ("pr", "merge", "--match-head-commit", CANDIDATE) in lane
    assert lane.index(("git", "push")) < lane.index(("pr", "merge", "--match-head-commit", CANDIDATE))
    assert "waiting for publication readback" not in capsys.readouterr().out


def test_readback_polling_is_bounded_and_then_retains_the_head_as_before(monkeypatch, lane, capsys):
    verdicts(monkeypatch, "pass")
    _publishing(monkeypatch, lane, [HEAD])
    assert q.integrate(7, True, "holder", wait=90) is False
    assert lane.count(("sleep", q.PUBLISH_SETTLE_POLL)) == q.PUBLISH_SETTLE_TRIES
    assert ("pr", "merge", "--match-head-commit", CANDIDATE) not in lane
    assert "waiting for publication readback; retained " + CANDIDATE[:12] in capsys.readouterr().out


def test_one_shot_callers_do_not_poll_the_readback(monkeypatch, lane):
    verdicts(monkeypatch, "pass")
    _publishing(monkeypatch, lane, [HEAD])
    assert q.integrate(7, True, "holder") is False
    assert not [c for c in lane if isinstance(c, tuple) and c[0] == "sleep"]


def test_a_foreign_head_seen_while_polling_is_still_refused(monkeypatch, lane):
    verdicts(monkeypatch, "pass")
    _publishing(monkeypatch, lane, [HEAD, HEAD, HEAD, "e" * 40])
    with pytest.raises(q.Refused, match="PR head changed before merge"):
        q.integrate(7, True, "holder", wait=90)
    assert ("pr", "merge", "--match-head-commit", CANDIDATE) not in lane


def test_an_already_allocated_head_is_never_polled(monkeypatch, lane):
    verdicts(monkeypatch, "pass")
    monkeypatch.setattr(q, "gh", lambda *args: lane.append(args[:2] + args[-2:]))
    assert q.integrate(7, True, "holder", wait=90) is True   # lane fixture: head is the candidate
    assert ("sleep", q.PUBLISH_SETTLE_POLL) not in lane


def test_a_red_hosted_check_is_explained_once_and_not_retried_at_once(monkeypatch, lane, tmp_path):
    comments = []
    monkeypatch.setattr(q, "_holds_path", lambda: tmp_path / q.hold_ledger.HOLDS_NAME)
    monkeypatch.setattr(q.hold_ledger, "hosted_failure",
                        lambda *args: {"reason": "Debt ratchets failed: x", "tests": [], "url": "u"})
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: None)
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)
    monkeypatch.setattr(q, "hosted_identity_state", lambda _sha: "fail")
    monkeypatch.setattr(q, "gh", lambda *args: comments.append(args))

    with pytest.raises(q.Refused, match="Debt ratchets failed"):
        q.integrate(7, True, "holder", wait=90)
    with pytest.raises(q.Unchanged, match="backing off"):
        q.integrate(7, True, "holder", wait=90)

    assert [c[:2] for c in comments] == [("pr", "comment")]
    assert "agent.py start 7" in comments[0][-1]


def test_required_failure_persists_hold_and_waits_for_proven_recovery(monkeypatch, lane, tmp_path):
    path = tmp_path / q.hold_ledger.HOLDS_NAME
    monkeypatch.setattr(q, "_holds_path", lambda: path)
    verdicts(monkeypatch, "pass")
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("pr", "merge"):
            raise q.Refused("merge denied")

    monkeypatch.setattr(q, "gh", gh)
    monkeypatch.setattr(q, "refresh", lambda: BASE)
    monkeypatch.setattr(q, "required_check_failures", lambda *args: ["mandatory lint"])
    with pytest.raises(q.Refused, match="mandatory lint"):
        q.integrate(7, True, "holder")
    entry = q.hold_ledger.load(path)["7"]
    assert entry["head"] == CANDIDATE
    assert entry["hosted"]["required"] is True
    assert entry["hosted"]["tests"] == ["mandatory lint"]

    for observed in (None, ["mandatory lint"]):
        monkeypatch.setattr(q, "required_check_result", lambda *args, observed=observed: observed)
        with pytest.raises(q.Unchanged, match="backing off"):
            q.integrate(7, True, "holder")
    assert [a[:2] for a in calls] == [("pr", "merge"), ("pr", "comment")]
    monkeypatch.setattr(q, "required_check_result", lambda *args: [])
    assert q.hold_lifted(entry, CANDIDATE, number=7)


def test_unknown_identity_observation_does_not_lift_hosted_hold(monkeypatch):
    for state in ("pending", "fail", "pass"):
        monkeypatch.setattr(q, "hosted_identity_state", lambda _, state=state: state)
        assert q.hold_lifted({"hosted": {}}, CANDIDATE) == (state == "pass")


def test_required_check_result_distinguishes_pending_from_green_and_fences_head(monkeypatch):
    import json
    import subprocess

    for bucket, changed, expected in (("pending", False, None), ("pass", True, None),
                                      ("pass", False, []), ("fail", False, ["lint"])):
        heads = iter((CANDIDATE, BASE if changed else CANDIDATE))
        monkeypatch.setattr(q, "inspect", lambda _: {"headRefOid": next(heads)})
        monkeypatch.setattr(q.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
            a, 0, json.dumps([{"name": "lint", "bucket": bucket}]), ""))
        assert q.required_check_result(7, CANDIDATE) == expected
