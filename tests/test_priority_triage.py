"""Priority triage is read-only unless an approved file says otherwise (#9220)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("priority_triage",
                                               ROOT / "scripts" / "priority_triage.py")
triage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(triage)

SECTION = "7 · CI, tests and agent tooling"


def row(number, *labels, title="A ticket", milestone=SECTION, **extra):
    return {"number": number, "title": title, "labels": [{"name": name} for name in labels],
            "milestone": {"title": milestone} if milestone else None, **extra}


class FakeApi:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def __call__(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if method != "GET":
            return None
        page = int(path.rsplit("page=", 1)[1])
        return self.rows[(page - 1) * 100:page * 100]


def test_dry_run_reads_every_page_and_writes_nothing(capsys):
    api = FakeApi([row(n, "P1", "next") for n in range(1, 151)])
    api.rows[0] = row(1, "P0", pull_request={})
    assert triage.main([], api=api) == 0
    assert [method for method, _, _ in api.calls] == ["GET", "GET"]
    out = capsys.readouterr().out
    assert "open issues: 149" in out and "P0: 0 " in out and "breaking a rule: 0" in out


@pytest.mark.parametrize("rows, status", [
    ([row(n, "P0") for n in range(1, 61)], 0),
    ([row(n, "P0") for n in range(1, 62)], 1),
    ([row(1, "P1", milestone=None)], 1),
    ([row(1, "P1", "enhancement", "now")], 0),  # reported, but not an exit condition
])
def test_exit_status(rows, status):
    assert triage.main([], api=FakeApi(rows)) == status


@pytest.mark.parametrize("labels, title, reason", [
    (("P0", "enhancement"), "Add a thing", "P0 on a feature"),
    (("next", "later"), "A ticket", "several horizon labels"),
    (("now", "P1"), "A ticket", "`now` without"),
    (("now", "P0"), "A P0 nobody has started", "`now` without"),
    (("now", "P0", "in-flight"), "A ticket", ""),
    (("now", "P1"), "[P1][SCR-D1] Roadmap ticket", ""),
    (("now", "P2"), "CI_BLOCKED: tests/test_x.py failed", ""),
    (("now", "P0", "enhancement", "release-blocker"), "A blocker", ""),
    (("now", "P0"), "[P0][2.9][CI_BLOCKED] Hosted run failed", ""),
])
def test_rules(labels, title, reason):
    issue = triage.open_issues(FakeApi([row(1, *labels, title=title)]), triage.REPO)[0]
    broken = "; ".join(triage.rule_breaks(issue))
    assert (reason in broken) if reason else not broken


def test_a_milestone_outside_the_ten_sections_is_a_break():
    issue = triage.open_issues(FakeApi([row(1, milestone="2.9.0")]), triage.REPO)[0]
    assert triage.rule_breaks(issue) == ["no roadmap milestone"]


def test_apply_writes_only_the_approved_labels_at_the_bounded_rate(tmp_path):
    approved = tmp_path / "approved.csv"
    approved.write_text("number,add,remove\n7,P1;next,P0\n8,,CI 2\n", encoding="utf-8")
    api, slept = FakeApi([]), []
    assert triage.main(["--apply", str(approved)], api=api, sleep=slept.append) == 0
    base = f"repos/{triage.REPO}/issues"
    assert [call for call in api.calls if call[0] != "GET"] == [
        ("POST", f"{base}/7/labels", {"labels": ["P1"]}),
        ("POST", f"{base}/7/labels", {"labels": ["next"]}),
        ("DELETE", f"{base}/7/labels/P0", None),
        ("DELETE", f"{base}/8/labels/CI%202", None),
    ]
    assert slept == [2.0, 2.0, 2.0]  # at most 30 write requests a minute


@pytest.mark.parametrize("content", [
    "7,P1,P0\n", "number,add,remove\n7,P1,\nall,P1,\n", "number,add,remove\n7,,\n",
    "number,add,remove\n7,P1,P0,extra\n",
])
def test_a_malformed_file_writes_nothing(tmp_path, content):
    approved = tmp_path / "approved.csv"
    approved.write_text(content, encoding="utf-8")
    api = FakeApi([])
    assert triage.main(["--apply", str(approved)], api=api) == 2
    assert api.calls == []
