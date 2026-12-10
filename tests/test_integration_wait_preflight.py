"""Read-only lookahead while the serial candidate awaits hosted checks."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


def test_lookahead_is_bounded_and_reuses_exact_pair(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    base = "a" * 40
    heads = {n: f"{n:040x}" for n in range(2, 8)}
    fetched, checked = [], []
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": f"sc/issue-{n}-work", "headRefOid": heads[n]})
    def fetch(branch, head):
        fetched.append((branch, head))
        return base
    monkeypatch.setattr(q, "refresh_ticket", fetch)
    monkeypatch.setattr(q, "merge_tree", lambda b, h: checked.append((b, h)))
    monkeypatch.setattr(q, "pressure", lambda: "")
    q.preflight_waiting(list(heads))
    assert len(fetched) == len(checked) == q.LOOKAHEAD_LIMIT
    q.preflight_waiting(list(heads))
    assert len(fetched) == len(checked) == 2 * q.LOOKAHEAD_LIMIT
    q.preflight_waiting(list(heads))
    assert len(checked) == len(heads)
    q._lookahead_observed.clear()  # simulate cooldown expiry
    heads[2] = "e" * 40
    q.preflight_waiting(list(heads))
    assert checked[-1] == (base, heads[2])


def test_lookahead_does_not_cache_failed_or_moving_inputs(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    base, head = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": "sc/issue-2-work", "headRefOid": head})
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: "c" * 40)
    def forbidden(*args):
        raise AssertionError("moving base must not be inspected")
    monkeypatch.setattr(q, "merge_tree", forbidden)
    q.preflight_waiting([2])
    assert not q._lookahead_seen
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    def failure(*args):
        raise q.Refused("object read failed")
    monkeypatch.setattr(q, "merge_tree", failure)
    q.preflight_waiting([2])
    assert not q._lookahead_seen


def test_pending_candidate_preserved_while_younger_prs_preflight(monkeypatch):
    seen = []
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "integrate_with_retry", lambda n, *args: seen.append(n) or False)
    monkeypatch.setattr(q, "preflight_waiting", lambda rows: seen.append(tuple(rows)))
    assert q.sweep(True, 10, "holder", rows=[1, 2, 3])
    assert seen == [1, (2, 3)]
    seen.clear()
    assert q.sweep(False, 10, rows=[1, 2, 3])
    assert seen == [1]


def test_advisory_polling_cooldown_and_new_arrival(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    now = [100.0]
    seen, bases = [], []
    monkeypatch.setattr(q.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "remote_base", lambda: bases.append(1) or "a" * 40)
    def unavailable(n):
        seen.append(n)
        raise q.Refused("temporary API failure")
    monkeypatch.setattr(q, "inspect", unavailable)
    q.preflight_waiting([])
    assert not bases
    q.preflight_waiting([2])
    q.preflight_waiting([2])
    assert seen == [2] and len(bases) == 1
    q.preflight_waiting([2, 3])
    assert seen == [2, 3]
    now[0] += q.LOOKAHEAD_COOLDOWN
    q.preflight_waiting([2, 3])
    assert seen == [2, 3, 2, 3]


def test_base_probe_failure_backoff(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "_lookahead_base_retry_at", float("-inf"))
    now = [100.0]
    calls = []
    monkeypatch.setattr(q.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(q, "pressure", lambda: "")
    def unavailable():
        calls.append(now[0])
        raise q.Refused("remote unavailable")
    monkeypatch.setattr(q, "remote_base", unavailable)
    q.preflight_waiting([2])
    q.preflight_waiting([2, 3])
    assert calls == [100.0]
    now[0] += q.LOOKAHEAD_COOLDOWN
    q.preflight_waiting([2, 3])
    assert len(calls) == 2


def test_base_movement_retains_already_fetched_immutable_pair(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "_lookahead_base_retry_at", float("-inf"))
    base, first, second = "a" * 40, "b" * 40, "c" * 40
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": f"sc/issue-{n}-work",
        "headRefOid": first if n == 2 else second})
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head:
                        base if head == first else "d" * 40)
    checked = []
    monkeypatch.setattr(q, "merge_tree", lambda b, h: checked.append((b, h)))
    q.preflight_waiting([2, 3])
    assert checked == [(base, first)]
    assert (base, first) in q._lookahead_seen
    assert (base, second) not in q._lookahead_seen
