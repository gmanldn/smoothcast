"""Quiet-hours windows, merging and fades (#375); fixed datetimes, no clock."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import house_rules as hr

MON = datetime(2026, 11, 30)  # a Monday


def at(day_offset, hh, mm=0):
    return MON + timedelta(days=day_offset, hours=hh, minutes=mm)


NIGHT = {"days": ["mon"], "start": "22:00", "end": "07:00", "cap": 0.3, "block_new": True}
DAY = {"start": "13:00", "end": "15:00", "cap": 0.5}


@pytest.mark.parametrize("local, on", [
    (at(0, 12, 59), False), (at(0, 13, 0), True), (at(0, 14, 59), True), (at(0, 15, 0), False),
])
def test_same_day_window_is_half_open_and_defaults_to_every_day(local, on):
    assert bool(hr.active([DAY], local)) is on
    assert bool(hr.active([DAY], at(3, local.hour, local.minute))) is on


def test_midnight_crossing_tail_belongs_to_start_day():
    assert hr.active([NIGHT], at(0, 22, 0))
    assert hr.active([NIGHT], at(0, 21, 59)) == []
    assert hr.active([NIGHT], at(1, 6, 59))      # Tuesday early tail, started Monday
    assert hr.active([NIGHT], at(1, 7, 0)) == []
    assert hr.active([NIGHT], at(0, 3, 0)) == []  # Monday 03:00 belongs to Sunday's start
    assert hr.active([NIGHT], at(1, 23, 0)) == []  # Tuesday evening: not a listed day


@pytest.mark.parametrize("bad", [
    {}, {"start": "25"}, {"start": "aa:bb", "end": "07:00"}, {"start": None, "end": "07:00"},
    {"start": "10:00", "end": "11:00", "days": 5}, "junk", None,
])
def test_malformed_rules_are_skipped_not_fatal(bad):
    assert hr.active([bad, DAY], at(0, 14)) == [DAY]
    assert hr.active(None, at(0, 14)) == []


def test_effective_merges_lowest_cap_and_any_block():
    other = {"start": "21:00", "end": "23:00", "cap": 0.2}
    eff = hr.effective([NIGHT, other], at(0, 22, 30), guest_ceiling=0.9)
    assert eff["cap"] == 0.2 and eff["block_new"] is True and eff["quiet"] is True
    assert eff["until"] == "23:00" and not eff["override"]  # two rules: latest end
    assert "20%" in eff["message"]
    assert hr.effective([NIGHT, other], at(0, 22, 30), guest_ceiling=0.1)["cap"] == 0.1


def test_effective_single_rule_message_strips_leading_zero_only():
    eff = hr.effective([NIGHT], at(1, 6, 0))
    assert eff["until"] == "07:00" and eff["message"] == "Quiet hours: max 30% until 7:00."
    late = hr.effective([{"start": "10:00", "end": "11:30", "cap": 0.5}], at(0, 10, 30))
    assert late["message"] == "Quiet hours: max 50% until 11:30."


def test_effective_quiet_without_cap_has_no_message_or_cap():
    eff = hr.effective([{"start": "10:00", "end": "11:00", "block_new": True}], at(0, 10, 5))
    assert eff["cap"] is None and eff["message"] == "" and eff["quiet"] and eff["block_new"]


def test_effective_quiet_off_passes_guest_ceiling_through():
    eff = hr.effective([DAY], at(0, 9), guest_ceiling=0.6)
    assert eff == {"cap": 0.6, "block_new": False, "quiet": False, "message": "", "until": None,
                   "override": False}
    assert hr.effective([], at(0, 9))["cap"] is None


def test_override_boundary_and_expiry_returns_to_rules():
    until = hr.override(100.0)
    assert until == 100.0 + hr.OVERRIDE_S
    during = hr.effective([NIGHT], at(0, 23), guest_ceiling=0.8, override_until=until, now=until - 1)
    assert during["override"] and during["cap"] == 0.8 and not during["block_new"]
    after = hr.effective([NIGHT], at(0, 23), override_until=until, now=until)
    assert not after["override"] and after["cap"] == 0.3


@pytest.mark.parametrize("requested, eff_cap, expected", [
    (0.5, None, (0.5, False)), (0.3, 0.3, (0.3, False)), (0.31, 0.3, (0.3, True)), (0.0, 0.0, (0.0, False)),
])
def test_clamp(requested, eff_cap, expected):
    assert hr.clamp(requested, {"cap": eff_cap}) == expected


@pytest.mark.parametrize("current, cap, started, expected", [
    (0.8, 0.3, True, {"from": 0.8, "to": 0.3, "seconds": hr.FADE_S}),
    (0.8, 0.3, False, None), (0.3, 0.3, True, None), (0.2, 0.3, True, None), (0.8, None, True, None),
])
def test_fade_plan(current, cap, started, expected):
    assert hr.fade_plan(current, {"cap": cap}, started) == expected


def test_can_start_host_exempt_and_message_fallbacks():
    assert hr.can_start({"block_new": False}) == (True, "")
    ok, msg = hr.can_start({"block_new": True, "until": "07:00"})
    assert not ok and "07:00" in msg
    assert "end of quiet hours" in hr.can_start({"block_new": True})[1]
    assert hr.can_start({"block_new": True}, host=True) == (True, "")


def test_transitioned_only_on_entering():
    assert hr.transitioned([DAY], at(0, 12, 59), at(0, 13, 0))
    assert not hr.transitioned([DAY], at(0, 13, 0), at(0, 13, 1))
    assert not hr.transitioned([DAY], at(0, 15, 0), at(0, 15, 1))
    assert not hr.transitioned([], at(0, 12), at(0, 13))
