"""A second person's cast against a stuck first one, on the headless owner (#8818 slice 2).

Fake receiver, fake clock and a recorded scheduler; the LOAD worker is run by hand."""
from __future__ import annotations

import threading

import cast_takeover as ct
import headless_owner as ho
import headless_takeover as ht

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
    assert rig.item() == "ann.mp4" and rig.card() == {"waiting": "Bob: waiting", "remembered": None}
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


def test_the_failed_caster_keeps_try_again_and_nothing_returns_by_itself():
    rig = Rig()
    rig.tv.fail.add("bob.mp4")
    rig.cast(ANN, "ann.mp4")
    rig.cast(BOB, "bob.mp4")
    rig.wait(ct.STUCK_AFTER)
    rig.run()
    assert rig.tv.loads() == ["bob.mp4"] and rig.item() is None
    assert rig.owner.recovery_offer()["label"] == "Try again"
    assert rig.card()["remembered"]["label"] == "Ann: waiting"
    rig.wait(60)
    rig.run()
    assert rig.tv.loads() == ["bob.mp4"]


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
    assert rig.item() == "bob.mp4" and rig.card() == {"waiting": "Ann: waiting", "remembered": None}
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
    assert host.status()["cast_takeover"] == {"waiting": "Bob: waiting", "remembered": None}
    rig.wait(ct.STUCK_AFTER)
    rig.wait(ct.COOLDOWN)
    offered = host.status()["cast_takeover"]["remembered"]["token"]
    host._portal_route = type(host)._portal_route.__get__(host)
    assert host._portal_handle("recover", {"token": offered, "_portal_auth_key": "bob"})
    assert rig.item() == "/m/a.wav"  # Play now, through the page's own operation
    assert host._cast_path("/m/local.wav", 0.0) is None  # outside a request: nobody to name
    assert rig.item() == "/m/local.wav"
    assert host.status()["cast_takeover"]["remembered"]["label"] == "Bob: waiting"  # still offered
