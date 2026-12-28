"""agent.py start refuses a seventh concurrent live claim (#7433, cap 6 since #8755)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

pytestmark = pytest.mark.usefixtures("no_live_pull_requests")


def _claims(n):
    return [{"issue": 100 + i, "agent": f"a{i}"} for i in range(n)]


def test_cap_is_three():
    """Name kept: the retention gate counts a rename as removal. The owner set the cap to 6 (#8755)."""
    assert agent.MAX_LIVE_CLAIMS == 6


def test_under_cap_is_allowed():
    assert agent.cap_refusal(_claims(5)) == ""


def test_at_cap_refuses_and_names_holders():
    msg = agent.cap_refusal(_claims(6))
    assert "agent cap reached" in msg and "#100" in msg and "#105" in msg and "agent.py finish" in msg


def test_expired_claims_do_not_count():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    ev = [{"issue": i, "agent": f"a{i}", "kind": "claim", "at": now - timedelta(minutes=500), "ttl": 30}
          for i in range(5)]
    assert agent.cap_refusal(agent.active_claims(ev, now)) == ""


def _work(n, phase="work"):
    return [{"issue": 200 + i, "agent": f"w{i}", "phase": phase} for i in range(n)]


def test_shipping_claims_do_not_count_toward_the_cap():
    claims = _work(1) + _work(5, "ship")
    assert agent.cap_refusal(claims) == ""
    assert "shipping" in agent.cap_refusal(_work(6) + _work(2, "ship"))


def test_overload_blocks_a_second_agent_but_never_the_first():
    assert "host overloaded" in agent.cap_refusal(_work(1), load=20.0, mem_mib=4096)
    assert "MemAvailable" in agent.cap_refusal(_work(1), load=1.0, mem_mib=300)
    assert agent.cap_refusal([], load=20.0, mem_mib=300) == ""
    assert agent.cap_refusal(_work(1, "ship"), load=20.0, mem_mib=300) == ""


def test_healthy_or_unmeasured_host_is_allowed():
    assert agent.cap_refusal(_work(1), load=3.0, mem_mib=4096) == ""
    assert agent.cap_refusal(_work(1), load=None, mem_mib=None) == ""


_real_live_claims = agent.live_claims_for_cap


def test_start_cap_check_fails_open_when_the_claim_feed_is_unreadable(monkeypatch, capsys):
    """Hosted runners have no GH_TOKEN: an unreadable feed must not abort start (#7469)."""
    import argparse

    def unreadable():
        raise agent.td.DigestError("gh exited 4: set GH_TOKEN")

    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "recent_comments", unreadable)
    monkeypatch.setattr(agent, "live_claims_for_cap", _real_live_claims)
    monkeypatch.setattr(agent, "ranked_candidates", lambda a: ([], None, None, None, None))
    ns = argparse.Namespace(number=None, files="", new="", fresh=False, lane="", recover_pending=False)
    assert agent.cmd_start(ns) == 3
    assert "no available ticket" in capsys.readouterr().out
