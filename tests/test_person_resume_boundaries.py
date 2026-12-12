"""Boundary guards for person_resume found by single-mutant testing (Refs #5002)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import person_resume as pr


def _row(**over):
    row = {"resident": "ann", "content_key": "film", "pos": 100.0, "dur": 1000.0,
           "updated_at": 50.0, "node_id": "B", "counter": 1}
    row.update(over)
    return row


def test_source_position_floors_speed_and_position():
    assert pr.source_position(10, 0.0, 0) == 1.0          # speed floored at 0.1
    assert pr.source_position(10, 0.5, 0) == 5.0
    assert pr.source_position(0, 1.0, -5) == 0.0          # never negative


def test_merge_orders_by_time_then_node_then_counter():
    s = pr.ResumeStore("me")
    assert s.apply([_row(node_id="A", counter=9, pos=1.0)], save=False) == 1
    assert s.apply([_row(node_id="B", counter=1, pos=2.0)], save=False) == 1     # node beats counter
    assert s.apply([_row(node_id="B", counter=1, pos=3.0)], save=False) == 0     # exact tie is not a change
    assert s.apply([_row(node_id="B", counter=2, pos=4.0)], save=False) == 1
    assert s.apply([_row(node_id="A", counter=99, pos=5.0)], save=False) == 0
    assert s.get("ann", "film")["pos"] == 4.0


def test_own_counter_resumes_after_the_highest_own_row_only():
    data = {"ann": {"a": {"pos": 20.0, "dur": 100.0, "updated_at": 1.0, "node_id": "me", "counter": 5},
                    "b": {"pos": 20.0, "dur": 100.0, "updated_at": 1.0, "node_id": "peer", "counter": 9}}}
    s = pr.ResumeStore("me", data)
    assert s.record("ann", "c", 20.0, 100.0, 2.0)
    assert s.get("ann", "c")["counter"] == 6
    assert s.record("ann", "d", 20.0, 100.0, 3.0) and s.get("ann", "d")["counter"] == 7


def test_record_refuses_unknown_inputs_and_keeps_exact_thresholds():
    s = pr.ResumeStore("me")
    assert not s.record("ann", "", 50.0, 100.0, 1.0)
    assert not s.record("ann", "f", 50.0, 0, 1.0) and not s.record("ann", "f", 0.0, 0, 1.0)
    assert s.record("ann", "f", pr.MIN_POS, 1000.0, 1.0) and s.get("ann", "f") is not None     # inclusive
    assert s.record("ann", "g", pr.MIN_POS - 0.1, 1000.0, 1.0) and s.get("ann", "g") is None
    assert s.record("ann", "h", 1000.0 * pr.NEAR_END - 1, 1000.0, 1.0) and s.get("ann", "h") is not None
    assert s.record("ann", "i", 1000.0 * pr.NEAR_END, 1000.0, 1.0) and s.get("ann", "i") is None
    assert s.record("ann", "j", 600.123, 1000.0, 1.0) and s.get("ann", "j")["pos"] == 600.1


def test_finishing_a_film_clears_its_row_and_still_reports_success(tmp_path):
    path = tmp_path / "r.json"
    s = pr.ResumeStore("me", path=path)
    assert s.record("ann", "f", 600.0, 1000.0, 1.0)
    assert [r["content_key"] for r in s.delta()] == ["f"]
    assert s.record("ann", "f", 990.0, 1000.0, 2.0) is True
    assert s.get("ann", "f") is None
    assert pr.ResumeStore("me", path=path).get("ann", "f") is None          # the clear was persisted


def test_counter_increments_per_write():
    s = pr.ResumeStore("me")
    s.record("ann", "a", 50.0, 1000.0, 1.0)
    s.record("ann", "b", 50.0, 1000.0, 2.0)
    assert (s.get("ann", "a")["counter"], s.get("ann", "b")["counter"]) == (1, 2)


def test_forgotten_time_is_exclusive_and_forgetting_is_monotone():
    s = pr.ResumeStore("me")
    s.forget_resident("ann", now=100.0)
    assert not s.record("ann", "f", 50.0, 1000.0, 100.0) and s.record("ann", "f", 50.0, 1000.0, 100.5)
    s.forget_resident("ann", now=50.0)
    assert s.forgotten["ann"] == 100.0 and "ann" not in s.records
    assert s.apply([_row(updated_at=100.0)], save=False) == 0
    assert s.apply([_row(updated_at=100.5)], save=False) == 1


def test_eviction_keeps_the_newest_exactly_at_the_cap():
    s = pr.ResumeStore("me")
    for i in range(pr.MAX_PER_RESIDENT):
        assert s.record("ann", f"k{i}", 50.0, 1000.0, float(i + 1))
    assert len(s.records["ann"]) == pr.MAX_PER_RESIDENT and "k0" in s.records["ann"]
    s.record("ann", "new", 50.0, 1000.0, 9999.0)
    assert len(s.records["ann"]) == pr.MAX_PER_RESIDENT
    assert "k0" not in s.records["ann"] and "new" in s.records["ann"] and "k1" in s.records["ann"]


def test_delta_since_is_exclusive_and_continue_row_is_newest_first_and_limited():
    s = pr.ResumeStore("me")
    for i in range(5):
        s.record("ann", f"k{i}", 50.0, 1000.0, float(i + 1))
    assert [r["content_key"] for r in s.delta(since=3.0)] == ["k3", "k4"]
    assert [r["content_key"] for r in s.continue_row("ann", limit=2)] == ["k4", "k3"]
    assert len(s.continue_row("ann", limit=5)) == 5


def test_peer_apply_bounds_are_exact():
    s = pr.ResumeStore("me")
    assert s.apply([_row(content_key=f"k{i}") for i in range(3)], limit=2, save=False) == 2
    s = pr.ResumeStore("me")
    row = _row()
    del row["counter"]
    assert s.apply([row], save=False) == 1 and s.get("ann", "film")["counter"] == 0
    assert s.apply([_row(content_key="c1", counter=-1)], save=False) == 0
    assert s.apply([_row(content_key="c2", counter=2**53)], save=False) == 0
    assert s.apply([_row(content_key="c3", counter=2**53 - 1)], save=False) == 1
    assert s.apply([_row(content_key="d1", dur=0.0, pos=0.0)], save=False) == 0
    assert s.apply([_row(content_key="d2", pos=-0.5)], save=False) == 0
    assert s.apply([_row(content_key="d3", pos=1000.0)], save=False) == 1        # position may equal duration
    assert s.apply([_row(content_key="d4", pos=1000.5)], save=False) == 0


def test_peer_row_at_the_tombstone_instant_is_refused_and_save_false_writes_nothing(tmp_path):
    path = tmp_path / "r.json"
    s = pr.ResumeStore("me", path=path)
    s.apply_tombstones({"ann": 50.0}, save=False)
    assert s.apply([_row(updated_at=50.0)], save=False) == 0
    assert s.apply([_row(updated_at=51.0)], save=False) == 1
    assert not path.exists()
    assert s.apply([_row(content_key="other", updated_at=52.0)]) == 1 and path.exists()


def test_tombstones_are_monotone_inclusive_and_drop_empty_residents():
    s = pr.ResumeStore("me")
    s.apply([_row(updated_at=50.0), _row(content_key="late", updated_at=60.0)], save=False)
    assert s.apply_tombstones({"ann": 50.0}, save=False) == 1
    assert list(s.records["ann"]) == ["late"]                                   # row at the instant is purged
    assert s.apply_tombstones({"ann": 50.0}, save=False) == 0                   # same time is no change
    assert s.apply_tombstones({"ann": 40.0}, save=False) == 0
    assert s.apply_tombstones({"ann": 60.0}, save=False) == 1
    assert "ann" not in s.records                                               # emptied resident is removed
    assert s.apply_tombstones({"bob": float("inf")}, save=False) == 0 and "bob" not in s.forgotten


def test_restart_restores_tombstones_and_refuses_oversized_files(tmp_path):
    path = tmp_path / "r.json"
    s = pr.ResumeStore("me", path=path)
    s.record("ann", "f", 50.0, 1000.0, 1.0)
    s.forget_resident("ann", now=100.0)
    again = pr.ResumeStore("me", path=path)
    assert again.forgotten == {"ann": 100.0}
    assert again.apply([_row(updated_at=90.0)], save=False) == 0
    body = json.dumps({"version": 1, "records": [_row()], "forgotten": {}}).encode()
    fits = tmp_path / "fits.json"
    fits.write_bytes(body + b" " * (pr.MAX_FILE_BYTES - len(body)))
    assert pr.ResumeStore("me", path=fits).get("ann", "film") is not None      # exactly at the limit loads
    big = tmp_path / "big.json"
    big.write_bytes(body + b" " * (pr.MAX_FILE_BYTES + 1 - len(body)))
    assert pr.ResumeStore("me", path=big).records == {}                        # one byte over is refused


def test_prompt_formats_hours_minutes_and_seconds():
    s = pr.ResumeStore("me")
    for key, pos, text in (("a", 3600, "Resume from 1:00:00"), ("b", 3905, "Resume from 1:05:05"),
                           ("c", 3599, "Resume from 59:59"), ("d", 65, "Resume from 1:05")):
        s.apply([_row(content_key=key, pos=float(pos), dur=20000.0)], save=False)
        assert s.prompt("ann", key) == text
    assert s.prompt(None, "a") is None and s.prompt("ann", "zzz") is None
