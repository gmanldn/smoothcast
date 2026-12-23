"""Smoothing, ETA wording and row view-model edge cases of transfer_progress (#3098)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import transfer_progress as tp

MIB = tp.MIB


@pytest.mark.parametrize("n,text", [(0, "0.0 MB"), (MIB, "1.0 MB"), (1536 * 1024, "1.5 MB"),
                                    (1024 * MIB - 1, "1024.0 MB"), (1024 * MIB, "1.00 GB"),
                                    (3 * 1024 * MIB, "3.00 GB")])
def test_fmt_bytes_unit_switch(n, text):
    assert tp.fmt_bytes(n) == text


@pytest.mark.parametrize("remaining,speed,text", [
    (0, 0, "a moment"), (-5, 10, "a moment"), (100, 0, None), (100, -1, None),
    (100, 100, "a few seconds"), (1000, 100, "5–15 seconds"),
    (100_000, 1000, "1–3 minutes"), (7200 * 1000, 1000, "92–172 minutes")])
def test_eta_range(remaining, speed, text):
    assert tp.eta_range(remaining, speed) == text


def test_eta_range_never_lies_with_zero_lower_bound():
    lo_hi = tp.eta_range(100, 12)       # hi ~ 11.9s, lo ~ 6.4s: bucket floors to 5, not 0
    assert lo_hi == "5–15 seconds"


def test_meter_smooths_with_ema_and_tracks_instant():
    m = tp.Meter()
    m.sample(0, 0)
    assert m.speed == 0.0
    m.sample(1, 100)
    assert m.speed == m.inst == 100
    m.sample(2, 300)                          # inst 200
    assert m.inst == 200 and m.speed == pytest.approx(0.3 * 200 + 0.7 * 100)


def test_meter_ignores_bad_samples_and_same_timestamp():
    m = tp.Meter()
    m.sample(1, 10)
    for now, got in ((None, 5), ("1", 5), (True, 5), (float("nan"), 5), (-1, 5), (2, None), (2, -3), (2, float("nan"))):
        m.sample(now, got)
    assert m.last == (1, 10) and m.speed == 0.0
    m.sample(1, 50)                           # same time: no division by zero, anchor moves
    assert m.speed == 0.0 and m.last == (1, 50)
    m.sample(0.5, 60)                         # clock going backwards: no negative speed
    assert m.speed == 0.0 and m.last == (0.5, 60)


def test_meter_resets_when_received_goes_backwards():
    m = tp.Meter()
    m.sample(0, 0)
    m.sample(1, 1000)
    m.sample(2, 100)                          # resumed from earlier offset
    assert m.speed == 0.0 and m.inst == 0.0 and m.last == (2, 100)
    m.sample(3, 300)
    assert m.speed == 200.0


@pytest.mark.parametrize("node,dest,stored,text", [
    (None, None, False, "This device · Still on your device"),
    ("Den", "TV", True, "This device → Den → TV · Stored on Den"),
    ("TV", "TV", False, "This device → TV · Still on your device"),
    (None, "TV", True, "This device → TV · Still on your device")])
def test_route_text(node, dest, stored, text):
    assert tp.route_text("This device", node, dest, stored) == text


def test_view_transferring_with_speed_and_eta():
    m = tp.Meter()
    m.sample(0, 0)
    m.sample(1, 2 * MIB)
    row = tp.view({"state": "transferring", "size": 20 * MIB, "received_bytes": 2 * MIB, "name": "a.mkv",
                   "target": {"node": "Den"}, "durable_bytes": 1}, m, dest="TV")
    assert row["percent"] == 10 and row["label"] == "Sending" and row["can_pause"] and row["can_cancel"]
    assert row["detail"].startswith("2.0 MB of 20.0 MB · 2.0 MB/s · about ") and row["detail"].endswith(" left")
    assert row["route"] == "This device → Den → TV · Stored on Den"
    assert row["aria"] == "a.mkv: Sending, 10 percent" and row["resume"] is None and row["error"] is None


def test_view_without_speed_has_no_rate_and_clamps_overshoot():
    row = tp.view({"state": "transferring", "size": 100, "received_bytes": 500}, tp.Meter())
    assert row["percent"] == 100 and "MB/s" not in row["detail"] and row["aria"].startswith("File:")


def test_view_unknown_size_and_junk_numbers():
    row = tp.view({"state": "negotiating", "size": "big", "received_bytes": -4}, tp.Meter())
    assert row["percent"] == 0 and row["detail"] == "" and row["can_pause"] is True
    assert tp.view({"size": True, "received_bytes": float("nan")}, tp.Meter())["percent"] == 0


@pytest.mark.parametrize("state", [None, "weird", 5])
def test_view_unknown_state_is_failed(state):
    row = tp.view({"state": state}, tp.Meter())
    assert row["state"] == "failed" and row["label"] == "Didn't work" and not row["can_cancel"]


def test_playing_is_only_shown_when_receiver_confirmed():
    s = {"state": "playing", "size": 1, "received_bytes": 1}
    assert tp.view(s, tp.Meter())["label"] == "Ready to play"
    assert tp.view(s, tp.Meter(), receiver_confirmed=True)["label"] == "Playing"


@pytest.mark.parametrize("state,cancel", [("ready", True), ("buffering", True), ("completed", False),
                                          ("cancelled", False), ("failed", False)])
def test_can_cancel_by_state(state, cancel):
    row = tp.view({"state": state}, tp.Meter())
    assert row["can_cancel"] is cancel and row["can_pause"] is False


@pytest.mark.parametrize("state", ["negotiating", "transferring"])
def test_missing_source_file_offers_resume_instead_of_pause(state):
    row = tp.view({"state": state, "size": 10, "received_bytes": 5}, tp.Meter(), file_available=False)
    assert row["state"] == "failed" and row["label"] == "Paused" and row["can_pause"] is False
    assert row["can_cancel"] is True and "same file again" in row["resume"]
    done = tp.view({"state": "completed"}, tp.Meter(), file_available=False)
    assert done["resume"] is None and done["label"] == "Done"


def test_error_is_passed_through_and_durable_bytes_validated():
    row = tp.view({"state": "failed", "error": "disk full", "durable_bytes": "x", "target": {"node": "Den"}}, tp.Meter())
    assert row["error"] == "disk full" and row["route"].endswith("Still on your device")


@pytest.mark.parametrize("a,b,same", [
    ({"name": "a", "size": 1}, {"name": "a", "size": 1}, True),
    ({"name": "a", "size": 1}, {"name": "b", "size": 1}, False),
    ({"name": "a", "size": 1}, {"name": "a", "size": 2}, False),
    ({"name": "a", "size": 1, "last_modified": 5}, {"name": "a", "size": 1, "last_modified": 5}, True),
    ({"name": "a", "size": 1, "last_modified": 5}, {"name": "a", "size": 1, "last_modified": 6}, False),
    ({"name": "a", "size": 1, "last_modified": 5}, {"name": "a", "size": 1}, True),
    ({"name": "a", "size": 1}, {"name": "a", "size": 1, "last_modified": 6}, True),
    ({}, {}, True)])
def test_same_file(a, b, same):
    assert tp.same_file(a, b) is same


def test_cast_confirm_three_outcomes():
    assert tp.cast_confirm("Film", "TV", ["Radio", "TV"]) == {
        "ask": "Cast Film to TV?", "suggest": "TV", "can_confirm": True}
    assert tp.cast_confirm("Film", "Gone", ["Radio"]) == {
        "ask": "Where should Film play?", "suggest": "Radio", "can_confirm": False}
    assert tp.cast_confirm("Film", None, ["Radio"])["can_confirm"] is False
    none = tp.cast_confirm("Film", "TV", [])
    assert none["suggest"] is None and none["can_confirm"] is False and "Up Next" in none["ask"]
