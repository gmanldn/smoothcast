"""Integration queue survives malformed gh JSON (Refs #2433). No network, no git."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q

SHA = "a" * 40


def _pr(**over):
    row = {"number": 5, "headRefName": "sc/issue-5-abc", "headRefOid": SHA,
           "baseRefName": "develop", "isCrossRepository": False, "isDraft": False,
           "state": "OPEN", "labels": [{"name": q.LABEL}], "autoMergeRequest": None}
    row.update(over)
    return row


@pytest.mark.parametrize("raw", ["", "not json", "null", "[]", "7", '"s"'])
def test_inspect_refuses_garbage_payload(monkeypatch, raw):
    monkeypatch.setattr(q, "gh", lambda *a: raw)
    with pytest.raises(q.Refused):
        q.inspect(5)


@pytest.mark.parametrize("labels", [None, "x", 3, [None, 7, "s"], [{}], {"name": q.LABEL},
                                    [{"name": []}], [{"name": {}}]])
def test_inspect_refuses_malformed_labels(monkeypatch, labels):
    import json
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(_pr(labels=labels)))
    with pytest.raises(q.Refused):
        q.inspect(5)


def test_inspect_accepts_valid_row_with_junk_label_entries(monkeypatch):
    import json
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(_pr(labels=[None, {"name": []}, {"name": {}}, {"name": q.LABEL}])))
    assert q.inspect(5)["headRefOid"] == SHA


def test_inspect_reads_the_pr_body_for_advisory_test_impact(monkeypatch):
    import json
    body = "```sc-test-impact-v1\n{}\n```"

    def gh(*args):
        assert "body" in args[4].split(",")
        return json.dumps(_pr(body=body))

    monkeypatch.setattr(q, "gh", gh)
    assert q.inspect(5)["body"] == body


def test_queue_numbers_skips_junk_and_sorts_unique():
    rows = [{"number": 9}, None, "x", {"number": True}, {"number": "4"}, {},
            {"number": 3}, {"number": 9}, {"number": -2}, {"number": 0}]
    assert q.queue_numbers(rows) == [3, 9]


@pytest.mark.parametrize("payload", [None, {}, "x", 5])
def test_queue_numbers_refuses_non_list(payload):
    with pytest.raises(q.Refused):
        q.queue_numbers(payload)


def test_sweep_ignores_junk_rows_and_survives_bad_json(monkeypatch, capsys):
    monkeypatch.setattr(q, "pressure", lambda: "")
    seen = []
    monkeypatch.setattr(q, "integrate", lambda n, apply, holder=None: seen.append(n) or True)
    monkeypatch.setattr(q, "gh", lambda *a: '[{"number": 8}, null, {"x": 1}, {"number": 2}]')
    assert q.sweep(False, 10) is True
    assert seen == [2, 8]
    monkeypatch.setattr(q, "gh", lambda *a: "garbage")
    with pytest.raises(q.Refused):
        q.sweep(False, 10)   # main() reports "queue unavailable" and exits cleanly


def test_required_check_failures_swallows_bad_check_json(monkeypatch):
    import subprocess
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefOid": SHA})
    for out in ("", "nope", "null", '{"a":1}', '[null]'):
        monkeypatch.setattr(subprocess, "run", lambda *a, out=out, **k:
                            subprocess.CompletedProcess(a, 0, out, ""))
        assert q.required_check_failures(5, SHA) == []


@pytest.mark.parametrize("over", [
    {"number": 5.0}, {"number": True}, {"headRefName": 5},
    {"headRefName": []}, {"headRefName": {"ref": "sc/issue-5-abc"}},
    {"autoMergeRequest": {}},
])
def test_inspect_refuses_wrong_identity_types(monkeypatch, over):
    import json
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(_pr(**over)))
    with pytest.raises(q.Refused):
        q.inspect(5)


def test_inspect_requires_explicit_auto_merge_state(monkeypatch):
    import json
    row = _pr()
    del row["autoMergeRequest"]
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(row))
    with pytest.raises(q.Refused):
        q.inspect(5)


def test_malformed_pr_does_not_stop_following_ticket(monkeypatch):
    import json
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(
        _pr(number=int(a[2]), headRefName={"bad": "branch"} if a[2] == "5"
            else "sc/issue-6-abc")))
    seen = []

    def integrate(number, *args):
        q.inspect(number)
        seen.append(number)
        return True

    monkeypatch.setattr(q, "integrate", integrate)
    assert q.sweep(False, 2, rows=[5, 6])
    assert seen == [6]

@pytest.mark.parametrize(("over", "reason"), [
    ({"headRefName": "fix/4829-screen-room-pin-policy"}, "invalid ticket branch"),
    ({"labels": []}, "missing sc-integration-ready"),
    ({"autoMergeRequest": {}}, "disable independent auto-merge"),
    ({"number": True}, "identity does not match"),
    ({"state": "CLOSED"}, "not open"),
    ({"baseRefName": "test"}, "target develop"),
    ({"isCrossRepository": True}, "same-repository"),
    ({"isDraft": True}, "ready for review"),
])
def test_handoff_refusals_name_exact_gate(monkeypatch, over, reason):
    import json
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(_pr(**over)))
    with pytest.raises(q.Refused, match=reason):
        q.inspect(5)


def test_invalid_only_queue_uses_idle_cadence_and_reobserves(monkeypatch, capsys):
    import json
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    branch = ["fix/4829-screen-room-pin-policy"]
    observed = []
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(_pr(headRefName=branch[0])))
    monkeypatch.setattr(q, "remembered_conflict", lambda *a: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *a: SHA)
    monkeypatch.setattr(q, "prepare", lambda *a: observed.append(a) or SHA)
    assert q.sweep(False, 1, rows=[5]) is False
    assert not observed
    assert "invalid ticket branch" in capsys.readouterr().out
    branch[0] = "sc/issue-5-corrected"
    assert q.sweep(False, 1, rows=[5]) is True
    assert len(observed) == 1


def test_initial_refusal_does_not_starve_following_pr(monkeypatch):
    import json
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(
        _pr(number=int(a[2]), headRefName="fix/5-invalid" if a[2] == "5"
            else "sc/issue-6-valid")))
    monkeypatch.setattr(q, "remembered_conflict", lambda *a: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *a: SHA)
    seen = []
    monkeypatch.setattr(q, "prepare", lambda base, head, branch: seen.append(branch) or SHA)
    assert q.sweep(False, 1, rows=[5, 6]) is True
    assert seen == ["sc/issue-6-valid"]


def test_later_refusal_remains_active_work(monkeypatch):
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "inspect", lambda n: _pr())
    monkeypatch.setattr(q, "remembered_conflict", lambda *a: False)

    def failed_refresh(*args):
        raise q.Refused("head changed after admission")

    monkeypatch.setattr(q, "refresh_ticket", failed_refresh)
    assert q.sweep(False, 1, rows=[5]) is True
