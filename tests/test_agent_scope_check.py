"""scope-check: read-only preflight that reports live leases on wanted files."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _claim(issue, who, files, mins_left):
    return {"kind": "claim", "issue": issue, "agent": who, "files": set(files), "ttl": 90,
            "at": NOW + timedelta(minutes=mins_left - 90), "id": issue}


def test_report_lists_holder_minutes_and_free_files():
    claims = [_claim(1987, "agent-a", {"src/control_api.py", "src/doctor.py"}, 61)]
    held, free = agent.scope_report({"src/control_api.py", "src/new.py"}, claims, "me", NOW)
    assert held == [("src/control_api.py", 1987, "agent-a", 61)]
    assert free == ["src/new.py"]


def test_own_claim_and_shared_paths_are_not_held():
    claims = [_claim(5, "me", {"src/a.py"}, 30), _claim(6, "other", {"docs/x.md", "tests/t.py"}, 30)]
    held, free = agent.scope_report({"src/a.py", "docs/x.md", "tests/t.py"}, claims, "me", NOW)
    assert held == [("docs/x.md", 6, "other", 30), ("tests/t.py", 6, "other", 30)]
    assert free == ["src/a.py"]


def test_expired_claims_do_not_appear():
    held, _ = agent.scope_report({"src/a.py"}, [_claim(5, "o", {"src/a.py"}, -5)], "me", NOW)
    assert held == []


def test_alternatives_share_a_directory_with_a_held_file():
    ranked = [(1, 10, {"title": "Same lane"}, {"src/other.py"}, ()),
              (1, 11, {"title": "Elsewhere"}, {"setup/z.py"}, ()),
              (1, 12, {"title": "Blocked"}, {"src/b.py"}, (3,))]
    alts = agent.scope_alternatives({"src/control_api.py"}, ranked)
    assert [n for n, _ in alts] == [10]


def test_cmd_scope_check_is_read_only_and_exits_nonzero_when_held(monkeypatch, capsys):
    claims = [_claim(1987, "agent-a", {"src/control_api.py"}, 61)]
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "parse_events", lambda c: [])
    monkeypatch.setattr(agent, "active_claims", lambda e, n: claims)
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda a: ([(1, 10, {"title": "Same lane"}, {"src/other.py"}, ())], [], claims, set(), "me"))
    monkeypatch.setattr(agent, "cmd_claim", lambda a: (_ for _ in ()).throw(AssertionError("claimed")))
    assert agent.cmd_scope_check(agent.build_parser().parse_args(
        ["scope-check", "src/control_api.py,src/free.py"])) == 1
    out = capsys.readouterr().out
    assert "src/control_api.py" in out and "#1987" in out and "agent-a" in out and "61m" in out
    assert "free: src/free.py" in out and "#10" in out
    monkeypatch.setattr(agent, "active_claims", lambda e, n: [])
    assert agent.cmd_scope_check(agent.build_parser().parse_args(["scope-check", "src/free.py"])) == 0
