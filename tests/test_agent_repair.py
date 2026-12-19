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
