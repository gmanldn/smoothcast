"""Coordinator selection cannot certify or mutate a PR."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ci"))
import integration_queue as q


def test_parked_removal_cannot_delay_independent_work(monkeypatch, capsys):
    monkeypatch.setattr(q, "_parked", {})
    monkeypatch.setattr(q, "require_lease", lambda _: None)
    monkeypatch.setattr(q, "inspect", lambda n: dict(headRefName="sc/issue-1-a", headRefOid="a"*40))
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: "b"*40)
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)

    def refused(*args):
        raise q.TestRemoval("test scopes removed: tests/test_x.py: test_first")

    monkeypatch.setattr(q, "prepare", refused)
    with pytest.raises(q.TestRemoval):
        q.integrate(1, True)
    assert "repair_required" in capsys.readouterr().out
    row = dict(number=1, headRefOid="a"*40, baseRefOid="b"*40)
    assert q.queue_order([row, dict(number=3), dict(number=2)]) == [2, 3]
    assert q.queue_order([row]) == []
    assert q.queue_order([dict(row, headRefOid="c"*40)]) == [1]


@pytest.mark.parametrize("change", [{"baseRefOid": "c"}, {"headRefOid": None}, {"baseRefOid": None}])
def test_changed_or_incomplete_snapshot_retries(monkeypatch, change):
    monkeypatch.setattr(q, "_parked", {1: ("b", "a", "lost"), 2: ("e", "f", "lost")})
    row = dict(number=1, headRefOid="a", baseRefOid="b")
    assert q.queue_order([{**row, **change}]) == [1]
    assert not q._parked


def test_release_blocker_then_oldest_and_poll_budget():
    assert q.queue_order([None, dict(number=True), dict(number=3), dict(number=1),
                          dict(number=5, labels=[dict(name="release-blocker")])]) == [5, 1, 3]
    assert q.IDLE_POLL_MAX + 2 <= 30


def test_watchdog_uses_only_owner_progress(monkeypatch):
    touched = []
    monkeypatch.setattr(q, "_progress_fd", 42)
    monkeypatch.setattr(q, "_progress_at", float("-inf"))
    monkeypatch.setattr(q.os, "utime", touched.append)
    token = q._advisory_deadline.set(123.0)
    try:
        q.mark_progress()
        assert touched == []
    finally:
        q._advisory_deadline.reset(token)
    q.mark_progress()
    q.mark_progress()
    assert touched == [42]


def test_queue_uses_portable_gh_fields_and_only_one_base_read(monkeypatch):
    calls = []

    def gh(*args):
        assert args[-1] == "number,headRefOid,labels"
        return '[{"number":1,"headRefOid":"a"},{"number":2,"headRefOid":"d"}]'

    monkeypatch.setattr(q, "gh", gh)
    monkeypatch.setattr(q, "remote_base", lambda: calls.append(1) or "b")
    monkeypatch.setattr(q, "_parked", {})
    assert q.queued_numbers() == [1, 2] and not calls
    q._parked.update({1: ("b", "a", "lost"), 2: ("b", "d", "lost")})
    assert q.queued_numbers() == [] and calls == [1]

    def unavailable():
        raise q.Refused("offline")
    monkeypatch.setattr(q, "remote_base", unavailable)
    assert q.queued_numbers() == [1, 2]
