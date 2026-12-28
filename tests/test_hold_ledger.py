"""Author-only integration refusals are remembered, backed off and reported (#8387)."""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from ci import hold_ledger as h
import integration_queue as iq
import queue_health as q

HEAD, OTHER = "a" * 40, "b" * 40
REASON = "test scopes removed from changed test files: test_x"


def test_same_head_and_reason_counts_up_and_a_new_head_resets(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    for i in range(3):
        entry = h.record(p, 7, HEAD, REASON, 1000.0 + i)
    assert entry["count"] == 3 and entry["since"] == 1000.0
    assert h.record(p, 7, OTHER, REASON, 2000.0)["count"] == 1
    assert h.record(p, 7, OTHER, "other reason", 2001.0)["count"] == 1


def test_backoff_starts_at_threshold_grows_and_is_capped(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    for i in range(h.THRESHOLD - 1):
        h.record(p, 7, HEAD, REASON, 100.0)
    assert h.suppressed(p, 7, HEAD, 100.0) is None  # below threshold: retry freely
    h.record(p, 7, HEAD, REASON, 100.0)
    assert h.suppressed(p, 7, HEAD, 100.0 + h.BACKOFF_BASE - 1)
    assert h.suppressed(p, 7, HEAD, 100.0 + h.BACKOFF_BASE) is None
    assert h.suppressed(p, 7, OTHER, 100.0) is None  # a push is always retried
    for _ in range(40):
        entry = h.record(p, 7, HEAD, REASON, 100.0)
    assert h.delay(entry) == h.BACKOFF_CAP


def test_owner_is_notified_once(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    for _ in range(h.THRESHOLD):
        entry = h.record(p, 7, HEAD, REASON, 5.0)
    assert h.needs_owner(entry) and HEAD in h.owner_comment(7, entry)
    h.mark_notified(p, 7, HEAD)
    assert not h.needs_owner(h.record(p, 7, HEAD, REASON, 6.0))


def test_bad_inputs_and_missing_state_are_ignored(tmp_path):
    assert h.record(None, 7, HEAD, REASON, 1.0) is None
    assert h.record(tmp_path / "x", 7, "nothex", REASON, 1.0) is None
    (tmp_path / "bad").write_text("[1]")
    assert h.load(tmp_path / "bad") == {} and h.suppressed(tmp_path / "bad", 7, HEAD, 1.0) is None


def test_queue_report_shows_the_real_reason_instead_of_not_established(tmp_path):
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    memo = tmp_path / "sc-integration-conflicts.json"
    memo.write_text("{}")
    for _ in range(h.THRESHOLD):
        h.record(tmp_path / h.HOLDS_NAME, 9, HEAD, REASON, now.timestamp() - 600)
    pr = {"number": 9, "created_at": "2026-12-19T00:00:00Z", "draft": False, "labels": [{"name": "sc-integration-ready"}],
          "head": {"ref": "sc/issue-9-x", "sha": HEAD, "repo": {"full_name": "gmanldn/smoothcast"}},
          "base": {"ref": "develop", "sha": OTHER}}
    out, _, _ = q._recovery_snapshot(lambda path: [pr] if "page=1" in path else [], now, memo)
    assert "needs owner fix x3" in out[1] and REASON in out[1] and "not established" not in out[1]


def test_report_reads_the_installed_coordinators_state_when_it_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "SERVICE_STATE_DIR", tmp_path)
    assert q._memo_path() != tmp_path / q.CONFLICTS_NAME  # absent: falls back to this checkout
    (tmp_path / q.CONFLICTS_NAME).write_text("{}")
    assert q._memo_path() == tmp_path / q.CONFLICTS_NAME


def _gh(log, conclusion="failure"):
    run = {"path": ".github/workflows/pr-identity.yml", "id": 5, "conclusion": "failure",
           "html_url": "https://example.invalid/run/5"}

    def gh(*args):
        if args[0] == "run":
            return log
        if args[1].endswith("/jobs"):
            return json.dumps({"jobs": [{"id": 9, "name": "Debt ratchets", "conclusion": conclusion}]})
        return json.dumps({"workflow_runs": [run]})

    return gh


def test_a_red_hosted_job_names_the_failing_ratchets():
    log = ("Debt ratchets\tstep\t2026-12-24T01:00:48.46Z NEW ratchet hit, holding the PR: "
           "tests/test_complexity_budget.py::test_budget\n")
    why = h.hosted_failure(_gh(log), "o/r", HEAD)
    assert why["tests"] == ["tests/test_complexity_budget.py::test_budget"]
    assert why["reason"] == "Debt ratchets failed: tests/test_complexity_budget.py::test_budget"
    cancelled = h.hosted_failure(_gh(log, "cancelled"), "o/r", HEAD)
    assert "gh run rerun 5 --failed" in cancelled["reason"]
    assert "did not succeed" in h.hosted_failure(lambda *a: "junk", "o/r", HEAD)["reason"]


def test_a_hosted_hold_is_told_once_with_commands_and_backs_off_at_once(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    hosted = {"tests": ["tests/test_complexity_budget.py::test_budget"], "url": "u"}
    entry = h.record(p, 7, HEAD, REASON, 100.0, hosted=hosted)
    assert h.needs_owner(entry) and h.suppressed(p, 7, HEAD, 101.0)
    body = h.owner_comment(7, entry, "sc/issue-12-abc")
    for step in (REASON, "agent.py start 12", "git fetch origin develop",
                 "pytest -q tests/test_complexity_budget.py", "agent.py recover 12", "agent.py ship"):
        assert step in body
    assert "--ff-only" not in body
    h.mark_notified(p, 7, HEAD)
    h.carry(p, 7, HEAD, OTHER)  # the coordinator merged develop into the same author head
    again = h.record(p, 7, OTHER, "a different list", 500.0, hosted=hosted)
    assert not h.needs_owner(again) and again["head"] == OTHER
    waits = [h.delay(again)]
    for _ in range(9):
        again = h.record(p, 7, OTHER, "a different list", 500.0, hosted=hosted)
        waits.append(h.delay(again))
    # Young holds retry within the hour; once the same source has failed the same way
    # HOSTED_SETTLED times the coordinator stops republishing it hourly (#10026).
    assert waits[:h.HOSTED_SETTLED - 1] == [300, 600, 1200] and max(waits[:h.HOSTED_SETTLED - 1]) <= h.HOSTED_CAP
    assert set(waits[h.HOSTED_SETTLED - 1:]) == {h.BACKOFF_CAP}
    assert h.suppressed(p, 7, OTHER, 500.0 + h.BACKOFF_CAP - 1) and not h.suppressed(p, 7, OTHER, 500.0 + h.BACKOFF_CAP)
    assert h.suppressed(p, 7, HEAD, 501.0) is None  # an author push is retried at once


def test_weak_test_findings_are_all_listed_with_their_own_check():
    log = "".join(f"Debt ratchets\tstep\t2026-12-24T01:00:48.46Z tests/test_a.py:{n}: [no-assertion] "
                  f"test_{n} never asserts\n" for n in (3, 9))
    why = h.hosted_failure(_gh(log), "o/r", HEAD)
    assert "test_3 never" in why["reason"] and "test_9 never" in why["reason"]
    body = h.owner_comment(7, {"head": HEAD, "reason": why["reason"], "hosted": why}, "sc/issue-12-a")
    assert "weak_test_delta.py --base" in body and "<failing tests>" not in body


def _oracle_refusal(tmp_path, monkeypatch):
    """A coordinator that refuses PR 42 for its visual delta, with fake GitHub, Git and clock."""
    sim = SimpleNamespace(now=1000.0, head=HEAD, prepared=0, comments=[], told=[],
                          ledger=tmp_path / h.HOLDS_NAME)
    sim.notices = lambda kind: [c for c in sim.comments if c[:2] == (kind, "comment")]
    memo = tmp_path / "sc-integration-conflicts.json"

    def prepare(*_args):
        sim.prepared += 1
        raise iq.VisualApprovalRequired(
            "visual acceptance oracle changed; owner approval required: " + "d" * 64)

    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)
    monkeypatch.delenv(iq.visual_approval.APPROVAL_ENV, raising=False)
    monkeypatch.setattr(iq, "_conflicts_path", lambda: memo)
    monkeypatch.setattr(iq.time, "time", lambda: sim.now)
    monkeypatch.setattr(iq, "require_lease", lambda _holder: None)
    monkeypatch.setattr(iq, "inspect", lambda _n: {"headRefName": "sc/issue-42-x", "headRefOid": sim.head})
    monkeypatch.setattr(iq, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(iq, "refresh_ticket", lambda *args: OTHER)
    monkeypatch.setattr(iq, "prepare", prepare)
    monkeypatch.setattr(iq, "gh", lambda *args: sim.comments.append(args))
    monkeypatch.setattr(iq.stuck_prs, "notify", lambda *args: sim.told.append(args))
    monkeypatch.setattr(iq, "git", lambda *args, **kwargs: pytest.fail("unexpected Git mutation"))

    def attempt(apply=True):
        with pytest.raises(iq.Refused) as refused:
            iq.integrate(42, apply, "holder")
        return type(refused.value)

    sim.attempt = attempt
    return sim


def test_a_visual_oracle_refusal_backs_off_and_comments_once_per_head(tmp_path, monkeypatch):
    sim = _oracle_refusal(tmp_path, monkeypatch)
    for _ in range(h.THRESHOLD):
        assert sim.attempt() is iq.VisualApprovalRequired
    for wait in (h.BACKOFF_BASE, 2 * h.BACKOFF_BASE):
        sim.now += wait - 1
        assert sim.attempt() is iq.Unchanged
        sim.now += 1
        assert sim.attempt() is iq.VisualApprovalRequired
    assert sim.prepared == h.THRESHOLD + 2 and len(sim.notices("pr")) == 1
    assert "does not grant approval" in sim.notices("pr")[0][-1]
    # The owner is told at once, once per head: on the desktop and on the ticket (#10026).
    assert sim.told == [("SmoothCast PR #42 needs your visual approval", "python3 scripts/approve_visual.py 42")]
    ticket = sim.notices("issue")
    assert len(ticket) == 1 and ticket[0][2] == "42" and "approve_visual.py 42" in ticket[0][-1]
    assert "do not adopt" in ticket[0][-1] and len(sim.comments) == 2
    sim.head = "c" * 40  # a push is retried at once and gets its own notice
    assert sim.attempt() is iq.VisualApprovalRequired
    assert len(sim.notices("pr")) == 2 and len(sim.told) == 2


def test_new_approval_configuration_retries_at_once_but_admits_nothing(tmp_path, monkeypatch):
    sim = _oracle_refusal(tmp_path, monkeypatch)
    for _ in range(h.THRESHOLD):
        sim.attempt()
    assert sim.attempt() is iq.Unchanged
    monkeypatch.setenv(iq.visual_approval.APPROVAL_ENV, "e" * 64)  # not this delta's digest
    assert sim.attempt() is iq.VisualApprovalRequired  # the real check ran and still refused
    assert sim.attempt() is iq.Unchanged
    assert len(sim.notices("pr")) == 1 and len(sim.told) == 1


def test_approving_a_test_retirement_lifts_its_hold_at_once(tmp_path, monkeypatch):
    ledger = tmp_path / h.HOLDS_NAME
    monkeypatch.setattr(iq, "_holds_path", lambda: ledger)
    monkeypatch.setattr(iq, "gh", lambda *args: None)
    monkeypatch.delenv(iq.RETIREMENT_ENV, raising=False)
    for _ in range(h.THRESHOLD):
        iq.note_hold(42, "test scopes removed", head=HEAD, retirements="")
    held = h.suppressed(ledger, 42, HEAD, iq.time.time())
    assert held and not iq.hold_lifted(held, HEAD)      # nothing approved yet: keep backing off
    monkeypatch.setenv(iq.RETIREMENT_ENV, "e" * 64)
    assert iq.hold_lifted(held, HEAD)                   # reconfigured: run the real check again
    h.carry(ledger, 42, HEAD, "c" * 40)                 # admitted and published
    assert h.load(ledger) == {}
    for _ in range(h.THRESHOLD):                        # any other author hold ignores the setting
        iq.note_hold(43, "unregistered browser suite", head=HEAD)
    assert not iq.hold_lifted(h.suppressed(ledger, 43, HEAD, iq.time.time()), HEAD)


def test_publishing_drops_the_visual_hold_and_a_dry_run_records_none(tmp_path, monkeypatch):
    sim = _oracle_refusal(tmp_path, monkeypatch)
    sim.attempt(apply=False)
    assert not sim.ledger.exists() and not sim.comments and not sim.told
    sim.attempt()
    h.carry(sim.ledger, 42, HEAD, "c" * 40)  # only reached once prepare() admits the head
    assert h.load(sim.ledger) == {}


def test_a_failed_pr_notice_tells_nobody_and_a_failed_desktop_notice_still_reaches_the_ticket(tmp_path, monkeypatch):
    sim = _oracle_refusal(tmp_path, monkeypatch)

    def refuse(*_args):
        raise iq.Refused("gh down")
    monkeypatch.setattr(iq, "gh", refuse)
    assert sim.attempt() is iq.VisualApprovalRequired
    assert not sim.told  # nothing durable was posted, so the next sweep tries the whole notice again

    def no_desktop(*_args):
        raise OSError("no notifier")
    monkeypatch.setattr(iq, "gh", lambda *args: sim.comments.append(args))
    monkeypatch.setattr(iq.stuck_prs, "notify", no_desktop)
    sim.head = "c" * 40
    assert sim.attempt() is iq.VisualApprovalRequired
    assert len(sim.notices("pr")) == 1 and len(sim.notices("issue")) == 1


def test_queue_report_names_the_prs_waiting_on_the_owner(tmp_path):
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    memo = tmp_path / "sc-integration-conflicts.json"
    memo.write_text("{}")
    ledger = tmp_path / h.HOLDS_NAME
    h.record(ledger, 9, HEAD, "visual acceptance oracle changed", now.timestamp() - 1200, approvals="")
    for _ in range(h.THRESHOLD):
        h.record(ledger, 11, HEAD, REASON, now.timestamp() - 600)
    h.record(ledger, 12, OTHER, "visual acceptance oracle changed", now.timestamp(), approvals="")  # an older push

    def pr(number):
        return {"number": number, "created_at": "2026-12-19T00:00:00Z", "draft": False,
                "labels": [{"name": "sc-integration-ready"}],
                "head": {"ref": f"sc/issue-{number}-x", "sha": HEAD, "repo": {"full_name": "gmanldn/smoothcast"}},
                "base": {"ref": "develop", "sha": OTHER}}
    out, _, _ = q._recovery_snapshot(lambda path: [pr(9), pr(11), pr(12)] if "page=1" in path else [], now, memo)
    assert "waiting on owner for 20 min: visual acceptance oracle changed" in out[1]
    assert "needs owner fix x3" in out[2] and "waiting on owner" not in out[2]
    assert out[-1] == "  needs the owner: #9 (python3 scripts/approve_visual.py <number>)"


def _sweeping(tmp_path, monkeypatch, refusal):
    """Drive the real sweep over one queued PR whose integration raises *refusal*."""
    sim = SimpleNamespace(comments=[], attempts=0, ledger=tmp_path / h.HOLDS_NAME, now=5000.0)
    memo = tmp_path / "memo.json"
    memo.write_text("{}")
    monkeypatch.setattr(iq, "_conflicts_path", lambda: memo)
    monkeypatch.setattr(iq, "_holds_path", lambda: sim.ledger)
    monkeypatch.setattr(iq, "pressure", lambda *a, **k: "")
    monkeypatch.setattr(iq, "gh", lambda *args: sim.comments.append(args))
    monkeypatch.setattr(iq.time, "time", lambda: sim.now)
    monkeypatch.setitem(iq._heads, 42, HEAD)
    monkeypatch.setitem(iq._branches, 42, "sc/issue-42-x")

    def integrate(number, apply, holder=None):
        if h.suppressed(sim.ledger, number, iq._heads[number], sim.now):
            raise iq.Unchanged("held")
        sim.attempts += 1
        raise refusal
    monkeypatch.setattr(iq, "integrate_with_retry", integrate)
    return sim


def test_a_source_refusal_reaches_the_pr_at_the_first_sweep_and_is_not_reprepared(tmp_path, monkeypatch):
    """#10172: these were printed on the coordinator host only, so the PR waited for ever unexplained."""
    why = "source history changes generated metadata: version or changelog. Rebuild the branch"
    sim = _sweeping(tmp_path, monkeypatch, iq.SourceRefused(why))
    iq.sweep(True, 5, rows=[42])
    assert sim.attempts == 1 and len(sim.comments) == 1
    body = sim.comments[0][-1]
    assert sim.comments[0][:3] == ("pr", "comment", "42")
    assert f"at source head `{HEAD}`: {why}." in body and "refused this head." in body
    sim.now += 60
    iq.sweep(True, 5, rows=[42])  # inside the backoff: no second prepare, no second notice
    assert sim.attempts == 1 and len(sim.comments) == 1
    monkeypatch.setitem(iq._heads, 42, OTHER)  # a push is retried and told at once
    iq.sweep(True, 5, rows=[42])
    assert sim.attempts == 2 and len(sim.comments) == 2 and OTHER in sim.comments[1][-1]


def test_a_transient_refusal_or_a_dry_run_tells_nobody(tmp_path, monkeypatch):
    sim = _sweeping(tmp_path, monkeypatch, iq.Refused("gh pr failed (1): 502"))
    iq.sweep(True, 5, rows=[42])
    assert sim.attempts == 1 and not sim.comments and not sim.ledger.exists()
    sim = _sweeping(tmp_path, monkeypatch, iq.SourceRefused("source has no remaining change"))
    iq.sweep(False, 5, rows=[42])
    assert sim.attempts == 1 and not sim.comments and not sim.ledger.exists()


def test_every_refusal_that_only_a_push_can_change_is_a_source_refusal():
    source = Path(iq.__file__).read_text(encoding="utf-8")
    plain = re.findall(r'raise Refused\("(source [^"]+|allocation is not single-parent|not an exact generated allocation)', source)
    assert not plain, plain
    assert source.count("raise SourceRefused(") == 7


@pytest.mark.parametrize("kind", ["history", "tree"])
def test_a_metadata_refusal_gets_rebuild_steps_and_other_refusals_keep_the_generic_ones(kind):
    entry = {"head": HEAD, "count": 1, "reason": f"source {kind} changes generated metadata: version or changelog. x"}
    body = h.owner_comment(7, entry, "sc/issue-12-abc")
    assert f"git push --force-with-lease=refs/heads/sc/issue-12-abc:{HEAD} origin HEAD:refs/heads/sc/issue-12-abc" in body
    assert "git merge origin/develop" not in body and "Never force-push" not in body
    other = h.owner_comment(7, {**entry, "reason": REASON}, "sc/issue-12-abc")
    assert "force-with-lease" not in other and "Never force-push" in other
    assert "a separate commit touching src/version.py or CHANGELOG.md is refused for good" in other
    unknown = h.owner_comment(7, entry)   # no branch known: still nothing a shell would redirect
    assert "<" not in "".join(line for line in unknown.splitlines() if line.startswith(("git push", "python3")))


def test_metadata_hold_reopens_once_after_coordinator_policy_update(tmp_path, monkeypatch):
    path = tmp_path / h.HOLDS_NAME
    reason = "source tree changes generated metadata: version or changelog. stale allocation"
    monkeypatch.setattr(h, "_METADATA_POLICY_ID", "a" * 64)
    old = h.record(path, 7, HEAD, reason, 10.0, certain=True)
    h.mark_notified(path, 7, HEAD)
    assert old["metadata_policy_id"] == "a" * 64
    assert h.suppressed(path, 7, HEAD, 11.0)
    monkeypatch.setattr(h, "_METADATA_POLICY_ID", "b" * 64)
    assert h.suppressed(path, 7, HEAD, 11.0) is None
    again = h.record(path, 7, HEAD, reason, 12.0, certain=True)
    assert again["metadata_policy_id"] == "b" * 64
    assert again["notified"] and again["count"] == 2 and again["since"] == 10.0
    assert h.suppressed(path, 7, HEAD, 13.0)


def test_legacy_metadata_hold_is_rechecked_but_other_holds_are_not(tmp_path, monkeypatch):
    path = tmp_path / h.HOLDS_NAME
    reason = "source tree changes generated metadata: version or changelog."
    monkeypatch.setattr(h, "_METADATA_POLICY_ID", "a" * 64)
    legacy = {"head": HEAD, "reason": reason, "count": 8, "since": 1.0, "last": 2.0, "certain": True}
    other = {"head": HEAD, "reason": "source history changes generated metadata: hand edit",
             "count": 8, "since": 1.0, "last": 2.0, "certain": True}
    h.store({"7": legacy, "8": other, "9": {**legacy, "approvals": ""},
             "10": {**legacy, "retirements": ""},
             "11": {**legacy, "hosted": {"tests": [], "url": ""}}}, path)
    assert h.suppressed(path, 7, HEAD, 3.0) is None
    assert all(h.suppressed(path, n, HEAD, 3.0) for n in (8, 9, 10, 11))
    monkeypatch.setattr(h, "_METADATA_POLICY_ID", None)
    assert h.suppressed(path, 7, HEAD, 3.0) == legacy
