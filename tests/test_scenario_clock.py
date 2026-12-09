"""Deterministic clock contracts and real update-admission scenarios."""
import random

import pytest

from scenario_clock import ScenarioClock
import update_admission


def test_order_and_nested_equal_time_events():
    clock = ScenarioClock(10)
    seen = []

    def first():
        seen.append(clock())
        clock.at(12, "nested", lambda: seen.append(clock()))

    clock.at(13, "last", lambda: seen.append(clock()))
    clock.at(12, "first", first)
    clock.at(12, "second", lambda: seen.append(clock()))
    clock.advance(2)
    assert clock.trace == [(12, "first"), (12, "second"), (12, "nested")]
    assert seen == [12, 12, 12]
    clock.advance(2)
    assert clock() == 14 and seen[-1] == 13


@pytest.mark.parametrize("bad", [-1, float("inf"), float("nan"), True, "1"])
def test_invalid_times_refused(bad):
    with pytest.raises(ValueError):
        ScenarioClock(bad)
    clock = ScenarioClock()
    with pytest.raises(ValueError):
        clock.at(bad, "bad", lambda: None)
    with pytest.raises(ValueError):
        clock.advance(bad)
    assert clock() == 0 and clock.trace == []


def test_budget_stops_self_scheduling_fault():
    clock = ScenarioClock(max_events=3)

    def repeat():
        clock.at(clock(), "repeat", repeat)

    clock.at(1, "repeat", repeat)
    with pytest.raises(RuntimeError, match="budget"):
        clock.advance(10)
    assert clock() == 1 and len(clock.trace) == 3


def test_recursive_advance_does_not_rewind_clock():
    clock = ScenarioClock()
    clock.at(2, "recursive", lambda: clock.advance(10))
    with pytest.raises(RuntimeError, match="recursive"):
        clock.advance(5)
    assert clock() == 2
    clock.advance(3)
    assert clock() == 5


@pytest.mark.parametrize("seed", [0, 1, 42, 2028])
def test_seeded_activity_faults_preserve_real_admission(seed):
    def run():
        clock = ScenarioClock()
        gate = update_admission.Admission()
        rng = random.Random(seed)
        outcomes = []
        work = gate.wrap(lambda: "fenced")(lambda: "admitted")

        def attempt(busy):
            admitted = gate.reserve(lambda: busy)
            assert admitted is (busy is False)
            assert work() == ("fenced" if admitted else "admitted")
            if admitted:
                gate.release()
            assert work() == "admitted"
            outcomes.append(admitted)

        for i in range(64):
            busy = rng.choice([True, False, None, 0])
            clock.at(rng.randrange(20), f"attempt-{i}", lambda value=busy: attempt(value))
        clock.advance(20)
        assert len(outcomes) == 64 and any(outcomes) and not all(outcomes)
        return clock.trace, outcomes

    assert run() == run()


def test_virtual_time_drives_real_refusal_log_throttle(monkeypatch):
    import error_log

    clock = ScenarioClock()
    logs = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: logs.append((clock(), message)))
    refusal = update_admission.RefusalLog(clock=clock)
    for when, reason in [(0, "busy"), (1, "busy"), (2, "unknown"), (59, "busy"), (60, "busy")]:
        clock.at(when, reason, lambda code=reason: refusal(code))
    clock.advance(60)
    assert [(when, msg.rsplit("=", 1)[-1]) for when, msg in logs] == [
        (0, "busy"), (2, "unknown"), (60, "busy")]
