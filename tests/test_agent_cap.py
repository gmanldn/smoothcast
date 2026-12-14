"""agent.py start refuses a fourth concurrent live claim (#7433)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent  # noqa: E402


def _claims(n):
    return [{"issue": 100 + i, "agent": f"a{i}"} for i in range(n)]


def test_cap_is_three():
    assert agent.MAX_LIVE_CLAIMS == 3


def test_under_cap_is_allowed():
    assert agent.cap_refusal(_claims(2)) == ""


def test_at_cap_refuses_and_names_holders():
    msg = agent.cap_refusal(_claims(3))
    assert "agent cap reached" in msg and "#100" in msg and "#102" in msg and "agent.py finish" in msg


def test_expired_claims_do_not_count():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    ev = [{"issue": i, "agent": f"a{i}", "kind": "claim", "at": now - timedelta(minutes=500), "ttl": 30}
          for i in range(5)]
    assert agent.cap_refusal(agent.active_claims(ev, now)) == ""


def _work(n, phase="work"):
    return [{"issue": 200 + i, "agent": f"w{i}", "phase": phase} for i in range(n)]


def test_shipping_claims_do_not_count_toward_the_cap():
    claims = _work(2) + _work(5, "ship")
    assert agent.cap_refusal(claims) == ""
    assert "shipping" in agent.cap_refusal(_work(3) + _work(2, "ship"))


def test_overload_blocks_a_second_agent_but_never_the_first():
    assert "host overloaded" in agent.cap_refusal(_work(1), load=20.0, mem_mib=4096)
    assert "MemAvailable" in agent.cap_refusal(_work(1), load=1.0, mem_mib=300)
    assert agent.cap_refusal([], load=20.0, mem_mib=300) == ""
    assert agent.cap_refusal(_work(1, "ship"), load=20.0, mem_mib=300) == ""


def test_healthy_or_unmeasured_host_is_allowed():
    assert agent.cap_refusal(_work(2), load=3.0, mem_mib=4096) == ""
    assert agent.cap_refusal(_work(2), load=None, mem_mib=None) == ""
