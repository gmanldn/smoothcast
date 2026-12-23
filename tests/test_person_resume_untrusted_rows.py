"""Peer or stored resume rows are untrusted: junk numbers never abort a batch or pin a row."""
import math

import pytest

import person_resume as pr


def _row(**over):
    row = {"resident": "ann", "content_key": "film", "pos": 100.0, "dur": 1000.0,
           "updated_at": 50.0, "node_id": "peer", "counter": 1}
    row.update(over)
    return row


GOOD = _row(content_key="good")
JUNK = [
    {"pos": 10**400}, {"dur": 10**400}, {"updated_at": 10**400}, {"counter": 10**400},
    {"counter": math.inf}, {"updated_at": math.nan}, {"updated_at": math.inf},
    {"pos": math.inf, "dur": math.inf}, {"dur": math.inf},
]


@pytest.mark.parametrize("over", JUNK)
def test_junk_row_is_skipped_and_the_rest_of_the_batch_applies(over):
    store = pr.ResumeStore("me")
    assert store.apply([_row(**over), GOOD], save=False) == 1
    assert list(store.records["ann"]) == ["good"]


@pytest.mark.parametrize("junk", [math.nan, math.inf])
def test_non_finite_timestamp_cannot_pin_a_row_against_newer_writes(junk):
    store = pr.ResumeStore("me")
    store.apply([_row(updated_at=junk)], save=False)
    assert store.apply([_row(updated_at=60.0, pos=200.0)], save=False) == 1
    assert store.get("ann", "film")["pos"] == 200.0


@pytest.mark.parametrize("at", [math.inf, math.nan])
def test_non_finite_tombstone_cannot_erase_a_resident_forever(at):
    store = pr.ResumeStore("me")
    store.apply([GOOD], save=False)
    assert store.apply_tombstones({"ann": at}, save=False) == 0
    assert store.get("ann", "good") is not None
    assert store.record("ann", "k2", 100.0, 1000.0, 70.0) is True


@pytest.mark.parametrize("over", [{"updated_at": math.inf}, {"updated_at": math.nan}, {"dur": math.inf},
                                  {"pos": math.inf, "dur": math.inf}])
def test_refused_row_is_not_stored(over):
    store = pr.ResumeStore("me")
    assert store.apply([_row(**over)], save=False) == 0
    assert store.get("ann", "film") is None
