"""Offline contracts for identity polling and fast-gate registration (#7440)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import fast_gate
import integration_queue as q

SHA = "a" * 40


@pytest.mark.parametrize("states,budget,expected_times,expected_result", [
    (("pass",), 90, (0,), "pass"),
    (("fail",), 90, (0,), "fail"),
    (("pending",), 0, (0,), "pending"),
    (("pending", "pass"), 90, (0, 2), "pass"),
    (("pending", "pending", "pass"), 90, (0, 2, 4), "pass"),
    (("pending", "pending", "pending", "fail"), 90, (0, 2, 4, 7), "fail"),
    (("pending", "pending"), 0.25, (0, 0.25), "pending"),
    (("pending", "pending", "pending"), 3, (0, 2, 3), "pending"),
])
def test_identity_poll_contract(monkeypatch, states, budget, expected_times, expected_result):
    now = 0.0
    reads, advisory = [], []
    responses = iter(states)

    def observe(sha):
        assert sha == SHA
        reads.append(now)
        return next(responses)  # unexpected extra polls fail rather than silently repeat

    def sleep(seconds):
        nonlocal now
        assert 0 < seconds <= budget - now
        now += seconds

    monkeypatch.setattr(q, "hosted_identity_state", observe)
    result = q.await_identity(SHA, budget, lambda: advisory.append(now),
                              clock=lambda: now, sleep=sleep)
    assert result == expected_result
    assert reads == list(expected_times)
    assert next(responses, None) is None
    assert advisory == ([0] if states[0] == "pending" and budget > 0 else [])


def test_historical_early_warning_guards_remain_registered():
    guards = fast_gate.EARLY_WARNING_TESTS
    assert len(guards) == len(set(guards)) <= fast_gate.MAX_EARLY_WARNING_TESTS
    assert {"tests/test_ring1_identity_contract.py", "tests/test_store.py",
            "tests/test_module_import_graph.py", "tests/test_no_raw_replace.py",
            "tests/test_request_path_file_openers_ratchet.py",
            "tests/test_managed_fetch.py"} <= set(guards)
