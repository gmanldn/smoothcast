"""room_queues error paths and namespace isolation."""
import pytest

import room_queues as rq
from room_queues import RoomQueues


def item(key):
    return {"content_key": key, "title": key}


@pytest.mark.parametrize("queue", ["ghost", 7, ["house"], object()])
def test_unknown_or_non_string_queue_is_unavailable(queue):
    q = RoomQueues()
    assert q.resolve(queue) is None
    for res in (q.add(queue, item("a")), q.remove(queue, "a")):
        assert res == {"ok": False, "error": "That room isn't available."}
    assert q.q[rq.HOUSE] == [] and q.rev[rq.HOUSE] == 0


@pytest.mark.parametrize("queue", [None, "", rq.HOUSE])
def test_house_aliases(queue):
    assert RoomQueues().resolve(queue) == rq.HOUSE


def test_add_rejections_leave_revision_untouched():
    q = RoomQueues()
    q.add(None, item("a"))
    stale = q.add(None, item("b"), revision=0)
    assert stale["stale"] and stale["revision"] == 1
    assert q.add(None, {"title": "no key"})["error"] == "That item isn't valid."
    assert q.add(None, {"content_key": 5})["ok"] is False
    assert q.rev[rq.HOUSE] == 1
    assert q.add(None, item("c"), revision=1)["revision"] == 2


def test_queue_full_boundary(monkeypatch):
    monkeypatch.setattr(rq, "MAX_ITEMS", 2)
    q = RoomQueues()
    assert q.add(None, item("a"))["ok"] and q.add(None, item("b"))["ok"]
    assert q.add(None, item("c")) == {"ok": False, "error": "The queue is full."}
    assert len(q.q[rq.HOUSE]) == 2


def test_remove_missing_key_does_not_bump_revision():
    q = RoomQueues()
    q.add(None, item("a"))
    assert q.remove(None, "zzz")["revision"] == 1
    assert q.remove(None, "a")["revision"] == 2


@pytest.mark.parametrize("room", ["", "bad room", "a" * 65, rq.HOUSE, None, 5, "x/y"])
def test_go_solo_rejects_bad_room_ids(room):
    q = RoomQueues()
    assert q.go_solo(room)["ok"] is False
    assert set(q.q) == {rq.HOUSE}


def test_solo_edits_do_not_touch_house_and_view_switches():
    q = RoomQueues()
    q.add(None, item("h"))
    assert q.go_solo("r1", "Kitchen" * 10, take_current=item("now"))["revision"] == 1
    assert q.add("r1", item("s"))["revision"] == 2
    view = q.view("r1")
    assert view["queue"] == "r1" and view["header"].endswith("(solo)") and len(view["items"]) == 2
    assert q.view("other")["queue"] == rq.HOUSE and q.rev[rq.HOUSE] == 1
    # re-entering solo never overwrites an existing solo queue with take_current
    q.go_solo("r1", take_current=item("again"))
    assert [i["content_key"] for i in q.q["r1"]] == ["now", "s"]


def test_view_returns_copies():
    q = RoomQueues()
    q.add(None, item("a"))
    q.view("x")["items"][0]["title"] = "mutated"
    assert q.q[rq.HOUSE][0]["title"] == "a"


def test_rejoin_confirmation_dedupe_and_cleanup():
    q = RoomQueues()
    q.add(None, item("a"))
    q.go_solo("r1")
    q.add("r1", item("a"))
    q.add("r1", item("b"))
    ask = q.rejoin("r1", confirmed=False)
    assert ask["needs_confirmation"] and "2 items" in ask["message"]
    assert q.rejoin("nobody", confirmed=True) == {"ok": True, "appended": 0}
    done = q.rejoin("r1", confirmed=True)
    assert done["appended"] == 1 and done["queue"] == rq.HOUSE
    assert [i["content_key"] for i in q.q[rq.HOUSE]] == ["a", "b"]
    assert "r1" not in q.q and "r1" not in q.mode and q.resolve("r1") is None


def test_singular_confirmation_message():
    q = RoomQueues()
    q.go_solo("r1", take_current=item("a"))
    assert "1 item to" in q.rejoin("r1", False)["message"]


def test_fold_respects_house_capacity_and_unchanged_revision(monkeypatch):
    monkeypatch.setattr(rq, "MAX_ITEMS", 2)
    q = RoomQueues()
    q.add(None, item("a"))
    q.go_solo("r1")
    q.q["r1"] = [item("a"), item("b"), item("c")]
    out = q.room_deleted("r1")
    assert out["appended"] == 1 and len(q.q[rq.HOUSE]) == 2
    q.go_solo("r2", take_current=item("a"))
    rev = q.rev[rq.HOUSE]
    assert q.room_deleted("r2")["revision"] == rev      # nothing new: no bump


def test_room_deleted_unknown_or_house_is_noop():
    q = RoomQueues()
    assert q.room_deleted("nope") == {"ok": True, "appended": 0}
    assert q.room_deleted(rq.HOUSE) == {"ok": True, "appended": 0}


@pytest.mark.parametrize("mode,name,text", [
    ("house", "x", "House queue"), ("solo", "", "This room (solo)"),
    ("solo", "N" * 60, "N" * 40 + " (solo)")])
def test_header(mode, name, text):
    assert rq.header(mode, name) == text
