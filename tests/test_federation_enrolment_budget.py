"""Hermetic enrolment budget tests: no sockets, router or receivers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from federation_policy import EnrolmentBudget


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_source_limit_and_exact_sliding_window():
    clock = Clock()
    budget = EnrolmentBudget(clock=clock)
    for _ in range(5):
        assert budget.reserve("8.8.8.8")
    clock.now = 59.999
    assert not budget.reserve("8.8.8.8")
    assert budget.reserve("1.1.1.1")
    clock.now = 60.0
    assert budget.reserve("8.8.8.8")
    for _ in range(4):
        assert budget.reserve("8.8.8.8")
    assert not budget.reserve("8.8.8.8")


def test_room_limit_survives_source_rotation_and_expires():
    clock = Clock()
    budget = EnrolmentBudget(clock=clock)
    for i in range(1, 31):
        assert budget.reserve(f"8.8.8.{i}")
    clock.now = 599.999
    for i in range(31, 256):
        assert not budget.reserve(f"8.8.8.{i}")
    clock.now = 600.0
    assert budget.reserve("8.8.8.31")


def test_mapped_ipv4_and_ipv6_aliases_share_a_budget():
    budget = EnrolmentBudget(clock=Clock())
    for _ in range(5):
        assert budget.reserve("8.8.8.8")
        assert budget.reserve("2001:4860::1")
    assert not budget.reserve("::ffff:8.8.8.8")
    assert not budget.reserve("2001:4860:0:0:0:0:0:1")


@pytest.mark.parametrize("source", [None, 123, "", "example.org", "8.8.8.8:6666", "::1%eth0", "a" * 200])
def test_invalid_source_does_not_consume_budget(source):
    budget = EnrolmentBudget(clock=Clock())
    for _ in range(40):
        assert not budget.reserve(source)
    assert budget.reserve("8.8.8.8")


def test_concurrent_attempts_cannot_oversubscribe_room_or_source():
    for unique, expected in ((False, 5), (True, 30)):
        budget = EnrolmentBudget(clock=Clock())
        sources = [f"8.8.8.{i}" if unique else "8.8.8.8" for i in range(1, 81)]
        with ThreadPoolExecutor(max_workers=16) as executor:
            results = list(executor.map(budget.reserve, sources))
        assert sum(results) == expected


def test_clock_rollback_and_nonfinite_values_fail_closed():
    clock = Clock()
    clock.now = 100.0
    budget = EnrolmentBudget(clock=clock)
    assert budget.reserve("8.8.8.8")
    for bad in (99.0, float("nan"), float("inf"), float("-inf")):
        clock.now = bad
        assert not budget.reserve("1.1.1.1")
    clock.now = 101.0
    assert budget.reserve("1.1.1.1")
