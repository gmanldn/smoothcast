"""Coordinator selection cannot certify or mutate a PR."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ci"))
import integration_queue as q


@pytest.mark.parametrize("error", [q.TestRemoval, q.InvalidTestSource])
def test_parked_removal_cannot_delay_independent_work(monkeypatch, capsys, error):
    monkeypatch.setattr(q, "_parked", {})
    monkeypatch.setattr(q, "require_lease", lambda _: None)
    monkeypatch.setattr(q, "inspect", lambda n: dict(headRefName="sc/issue-1-a", headRefOid="a"*40))
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: "b"*40)
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)

    def refused(*args):
        raise error("test retention refused: tests/test_x.py")

    monkeypatch.setattr(q, "prepare", refused)
    with pytest.raises(error):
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
    fresh = dict(createdAt="2026-12-14T00:00:00Z")
    assert q.queue_order([None, dict(number=True), dict(number=3, **fresh),
                          dict(number=1, **fresh),
                          dict(number=5, labels=[dict(name="release-blocker")], **fresh)],
                         now=q.datetime(2026, 12, 14, tzinfo=q.timezone.utc).timestamp()) == [5, 1, 3]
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
        assert args[-1] == "number,headRefOid,labels,createdAt"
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


@pytest.mark.parametrize("elapsed,expected", [(599, [3, 1]), (600, [1, 3]), (601, [1, 3])])
def test_urgent_arrivals_cannot_starve_old_work(monkeypatch, elapsed, expected):
    monkeypatch.setattr(q, "_parked", {})
    start = q.datetime(2026, 12, 14, tzinfo=q.timezone.utc).timestamp()
    old = dict(number=1, createdAt="2026-12-14T00:00:00Z")
    # An urgent submission arriving one second before the observation.
    new = dict(number=3, labels=[dict(name="release-blocker")],
               createdAt=q.datetime.fromtimestamp(start + elapsed - 1, q.timezone.utc)
               .strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert q.queue_order([new, old], now=start + elapsed) == expected


@pytest.mark.parametrize("stamp", [None, "invalid", "2099-01-01T00:00:00Z"])
def test_unknown_age_does_not_permit_unbounded_overtaking(monkeypatch, stamp):
    monkeypatch.setattr(q, "_parked", {})
    now = q.datetime(2026, 12, 14, tzinfo=q.timezone.utc).timestamp()
    old = dict(number=1, createdAt=stamp)
    urgent = dict(number=2, createdAt="2026-12-14T00:00:00Z",
                  labels=[dict(name="release-blocker")])
    assert q.queue_order([urgent, old], now=now) == [1, 2]


def test_aged_parked_pr_does_not_block_independent_urgent_work(monkeypatch):
    monkeypatch.setattr(q, "_parked", {1: ("b", "a", "lost")})
    old = dict(number=1, headRefOid="a", baseRefOid="b")
    urgent = dict(number=2, labels=[dict(name="release-blocker")])
    assert q.queue_order([old, urgent]) == [2]
