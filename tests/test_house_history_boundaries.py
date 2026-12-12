"""Boundary guards for house_history found by single-mutant testing (Refs #5108)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import house_history as h

LOUNGE = {"id": "lounge", "name": "Lounge"}
T0 = 1_700_000_000.0
GOOD = {"seq": 3, "ts": T0, "room_id": "lounge", "room": "Lounge", "private_to": [],
        "content_key": "qh:film-1", "title": "Film One", "resident": None, "watched_seconds": 90}


def _hist(tmp_path, events=(), seq=None, name="h.json"):
    path = tmp_path / name
    doc = {"version": 1, "events": list(events)}
    if seq is not None:
        doc["seq"] = seq
    path.write_bytes(json.dumps(doc).encode())
    return h.History(path, lambda: T0)


def _clock(t):
    box = [t]
    return h.History(None, lambda: box[0]), box


def test_event_numbers_reject_bool_and_keep_zero_and_limits(tmp_path):
    assert _hist(tmp_path, [dict(GOOD, ts=True)]).events == []
    assert _hist(tmp_path, [dict(GOOD, watched_seconds=True)]).events == []
    assert len(_hist(tmp_path, [dict(GOOD, ts=0)]).events) == 1                       # zero is a valid time
    assert len(_hist(tmp_path, [dict(GOOD, watched_seconds=0)]).events) == 1
    assert _hist(tmp_path, [dict(GOOD, seq=0)]).events == []
    assert len(_hist(tmp_path, [dict(GOOD, seq=h.MAX_SEQ)]).events) == 1
    assert _hist(tmp_path, [dict(GOOD, seq=h.MAX_SEQ + 1)]).events == []
    assert len(_hist(tmp_path, [dict(GOOD, ts=h.MAX_TS)]).events) == 1
    assert _hist(tmp_path, [dict(GOOD, ts=h.MAX_TS + 1)]).events == []


def test_private_owner_list_is_capped_at_twenty(tmp_path):
    owners = [f"o{i}" for i in range(21)]
    assert len(_hist(tmp_path, [dict(GOOD, private_to=owners[:20])]).events) == 1
    assert _hist(tmp_path, [dict(GOOD, private_to=owners)]).events == []


def test_loaded_text_is_truncated_and_watch_time_is_whole_seconds(tmp_path):
    e = _hist(tmp_path, [dict(GOOD, room_id="r" * 70, room="n" * 70, content_key="k" * 140,
                              title="t" * 210, resident="p" * 70, watched_seconds=90.9)]).events[0]
    assert (len(e["room_id"]), len(e["room"]), len(e["content_key"]), len(e["title"]), len(e["resident"])) \
        == (64, 60, 128, 200, 64)
    assert e["watched_seconds"] == 90 and type(e["watched_seconds"]) is int


def test_start_truncates_what_it_writes():
    hh, _ = _clock(T0)
    room = {"id": "r" * 70, "name": "n" * 70, "private_to": [f"o{i}" for i in range(25)]}
    hh.start(room, {"content_key": "k" * 140, "title": "t" * 210})
    e = hh.events[0]
    assert (len(e["room_id"]), len(e["room"]), len(e["content_key"]), len(e["title"]), len(e["private_to"])) \
        == (64, 60, 128, 200, 20)


def test_stop_stores_whole_seconds_and_persists(tmp_path):
    hh = h.History(tmp_path / "h.json", lambda: T0)
    seq = hh.start(LOUNGE, {"title": "x"})
    assert hh.stop(seq, 100.9) and hh.events[0]["watched_seconds"] == 100
    assert h.History(tmp_path / "h.json", lambda: T0).events[0]["watched_seconds"] == 100
    assert hh.stop(seq, "100") is True and len(hh.events) == 0             # non-numeric counts as too short


def test_file_size_limit_is_exact_and_non_list_events_are_refused(tmp_path):
    body = json.dumps({"seq": 3, "events": [GOOD]}).encode()
    fits = tmp_path / "fits.json"
    fits.write_bytes(body + b" " * (h.MAX_FILE_BYTES - len(body)))
    assert len(h.History(fits, lambda: T0).events) == 1
    big = tmp_path / "big.json"
    big.write_bytes(body + b" " * (h.MAX_FILE_BYTES + 1 - len(body)))
    assert h.History(big, lambda: T0).events == []
    odd = tmp_path / "odd.json"
    odd.write_bytes(b'{"seq": 9, "events": "ab"}')
    assert h.History(odd, lambda: T0).seq == 0                                # not-a-list is refused before seq is read


def test_top_level_seq_bounds_without_events(tmp_path):
    assert _hist(tmp_path, [], seq=h.MAX_SEQ).seq == h.MAX_SEQ
    assert _hist(tmp_path, [], seq=h.MAX_SEQ + 1).seq == 0
    assert _hist(tmp_path, [], seq=True).seq == 0
    assert _hist(tmp_path, [], seq=7).seq == 7


def test_listing_limit_is_clamped_and_next_cursor_only_when_more():
    hh, _ = _clock(T0)
    for i in range(201):
        hh.events.append(dict(GOOD, seq=i + 1))
    hh.seq = 201
    assert len(hh.listing("x", "host", limit=0)["events"]) == 1
    assert len(hh.listing("x", "host", limit=1000)["events"]) == 200
    assert hh.listing("x", "host", limit=200)["next_cursor"] == 2
    few, _ = _clock(T0)
    for i in range(3):
        few.events.append(dict(GOOD, seq=i + 1))
    assert few.listing("x", "host", limit=3)["next_cursor"] is None               # exactly full: no next page
    assert few.listing("x", "host", limit=2)["next_cursor"] == 2
    assert [e["seq"] for e in hh.listing("x", "host", cursor=3)["events"]] == [2, 1]   # cursor is exclusive


def test_unfinished_plays_are_not_listed_and_clear_persists(tmp_path):
    hh = h.History(tmp_path / "h.json", lambda: T0)
    hh.start(LOUNGE, {"title": "pending"})
    assert hh.listing("x", "host")["events"] == []
    hh.stop(hh.start(LOUNGE, {"title": "done"}), 100)
    assert hh.clear("host") and h.History(tmp_path / "h.json", lambda: T0).events == []


def test_only_a_plausible_clock_is_used_and_bounds_are_inclusive():
    hh, box = _clock(T0)
    hh.start(LOUNGE, {})
    box[0] = h.MIN_SANE_CLOCK
    hh.start(LOUNGE, {})
    assert hh.events[-1]["ts"] == h.MIN_SANE_CLOCK                               # not the previous event's time
    top, box = _clock(h.MAX_SANE_CLOCK)
    top.start(LOUNGE, {})
    assert top.events[-1]["ts"] == h.MAX_SANE_CLOCK
    box[0] = h.MAX_SANE_CLOCK + 1
    top.start(LOUNGE, {})
    assert top.events[-1]["ts"] == h.MAX_SANE_CLOCK                              # bad clock reuses the newest time
    assert len(top.events) == 2


def test_bad_clock_before_any_event_falls_back_to_the_floor_and_text_clock_is_harmless():
    hh, box = _clock(5.0)
    hh.start(LOUNGE, {})
    assert hh.events[0]["ts"] == float(h.MIN_SANE_CLOCK)
    box[0] = "noon"
    hh.start(LOUNGE, {})                                                          # must not raise or prune
    assert len(hh.events) == 2


def test_retention_cutoff_keeps_an_event_exactly_two_years_old():
    hh, box = _clock(T0)
    hh.start(LOUNGE, {})
    box[0] = T0 + h.MAX_AGE_S
    hh.start(LOUNGE, {})
    assert [e["seq"] for e in hh.events] == [1, 2]
    box[0] = T0 + h.MAX_AGE_S + 1
    hh.start(LOUNGE, {})
    assert [e["seq"] for e in hh.events] == [2, 3]


def test_count_cap_keeps_exactly_max_events():
    hh, _ = _clock(T0)
    for i in range(h.MAX_EVENTS):
        hh.events.append(dict(GOOD, seq=i + 1))
    hh.seq = h.MAX_EVENTS
    hh.start(LOUNGE, {})
    assert len(hh.events) == h.MAX_EVENTS and hh.events[-1]["seq"] == h.MAX_EVENTS + 1


def test_tz_offset_bounds_are_the_real_utc_range():
    e = dict(GOOD, ts=T0)                                   # 2023-11-14 22:13:20 UTC
    def day(off):
        return [d["day"] for d in h.group_by_day_room([e], off)]

    assert day(h.MAX_TZ_OFFSET_S) == ["2023-11-15"]         # +14h applies
    assert day(h.MAX_TZ_OFFSET_S + 1) == ["2023-11-14"]     # beyond it is ignored
    early = dict(GOOD, ts=1_699_920_000.0 + 3600)           # 2023-11-14 01:00 UTC
    assert [d["day"] for d in h.group_by_day_room([early], -h.MAX_TZ_OFFSET_S)] == ["2023-11-13"]
    assert [d["day"] for d in h.group_by_day_room([early], -h.MAX_TZ_OFFSET_S - 1)] == ["2023-11-14"]


def test_timestamps_too_close_to_the_calendar_end_are_skipped_whatever_the_offset():
    near_end = dict(GOOD, ts=h.MAX_TS - 1)
    assert h.group_by_day_room([near_end], h.MAX_TZ_OFFSET_S) == []
    assert h.group_by_day_room([dict(GOOD, ts=h.MAX_TS - h.MAX_TZ_OFFSET_S)], h.MAX_TZ_OFFSET_S) != []
