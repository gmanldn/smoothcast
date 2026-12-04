"""Advisory short work leases and the host-wide local lease table (#3269)."""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
import agent_leases as L
from test_agent_coordination import NOW, comment


def test_work_ttl_is_short_bounded_and_malformed_is_max():
    assert L.WORK_TTL == 15
    assert L.clamp_work_ttl(None) == 15 and L.clamp_work_ttl(1) == 10
    assert L.clamp_work_ttl(180) == 15 and L.clamp_work_ttl("junk") == 15


def test_work_claim_expires_and_is_reclaimable_without_release():
    body = agent.claim_marker("a", ["src/x.py"], 60, (NOW - timedelta(minutes=16)).timestamp(), phase="work")
    c = comment(1, 7, 16, "Claim\n" + body)
    claims = agent.active_claims(agent.parse_events([c]), NOW)
    assert claims == []  # old 60 min work lease is clamped to 15; a successor may claim
    assert agent.conflicts(7, {"src/x.py"}, "b", claims) == []


def test_live_work_claim_still_fences_the_issue():
    body = agent.claim_marker("a", ["src/x.py"], 15, (NOW - timedelta(minutes=5)).timestamp(), phase="work")
    claims = agent.active_claims(agent.parse_events([comment(1, 7, 5, "Claim\n" + body)]), NOW)
    assert agent.conflicts(7, set(), "b", claims) == ["#7 already claimed by a"]


def test_local_table_fast_path(tmp_path):
    t = L.LocalLeaseTable(tmp_path / "leases")
    assert t.acquire(5, "a", 15, now=1000) == ("ok", "a")
    assert t.acquire(5, "a", 15, now=1100) == ("ok", "a")           # own renewal
    assert t.acquire(5, "b", 15, now=1200) == ("held", "a")          # live foreign lease
    assert t.release(5, "b") is False and t.holder(5, now=1200) == "a"  # never release foreign
    assert t.acquire(5, "b", 15, now=1100 + 15 * 60 + 1) == ("ok", "b")  # expired: reclaim
    assert t.release(5, "b") is True and t.holder(5, now=1) is None


def test_local_table_unavailable_falls_back_safely(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    t = L.LocalLeaseTable(blocker / "sub")   # cannot be created
    assert t.acquire(1, "a", 15)[0] == "unavailable"
    assert t.release(1, "a") is False and t.holder(1) is None
    corrupt = L.LocalLeaseTable(tmp_path / "ok")
    corrupt.acquire(2, "a", 15, now=1)
    (tmp_path / "ok" / "issue-2.json").write_text("{not json")
    assert corrupt.acquire(2, "b", 15, now=2) == ("ok", "b")
