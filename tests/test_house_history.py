import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import house_history as h

LOUNGE = {"id": "lounge", "name": "Lounge"}
KIDS = {"id": "kids", "name": "Kids", "private_to": ["sam"]}
FILM = {"content_key": "qh:film-1", "title": "Film One"}


def mk(path=None):
    t = [1_700_000_000.0]
    return h.History(path, lambda: t[0]), t


def test_short_plays_are_not_recorded_and_long_ones_are_finalised():
    hh, t = mk()
    a = hh.start(LOUNGE, FILM)
    assert hh.stop(a, 59) and hh.events == []
    b = hh.start(LOUNGE, FILM)
    assert hh.stop(b, 60) and hh.events[0]["watched_seconds"] == 60
    c = hh.start(LOUNGE, FILM)
    assert hh.stop(c, None) and len(hh.events) == 1 and hh.stop(999, 100) is False


def test_retention_by_count_and_by_age_and_clear_is_host_only():
    hh, t = mk()
    for i in range(h.MAX_EVENTS + 5):
        hh.events.append({"seq": i + 1, "ts": t[0], "watched_seconds": 100, "room": "r", "room_id": "r", "title": "t", "content_key": "k", "resident": None, "private_to": []})
    hh.seq = h.MAX_EVENTS + 5
    hh.start(LOUNGE, FILM)
    assert len(hh.events) == h.MAX_EVENTS and hh.events[0]["seq"] == 7
    old, t2 = mk()
    old.start(LOUNGE, FILM)
    t2[0] += h.MAX_AGE_S + 1
    old.start(LOUNGE, FILM)
    assert [e["seq"] for e in old.events] == [2]
    assert hh.clear("guest") is False and hh.clear("resident") is False and len(hh.events) == h.MAX_EVENTS and hh.clear("host") and hh.events == []


def test_private_room_events_only_for_owners_not_even_host():
    hh, t = mk()
    hh.stop(hh.start(LOUNGE, FILM), 100)
    hh.stop(hh.start(KIDS, {"content_key": "qh:k", "title": "Secret"}), 100)
    def titles(actor, role):
        return [e["title"] for e in hh.listing(actor, role)["events"]]
    assert titles("sam", "resident") == ["Secret", "Film One"]
    assert titles("lee", "resident") == ["Film One"] and titles(None, "host") == ["Film One"] and titles(None, "guest") == ["Something"]


def test_guest_and_privacy_mode_hide_titles_keys_and_people():
    hh, t = mk()
    hh.stop(hh.start(LOUNGE, FILM, "sam"), 100)
    g = hh.listing(None, "guest")["events"][0]
    assert g["title"] == "Something" and g["content_key"] is None and g["resident"] is None
    p = hh.listing("sam", "resident", privacy="titles_hidden")["events"][0]
    assert p["title"] == "Something"
    r = hh.listing("sam", "resident")["events"][0]
    assert r["title"] == "Film One" and r["content_key"] == "qh:film-1" and r["resident"] == "sam"
    assert "Film One" not in json.dumps(hh.listing(None, "guest"))


def test_cursor_paging_newest_first_without_gaps_or_dupes():
    hh, t = mk()
    for i in range(7):
        hh.stop(hh.start(LOUNGE, {"content_key": f"k{i}", "title": f"T{i}"}), 100)
    seen, cur = [], None
    while True:
        pg = hh.listing("x", "resident", cur, limit=3)
        seen += [e["seq"] for e in pg["events"]]
        cur = pg["next_cursor"]
        if cur is None:
            break
    assert seen == [7, 6, 5, 4, 3, 2, 1]


def test_persistence_drops_unfinished_plays_and_survives_corruption(tmp_path):
    f = tmp_path / "hh.json"
    hh, t = mk(f)
    hh.stop(hh.start(LOUNGE, FILM), 100)
    hh.start(LOUNGE, FILM)       # second never stopped (crash)
    r = h.History(f)
    assert [e["seq"] for e in r.events] == [1] and r.seq == 2
    f.write_text("{x")
    assert h.History(f).events == []


def test_group_by_day_and_room():
    hh, t = mk()
    for room in (LOUNGE, KIDS, LOUNGE):
        hh.stop(hh.start(room, FILM), 100)
    t[0] += 86400
    hh.stop(hh.start(LOUNGE, FILM), 100)
    g = h.group_by_day_room(hh.listing("sam", "resident")["events"])
    assert [d["day"] for d in g] == ["2023-11-15", "2023-11-14"] and [r["room"] for r in g[1]["rooms"]] == ["Lounge", "Kids"] and len(g[1]["rooms"][0]["events"]) == 2


# --- hostile / corrupt persisted file (#433) -------------------------------------------------
import pytest

GOOD = {"seq": 3, "ts": 1_700_000_000.0, "room_id": "lounge", "room": "Lounge", "private_to": [],
        "content_key": "qh:film-1", "title": "Film One", "resident": None, "watched_seconds": 90}


def _load(tmp_path, payload):
    path = tmp_path / "h.json"
    path.write_bytes(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    return mk(path)[0]


@pytest.mark.parametrize("payload", [
    b"", b"not json", b"[]", b"null", b'{"events": 5}', b'{"events": {"a": 1}}', b'{"events": null}',
    b'{"seq": Infinity, "events": []}', b'{"events": [{"seq": NaN}]}', b"[" * 100_000 + b"]" * 100_000,
    b'{"events": ' + b"[" * 100_000 + b"]" * 100_000 + b"}", b"\xff\xfe\x00bad", b'{"seq": 1e999, "events": []}',
])
def test_corrupt_file_starts_empty_without_raising(tmp_path, payload):
    hh = _load(tmp_path, payload)
    assert hh.events == [] and hh.seq == 0
    assert hh.stop(hh.start(LOUNGE, FILM), 120)          # and it stays fully usable
    assert hh.listing("any", "host")["events"][0]["title"] == "Film One"


def test_malformed_events_are_dropped_and_cannot_crash_later_calls(tmp_path):
    bad = [{"seq": 4}, {**GOOD, "seq": True}, {**GOOD, "seq": -1}, {**GOOD, "seq": 10 ** 30},
           {**GOOD, "ts": "x"}, {**GOOD, "ts": float("inf")}, {**GOOD, "ts": None},
           {**GOOD, "watched_seconds": float("nan")}, {**GOOD, "watched_seconds": -5},
           {**GOOD, "title": ["x"]}, {**GOOD, "room": 7}, {**GOOD, "resident": 3}, "str", 5, None]
    hh = _load(tmp_path, {"version": 1, "seq": 3, "events": bad + [GOOD]})
    assert [e["seq"] for e in hh.events] == [3]
    hh.start(LOUNGE, FILM)                               # prune/listing used to KeyError on missing fields
    assert [e["seq"] for e in hh.listing("x", "host")["events"]] == [3]
    assert hh.seq == 4


def test_malformed_privacy_list_fails_closed(tmp_path):
    hh = _load(tmp_path, {"seq": 5, "events": [{**GOOD, "seq": 1, "private_to": "sam"},
                                                {**GOOD, "seq": 2, "private_to": ["sam", 7]},
                                                {**GOOD, "seq": 3, "private_to": ["sam"]}]})
    assert [e["seq"] for e in hh.events] == [3]
    assert hh.listing("guest-x", "viewer")["events"] == []
    assert len(hh.listing("sam", "viewer")["events"]) == 1


def test_bad_top_level_seq_is_ignored_but_never_reused(tmp_path):
    for top in (float("nan"), "9", -4, True, 10 ** 40, None):
        hh = _load(tmp_path, b'{"seq": %s, "events": [%s]}' % (
            json.dumps(top if top == top else "NaN").encode(), json.dumps(GOOD).encode()))
        assert hh.seq == 3 and hh.start(LOUNGE, FILM) == 4


def test_oversized_file_is_refused_not_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "MAX_FILE_BYTES", 200)
    hh = _load(tmp_path, {"seq": 3, "events": [GOOD] * 5})
    assert hh.events == []


def test_load_caps_event_count(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "MAX_EVENTS", 3)
    rows = [{**GOOD, "seq": i} for i in range(1, 11)]
    hh = _load(tmp_path, {"seq": 10, "events": rows})
    assert [e["seq"] for e in hh.events] == [8, 9, 10] and hh.seq == 10


def test_roundtrip_keeps_valid_history(tmp_path):
    hh, t = mk(tmp_path / "h.json")
    hh.stop(hh.start(KIDS, FILM, "sam"), 300)
    again = mk(tmp_path / "h.json")[0]
    assert again.events == hh.events and again.seq == 1


# --- hostile timestamps and offsets (#366) -----------------------------------------------------
@pytest.mark.parametrize("ts", [1e18, 1e300, 253402300800, 2 ** 80])
def test_event_with_out_of_calendar_ts_is_dropped_on_load(tmp_path, ts):
    hh = _load(tmp_path, {"version": 1, "seq": 3, "events": [dict(GOOD, ts=ts), dict(GOOD, seq=4)]})
    assert [e["seq"] for e in hh.events] == [4]


@pytest.mark.parametrize("ts", [1e18, 1e300, -1e300, float("nan"), float("inf"), None, "x"])
def test_group_by_day_room_survives_unrenderable_ts(ts):
    good = dict(GOOD)
    g = h.group_by_day_room([dict(good, ts=ts), good])
    assert [d["day"] for d in g] == ["2023-11-14"] and len(g[0]["rooms"][0]["events"]) == 1


@pytest.mark.parametrize("off", [float("nan"), float("inf"), 10 ** 12, -10 ** 12, "x", None])
def test_group_by_day_room_ignores_hostile_tz_offset(off):
    g = h.group_by_day_room([dict(GOOD)], off)
    assert [d["day"] for d in g] == ["2023-11-14"]


def test_group_by_day_room_applies_a_sane_tz_offset():
    late = dict(GOOD, ts=1_700_000_000.0 + 3 * 3600)           # 2023-11-14 25:13 UTC -> next day at +3h
    assert [d["day"] for d in h.group_by_day_room([late], 3 * 3600)] == ["2023-11-15"]
    assert [d["day"] for d in h.group_by_day_room([late], -3 * 3600)] == ["2023-11-14"]


# --- a wrong clock must never erase the house memory (#366) --------------------------------------
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 1e18, 1e300, 0.0, -5.0, 4_200_000_000.0])
def test_implausible_clock_does_not_prune_existing_history(tmp_path, bad):
    hh, t = mk(tmp_path / "h.json")
    hh.stop(hh.start(LOUNGE, FILM), 100)
    t[0] = bad
    hh.stop(hh.start(KIDS, FILM), 100)
    assert len(hh.events) == 2 and len(h.History(tmp_path / "h.json", lambda: 1_700_000_000.0).events) == 2


def test_a_sane_clock_still_prunes_events_older_than_two_years():
    hh, t = mk()
    hh.stop(hh.start(LOUNGE, FILM), 100)
    t[0] += h.MAX_AGE_S + 86400
    hh.start(LOUNGE, FILM)
    assert len(hh.events) == 1


def test_clock_stepping_backwards_keeps_every_event():
    hh, t = mk()
    hh.stop(hh.start(LOUNGE, FILM), 100)
    t[0] -= 5 * 365 * 86400
    hh.start(LOUNGE, FILM)
    assert len(hh.events) == 2
