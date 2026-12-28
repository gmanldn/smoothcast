"""Stop always works while a LOAD is pending (#8818). Fake receiver, no real threads
except where a LOAD must be in flight."""
from __future__ import annotations

import threading

import pytest

import headless_owner as ho


class Receiver:
    name = "fake-tv"

    def __init__(self, *, lands=True, stops=True, block=False):
        self.lands, self.stops, self.calls = lands, stops, []
        self.started, self.release = threading.Event(), threading.Event()
        if not block:
            self.release.set()

    def load(self, media, start=0.0):
        self.calls.append(("load", media))
        self.started.set()
        assert self.release.wait(5)
        return self.lands

    def cancel_load(self):
        self.calls.append(("cancel",))

    def stop(self):
        self.calls.append(("stop",))
        return self.stops


STOPPED = {"accepted": True, "command": "stop"}


def playback(owner):
    state = owner.snapshot()["playback"]
    return state["owner"], state["status"]


def in_flight(receiver):
    work = []
    owner = ho.HeadlessOwner(port=receiver, spawn=work.append)
    assert owner.handle("play", {"media": "a"})["accepted"]
    thread = threading.Thread(target=work.pop())
    thread.start()
    assert receiver.started.wait(5)
    return owner, thread, work


def test_stop_before_the_load_is_sent_never_reaches_the_receiver():
    work, receiver = [], Receiver()
    owner = ho.HeadlessOwner(port=receiver, spawn=work.append)
    owner.handle("play", {"media": "a"})
    assert owner.handle("stop", {}, load_wait=0) == STOPPED
    assert playback(owner) == (None, "idle")
    assert owner.handle("stop", {}, load_wait=0) == STOPPED  # a second press is not refused
    work.pop()()
    assert ("load", "a") not in receiver.calls and ("stop",) not in receiver.calls
    assert not owner.loading() and owner.recovery_offer() is None


@pytest.mark.parametrize("lands", [True, False])
def test_stop_during_a_stuck_load_answers_at_once_and_stops_the_receiver_afterwards(lands):
    receiver = Receiver(lands=lands, block=True)
    owner, thread, _ = in_flight(receiver)
    try:
        assert owner.handle("stop", {}, load_wait=0) == STOPPED
        assert playback(owner) == (None, "idle")
        assert receiver.calls == [("load", "a"), ("cancel",)]  # nothing sent mid-preparation
    finally:
        receiver.release.set()
        thread.join(5)
    assert receiver.calls[-1] == ("stop",) and receiver.calls.count(("stop",)) == 1
    assert playback(owner) == (None, "idle")
    assert owner.snapshot()["last_error"] == "" and owner.recovery_offer() is None


def test_an_unconfirmed_stop_of_a_landed_load_is_reported():
    receiver = Receiver(stops=False, block=True)
    owner, thread, _ = in_flight(receiver)
    try:
        assert owner.handle("stop", {}, load_wait=0) == STOPPED
    finally:
        receiver.release.set()
        thread.join(5)
    assert "did not confirm Stop" in owner.snapshot()["last_error"]


def test_a_play_after_stop_loads_only_after_the_owed_stop():
    receiver = Receiver(block=True)
    owner, thread, work = in_flight(receiver)
    try:
        owner.handle("stop", {}, load_wait=0)
        assert owner.handle("play", {"media": "b"})["accepted"]
        assert not work
    finally:
        receiver.release.set()
        thread.join(5)
    assert [c for c in receiver.calls if c[0] != "cancel"] == [("load", "a"), ("stop",), ("load", "b")]
    assert playback(owner) == ("core", "playing")


def test_stop_does_not_withdraw_another_owners_session():
    work, receiver = [], Receiver()
    owner = ho.HeadlessOwner(port=receiver, spawn=work.append)
    owner.handle("play", {"media": "a"})
    owner.room.command({"kind": "release", "key": "r", "owner": "core"})
    owner.room.command({"kind": "claim", "key": "c", "owner": "gui", "receiver": "tv"})
    assert not owner.handle("stop", {}, load_wait=0)["accepted"]
