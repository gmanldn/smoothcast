"""Fixed runtime SQLite evidence, no hardware, network or wall-clock dependency."""
import copy
import sqlite3
import threading

import pytest
from sqlite_observe import Metrics, valid


def test_lock_wait_and_held_are_separate_and_failure_preserved():
    ticks = iter([0, 6_000_000, 56_000_000, 100_000_000, 100_000_000, 101_000_000])
    observed = Metrics(clock=lambda: next(ticks))
    lock = threading.RLock()
    with observed.operation("replica_snapshot", lock):
        pass
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        with observed.operation("replica_changes", lock):
            raise sqlite3.OperationalError("database is locked")
    value = observed.snapshot()
    assert valid(value)
    first = value["operations"]["replica_snapshot"]
    assert first["wait"] == [0, 0, 1, 0, 0, 0, 0, 0]
    assert first["held"] == [0, 0, 0, 1, 0, 0, 0, 0]
    failed = value["operations"]["replica_changes"]
    assert (failed["failed"], failed["busy"]) == (1, 1)
    assert failed["held"][0] == 1


def test_cache_outcomes_and_snapshot_isolation():
    observed = Metrics()
    for outcome in ("ram_hit", "disk_hit", "miss", "error"):
        observed.cache_result(outcome)
    value = observed.snapshot()
    assert value["cache_results"] == dict.fromkeys(("ram_hit", "disk_hit", "miss", "error"), 1)
    assert valid(value)
    assert Metrics().snapshot()["generation"] != value["generation"]
    value["operations"]["replica_search"]["wait"][0] = 999
    assert observed.snapshot()["operations"]["replica_search"]["wait"][0] == 0
    assert not valid(value)


@pytest.mark.parametrize("alter", [
    lambda x: x.update(private="SECRET"),
    lambda x: x["operations"].update(private={}),
    lambda x: x["cache_results"].update(error=True),
    lambda x: x["operations"]["replica_changes"].update(busy=1),
    lambda x: x["operations"]["replica_changes"]["held"].append(0),
    lambda x: x.update(generation="secret"),
])
def test_invalid_evidence_rejected(alter):
    value = copy.deepcopy(Metrics().snapshot())
    alter(value)
    assert not valid(value)


def _held_bucket(held_ns):
    ticks = iter([0, 0, held_ns])
    observed = Metrics(clock=lambda: next(ticks))
    with observed.operation("knowledge_get", threading.Lock()):
        pass
    return observed.snapshot()["operations"]["knowledge_get"]["held"].index(1)


@pytest.mark.parametrize("held_ns, bucket", [
    (0, 0), (1_000_000, 0), (1_000_001, 1), (5_000_000, 1), (1_000_000_000, 6),
    (1_000_000_001, 7), (10**15, 7),
])
def test_bucket_upper_bounds_are_inclusive_and_the_last_bucket_catches_overflow(held_ns, bucket):
    assert _held_bucket(held_ns) == bucket


def test_a_clock_that_runs_backwards_lands_in_the_first_bucket_not_a_wrapped_index():
    assert _held_bucket(-5_000_000) == 0


@pytest.mark.parametrize("error, busy", [
    (sqlite3.OperationalError("disk I/O error"), False),
    (sqlite3.OperationalError("database table is locked"), True),
    (sqlite3.IntegrityError("constraint failed"), False),
    (ValueError("database is locked"), False),
    (KeyboardInterrupt(), False),
])
def test_only_sqlite_lock_contention_counts_as_busy_and_every_failure_propagates(error, busy):
    observed = Metrics()
    lock = threading.Lock()
    with pytest.raises(type(error)):
        with observed.operation("replica_search", lock):
            raise error
    row = observed.snapshot()["operations"]["replica_search"]
    assert (row["failed"], row["busy"]) == (1, int(busy))
    assert lock.acquire(blocking=False), "a failed operation must release the owner lock"
    lock.release()
    assert valid(observed.snapshot())


@pytest.mark.parametrize("code, busy", [(5, True), (6, True), (517, True), (262, True),
                                         (1, False), (13, False), (266, False), (261, True)])
def test_extended_result_codes_are_classified_by_their_primary_code(code, busy):
    exc = sqlite3.OperationalError("any text")
    exc.sqlite_errorcode = code
    observed = Metrics()
    with pytest.raises(sqlite3.OperationalError):
        with observed.operation("replica_holders", threading.Lock()):
            raise exc
    assert observed.snapshot()["operations"]["replica_holders"]["busy"] == int(busy)


@pytest.mark.parametrize("alter", [
    lambda x: x["operations"]["knowledge_get"]["wait"].__setitem__(0, True),
    lambda x: x["operations"]["knowledge_get"]["wait"].__setitem__(0, -1),
    lambda x: [x["operations"]["knowledge_get"][k].__setitem__(0, 2**53) for k in ("wait", "held")],
    lambda x: x["cache_results"].__setitem__("miss", 1.0),
    lambda x: x["bucket_upper_ms"].reverse(),
])
def test_counters_must_be_real_bounded_non_negative_integers(alter):
    value = copy.deepcopy(Metrics().snapshot())
    assert valid(value)
    alter(value)
    assert not valid(value)


def test_a_coded_non_busy_error_is_not_busy_even_if_its_text_says_locked():
    exc = sqlite3.OperationalError("database is locked")
    exc.sqlite_errorcode = 1
    observed = Metrics()
    with pytest.raises(sqlite3.OperationalError):
        with observed.operation("replica_holders", threading.Lock()):
            raise exc
    assert observed.snapshot()["operations"]["replica_holders"]["busy"] == 0
