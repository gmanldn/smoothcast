import pytest

import headless_owner as ho
from headless_takeover import Caster


class FakeReceiver:
    name = "fake-tv"

    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def _do(self, *call):
        self.calls.append(call)
        return self.ok

    def load(self, media): return self._do("load", media)
    def pause(self): return self._do("pause")
    def resume(self): return self._do("resume")
    def stop(self): return self._do("stop")
    def seek(self, position): return self._do("seek", position)
    def set_volume(self, level): return self._do("volume", level)


def test_no_receiver_refuses_playback_but_queue_works():
    o = ho.HeadlessOwner()
    assert o.handle("play", {"media": "a"}) == {"accepted": False, "reason": "no_receiver_owner", "command": "play"}
    assert o.handle("queue.add", {"media": "a"})["accepted"]
    assert o.handle("queue.add", {"media": "a"}) == {"accepted": False, "reason": "duplicate_item", "command": "queue.add"}
    assert len(o.snapshot()["queue"]["items"]) == 1


def test_play_pause_resume_stop_lifecycle():
    r = FakeReceiver()
    o = ho.HeadlessOwner(port=r)
    assert o.handle("pause", {}) ["reason"] == "not_playing"
    assert o.handle("play", {"media": "a.mp4"})["accepted"]
    pb = o.snapshot()["playback"]
    assert (pb["owner"], pb["status"], pb["item"]) == ("core", "playing", "a.mp4")
    assert o.handle("pause", {})["accepted"] and o.snapshot()["playback"]["status"] == "paused"
    assert o.handle("resume", {})["accepted"] and o.snapshot()["playback"]["status"] == "playing"
    assert o.handle("seek", {"position": 5.0})["accepted"]
    assert o.handle("volume", {"level": 0.5})["accepted"]
    assert o.handle("stop", {})["accepted"]
    assert o.snapshot()["playback"]["owner"] is None
    assert [c[0] for c in r.calls] == ["load", "pause", "resume", "seek", "volume", "stop"]


def test_receiver_rejection_does_not_hold_ownership_or_change_state():
    r = FakeReceiver(ok=False)
    o = ho.HeadlessOwner(port=r)
    assert o.handle("play", {"media": "a"}) == {"accepted": False, "reason": "receiver_rejected", "command": "play"}
    assert o.snapshot()["playback"]["owner"] is None
    r.ok = True
    o.handle("play", {"media": "a"})
    r.ok = False
    assert o.handle("pause", {})["reason"] == "receiver_rejected"
    assert o.snapshot()["playback"]["status"] == "playing"


def test_single_receiver_and_detach_releases():
    o = ho.HeadlessOwner()
    assert o.attach(FakeReceiver()) and not o.attach(FakeReceiver())
    o.handle("queue.add", {"media": "q"})
    o.handle("play", {"media": "a"})
    o.detach()
    snap = o.snapshot()
    assert snap["playback"]["owner"] is None and snap["receiver"] is None
    assert len(snap["queue"]["items"]) == 1
    assert o.handle("stop", {})["reason"] == "no_receiver_owner"


def test_seek_requires_ownership_and_other_owner_blocks_play():
    r = FakeReceiver()
    o = ho.HeadlessOwner(port=r)
    assert o.handle("seek", {"position": 1.0})["reason"] == "not_playing"
    o.room.command({"kind": "claim", "key": "x", "owner": "gui", "receiver": "tv"})
    assert o.handle("play", {"media": "a"})["reason"] == "receiver_busy"
    assert r.calls == []


def test_playing_other_media_while_owning_the_receiver_switches_instead_of_refusing():
    class P:
        name = "r"
        load = pause = resume = stop = lambda self, *a: True
        seek = set_volume = lambda self, v: True
    owner = ho.HeadlessOwner(port=P())
    assert owner.handle("play", {"media": "a"})["accepted"]
    assert owner.handle("play", {"media": "b"})["accepted"]
    assert owner.room.snapshot()["playback"]["item"] == "b"


def test_a_command_waiting_for_a_pending_load_does_not_hold_the_owner_lock():
    """#3343: pause right after play waits for the LOAD outside the owner lock, so other
    commands are not serialised behind it. A newer play supersedes that LOAD, and the
    stale pause is then refused as ``loading`` instead of pausing the new item (#5502)."""
    import threading

    gate = threading.Event()

    class Loading(FakeReceiver):
        def wait_loaded(self, timeout=60.0):
            return gate.wait(timeout)

    r = Loading()
    o = ho.HeadlessOwner(port=r)
    assert o.handle("play", {"media": "a"})["accepted"]
    replies = []
    pauser = threading.Thread(target=lambda: replies.append(o.handle("pause", {})))
    pauser.start()
    pauser.join(0.2)
    assert pauser.is_alive() and not replies  # still waiting for the LOAD to settle
    done = threading.Event()
    threading.Thread(target=lambda: (o.handle("play", {"media": "b"}), done.set())).start()
    assert done.wait(2), "play queued behind a pending LOAD's waiting pause"
    gate.set()
    pauser.join(2)
    assert replies == [{"accepted": False, "reason": "loading", "command": "pause"}]
    assert [c[0] for c in r.calls] == ["load", "load"]  # the stale pause never reaches the receiver


# -- receiver status wiring (#3369) -------------------------------------------------------

class FakeStatus:
    def __init__(self, on_event):
        self.on_event, self.log = on_event, []

    def arm(self, item, *, generation=None): self.log.append(("arm", item))
    def disarm(self): self.log.append(("disarm",))
    def start(self, device): self.log.append(("start", device))
    def close(self): self.log.append(("close",))


class WatchedReceiver(FakeReceiver):
    def connect(self):
        self.calls.append(("connect",))
        return "dev"

    def retire(self):
        self.calls.append(("retire",))


def watched_owner(settings=None, items=("a", "b")):
    import receiver_watch
    r = WatchedReceiver()
    made = []
    o = ho.HeadlessOwner(port=r, status=lambda cb: made.append(FakeStatus(cb)) or made[-1],
                         settings=settings)
    for item in items:
        o.handle("queue.add", {"media": item})
    return o, r, made[0], receiver_watch


def test_first_play_arms_then_subscribes_before_the_load():
    o, r, status, _ = watched_owner()
    assert o.handle("play", {"media": "a"})["accepted"]
    assert status.log == [("arm", "a"), ("start", "dev")]
    assert [c[0] for c in r.calls] == ["connect", "load"]  # subscribed before LOAD


def test_finish_with_autonext_plays_the_next_queue_item():
    o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
    o.handle("play", {"media": "a"})
    status.on_event(rw.WatchEvent(rw.FINISHED, "a"))
    pb = o.snapshot()["playback"]
    assert (pb["owner"], pb["status"], pb["item"]) == ("core", "playing", "b")
    assert ("load", "b") in r.calls and ("arm", "b") in status.log


def test_finish_without_a_next_item_goes_idle_and_keeps_the_receiver():
    o, r, status, rw = watched_owner(settings=lambda: {"autonext": False})
    o.handle("play", {"media": "a"})
    status.on_event(rw.WatchEvent(rw.FINISHED, "a"))
    pb = o.snapshot()["playback"]
    assert (pb["owner"], pb["status"]) == ("core", "idle")
    assert r.calls[-1] == ("retire",) and ("stop",) not in r.calls  # never STOP after IDLE
    assert o.snapshot()["last_error"] == ""


def test_failure_and_loss_are_reported_and_release_the_receiver():
    for kind, detail in (("failed", "The receiver stopped the media (error 104)."),
                         ("lost", "The receiver stopped answering.")):
        o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
        o.handle("play", {"media": "a"})
        status.on_event(rw.WatchEvent(kind, "a", detail))
        snap = o.snapshot()
        assert (snap["playback"]["owner"], snap["playback"]["status"]) == (None, "idle")
        assert snap["last_error"] == detail  # reported, never silent; no auto-advance
        assert r.calls[-1] == ("retire",) and ("load", "b") not in r.calls


def test_an_outcome_for_an_item_no_longer_playing_is_ignored():
    o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
    o.handle("play", {"media": "a"})
    o.handle("play", {"media": "b"})  # the user switched
    status.on_event(rw.WatchEvent(rw.FINISHED, "a"))
    assert o.snapshot()["playback"]["item"] == "b" and r.calls.count(("load", "b")) == 1
    assert o.handle("stop", {})["accepted"]
    status.on_event(rw.WatchEvent(rw.LOST, "b", "gone"))
    assert o.snapshot()["last_error"] == ""


def test_our_stop_disarms_and_detach_closes_the_watch():
    o, r, status, _ = watched_owner()
    o.handle("play", {"media": "a"})
    o.handle("stop", {})
    assert ("disarm",) in status.log
    o.detach()
    assert status.log[-1] == ("close",)


def test_status_events_run_on_the_owner_worker_not_the_feed_thread():
    import receiver_watch as rw
    queued = []
    r = WatchedReceiver()
    made = []
    o = ho.HeadlessOwner(port=r, spawn=queued.append,
                         status=lambda cb: made.append(FakeStatus(cb)) or made[-1])
    o.handle("play", {"media": "a"})
    queued.pop()()  # the LOAD worker
    made[0].on_event(rw.WatchEvent(rw.FINISHED, "a"))
    assert o.snapshot()["playback"]["status"] == "playing"  # nothing ran on the feed thread
    queued.pop()()
    assert o.snapshot()["playback"]["status"] == "idle"


def test_a_status_outcome_republishes_like_a_command_does():
    o, r, status, rw = watched_owner()
    changes = []
    o.on_change = lambda: changes.append(o.snapshot()["last_error"])
    o.handle("play", {"media": "a"})
    status.on_event(rw.WatchEvent(rw.LOST, "a", "The receiver stopped answering."))
    assert changes == ["The receiver stopped answering."]  # the portal sees the report


# -- one-click recovery (#3579, #3062) ----------------------------------------
def failed_owner():
    r = FakeReceiver(ok=False)
    o = ho.HeadlessOwner(port=r)
    assert not o.handle("play", {"media": "a"})["accepted"]
    return o, r


def test_a_refused_load_offers_retry_on_the_same_receiver_once():
    import web_recovery
    o, r = failed_owner()
    offer = o.recovery_offer()
    assert offer["kind"] == "retry" and offer["label"] == "Try again"
    assert offer["device"] == "fake-tv"
    assert set(offer) == {"token", "kind", "label", "reason", "device"}  # no media path published
    assert o.snapshot()["last_error"]  # reported, not silent
    r.ok = True
    assert o.recover(offer["token"]) is None  # same receiver: not refused as changed
    assert r.calls.count(("load", "a")) == 2
    assert o.snapshot()["playback"]["status"] == "playing" and o.recovery_offer() is None
    assert o.recover(offer["token"]) == web_recovery.STALE  # one click, one attempt


def test_recovery_never_loops_the_same_receiver_and_media():
    o, r = failed_owner()
    assert o.recover(o.recovery_offer()["token"])  # retried, refused again by the TV
    assert r.calls.count(("load", "a")) == 2
    assert o.recovery_offer() is None  # failed twice on this receiver: nothing to offer


def test_a_stale_or_unsafe_offer_is_withdrawn_and_refused():
    import web_recovery
    o, r = failed_owner()
    token = o.recovery_offer()["token"]
    assert o.recover(token + 1) == web_recovery.STALE
    o.room.command({"kind": "claim", "key": "x", "owner": "gui", "receiver": "tv"})  # another caster
    assert o.recovery_offer() is None
    assert o.recover(token) == web_recovery.PLAYBACK_CHANGED and r.calls == [("load", "a")]
    o2, _ = failed_owner()
    token = o2.recovery_offer()["token"]
    o2.detach()
    other = FakeReceiver()
    other.name = "kitchen"
    o2.attach(other)
    assert o2.recovery_offer() is None
    assert o2.recover(token) == web_recovery.RECEIVER_CHANGED and other.calls == []


def test_a_new_play_clears_the_offer():
    o, r = failed_owner()
    r.ok = True
    o.handle("queue.add", {"media": "b"})
    assert o.handle("play", {"media": "b"})["accepted"] and o.recovery.pending is None


def test_a_watched_failure_or_loss_offers_recovery():
    o, r, status, rw = watched_owner()
    o.handle("play", {"media": "a"})
    status.on_event(rw.WatchEvent(rw.LOST, "a", "The receiver stopped answering."))
    offer = o.recovery_offer()
    assert offer["kind"] == "retry" and offer["device"] == "fake-tv"
    assert o.recover(offer["token"]) is None and r.calls.count(("load", "a")) == 2


def test_an_async_load_failure_offers_recovery_and_republishes():
    work, published = [], []
    o = ho.HeadlessOwner(port=FakeReceiver(ok=False), spawn=work.append)
    o.on_change = lambda: published.append(o.recovery_offer())
    assert o.handle("play", {"media": "a"})["accepted"]
    work.pop()()
    assert published and published[-1]["kind"] == "retry"


def test_expired_load_wait_never_sends_transport_commands():
    class Loading(FakeReceiver):
        def wait_loaded(self, timeout=60.0):
            return False

    r = Loading()
    o = ho.HeadlessOwner(port=r)
    assert o.handle("play", {"media": "a"})["accepted"]
    for command, args in (("pause", {}), ("resume", {}), ("stop", {}),
                          ("seek", {"position": 1}), ("volume", {"level": 0.5})):
        assert o.handle(command, args) == {
            "accepted": False, "reason": "loading", "command": command}
    assert r.calls == [("load", "a")]
    assert o.snapshot()["playback"]["item"] == "a"


def test_next_and_previous_use_the_async_load_and_recovery_path():
    work = []
    r = FakeReceiver()
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    for item in ("a", "b"):
        o.handle("queue.add", {"media": item})
    assert o.handle("play", {"media": "a"})["accepted"]
    work.pop()()
    assert o.step(1) == {"accepted": True, "command": "next"}
    assert r.calls == [("load", "a")]  # no receiver I/O on the scheduler
    assert o.snapshot()["playback"]["item"] == "b"
    work.pop()()
    assert o.step(-1) == {"accepted": True, "command": "previous"}
    r.ok = False
    work.pop()()
    assert r.calls == [("load", "a"), ("load", "b"), ("load", "a")]
    assert o.snapshot()["playback"]["owner"] is None
    assert o.recovery_offer()["kind"] == "retry"


def test_pending_load_prevents_overlapping_queue_navigation():
    class Loading(FakeReceiver):
        def wait_loaded(self, timeout=60.0):
            return False

    r = Loading()
    work = []
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    for item in ("a", "b"):
        o.handle("queue.add", {"media": item})
    assert o.handle("play", {"media": "a"})["accepted"]
    assert o.step(1) == {"accepted": False, "reason": "loading", "command": "next"}
    assert len(work) == 1 and not r.calls
    assert o.snapshot()["playback"]["item"] == "a"


def test_latest_pending_play_replaces_unstarted_plays():
    work = []
    r = FakeReceiver()
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    for item in ("a", "b", "c"):
        assert o.handle("play", {"media": item})["accepted"]
    assert len(work) == 1 and not r.calls
    work.pop()()
    assert r.calls == [("load", "c")]
    assert o.snapshot()["playback"]["item"] == "c"


def test_inflight_load_is_serial_and_stale_failure_cannot_release_same_media():
    import threading

    started, release = threading.Event(), threading.Event()

    class Blocked(FakeReceiver):
        def load(self, media):
            self.calls.append(("load", media))
            if len(self.calls) == 1:
                started.set()
                assert release.wait(3)
                return False
            return True

    work = []
    r = Blocked()
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    o.handle("play", {"media": "a"})
    thread = threading.Thread(target=work.pop())
    thread.start()
    try:
        assert started.wait(2)
        o.handle("play", {"media": "b"})
        o.handle("play", {"media": "a"})
        assert not work and r.calls == [("load", "a")]
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert r.calls == [("load", "a"), ("load", "a")]
    assert o.snapshot()["playback"]["owner"] == "core"
    assert o.snapshot()["last_error"] == "" and o.recovery_offer() is None


def test_stale_same_item_status_event_cannot_finish_replay():
    import receiver_watch as rw

    work = []
    r = WatchedReceiver()
    o = ho.HeadlessOwner(port=r, spawn=work.append, status=FakeStatus)
    o.handle("play", {"media": "a"})
    work.pop()()
    o._status.on_event(rw.WatchEvent(rw.FINISHED, "a", generation=1))
    o.handle("play", {"media": "a"})
    work.pop()()  # replacement LOAD
    work.pop()()  # delayed finish from generation 1
    assert o.snapshot()["playback"]["status"] == "playing"
    assert ("retire",) not in r.calls


def test_detach_invalidates_unstarted_load_and_refuses_reattach_until_worker_drains():
    work = []
    r = FakeReceiver()
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    o.handle("play", {"media": "a"})
    o.detach()
    assert not o.attach(FakeReceiver())
    work.pop()()
    assert not r.calls and o.snapshot()["playback"]["owner"] is None
    assert o.attach(FakeReceiver())


def test_rejected_worker_does_not_leave_pending_play():
    o = ho.HeadlessOwner(port=FakeReceiver(), spawn=lambda work: False)
    assert o.handle("play", {"media": "a"}) == {
        "accepted": False, "reason": "closing", "command": "play"}
    assert o.snapshot()["playback"]["owner"] is None


def test_unconfirmed_finish_and_input_loss_never_autoload_the_next_episode():
    for evidence in (
        {},
        {"idle_reason": "FINISHED", "is_active_input": False},
        {"idle_reason": "FINISHED", "is_stand_by": True},
    ):
        o, r, status, rw = watched_owner(settings=lambda: {"autonext": True, "loop": True})
        assert o.handle("play", {"media": "a"})["accepted"]
        watch = rw.ReceiverWatch(status.on_event)
        watch.arm("a", generation=o._load_generation)
        watch.feed({"player_state": "PLAYING", "content_id": "owned-url"})
        watch.feed({"player_state": "IDLE", "content_id": "owned-url", **evidence})
        assert [call for call in r.calls if call[0] == "load"] == [("load", "a")]
        assert ("stop",) not in r.calls
        assert o.snapshot()["playback"]["status"] == "idle"
        assert o.snapshot()["playback"]["owner"] is None


def test_a_transport_command_gives_up_on_a_pending_load_within_its_callers_budget():
    """#5502: the room owner thread must not sit behind a slow LOAD for a minute."""
    import time
    work = []
    r = FakeReceiver()
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    assert o.handle("play", {"media": "a"})["accepted"]  # LOAD queued, not yet run
    began = time.monotonic()
    assert o.handle("pause", {}, load_wait=0.05) == {
        "accepted": False, "reason": "loading", "command": "pause"}
    assert time.monotonic() - began < 2
    assert ("pause",) not in r.calls and "pause" not in r.calls
    before = list(r.calls)
    work.pop()()  # the LOAD settles
    assert o.handle("pause", {}, load_wait=0.05)["accepted"]
    assert len(r.calls) == len(before) + 2  # the load, then exactly one pause


def test_both_load_waits_share_one_budget():
    seen = []

    class Slow(FakeReceiver):
        def wait_loaded(self, timeout=60.0):
            seen.append(timeout)
            return False

    o = ho.HeadlessOwner(port=Slow())
    assert o.handle("play", {"media": "a"})["accepted"]
    assert not o.handle("stop", {}, load_wait=1.5)["accepted"]
    assert not o.handle("stop", {})["accepted"]
    assert 0 <= seen[0] <= 1.5 and 1.5 < seen[1] <= ho.LOAD_WAIT


def test_recovery_rejects_same_address_after_detach_and_reattach():
    import web_recovery

    owner, original = failed_owner()
    token = owner.recovery_offer()["token"]
    owner.detach()
    replacement = FakeReceiver()
    assert replacement.name == original.name
    assert owner.attach(replacement)
    assert owner.recovery_offer() is None
    assert owner.recover(token) == web_recovery.RECEIVER_CHANGED
    assert not replacement.calls


def test_recovery_does_not_revive_after_intervening_room_owner_releases():
    import web_recovery

    owner, receiver = failed_owner()
    token = owner.recovery_offer()["token"]
    assert owner.room.command({"kind": "claim", "key": "other-claim",
                               "owner": "other", "receiver": "fake-tv"})["ok"]
    assert owner.room.command({"kind": "release", "key": "other-release",
                               "owner": "other"})["ok"]
    assert owner.recovery_offer() is None
    assert owner.recover(token) == web_recovery.PLAYBACK_CHANGED
    assert receiver.calls == [("load", "a")]


def test_recovery_claim_is_atomic_against_intervening_room_revision(monkeypatch):
    import web_recovery

    owner, receiver = failed_owner()
    token = owner.recovery_offer()["token"]
    original = owner._send

    def race(kind, **fields):
        if kind == "claim":
            assert owner.room.command({"kind": "claim", "key": "race-claim",
                                       "owner": "other", "receiver": "fake-tv"})["ok"]
            assert owner.room.command({"kind": "release", "key": "race-release",
                                       "owner": "other"})["ok"]
        return original(kind, **fields)

    monkeypatch.setattr(owner, "_send", race)
    receiver.ok = True
    assert owner.recover(token) == web_recovery.PLAYBACK_CHANGED
    assert receiver.calls == [("load", "a")]
    assert owner.snapshot()["playback"]["owner"] is None


def test_recovery_remains_available_after_unrelated_queue_edit():
    owner, receiver = failed_owner()
    offer = owner.recovery_offer()
    assert owner.handle("queue.add", {"media": "b"})["accepted"]
    assert owner.recovery_offer() == offer
    receiver.ok = True
    assert owner.recover(offer["token"]) is None
    assert receiver.calls == [("load", "a"), ("load", "a")]


def test_confirmed_recovery_position_survives_local_retirement(monkeypatch):
    import headless_owner_status
    from receiver_watch import RecoveryEvidence

    monkeypatch.setattr(headless_owner_status, "_record_failure", lambda: None)
    o, r, status, rw = watched_owner()
    evidence = RecoveryEvidence("private-session", 7, "http://host/private.m3u8", 14.5)
    r.recovery_position = lambda media, observed: 49.0 if observed is evidence else None
    r.duration = lambda: 120.0
    r.position = lambda: 0.0
    assert o.handle("play", {"media": "a"})["accepted"]
    status.on_event(rw.WatchEvent(rw.FAILED, "a", recovery=evidence))
    assert o.recovery.pending is not None
    assert o.recovery.pending.position == 49.0
    assert o._recovery_evidence is evidence
    offer = o.recovery_offer()
    assert "private" not in repr(offer)
    assert r.calls[-1] == ("retire",)
    assert o.handle("play", {"media": "b"})["accepted"]
    assert o._recovery_evidence is None


def test_refused_stop_preserves_real_watch_until_confirmed_outcome():
    import receiver_watch as rw

    for state in ("PLAYING", "PAUSED"):
        for outcome in ("finished", "failed", "lost"):
            r = FakeReceiver()
            o = ho.HeadlessOwner(port=r, status=rw.ReceiverStatus)
            assert o.handle("play", {"media": "a"})["accepted"]
            watch = o._status.watch
            url = "http://127.0.0.1:5000/movie.m3u8"
            watch.feed({"player_state": "PLAYING", "content_id": url})
            if state == "PAUSED":
                assert o.handle("pause", {})["accepted"]
                watch.feed({"player_state": state, "content_id": url})
            before = o.snapshot()["playback"]
            generation = o._load_generation
            r.ok = False
            assert o.handle("stop", {}) == {
                "accepted": False, "reason": "receiver_rejected", "command": "stop"}
            assert o.snapshot()["playback"] == before
            assert o._load_generation == generation and watch.item == "a"
            assert r.calls.count(("stop",)) == 1
            if outcome == "lost":
                for _ in range(rw.MISS_LIMIT - 1):
                    assert watch.feed(None) is None
                event = watch.feed(None)
            else:
                event = watch.feed({"player_state": "IDLE", "content_id": url,
                                    "idle_reason": "FINISHED" if outcome == "finished" else "ERROR"})
            assert event is not None and event.kind == outcome
            assert event.generation == generation
            after = o.snapshot()["playback"]
            assert after["status"] == "idle" and after["item"] is None
            assert r.calls.count(("stop",)) == 1  # do not issue a second, blind STOP
            assert watch.feed({"player_state": "IDLE", "content_id": url,
                               "idle_reason": "FINISHED"}) is None
            assert (o.snapshot()["last_error"] != "") == (outcome != "finished")


def test_acknowledged_stop_fences_already_queued_receiver_outcomes():
    import receiver_watch as rw

    for reason in ("FINISHED", "ERROR", "CANCELLED"):
        work = []
        r = FakeReceiver()
        o = ho.HeadlessOwner(port=r, spawn=work.append, status=rw.ReceiverStatus,
                             settings=lambda: {"autonext": True})
        assert o.handle("queue.add", {"media": "a"})["accepted"]
        assert o.handle("queue.add", {"media": "b"})["accepted"]
        assert o.handle("play", {"media": "a"})["accepted"]
        work.pop(0)()
        watch = o._status.watch
        url = "http://127.0.0.1:5000/movie.m3u8"
        watch.feed({"player_state": "PLAYING", "content_id": url})
        event = watch.feed({"player_state": "IDLE", "content_id": url, "idle_reason": reason})
        assert event is not None and len(work) == 1
        old_generation = o._load_generation
        assert o.handle("stop", {})["accepted"]
        assert o._load_generation == old_generation + 1 and watch.item is None
        work.pop(0)()
        assert not work
        state = o.snapshot()["playback"]
        assert state["status"] == "idle" and state["owner"] is None
        assert o.snapshot()["last_error"] == ""
        assert o.recovery_offer() is None
        assert ("load", "b") not in r.calls
        assert r.calls.count(("stop",)) == 1


def test_confirmed_relinquishment_cannot_offer_retry_before_external_observation():
    for terminal in (
        {"player_state": "UNKNOWN", "app_id": "OTHER"},
        {"player_state": "UNKNOWN", "receiver_session_id": "session-b"},
        {"player_state": "PLAYING", "content_id": "other-url"},
        {"player_state": "IDLE", "idle_reason": "CANCELLED"},
        {"player_state": "IDLE", "idle_reason": "INTERRUPTED"},
        {"player_state": "IDLE", "idle_reason": "FINISHED", "is_active_input": False},
        {"player_state": "IDLE", "idle_reason": "FINISHED", "is_stand_by": True},
        {"player_state": "IDLE"},
    ):
        o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
        assert o.handle("play", {"media": "a"})["accepted"]
        w = rw.ReceiverWatch(status.on_event)
        generation = o._load_generation
        url = "http://127.0.0.1:5000/movie.m3u8"
        w.arm("a", generation=generation, require_content_identity=True)
        assert w.bind_content(url, generation=generation)
        assert w.feed({"player_state": "PLAYING", "content_id": url,
                       "app_id": "CC1AD845", "receiver_session_id": "session-a"}) is None
        assert not o.external.active()
        sample = {"content_id": url, **terminal}
        event = w.feed(sample)
        assert event.kind == rw.LOST and event.allow_recovery is False
        assert o.snapshot()["playback"]["status"] == "idle"
        assert o.snapshot()["playback"]["owner"] is None
        assert o.recovery.pending is None and o.recovery_offer() is None
        assert o.recover(1) is not None
        assert r.calls.count(("load", "a")) == 1
        assert ("load", "b") not in r.calls and ("stop",) not in r.calls
        assert r.calls.count(("retire",)) == 1
        assert w.feed(sample) is None


def _loading_owner():
    class Audio(FakeReceiver):
        muted = False

        def set_muted(self, muted):
            self.muted = muted
            return self._do("muted", muted)

        volume = 50

        def set_volume(self, level):
            self.volume = round(level * 100)
            return self._do("volume", level)

        def audio(self):
            return {"muted": self.muted, "volume": self.volume}

        def refresh_audio(self):
            return self.audio()

    work, r = [], Audio()
    o = ho.HeadlessOwner(port=r, spawn=work.append)
    assert o.handle("play", {"media": "a"})["accepted"]  # LOAD queued, not yet run
    return o, r, work


def test_volume_and_mute_during_a_load_are_held_and_the_latest_applies_after_it():
    """#9579: an EQ or compressor restream must not answer "still starting this"."""
    o, r, work = _loading_owner()
    for level in (0.2, 0.3, 0.4):
        assert o.handle("volume", {"level": level}) == {"accepted": True, "command": "volume"}
    assert o.handle("mute", {"muted": None}) == {"accepted": True, "command": "mute"}
    assert r.calls == []  # nothing races the LOAD
    work.pop()()
    assert r.calls == [("load", "a"), ("muted", True), ("volume", 0.4)]  # mute on goes first
    assert not o.loading()


def test_two_mute_toggles_during_a_load_cancel_and_a_value_then_toggle_inverts():
    o, r, work = _loading_owner()
    o.handle("mute", {"muted": None})
    o.handle("mute", {"muted": None})
    work.pop()()
    assert r.calls == [("load", "a"), ("muted", False)]  # latest wins, as an explicit value
    o, r, work = _loading_owner()
    o.handle("mute", {"muted": True})
    o.handle("mute", {"muted": None})
    work.pop()()
    assert r.calls == [("load", "a"), ("muted", False)]


def test_a_held_volume_is_dropped_on_detach_and_a_refusal_is_reported():
    o, r, work = _loading_owner()
    o.handle("volume", {"level": 0.5})
    o.detach()
    work.pop()()
    assert not [call for call in r.calls if call[0] == "volume"]
    o, r, work = _loading_owner()
    o.handle("volume", {"level": 0.5})
    r.set_volume = lambda level: False
    work.pop()()
    assert "volume change" in o.last_error and not o.loading()


def test_stop_and_a_failed_load_forget_held_audio():
    o, r, work = _loading_owner()
    o.handle("volume", {"level": 0.9})
    assert o.handle("stop", {})["accepted"]
    work.pop()()
    assert not [call for call in r.calls if call[0] == "volume"]
    o, r, work = _loading_owner()
    o.handle("volume", {"level": 0.9})
    r.ok = False
    work.pop()()
    assert r.calls == [("load", "a")]


def test_a_superseding_cast_forgets_held_audio_but_a_restream_keeps_it():
    for media, applied in (("b", []), ("a", [("volume", 0.9)])):
        o, r, work = _loading_owner()
        o.handle("volume", {"level": 0.9})
        assert o.handle("play", {"media": media})["accepted"]
        work.pop()()
        assert [call for call in r.calls if call[0] == "volume"] == applied


def test_held_mute_on_goes_first_and_unmute_goes_last():
    for muted, order in ((True, ["muted", "volume"]), (False, ["volume", "muted"])):
        o, r, work = _loading_owner()
        o.handle("volume" if muted else "mute", {"level": 0.3} if muted else {"muted": muted})
        o.handle("mute" if muted else "volume", {"muted": muted} if muted else {"level": 0.3})
        work.pop()()
        assert [call[0] for call in r.calls[1:]] == order


def test_a_stale_or_overtaken_volume_is_not_applied_and_an_earlier_error_survives():
    o, r, work = _loading_owner()
    o.handle("volume", {"level": 0.9})
    r.volume = 10  # turned down on the TV
    work.pop()()
    assert r.calls == [("load", "a")]
    o, r, work = _loading_owner()
    now = [0.0]
    o._clock = lambda: now[0]
    o.handle("volume", {"level": 0.3})
    now[0] = 1000.0
    work.pop()()
    assert r.calls == [("load", "a")]
    o, r, work = _loading_owner()
    o.handle("volume", {"level": 0.3})
    o.last_error = "earlier"
    r.set_volume = lambda level: False
    work.pop()()
    assert o.last_error == "earlier"


def test_the_cast_session_survives_restarts_and_ends_with_the_cast():
    class Port(FakeReceiver):
        forgotten = 0

        def forget_generated(self):
            self.forgotten += 1

        def load(self, media, start=0.0):
            return True

        def reload_at_seek(self, _position):
            return True

        def position(self):
            return 42.0

        def choose_subtitle(self, _media, **_kw):
            return True

    port = Port()
    owner = ho.HeadlessOwner(port=port)
    owner.handle("play", {"media": "a"})
    first, forgot = owner.cast_session, port.forgotten
    assert owner.handle("subtitles", {"index": 0})["accepted"]
    assert owner.handle("seek", {"position": 9.0})["accepted"]
    assert (owner.cast_session, port.forgotten) == (first, forgot)
    assert owner.handle("stop", {})["accepted"]
    assert owner.cast_session == first + 1
    owner.handle("play", {"media": "a"})
    assert owner.cast_session == first + 2 and port.forgotten == forgot + 2
    owner.detach()
    assert owner.cast_session == first + 3


def test_a_subtitle_change_restarts_where_the_film_is_not_at_the_last_report():
    class Port(FakeReceiver):
        starts = []

        def load(self, media, start=0.0):
            self.starts.append(start)
            return True

        def position(self):
            return 40.0  # the only report so far: the LOAD's

        def playback_display(self, _media):
            return 81.0, 1.0, "PLAYING"

        def choose_subtitle(self, _media, **_kw):
            return True

    port = Port()
    owner = ho.HeadlessOwner(port=port)
    owner.handle("play", {"media": "a"})
    assert owner.handle("subtitles", {"index": 0})["accepted"]
    assert port.starts[-1] == 81.0


def test_a_casters_recast_of_a_removed_item_forgets_its_old_successor():
    """#9835: the web page plays with a caster, which skips ``_receiver_command``."""
    o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
    caster = Caster("session-1", "Bob")
    assert o.handle("play", {"media": "a"}, caster=caster)["accepted"]
    assert o.room.command({"kind": "remove", "key": "rm", "item": "a"})["ok"]
    assert o.handle("play", {"media": "a"}, caster=caster)["accepted"]
    status.on_event(rw.WatchEvent(rw.FINISHED, "a"))
    assert ("load", "b") not in r.calls


@pytest.mark.parametrize("before,command,args", [
    ((), "resume", {}), ((), "pause", {}), ((), "seek", {"position": 5.0}),
    (("pause",), "pause", {}), (("pause",), "resume", {})])
def test_the_queue_advances_again_after_a_refused_stop_and_a_later_command(before, command, args):
    """#9835: whoever plays, pauses or seeks after a refused Stop is watching on."""
    o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
    assert o.handle("play", {"media": "a"})["accepted"]
    for first in before:
        assert o.handle(first, {})["accepted"]
    r.ok = False
    assert not o.handle("stop", {})["accepted"]
    r.ok = True
    assert o.handle(command, args)["accepted"]
    status.on_event(rw.WatchEvent(rw.FINISHED, "a"))
    assert ("load", "b") in r.calls


def test_a_refused_stop_and_refused_later_command_still_do_not_advance():
    o, r, status, rw = watched_owner(settings=lambda: {"autonext": True})
    assert o.handle("play", {"media": "a"})["accepted"]
    r.ok = False
    assert not o.handle("stop", {})["accepted"]
    assert not o.handle("seek", {"position": 5.0})["accepted"]
    r.ok = True
    status.on_event(rw.WatchEvent(rw.FINISHED, "a"))
    assert ("load", "b") not in r.calls
