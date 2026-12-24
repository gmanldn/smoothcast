"""A second person's cast against a stuck first one, on the headless owner (#8818 slice 2).

Fake receiver, fake clock and a recorded scheduler; the LOAD worker is run by hand."""
from __future__ import annotations

import threading

import pytest

import cast_takeover as ct
import headless_owner as ho
import headless_takeover as ht
import receiver_watch as rw

ANN, BOB, CAT = (ht.Caster(name.lower(), name) for name in ("Ann", "Bob", "Cat"))


class Receiver:
    name = "fake-tv"

    def __init__(self):
        self.calls, self.fail, self.during = [], set(), {}

    def load(self, media, start=0.0):
        self.calls.append(("load", media))
        self.during.pop(media, lambda: None)()  # what happens while this one prepares
        return media not in self.fail

    def cancel_load(self):
        self.calls.append(("cancel",))

    def stop(self):
        self.calls.append(("stop",))
        return True

    def loads(self):
        return [media for kind, *rest in self.calls if kind == "load" for media in rest]


class Rig:
    def __init__(self):
        self.now, self.work, self.ticks, self.changes = 1000.0, [], [], 0
        self.tv = Receiver()
        self.owner = ho.HeadlessOwner(port=self.tv, spawn=self.work.append,
                                      clock=lambda: self.now, schedule=self._schedule)
        self.owner.on_change = self._changed

    def _changed(self):
        self.changes += 1

    def _schedule(self, delay, work):
        entry = (self.now + delay, work)
        self.ticks.append(entry)
        return lambda: self.ticks.remove(entry) if entry in self.ticks else None

    def cast(self, caster, media):
        reply = self.owner.handle("play", {"media": media}, caster=caster)
        assert reply["accepted"], reply
        return reply

    def run(self):
        while self.work:
            self.work.pop(0)()

    def wait(self, seconds):
        self.now += seconds
        for due, work in list(self.ticks):
            if due <= self.now and (due, work) in self.ticks:
                self.ticks.remove((due, work))
                work()

    def item(self):
        return self.owner.snapshot()["playback"]["item"]

    def card(self):
        return self.owner.takeover_view()


def stuck_then_jumped():
    """Ann's LOAD never confirms before Bob has waited out the deadline."""
    rig = Rig()
    rig.cast(ANN, "ann.mp4")
    assert rig.cast(BOB, "bob.mp4")["waiting"]
    assert rig.item() == "ann.mp4" and rig.card() == {"waiting": "Bob", "failed": "", "remembered": None}
    assert rig.owner.takeover_in() == ct.STUCK_AFTER
    rig.wait(ct.STUCK_AFTER)
    assert rig.item() == "bob.mp4"
    rig.run()
    return rig


def test_a_load_stuck_in_flight_is_jumped_and_its_late_success_changes_nothing():
    rig, started, release = Rig(), threading.Event(), threading.Event()

    def stuck():
        started.set()
        assert release.wait(5)  # then reports success, after Bob has taken over

    rig.tv.during["ann.mp4"] = stuck
    rig.cast(ANN, "ann.mp4")
    worker = threading.Thread(target=rig.work.pop())
    worker.start()
    try:
        assert started.wait(5)
        rig.cast(BOB, "bob.mp4")
        rig.wait(ct.STUCK_AFTER)
        assert rig.item() == "bob.mp4" and ("cancel",) in rig.tv.calls
    finally:
        release.set()
        worker.join(5)
    assert rig.tv.loads() == ["ann.mp4", "bob.mp4"] and rig.item() == "bob.mp4"
    assert rig.card()["remembered"]["label"] == "Ann: waiting"
    assert rig.owner.snapshot()["last_error"] == "" and rig.owner.recovery_offer() is None


def token(rig):
    return rig.card()["remembered"]["token"]


def test_a_stuck_cast_is_jumped_and_remembered_with_a_card():
    rig = stuck_then_jumped()
    assert rig.tv.loads() == ["bob.mp4"] and rig.changes >= 1
    assert rig.card()["remembered"]["label"] == "Ann: waiting" and rig.card()["waiting"] == ""
    assert rig.owner.takeover_in() is None
    assert "ann.mp4" not in repr(rig.card())


def test_the_same_person_and_an_unnamed_cast_are_never_delayed():
    for second in (ANN, None):
        rig = Rig()
        rig.cast(ANN, "one.mp4")
        assert rig.owner.handle("play", {"media": "two.mp4"}, caster=second) == {
            "accepted": True, "command": "play"}
        assert rig.item() == "two.mp4" and rig.card() is None
        rig.run()
        assert rig.tv.loads() == ["two.mp4"]
    rig = Rig()
    assert rig.owner.handle("play", {"media": "host.mp4"})["accepted"]
    rig.cast(BOB, "bob.mp4")  # nobody to wait for: unnamed casts are replaced as before
    assert rig.item() == "bob.mp4"


def test_recasting_does_not_starve_the_person_waiting():
    rig = Rig()
    rig.cast(ANN, "one.mp4")
    rig.cast(BOB, "bob.mp4")
    rig.wait(ct.STUCK_AFTER - 1)
    assert "waiting" not in rig.cast(ANN, "two.mp4")
    assert rig.item() == "two.mp4"
    rig.wait(1)
    assert rig.item() == "bob.mp4" and rig.card()["remembered"]["label"] == "Ann: waiting"


def test_a_confirmed_cast_hands_over_and_later_takeovers_wait_out_the_cooldown():
    rig = Rig()
    rig.cast(ANN, "ann.mp4")
    rig.cast(BOB, "bob.mp4")
    rig.run()  # Ann is confirmed in time: Bob follows, nothing is remembered
    assert rig.tv.loads() == ["ann.mp4", "bob.mp4"] and rig.card() is None
    assert rig.cast(CAT, "cat.mp4")["waiting"]
    assert rig.item() == "bob.mp4"
    rig.wait(ct.COOLDOWN)
    assert rig.item() == "cat.mp4"


def bob_fails():
    """Ann is remembered, then Bob's own LOAD is refused."""
    rig = stuck_then_jumped_unsent()
    rig.tv.fail.add("bob.mp4")
    rig.run()
    return rig


def stuck_then_jumped_unsent():
    rig = Rig()
    rig.cast(ANN, "ann.mp4")
    rig.cast(BOB, "bob.mp4")
    rig.wait(ct.STUCK_AFTER)
    return rig


def offer(rig):
    return rig.owner.recovery_offer()


FAILURE = "Bob: The receiver did not accept the media."


def test_a_refused_load_brings_the_remembered_cast_back_and_keeps_try_again():
    rig = bob_fails()
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4"] and rig.item() == "ann.mp4"
    assert offer(rig)["label"] == "Try again"
    assert rig.card() == {"waiting": "", "failed": FAILURE, "remembered": None}
    assert rig.owner.snapshot()["last_error"] == FAILURE
    rig.wait(ct.COOLDOWN)
    rig.tv.fail.clear()
    pressed = offer(rig)["token"]
    assert rig.owner.recover(pressed) is None
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4", "bob.mp4"] and rig.item() == "bob.mp4"
    assert offer(rig) is None and rig.card() is None and rig.owner.snapshot()["last_error"] == ""
    assert rig.owner.recover(pressed) == ht.GONE


def test_try_again_during_the_cooldown_waits_as_that_person():
    rig = bob_fails()  # the takeover's cooldown is still running
    rig.cast(CAT, "cat.mp4")  # waits too
    assert rig.owner.recover(offer(rig)["token"]) is None
    assert rig.item() == "ann.mp4" and rig.card()["waiting"] == "Bob"
    rig.wait(ct.COOLDOWN)
    assert rig.item() == "bob.mp4"


def test_the_failure_keeps_its_own_line_while_someone_else_waits():
    rig = bob_fails()  # the takeover's cooldown is still running
    rig.cast(CAT, "cat.mp4")
    assert rig.card() == {"waiting": "Cat", "failed": FAILURE, "remembered": None}
    assert rig.owner.takeover_in() == ct.COOLDOWN
    rig.wait(ct.COOLDOWN - 7)
    assert rig.owner.takeover_in() == 7.0 and rig.card()["failed"] == FAILURE
    rig.wait(7)
    assert rig.item() == "cat.mp4" and rig.owner.takeover_in() is None and rig.card() is None


def test_a_return_that_also_fails_does_not_ping_pong():
    rig = stuck_then_jumped_unsent()
    rig.tv.fail.update({"ann.mp4", "bob.mp4"})
    rig.run()
    rig.wait(ct.PRIMED_TTL)
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4"] and rig.item() is None


def playing(rig, event_kind, **details):
    rig.owner._apply_status(rw.WatchEvent(event_kind, "bob.mp4", "Gone.", **details),
                            rig.owner._load_generation)
    rig.run()


@pytest.mark.parametrize("kind,details", [(rw.FAILED, {}),
                                          (rw.LOST, {"allow_recovery": False, "stopped_at_receiver": True})])
def test_a_failure_or_a_stop_at_the_tv_returns_the_remembered_cast(kind, details):
    rig = stuck_then_jumped()
    playing(rig, kind, **details)
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4"] and rig.item() == "ann.mp4"
    assert rig.card() == {"waiting": "", "failed": "Bob: Gone.", "remembered": None}
    assert (offer(rig) is not None) == details.get("allow_recovery", True)


@pytest.mark.parametrize("kind,details", [(rw.FINISHED, {}), (rw.LOST, {"allow_recovery": False}), (rw.LOST, {})])
def test_finishing_or_losing_the_tv_only_offers_the_remembered_cast(kind, details):
    rig = stuck_then_jumped()
    playing(rig, kind, **details)
    assert rig.tv.loads() == ["bob.mp4"] and rig.card()["remembered"]["label"] == "Ann: waiting"


@pytest.mark.parametrize("reason,extra,stopped", [
    ("CANCELLED", {}, True), ("INTERRUPTED", {}, False),
    ("CANCELLED", {"is_stand_by": True}, False), ("CANCELLED", {"is_active_input": False}, False)])
def test_only_a_cancel_on_a_live_tv_counts_as_stopped_there(reason, extra, stopped):
    watch = rw.ReceiverWatch(lambda event: None)
    watch.arm("a.mp4")
    watch.feed({"player_state": "PLAYING", "content_id": "x"})
    event = watch.feed({"player_state": "IDLE", "content_id": "x", "idle_reason": reason, **extra})
    assert event.stopped_at_receiver is stopped


@pytest.mark.parametrize("acknowledged", [True, False])
def test_nothing_returns_after_stop_even_an_unacknowledged_one(acknowledged):
    rig = stuck_then_jumped()
    rig.tv.stop = lambda: acknowledged
    rig.owner.handle("stop", {})
    playing(rig, rw.LOST, allow_recovery=False, stopped_at_receiver=True)
    assert rig.tv.loads() == ["bob.mp4"] and rig.card() is None


def test_stop_clears_the_kept_try_again():
    rig = bob_fails()
    pressed = offer(rig)["token"]
    assert rig.owner.handle("stop", {})["accepted"]
    assert offer(rig) is None and rig.card() is None and rig.owner.recover(pressed) == ht.GONE


def test_a_person_already_waiting_wins_over_the_remembered_cast():
    rig = stuck_then_jumped_unsent()
    rig.tv.fail.add("bob.mp4")
    rig.cast(CAT, "cat.mp4")
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "cat.mp4"] and rig.item() == "cat.mp4"
    assert rig.card()["remembered"]["label"] == "Ann: waiting"


def test_the_failed_caster_keeps_try_again_and_nothing_returns_by_itself():
    """Once a cast from outside took the TV, a later failure brings nothing back."""
    rig = stuck_then_jumped()
    assert rig.owner.handle("play", {"media": "host.mp4"})["accepted"]
    rig.run()
    rig.tv.fail.add("cat.mp4")
    rig.cast(CAT, "cat.mp4")
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "host.mp4", "cat.mp4"] and rig.item() is None
    assert rig.owner.recovery_offer()["label"] == "Try again"
    assert rig.card()["remembered"]["label"] == "Ann: waiting"
    rig.wait(60)
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "host.mp4", "cat.mp4"]


def test_a_failed_load_gives_the_tv_to_the_person_already_waiting():
    rig = Rig()
    rig.tv.fail.add("ann.mp4")
    rig.cast(ANN, "ann.mp4")
    rig.tv.during["ann.mp4"] = lambda: rig.cast(BOB, "bob.mp4")
    rig.run()
    assert rig.tv.loads() == ["ann.mp4", "bob.mp4"] and rig.item() == "bob.mp4"
    assert rig.owner.recovery_offer() is None and rig.owner.snapshot()["last_error"] == ""


def test_play_now_prepares_the_remembered_cast_from_scratch_once():
    rig = stuck_then_jumped()
    offered = token(rig)
    rig.wait(ct.COOLDOWN)
    assert rig.owner.recover(offered) is None
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4"] and rig.item() == "ann.mp4"
    assert rig.card() is None
    assert rig.owner.recover(offered) == ht.GONE


def test_play_now_during_the_cooldown_waits_visibly():
    rig = stuck_then_jumped()
    assert rig.owner.recover(token(rig)) is None
    assert rig.item() == "bob.mp4" and rig.card() == {"waiting": "Ann", "failed": "", "remembered": None}
    rig.wait(ct.COOLDOWN)
    assert rig.item() == "ann.mp4"


def test_stop_detach_and_expiry_leave_no_card():
    for leave in (lambda rig: rig.owner.handle("stop", {}),
                  lambda rig: rig.owner.detach(),
                  lambda rig: rig.wait(ct.PRIMED_TTL)):
        rig = stuck_then_jumped()
        offered = token(rig)
        leave(rig)
        assert rig.card() is None and rig.owner.recover(offered) is not None
    rig = Rig()
    rig.cast(ANN, "ann.mp4")
    rig.cast(BOB, "bob.mp4")
    assert rig.owner.handle("stop", {}, load_wait=0)["accepted"]
    rig.wait(ct.STUCK_AFTER)
    rig.run()
    assert rig.tv.loads() == [] and rig.card() is None and not rig.ticks


def test_the_portal_names_its_caster_and_publishes_the_card(monkeypatch):
    import headless_portal as hp
    from cast_portal_queue import PortalQueueController

    rig = Rig()
    host = hp.HeadlessPortalHost(rig.owner, cfg={}, save=lambda cfg: None)
    rig.owner.on_change = None
    server = type("Server", (), {"session_key_active": lambda self, key: True,
                                 "session_display_name": lambda self, key: key.title()})()
    host._portal = type("Portal", (), {"server": server})()
    assert PortalQueueController(host)._portal_contributor({"_portal_auth_key": "ann"}) == "Ann"
    monkeypatch.setattr(host, "_portal_route",
                        lambda operation, payload, server, key: host._cast_path(operation, 0.0))
    host._portal_handle("/m/a.wav", {"_portal_auth_key": "ann"})
    host._portal_handle("/m/b.wav", {"_portal_auth_key": "bob"})
    assert rig.item() == "/m/a.wav"
    doc = host.status()
    assert doc["cast_takeover"] == {"waiting": "Bob", "failed": "", "remembered": None}
    assert doc["cast_takeover_in"] == ct.STUCK_AFTER
    rig.wait(ct.STUCK_AFTER)
    rig.wait(ct.COOLDOWN)
    offered = host.status()["cast_takeover"]["remembered"]["token"]
    host._portal_route = type(host)._portal_route.__get__(host)
    assert host._portal_handle("recover", {"token": offered, "_portal_auth_key": "bob"})
    assert rig.item() == "/m/a.wav"  # Play now, through the page's own operation
    assert host._cast_path("/m/local.wav", 0.0) is None  # outside a request: nobody to name
    assert rig.item() == "/m/local.wav"
    assert host.status()["cast_takeover"]["remembered"]["label"] == "Bob: waiting"  # still offered


def test_an_expired_remembered_cast_does_not_return():
    rig = stuck_then_jumped()
    rig.now += ct.PRIMED_TTL  # no tick has run yet
    playing(rig, rw.FAILED)
    assert rig.tv.loads() == ["bob.mp4"] and rig.item() is None and rig.card() is None


def test_the_kept_failure_follows_the_returned_cast_and_no_other_load():
    rig = bob_fails()
    assert rig.owner.handle("play", {"media": "ann.mp4"})["accepted"]  # a reload of the same media
    assert offer(rig) is not None and rig.card()["failed"] == FAILURE
    assert rig.owner.handle("play", {"media": "host.mp4"})["accepted"]
    assert offer(rig) is None and rig.card() is None and rig.owner.snapshot()["last_error"] == ""


def test_try_again_works_through_the_pages_own_recover_operation():
    import headless_portal as hp
    import portal_commands

    rig = bob_fails()
    host = hp.HeadlessPortalHost(rig.owner, cfg={}, save=lambda cfg: None)
    rig.owner.on_change = None
    pressed = host.status()["cast_recovery"]["token"]
    assert portal_commands._payload("recover", {"token": pressed}) == {"token": pressed}  # not too large
    rig.wait(ct.COOLDOWN)
    rig.tv.fail.clear()
    assert host._portal_handle("recover", {"token": pressed})
    rig.run()
    assert rig.item() == "bob.mp4"


def test_a_return_that_also_fails_leaves_the_failed_caster_their_try_again():
    rig = stuck_then_jumped_unsent()
    rig.tv.fail.update({"ann.mp4", "bob.mp4"})  # a dead TV refuses the return too (#9160)
    rig.run()
    assert rig.card() == {"waiting": "", "failed": FAILURE, "remembered": None}
    rig.wait(ct.COOLDOWN)
    rig.tv.fail.clear()
    assert rig.owner.recover(offer(rig)["token"]) is None
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4", "bob.mp4"] and rig.item() == "bob.mp4"


def test_a_refused_seek_of_the_returned_cast_is_recovered_as_its_own():
    rig = bob_fails()
    rig.tv.fail.add("ann.mp4")
    assert rig.owner.handle("play", {"media": "ann.mp4"})["accepted"]  # reloaded, then refused
    rig.run()
    rig.wait(ct.COOLDOWN)
    rig.tv.fail.clear()
    assert rig.owner.recover(offer(rig)["token"]) is None
    rig.run()
    assert rig.item() == "ann.mp4"


@pytest.mark.parametrize("away", [{"is_stand_by": True}, {"is_active_input": False}])
def test_an_error_on_a_tv_that_says_it_is_away_only_offers_the_remembered_cast(away):
    rig = stuck_then_jumped()
    watch = rw.ReceiverWatch(lambda event: rig.owner._apply_status(event, rig.owner._load_generation))
    watch.arm("bob.mp4")
    watch.feed({"player_state": "PLAYING", "content_id": "x"})
    watch.feed({"player_state": "IDLE", "content_id": "x", "idle_reason": "ERROR", **away})
    rig.run()
    assert rig.tv.loads() == ["bob.mp4"] and rig.item() is None  # returning Ann would wake the TV
    assert rig.card()["remembered"]["label"] == "Ann: waiting"
    assert offer(rig)["label"] == "Try again"  # Bob's own, as for any failure
    rig.wait(ct.COOLDOWN)
    assert rig.owner.recover(token(rig)) is None  # Play now
    rig.run()
    assert rig.tv.loads() == ["bob.mp4", "ann.mp4"] and rig.item() == "ann.mp4"
