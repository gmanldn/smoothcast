"""Boundary and eviction coverage for house_health (#386). Pure, no clocks."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import house_health as hh

HB = {"node": "Lounge PC", "version": "2.2.10", "platform": "linux", "uptime_s": 1, "sessions": 0,
      "roots": {"Movies": 500 * 10**9}, "encoders": ["cpu"]}


@pytest.mark.parametrize("patch,why", [
    ({"node": "/home/bob"}, "bad_node"), ({"node": "bob@host"}, "bad_node"), ({"node": "C:\\x"}, "bad_node"),
    ({"node": ""}, "bad_node"), ({"node": "x" * 41}, "bad_node"), ({"node": 5}, "bad_node"),
    ({"version": "2.2"}, "bad_version"), ({"version": "2.2.10-beta"}, "bad_version"), ({"version": 3}, "bad_version"),
    ({"platform": "amiga"}, "malformed"), ({"uptime_s": -1}, "malformed"), ({"uptime_s": True}, "malformed"),
    ({"sessions": 10**9 + 1}, "malformed"), ({"sessions": 1.5}, "malformed"),
    ({"roots": []}, "malformed"), ({"roots": {f"r{i}": 1 for i in range(17)}}, "malformed"),
    ({"roots": {"/etc": 1}}, "bad_root"), ({"roots": {"ok": -1}}, "bad_root"), ({"roots": {"ok": 1.0}}, "bad_root"),
    ({"roots": {"ok": 10**15 + 1}}, "bad_root"),
    ({"encoders": "cpu"}, "malformed"), ({"encoders": ["gpu9000"]}, "malformed"), ({"encoders": ["cpu"] * 9}, "malformed"),
])
def test_validate_rejects_each_bad_field(patch, why):
    assert hh.validate({**HB, **patch}) == (None, why)


@pytest.mark.parametrize("raw", [[], 7, None, "not json", b"{", b"[1]", '"x"'])
def test_validate_non_object_or_unparseable_is_malformed(raw):
    assert hh.validate(raw) == (None, "malformed")


def test_validate_missing_required_and_boundary_values_ok():
    assert hh.validate({"version": "1.0.0"}) == (None, "malformed")
    ok, why = hh.validate({"node": "a", "version": "99999.99999.99999", "uptime_s": 10**9, "roots": {"r": 0}})
    assert why == "" and ok["platform"] == "other" and ok["sessions"] == 0 and ok["roots"] == {"r": 0}
    assert hh.validate(json.dumps(HB).encode())[1] == ""
    assert hh.validate(b"x" * (hh.MAX_BYTES + 1)) == (None, "too_large")


def test_validate_dedupes_and_sorts_encoders():
    ok, _ = hh.validate({**HB, "encoders": ["vaapi", "cpu", "cpu"]})
    assert ok["encoders"] == ["cpu", "vaapi"]


def test_board_rejects_invalid_and_evicts_oldest_at_capacity(monkeypatch):
    monkeypatch.setattr(hh, "MAX_NODES", 3)
    b = hh.Board()
    assert b.heartbeat({"node": "x"}, 0) == (False, "malformed")
    for i, t in enumerate((10, 5, 20)):
        assert b.heartbeat({**HB, "node": f"n{i}"}, t) == (True, "")
    b.heartbeat({**HB, "node": "n0"}, 30)           # known node refreshes, no eviction
    assert set(b.nodes) == {"n0", "n1", "n2"}
    b.heartbeat({**HB, "node": "new"}, 40)          # n1 has the oldest receive time
    assert set(b.nodes) == {"n0", "n2", "new"}


def test_receiver_cap_and_name_truncation(monkeypatch):
    b = hh.Board()
    b.receivers = {f"r{i}": {"reachable": True, "seen": 0} for i in range(500)}
    b.set_receiver("extra", True, 1)                # full: a new name is refused
    assert "extra" not in b.receivers
    b.set_receiver("r3", False, 2)                  # an existing name may still update
    assert b.receivers["r3"]["reachable"] is False
    b2 = hh.Board()
    b2.set_receiver("n" * 100, 1, 0)
    assert list(b2.receivers) == ["n" * 60] and b2.receivers["n" * 60]["reachable"] is True


@pytest.mark.parametrize("free,status", [(hh.RED_FREE - 1, "red"), (hh.RED_FREE, "amber"),
                                         (hh.AMBER_FREE - 1, "amber"), (hh.AMBER_FREE, "green")])
def test_disk_thresholds_are_strict(free, status):
    b = hh.Board()
    b.heartbeat({**HB, "roots": {"Disk": free}}, 0)
    assert b.rows(1)[0]["status"] == status


def test_offline_boundary_and_minutes_floor():
    b = hh.Board()
    b.heartbeat(HB, 0)
    assert b.rows(hh.OFFLINE_S)[0]["online"] is True
    row = b.rows(hh.OFFLINE_S + 1)[0]
    assert row["status"] == "red" and row["online"] is False and "1 min" in row["reasons"][0]
    assert "5 min" in b.rows(300)[0]["reasons"][0]


def test_outdated_node_is_amber_and_worst_status_wins_and_sorting():
    b = hh.Board()
    b.heartbeat({**HB, "node": "old", "version": "2.1.9", "roots": {"A": hh.RED_FREE - 1}}, 0)
    b.heartbeat({**HB, "node": "Zed"}, 0)
    b.heartbeat({**HB, "node": "alpha", "version": "2.1.9"}, 0)
    b.set_receiver("TV", False, 0)
    b.set_receiver("Box", True, 0)
    rows = b.rows(1)
    by = {r["node"]: r for r in rows}
    assert by["old"]["status"] == "red" and by["old"]["reasons"][0] == "Update available" and len(by["old"]["reasons"]) == 2
    assert by["alpha"]["status"] == "amber" and by["Zed"]["status"] == "green"
    assert by["TV"]["status"] == "amber" and "isn't answering" in by["TV"]["reasons"][0]
    assert by["Box"]["reasons"] == [] and by["Box"]["kind"] == "receiver"
    assert [r["node"] for r in rows] == ["old", "alpha", "TV", "Box", "Zed"]


def test_summary_and_empty_board():
    b = hh.Board()
    assert b.rows(0) == [] and b.summary(0) == "Everything looks good."
    b.heartbeat(HB, 0)
    assert b.summary(1) == "Everything looks good."
    assert b.summary(1000) == "1 of 1 need attention."
