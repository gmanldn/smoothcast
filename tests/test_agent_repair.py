"""Offline recovery eligibility: only exact, authorised, original delivery."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_repair as repair

HEAD = "a" * 40
BRANCH = "sc/issue-42-repair"
REQUEST = repair.Request(100, HEAD, ("src/a.py",))


def test_read_requests_is_bounded_and_rejects_malformed_paths(tmp_path):
    memo = tmp_path / "memo.json"
    memo.write_text(json.dumps({
        "100": {"head": HEAD, "paths": ["src/a.py", "src/a.py"]},
        "101": {"head": HEAD, "paths": ["../outside"]},
        "102": {"head": HEAD, "paths": ["src/a.py\nother"]},
        "103": {"head": "bad", "paths": ["src/a.py"]},
        "104": {"head": HEAD, "paths": ["/absolute"]},
        "105": {"head": HEAD, "paths": ["src/a.py"] * 33},
    }))
    assert repair.read_requests(memo) == {100: REQUEST}
    memo.write_text("{")
    assert repair.read_requests(memo) == {}
    memo.write_text(" " * 1_000_001)
    assert repair.read_requests(memo) == {}
    assert repair.read_requests(tmp_path / "missing") == {}


def test_journal_requires_exact_queued_original_and_never_reassigns_same_head():
    receipt = {"queued": True, "pr": 100, "sha": HEAD}
    prior = {"issue": 42, "branch": BRANCH, "pending_pr": receipt}
    assert repair.journal_matches(prior, 42, BRANCH, REQUEST)
    assert not repair.journal_matches({**prior, "conflict_repair_head": HEAD}, 42, BRANCH, REQUEST)
    assert not repair.journal_matches({**prior, "pending_push": {}}, 42, BRANCH, REQUEST)
    assert not repair.journal_matches({**prior, "pending_handover": {}}, 42, BRANCH, REQUEST)
    assert not repair.journal_matches({**prior, "branch": "other"}, 42, BRANCH, REQUEST)
    for change in ({"sha": "b" * 40}, {"pr": 101}, {"queued": False}, {"merge_sha": HEAD}):
        assert not repair.journal_matches({**prior, "pending_pr": {**receipt, **change}},
                                          42, BRANCH, REQUEST)


@pytest.mark.parametrize("change", [
    {"headRefOid": "b" * 40}, {"headRefName": "another"}, {"number": 101},
    {"baseRefName": "main"}, {"state": "MERGED"}, {"isCrossRepository": True},
    {"isDraft": True}, {"autoMergeRequest": {}}, {"labels": []},
])
def test_current_pr_rejects_every_changed_authority(change):
    row = {"number": 100, "headRefName": BRANCH, "headRefOid": HEAD,
           "baseRefName": "develop", "state": "OPEN", "isCrossRepository": False,
           "isDraft": False, "autoMergeRequest": None,
           "labels": [{"name": "sc-integration-ready"}]}
    assert repair.pr_matches(row, BRANCH, REQUEST)
    assert not repair.pr_matches({**row, **change}, BRANCH, REQUEST)
    row.pop("autoMergeRequest")
    assert not repair.pr_matches(row, BRANCH, REQUEST)


def held_row(number=100, branch=BRANCH, **over):
    return {"number": number, "headRefName": branch, "headRefOid": HEAD,
            "baseRefName": "develop", "state": "OPEN", "isCrossRepository": False,
            "isDraft": False, "autoMergeRequest": None,
            "labels": [{"name": "sc-integration-ready"}],
            "statusCheckRollup": [{"conclusion": "FAILURE"}], **over}


def test_held_dispatch_selects_oldest_exact_red_ready_prs():
    rows = [held_row(n, f"sc/issue-{n}-repair") for n in range(120, 100, -1)]
    rows += [held_row(1, "sc/issue-1-a", isDraft=True),
             held_row(2, "sc/issue-2-a", isCrossRepository=True),
             held_row(3, "sc/issue-3-a", statusCheckRollup=[{"conclusion": "SUCCESS"}]),
             held_row(4, "sc/issue-4-a", labels=[]),
             held_row(5, "sc/issue-5-a", autoMergeRequest={}),
             held_row(6, "sc/issue-6-a", headRefOid="bad")]
    assert [c[1] for c in repair.held_candidates(rows, now=0)] == list(range(101, 109))
    assert repair.held_candidates([held_row(1), held_row(2)]) == []


def handback(pr=100, head=HEAD, minutes=35, association="OWNER"):
    return {"author_association": association,
            "body": f"PR #{pr} has been held for {minutes} min at `{head}` on a fix only its author can make: red\n\n"
                    "Handed back: any agent may adopt it."}


def test_only_trusted_current_handback_is_adoptable():
    assert repair.handed_back([handback()], 100, HEAD)
    for comment in (handback(pr=99), handback(head="b" * 40), handback(minutes=29),
                    handback(association="NONE"), handback(association=None),
                    {"author_association": "OWNER", "body": "needs visual approval"}):
        assert not repair.handed_back([comment], 100, HEAD)


def test_dispatch_refuses_live_author_and_prioritises_next_repair(monkeypatch):
    from types import SimpleNamespace
    import argparse
    import agent_adopt
    rows = [held_row(100), held_row(101, "sc/issue-43-repair")]
    fake = SimpleNamespace(queue_json=lambda *a: rows, argparse=argparse,
                           td=SimpleNamespace(DigestError=ValueError),
                           issue_comments=lambda n: [handback(pr=100 if n == 42 else 101)])
    def inspect(_agent, n, *, expected):
        if n == 42:
            raise agent_adopt.Refused("live claim")
        return expected
    picked = []
    monkeypatch.setattr(agent_adopt, "inspect", inspect)
    monkeypatch.setattr(agent_adopt, "run", lambda a, args: picked.append(args) or 3)
    assert repair.start_held_repair(fake) == 3
    assert len(picked) == 1 and picked[0].number == 43
    assert picked[0].expected_repair == (101, "sc/issue-43-repair", HEAD)
    fake.issue_comments = lambda _n: []
    assert repair.start_held_repair(fake) is None and len(picked) == 1


def test_source_only_candidates_require_no_pending_checks_and_unique_ticket():
    empty = held_row(101, "sc/issue-101-repair", statusCheckRollup=[])
    success = held_row(102, "sc/issue-102-repair", statusCheckRollup=[
        {"status": "COMPLETED", "conclusion": "SUCCESS"}])
    pending = held_row(103, "sc/issue-103-repair", statusCheckRollup=[
        {"status": "IN_PROGRESS", "conclusion": None}])
    draft = held_row(104, "sc/issue-104-repair", statusCheckRollup=[], isDraft=True)
    assert [c[1] for c in repair.source_candidates([empty, success, pending, draft], now=0)] == [101, 102]
    assert repair.source_candidates([empty, held_row(105, "sc/issue-101-other")], now=0) == []
    rows = [held_row(n, f"sc/issue-{n}-repair", statusCheckRollup=[]) for n in range(110, 117)]
    seen = {c[1] for minute in range(7) for c in repair.source_candidates(rows, now=minute*60)}
    assert seen == set(range(110, 117))


def test_source_only_handback_requires_specific_trusted_exact_head_refusal():
    source = handback()
    source["body"] = source["body"].replace(": red", ": invalid test source: tests/test_x.py")
    assert repair.handed_back([source], 100, HEAD, source_only=True)
    assert not repair.handed_back([handback()], 100, HEAD, source_only=True)
    assert not repair.handed_back([{**source, "author_association": "NONE"}], 100, HEAD, source_only=True)
    assert not repair.handed_back([source], 100, "b" * 40, source_only=True)


def test_dispatch_recovers_prepublication_source_hold_within_existing_budget(monkeypatch):
    from types import SimpleNamespace
    import argparse
    import agent_adopt

    source = held_row(100, statusCheckRollup=[])
    rows = [source] + [held_row(n, f"sc/issue-{n}-repair") for n in range(101, 120)]
    comment = handback()
    comment["body"] = comment["body"].replace(": red", ": invalid test source: tests/test_x.py")
    probes, picked = [], []

    def comments(ticket):
        probes.append(ticket)
        return [comment] if ticket == 42 else []

    fake = SimpleNamespace(queue_json=lambda *a: rows, argparse=argparse,
                           td=SimpleNamespace(DigestError=ValueError), issue_comments=comments)
    monkeypatch.setattr(agent_adopt, "inspect", lambda *_a, expected: expected)
    monkeypatch.setattr(agent_adopt, "run", lambda a, args: picked.append(args) or 0)
    assert repair.start_held_repair(fake) == 0
    assert picked[0].expected_repair == (100, BRANCH, HEAD)
    assert len(probes) == 1
    probes.clear()
    comment["body"] = handback()["body"]  # generic hold is not sufficient for a green PR
    assert repair.start_held_repair(fake) is None
    assert len(probes) == 8 and len(picked) == 1


def test_uncertain_adoption_does_not_fall_through_to_another_ticket(monkeypatch):
    from types import SimpleNamespace
    import argparse
    import agent_adopt

    fake = SimpleNamespace(queue_json=lambda *a: [held_row()],
                           argparse=argparse, td=SimpleNamespace(DigestError=ValueError),
                           issue_comments=lambda _n: [handback()])
    monkeypatch.setattr(agent_adopt, "inspect", lambda *_a, expected: expected)

    def uncertain(*_a):
        raise OSError("claim outcome unknown")

    monkeypatch.setattr(agent_adopt, "run", uncertain)
    with pytest.raises(OSError, match="claim outcome unknown"):
        repair.start_held_repair(fake)


def test_held_discovery_rotates_tail_without_sacrificing_oldest_or_budget():
    rows = [held_row(n, f"sc/issue-{n}-repair") for n in range(100, 117)]
    seen = set()
    for minute in range(13):
        selected = repair.held_candidates(list(reversed(rows)), now=minute * 60)
        numbers = [item[1] for item in selected]
        assert numbers[:4] == [100, 101, 102, 103]
        assert len(numbers) == len(set(numbers)) == 8
        seen.update(numbers)
    assert seen == set(range(100, 117))
    assert repair.held_candidates(rows[:8], now=600) == repair.held_candidates(rows[:8], now=0)


def test_dispatch_reaches_eligible_repair_behind_permanent_prefix(monkeypatch):
    from types import SimpleNamespace
    import argparse
    import agent_adopt

    rows = [held_row(n, f"sc/issue-{n}-repair") for n in range(100, 112)]
    probes, picked = [], []

    def comments(ticket):
        probes.append(ticket)
        return [handback(pr=ticket)] if ticket == 110 else []

    fake = SimpleNamespace(queue_json=lambda *a: rows, argparse=argparse,
                           td=SimpleNamespace(DigestError=ValueError), issue_comments=comments)
    monkeypatch.setattr(agent_adopt, "inspect", lambda *_a, expected: expected)
    monkeypatch.setattr(agent_adopt, "run", lambda a, args: picked.append(args) or 0)
    monkeypatch.setattr(repair.time, "time", lambda: 0)
    assert repair.start_held_repair(fake) is None
    assert len(probes) == 8
    probes.clear()
    monkeypatch.setattr(repair.time, "time", lambda: 60)
    assert repair.start_held_repair(fake) == 0
    assert len(probes) <= 8
    assert picked[0].expected_repair == (110, "sc/issue-110-repair", HEAD)
