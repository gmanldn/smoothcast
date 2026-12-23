"""Edge coverage for private_rooms (#376): sharing clamps, host stop log, ownership transfer."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import private_rooms as pr


def room(**kw):
    return {"id": "r1", "name": "Den", "private_to": ["ann"], "receivers": ["tv"], **kw}


def test_share_expiry_boundary_exact():
    r = room(share_until=50.0)
    assert pr.can_see(r, "bob", "resident", 49.999) is True
    assert pr.can_see(r, "bob", "resident", 50.0) is False
    assert pr.can_see(room(share_until="x"), "bob", "resident", 0) is False
    assert pr.can_see(room(private_to=None), None, "guest", 0) is True


def test_share_clamps_negative_zero_huge_and_nonnumeric():
    r = room()
    assert pr.share(r, "ann", -5, 10) == (True, "") and r["share_until"] == 10
    pr.share(r, "ann", 10**9, 10)
    assert r["share_until"] == 10 + pr.SHARE_MAX_S
    pr.share(r, "ann", 10**400, 10)                       # int too large for float: clamped by sign
    assert r["share_until"] == 10 + pr.SHARE_MAX_S
    pr.share(r, "ann", -(10**400), 10)
    assert r["share_until"] == 10
    pr.share(r, "ann", float("inf"), 10)
    assert r["share_until"] == 10 + pr.SHARE_MAX_S
    pr.share(r, "ann", "60", 10)
    assert r["share_until"] == 70
    with pytest.raises(ValueError):                       # garbage is surfaced, not silently shared
        pr.share(r, "ann", "soon", 10)


def test_share_and_unshare_require_owner():
    r = room()
    assert pr.share(r, "bob", 60, 0) == (False, "Only the owner can share this room.") and "share_until" not in r
    assert pr.unshare(r, "bob") is False
    pr.share(r, "ann", 60, 0)
    assert pr.unshare(r, "ann") is True and "share_until" not in r


def test_set_private_permissions_dedupe_and_clearing_share():
    r = room(share_until=5)
    assert pr.set_private(r, ["x"], "bob", "resident")[0] is False and r["private_to"] == ["ann"]
    assert pr.set_private(r, ["bob", "", "bob", "ann"], "ann", "resident") == (True, "")
    assert r["private_to"] == ["ann", "bob"] and r["share_until"] == 5
    assert pr.set_private(r, [], "host-user", "host")[0] is True
    assert r["private_to"] == [] and "share_until" not in r


def test_host_stop_logs_only_private_rooms():
    log = []
    assert pr.host_stop(room(), "h", 7, log) is True
    assert log == [{"at": 7, "actor": "h", "room": "r1", "action": "host_stop_private"}]
    assert pr.host_stop(room(private_to=[]), "h", 8, log) is True and len(log) == 1


def test_owner_deleted_only_notifies_when_room_becomes_public():
    rooms = [room(private_to=["ann", "bob"]), room(id="r2", name="Loft", private_to=["ann"], share_until=3),
             {"id": "r3"}, room(id="r4", private_to=["zed"]), {"id": "r5", "private_to": ["ann"]}]
    notes = pr.owner_deleted(rooms, "ann")
    assert rooms[0]["private_to"] == ["bob"] and "share_until" not in rooms[1] and rooms[3]["private_to"] == ["zed"]
    assert notes == ["Loft is no longer private because its owner was removed.", "A room is no longer private because its owner was removed."]


def test_filters_status_and_tooltips():
    rooms = [room(), room(id="r2", private_to=[], receivers=["spk"]), room(id="r3", receivers=["bar", "baz"])]
    assert pr.visible_rooms(rooms, "bob", "resident", 0) == [rooms[1]]
    assert pr.hidden_receivers(rooms, "bob", "resident", 0) == {"tv", "bar", "baz"}
    items = [{"id": "tv"}, {"id": "spk"}, {"name": "no id"}, {"dev": "bar"}]
    assert pr.filter_receivers(items, rooms, "bob", "resident", 0) == [{"id": "spk"}, {"name": "no id"}, {"dev": "bar"}]
    assert pr.filter_receivers(items, rooms, "bob", "resident", 0, key="dev") == [{"id": "tv"}, {"id": "spk"}, {"name": "no id"}]
    assert pr.filter_receivers(items, rooms, "ann", "resident", 0) == items
    assert pr.api_status(None, "ann", "host", 0) == 404 and pr.api_status(rooms[0], "bob", "guest", 0) == 404
    assert pr.api_status(rooms[0], "ann", "guest", 0) == 200 and pr.api_status(rooms[0], None, "host", 0) == 200
    assert pr.lock_tooltip(rooms[1], "ann") is None
    assert pr.lock_tooltip(rooms[0], "ann") == "Only you can see this room" and pr.lock_tooltip(rooms[0], None) == "Private room"
    assert pr.can_control(rooms[0], "bob", "resident", 0) is False
