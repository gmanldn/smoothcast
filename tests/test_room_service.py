import math
import threading

import room_playback as rp
import room_service as svc
import room_events


class FakeBackend:
    def __init__(self, status=None):
        self.status = status
        self.listener = None
        self.unsubscribed = False

    def subscribe(self, _receiver, listener):
        self.listener = listener
        if self.status is not None:
            listener(self.status)
        return lambda: setattr(self, "unsubscribed", True)


def test_queue_and_playback_commands_share_one_snapshot():
    r = svc.RoomService()
    assert r.command({"kind": "add", "key": "k1", "item": "a", "title": "A"})["ok"]
    assert r.command({"kind": "claim", "key": "k2", "owner": "gui", "receiver": "tv"})["ok"]
    assert r.command({"kind": "play", "key": "k3", "owner": "gui", "item": "a"})["ok"]
    snap = r.snapshot()
    assert snap["queue"]["items"] == [{"item": "a", "title": "A"}]
    assert snap["playback"]["status"] == "playing" and snap["playback"]["owner"] == "gui"


def test_live_room_queue_facade_shares_desktop_store_and_hides_paths():
    paths = ["/private/one.mkv", "/private/two.mkv"]
    queue = room_events.QueueStore(paths)
    room = svc.RoomService(queue_store=queue)

    initial = room.snapshot()["queue"]
    assert initial["revision"] == 1
    assert [item["item"] for item in initial["items"]] == [
        "a9dbb6d40da8", "b22208161fe9",
    ]
    assert "/private" not in str(initial)

    moved = room.command({
        "kind": "move", "key": "web-move-1", "item": paths[1],
        "index": 0, "base_revision": initial["revision"],
    })
    assert moved["ok"] and moved["revision"] == 2
    assert paths == ["/private/two.mkv", "/private/one.mkv"]
    assert room_events.replay(queue.log).items == paths
    duplicate = room.command({
        "kind": "move", "key": "web-move-1", "item": paths[0],
        "index": 0, "base_revision": 0,
    })
    assert duplicate["ok"] and duplicate["duplicate"] and duplicate["revision"] == 2
    assert paths == ["/private/two.mkv", "/private/one.mkv"]

    stale = room.command({
        "kind": "remove", "key": "web-remove-stale", "item": paths[0],
        "base_revision": initial["revision"],
    })
    assert stale["reason"] == "stale_revision" and paths[0] == "/private/two.mkv"


def test_live_room_queue_snapshot_survives_non_utf8_filename():
    """A surrogateescape'd filename must not crash the snapshot (#2691)."""
    queue = room_events.QueueStore(["/music/\udcff.mp3", "/music/ok.mp3"])
    room = svc.RoomService(queue_store=queue)
    items = room.snapshot()["queue"]["items"]
    assert len({item["item"] for item in items}) == 2


def test_live_queue_reconciles_desktop_edit_before_checking_browser_revision():
    paths = ["/media/first.mkv"]
    queue = room_events.QueueStore(paths)
    room = svc.RoomService(queue_store=queue)
    initial_revision = room.queue_revision()

    paths.append("/media/second.mkv")
    command = {"kind": "clear", "key": "browser-clear", "base_revision": initial_revision}
    assert room.command(command) == {
        "ok": False, "reason": "stale_revision", "duplicate": False,
        "revision": initial_revision + 1,
    }
    assert paths == ["/media/first.mkv", "/media/second.mkv"]
    assert room_events.replay(queue.log).items == paths

    command["base_revision"] += 1
    assert room.command(command)["ok"]
    assert paths == []
    assert room.command(command)["duplicate"]
    assert room.queue_revision() == initial_revision + 2


def test_second_controller_cannot_take_a_held_receiver():
    r = svc.RoomService()
    r.command({"kind": "claim", "key": "k1", "owner": "gui", "receiver": "tv"})
    out = r.command({"kind": "claim", "key": "k2", "owner": "web", "receiver": "tv"})
    assert (out["ok"], out["reason"]) == (False, "receiver_busy")


def test_duplicate_key_is_idempotent_and_reported():
    r = svc.RoomService()
    first = r.command({"kind": "add", "key": "k", "item": "a"})
    again = r.command({"kind": "add", "key": "k", "item": "a"})
    assert first["ok"] and again["ok"] and again["duplicate"] and r.snapshot()["queue"]["revision"] == 1


def test_bad_payloads_are_rejected_without_raising():
    r = svc.RoomService()
    for bad in (None, [], {}, {"kind": 1, "key": "k"}, {"kind": "add"}, {"kind": "add", "key": "k", "item": 5},
                {"kind": "add", "key": "k", "item": "x" * (svc.MAX_ITEM + 1)}, {"kind": "move", "key": "k", "item": "a", "index": True},
                {"kind": "add", "key": "k", "base_revision": "0"}, {"kind": "explode", "key": "k"}):
        out = r.command(bad)
        assert out["ok"] is False and out["reason"] in ("bad_payload", "unknown_kind"), bad
    assert r.snapshot()["queue"]["revision"] == 0


def test_stale_base_revision_is_refused():
    r = svc.RoomService()
    r.command({"kind": "add", "key": "k1", "item": "a"})
    assert r.command({"kind": "add", "key": "k2", "item": "b", "base_revision": 0})["reason"] == "stale_revision"


def test_receiver_poller_is_single_flight_and_only_its_reports_update_playback():
    r = svc.RoomService()
    assert r.command({"kind": "claim", "key": "c", "owner": "gui"})["ok"]
    assert r.command({"kind": "play", "key": "p", "owner": "gui", "item": "film"})["ok"]
    assert r.command({"kind": "attach_poller", "key": "a", "receiver": "tv-a"})["ok"]
    rejected = r.command({"kind": "attach_poller", "key": "b", "receiver": "tv-b"})
    assert (rejected["ok"], rejected["reason"]) == (False, "rejected")
    assert r.command({"kind": "report", "key": "wrong", "receiver": "tv-b", "position": 30})["ok"] is False
    assert r.command({"kind": "report", "key": "pos", "receiver": "tv-a", "position": 30})["ok"]
    assert r.snapshot()["playback"] == {
        "revision": 4, "owner": "gui", "status": "playing", "item": "film",
        "position": 30.0, "poller": "tv-a",
    }
    assert r.command({"kind": "detach_poller", "key": "d", "receiver": "tv-a"})["ok"]
    assert r.command({"kind": "attach_poller", "key": "e", "receiver": "tv-b"})["ok"]


def test_poller_positions_require_finite_nonnegative_numbers():
    r = svc.RoomService()
    for value in (True, "2", -1, math.inf, math.nan):
        result = r.command({"kind": "report", "key": str(value), "receiver": "tv", "position": value})
        assert (result["ok"], result["reason"]) == (False, "bad_payload")


def test_backend_status_subscription_reports_position_without_blocking_ui():
    r = svc.RoomService()
    assert r.command({"kind": "claim", "key": "c", "owner": "gui"})["ok"]
    assert r.command({"kind": "play", "key": "p", "owner": "gui", "item": "film"})["ok"]
    backend = FakeBackend({"player_state": "PLAYING", "current_time": 12.5})
    assert r.bind_receiver(backend, "tv")
    assert r.snapshot()["playback"]["position"] == 12.5
    assert not r.bind_receiver(FakeBackend(), "other-tv")
    backend.listener({"player_state": "PAUSED", "current_time": 20})
    assert r.snapshot()["playback"]["status"] == "paused"
    assert r.snapshot()["playback"]["position"] == 20
    assert r.unbind_receiver("tv")
    before = r.snapshot()["playback"]
    backend.listener({"player_state": "PLAYING", "current_time": 25})
    assert r.snapshot()["playback"] == before
    assert backend.unsubscribed


def test_backend_without_push_subscription_does_not_leave_poller_attached():
    class NoPushBackend:
        def subscribe(self, _receiver, _listener):
            return None

    r = svc.RoomService()
    assert not r.bind_receiver(NoPushBackend(), "tv")
    assert r.snapshot()["playback"]["poller"] is None


def test_existing_status_observer_tracks_receiver_state_and_switches_poller():
    r = svc.RoomService()
    r.observe_receiver_status("tv-a", {"player_state": "BUFFERING", "content_id": "url-a", "current_time": 5})
    assert r.snapshot()["playback"] == {
        "revision": 2, "owner": None, "status": "playing", "item": "url-a",
        "position": 5.0, "poller": "tv-a",
    }
    r.observe_receiver_status("tv-a", {"player_state": "PAUSED", "content_id": "url-a", "current_time": 7})
    assert r.snapshot()["playback"]["status"] == "paused"
    r.observe_receiver_status("tv-b", {"player_state": "IDLE"})
    assert r.snapshot()["playback"] == {
        "revision": 6, "owner": None, "status": "idle", "item": None,
        "position": 0.0, "poller": "tv-b",
    }
    assert rp.replay(r.playback.log) == r.playback.state


def test_concurrent_adds_keep_a_gapless_log():
    r = svc.RoomService()
    threads = [threading.Thread(target=lambda n=n: r.command({"kind": "add", "key": f"k{n}", "item": f"i{n}"})) for n in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert r.snapshot()["queue"]["revision"] == 40 and len(r.snapshot()["queue"]["items"]) == 40


def test_queue_revision_avoids_hashing_entire_library(monkeypatch):
    paths = [f"/private/movie-{i}.mkv" for i in range(1000)]
    room = svc.RoomService(queue_store=room_events.QueueStore(paths))

    def unexpected_hash(*args, **kwargs):
        raise AssertionError("revision read must not hash paths")

    monkeypatch.setattr(svc.hashlib, "sha256", unexpected_hash)
    assert room.queue_revision() == 1
    paths.reverse()
    assert room.queue_revision() == 2
    assert room.queue_revision() == 2


def test_standalone_queue_revision_matches_snapshot():
    room = svc.RoomService()
    assert room.queue_revision() == 0
    assert room.command({"kind": "add", "key": "k", "item": "one"})["ok"]
    assert room.queue_revision() == room.snapshot()["queue"]["revision"] == 1


def test_item_limit_covers_every_path_the_room_checkpoint_can_save():
    import room_checkpoint
    assert svc.MAX_ITEM >= room_checkpoint.MAX_PATH_CHARS


def test_a_600_char_item_is_accepted_but_oversized_titles_are_still_refused():
    r = svc.RoomService()
    assert r.command({"kind": "add", "key": "k1", "item": "/" + "x" * 599})["ok"] is True
    assert r.command({"kind": "add", "key": "k2", "item": "/b", "title": "t" * 600})["reason"] == "bad_payload"
