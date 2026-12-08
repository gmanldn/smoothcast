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


def test_concurrent_local_claims_have_exactly_one_owner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    table = L.LocalLeaseTable(tmp_path / "leases")
    start = Barrier(8)

    def claim(index):
        start.wait(timeout=5)
        return table.acquire(42, f"agent-{index}", 15, now=1000)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(8)))
    winners = [owner for status, owner in results if status == "ok"]
    assert len(winners) == 1
    assert results.count(("held", winners[0])) == 7
    assert table.holder(42, now=1001) == winners[0]
    assert table.release(42, winners[0])
    assert table.acquire(42, "next", 15, now=1002) == ("ok", "next")


def test_concurrent_ship_queue_assigns_unique_sequence_numbers(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    queue = L.ShipQueue(tmp_path / "queue.json", alive=lambda *_: True)
    start = Barrier(8)

    def join(index):
        start.wait(timeout=5)
        return queue.join(f"agent-{index}", index + 1, ["src/shared.py"])

    with ThreadPoolExecutor(max_workers=8) as pool:
        sequences = list(pool.map(join, range(8)))
    assert sorted(sequences) == list(range(1, 9))
    waiting = queue.ahead("outsider", {"src/shared.py"})
    assert [entry["seq"] for entry in waiting] == list(range(1, 9))
    assert not queue.ahead("outsider", {"src/other.py"})
    for entry in waiting:
        queue.leave(entry["agent"])
    assert queue.ahead("outsider", {"src/shared.py"}) == []


def test_table_lock_releases_after_exception(tmp_path):
    import pytest

    path = tmp_path / "lock"
    with pytest.raises(RuntimeError, match="write failed"):
        with L._table_lock(path):
            raise RuntimeError("write failed")
    with L._table_lock(path):
        assert path.is_file()
