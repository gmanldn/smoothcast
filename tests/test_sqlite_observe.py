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
