"""Short ship-time leases (#3048): real-diff conflicts, short TTL, release on every exit, dead sweep."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
import agent_leases as L
agent_leases = L
from test_agent_coordination import NOW, comment


def claim(cid, issue, who, files, phase, ttl, ago=0):
    body = agent.claim_marker(who, files, ttl, (NOW - timedelta(minutes=ago)).timestamp(), phase=phase)
    return comment(cid, issue, ago, "Claim\n" + body)


def live(*comments):
    return agent.active_claims(agent.parse_events(list(comments)), NOW)


def test_ship_ttl_is_short_and_bounded():
    assert L.clamp_ship_ttl(None) == 8 and L.clamp_ship_ttl(1) == 3 and L.clamp_ship_ttl(90) == 15
    assert L.clamp_ship_ttl("junk") == 15


def test_parse_events_keeps_short_ship_ttl_and_expires_it():
    c = claim(1, 5, "a", ["src/x.py"], "ship", 8, ago=0)
    assert live(c)[0]["ttl"] == 8 and live(c)[0]["phase"] == "ship"
    assert not live(claim(2, 5, "a", ["src/x.py"], "ship", 8, ago=9))


def test_work_scope_never_blocks_only_real_diff_vs_ship_lease():
    work = claim(1, 1, "w", ["src/stale_scope.py"], "work", 30)
    ship = claim(2, 2, "s", ["src/hot.py"], "ship", 8)
    claims = live(work, ship)
    lp = agent.lease_paths
    assert L.ship_conflicts(["src/stale_scope.py"], claims, "me", 9, lp) == []
    assert L.ship_conflicts(["src/other.py", "tests/t.py"], claims, "me", 9, lp) == []
    assert "src/hot.py" in L.ship_conflicts(["src/hot.py"], claims, "me", 9, lp)[0]
    assert L.ship_conflicts(["src/hot.py"], claims, "s", 9, lp) == []


def test_lifecycle_retries_then_releases_once_even_on_repeat_end():
    calls, rel = [], []
    results = iter([False, True])
    lease = L.ShipLease(lambda f, r: calls.append((f, r)) or next(results), lambda: rel.append(1),
                        sleep=lambda s: None, beat=0)
    assert lease.begin(["src/a.py"]) and lease.held
    lease.end()
    lease.end()
    assert rel == [1] and len(calls) == 2


def test_lifecycle_refuses_when_always_conflicted_and_skips_empty_diff():
    lease = L.ShipLease(lambda f, r: False, lambda: None, sleep=lambda s: None, beat=0)
    assert lease.begin(["src/a.py"]) is False and not lease.held
    assert lease.begin([]) is True and not lease.held


def test_dead_owner_sweep_only_judges_local_pid_records(tmp_path):
    claims = live(claim(1, 1, "dead", ["src/a.py"], "ship", 8), claim(2, 2, "alive", ["src/b.py"], "ship", 8),
                  claim(3, 3, "foreign", ["src/c.py"], "ship", 8), claim(4, 4, "wk", ["src/d.py"], "work", 30))
    for name, pid in (("dead", 111), ("alive", 222), ("wk", 111)):
        (tmp_path / f"{name}.json").write_text(f'{{"pid": {pid}}}')
    got = L.dead_ship_leases(claims, tmp_path, alive=lambda pid, started=None: pid == 222)
    assert [c["agent"] for c in got] == ["dead"]


def test_pid_alive_real_process_and_dead_pid():
    import os
    assert L.pid_alive(os.getpid())
    assert not L.pid_alive(2 ** 22 + 12345)


def test_pid_alive_never_signals_on_windows(monkeypatch):
    # os.kill(pid, 0) on Windows is GenerateConsoleCtrlEvent(CTRL_C_EVENT): it
    # interrupted the whole xdist console group at ~12% of the suite (#4139).
    def boom(*_a):
        raise AssertionError("os.kill must never run on Windows")
    probed = []
    monkeypatch.setattr(L, "_IS_WINDOWS", True)
    monkeypatch.setattr(L.os, "kill", boom)
    monkeypatch.setattr(L, "_pid_alive_windows", lambda pid: probed.append(pid) or pid == 4242)
    assert L.pid_alive(4242) and not L.pid_alive(4243)
    assert not L.pid_alive(0) and not L.pid_alive(-1) and not L.pid_alive(2 ** 40)
    assert probed == [4242, 4243]


def test_ship_hook_claims_only_diff_lease_paths_with_short_ttl_and_releases(monkeypatch, tmp_path):
    seen, rel = [], []
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "git", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    monkeypatch.setattr(agent, "cmd_claim", lambda ns: seen.append(ns) or 0)
    monkeypatch.setattr(agent, "release", lambda n, note, as_agent=None: rel.append((n, as_agent)))
    monkeypatch.setattr(agent, "_SHIP_LEASE", None)
    monkeypatch.setattr(agent_leases, "SHIP_BEAT", 0)
    assert agent.begin_ship_lease({"issue": 7}, ["src/a.py", "tests/t.py", "docs/x.md"])
    assert seen[0].phase == "ship" and seen[0].files == "docs/x.md,src/a.py,tests/t.py" and seen[0].ttl == 8
    agent.end_ship_lease()
    agent.end_ship_lease()
    assert rel == [(7, "me")]
    assert not (tmp_path / "sc-ship-pids" / "me.json").exists()
    # A documentation-only diff can conflict just as source code can.
    seen.clear()
    monkeypatch.setattr(agent, "_SHIP_LEASE", None)
    assert agent.begin_ship_lease({"issue": 8}, ["docs/x.md"])
    assert seen[0].files == "docs/x.md"
    agent.end_ship_lease()
    seen.clear()
    monkeypatch.setattr(agent, "_SHIP_LEASE", None)
    assert agent.begin_ship_lease({"issue": 9}, ["src/version.py", "CHANGELOG.md"])
    assert not seen


def test_ship_time_check_ignores_stale_predicted_scope_but_blocks_real_overlap(monkeypatch):
    legacy = claim(1, 2, "other", ["src/stale.py", "src/hot.py"], "exclusive", 90)
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "issue_comments", lambda n: [])
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: [legacy])
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "cmd_heartbeat", lambda ns: 0)
    monkeypatch.setattr(agent, "cmd_claim", lambda ns: 0)
    task = {"issue": 9, "files": ["src/stale.py"]}
    assert agent.ensure_live_task_claim(task) is False                  # old predicted-scope behaviour
    assert agent.ensure_live_task_claim(task, {"src/mine.py"}) is True  # real diff does not overlap
    assert agent.ensure_live_task_claim(task, {"src/hot.py"}) is False  # real overlap with a live lease


def test_expired_foreign_lease_never_blocks(monkeypatch):
    old = claim(1, 2, "other", ["src/hot.py"], "exclusive", 30, ago=45)
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "issue_comments", lambda n: [])
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: [old])
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "cmd_claim", lambda ns: 0)
    assert agent.ensure_live_task_claim({"issue": 9, "files": []}, {"src/hot.py"}) is True


def test_blocked_ship_names_the_holder_and_an_eta():
    ship = claim(2, 2, "holder", ["src/hot.py"], "ship", 8, ago=3)
    msg = L.ship_conflicts(["src/hot.py"], live(ship), "me", 9, agent.lease_paths, now=NOW)[0]
    assert "holder" in msg and "src/hot.py" in msg and "~6 min" in msg


def test_lease_metrics_count_conflicts_and_waited_seconds():
    slept, results = [], iter([False, False, True])
    lease = L.ShipLease(lambda f, r: next(results), lambda: None, sleep=slept.append, beat=0)
    assert lease.begin(["src/x.py"]) is True
    assert lease.stats == {"attempts": 3, "conflicts": 2, "waited": 2 * L.ACQUIRE_WAIT, "acquired": True}
    assert L.LAST_STATS == lease.stats
    lease.end()
    gave_up = L.ShipLease(lambda f, r: False, lambda: None, sleep=lambda s: None, beat=0)
    assert gave_up.begin(["src/x.py"]) is False
    assert gave_up.stats["acquired"] is False and gave_up.stats["conflicts"] == L.ACQUIRE_TRIES
