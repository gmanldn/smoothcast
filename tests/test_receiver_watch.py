"""Receiver status watcher for the headless owner (#3369): finish, failure, loss.

Status sequences are the ones fakecast + PyChromecastBackend deliver through
``CastReceiverPort`` (measured): a stale IDLE placeholder, BUFFERING/PLAYING of our
HLS URL, IDLE/FINISHED; a dropped receiver pushes ``{}``/UNKNOWN and reads return None.
"""
import sys
import threading

import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import receiver_watch as rw  # noqa: E402

OURS = "http://127.0.0.1:5000/movie-1.m3u8"
STALE = {"player_state": "IDLE", "content_id": "http://127.0.0.1/fake.mp4"}


def status(state, content=OURS, **extra):
    return {"player_state": state, "content_id": content, **extra}


def watch(item="a"):
    events = []
    w = rw.ReceiverWatch(events.append)
    w.arm(item)
    return w, events


def test_measured_sequence_finishes_once_even_when_idle_precedes_load_return():
    w, events = watch()
    for info in (STALE, STALE, status("BUFFERING"), status("PLAYING")):
        assert w.feed(info) is None
    assert w.feed(status("IDLE", idle_reason="FINISHED")) == rw.WatchEvent(rw.FINISHED, "a")
    assert w.feed(status("IDLE", idle_reason="FINISHED")) is None and w.item is None
    assert [e.kind for e in events] == [rw.FINISHED]


def test_stale_status_before_our_media_plays_never_ends_the_item():
    w, events = watch()
    assert w.feed(status("IDLE", "old", idle_reason="FINISHED")) is None
    assert w.feed(status("IDLE", "old", idle_reason="ERROR")) is None  # cached replay
    assert events == []
    w.feed(status("PLAYING"))
    assert w.feed(status("IDLE", idle_reason="FINISHED")).kind == rw.FINISHED


def test_switching_items_ignores_the_previous_items_status():
    w, events = watch("a")
    w.feed(status("PLAYING", "a-url"))
    w.arm("b")  # the user plays b while a still plays
    assert w.feed(status("PLAYING", "a-url")) is None
    assert w.feed(status("IDLE", "a-url", idle_reason="INTERRUPTED")) is None
    assert w.feed(status("BUFFERING", "b-url")) is None
    assert w.feed(status("IDLE", "b-url", idle_reason="FINISHED")).kind == rw.FINISHED
    assert [e.item for e in events] == ["b"]


def test_repeating_the_same_url_is_recognised_after_an_idle():
    w, _ = watch()
    w.feed(status("PLAYING"))
    w.feed(status("IDLE", idle_reason="FINISHED"))  # the previous play of the same URL
    w.arm("a-again")
    w.feed(status("PLAYING"))
    assert w.feed(status("IDLE", idle_reason="FINISHED")).kind == rw.FINISHED


def test_our_own_buffering_as_the_first_status_after_arming_is_ours():
    """Measured: replaying a file reuses its HLS URL and the first push after arming
    is already our BUFFERING; the baseline is the status before arming."""
    w, events = watch("a")
    for info in (status("BUFFERING"), status("PLAYING"), status("IDLE", idle_reason="FINISHED")):
        w.feed(info)
    w.arm("b")
    for info in (status("BUFFERING"), status("PLAYING")):
        assert w.feed(info) is None
    assert w.feed(status("IDLE", idle_reason="FINISHED")).item == "b"
    assert [e.item for e in events] == ["a", "b"]


def test_idle_with_error_is_a_failure_not_a_finish():
    w, events = watch()
    w.feed(STALE)
    w.feed(status("PLAYING"))
    event = w.feed(status("IDLE", idle_reason="ERROR", error_code=104))
    assert event.kind == rw.FAILED and "104" in event.detail


def test_cancelled_by_another_sender_is_a_loss_not_a_finish():
    w, _ = watch()
    w.feed(STALE)
    w.feed(status("PLAYING"))
    assert w.feed(status("IDLE", idle_reason="CANCELLED")).kind == rw.LOST


def test_another_apps_media_replacing_ours_is_a_loss():
    w, _ = watch()
    w.feed(STALE)
    w.feed(status("PLAYING"))
    event = w.feed(status("PLAYING", "https://other.example/clip.mp4"))
    assert event.kind == rw.LOST and "Another app" in event.detail


def test_receiver_drop_needs_consecutive_unavailable_reads():
    w, events = watch()
    w.feed(STALE)
    w.feed(status("PLAYING"))
    assert w.feed({"player_state": "UNKNOWN"}) is None  # neither life nor loss
    assert w.feed({}) is None and w.feed(None) is None
    assert w.feed(status("PLAYING")) is None  # one good read resets the count
    assert w.feed(None) is None and w.feed(None) is None
    assert w.feed(None).kind == rw.LOST
    assert [e.kind for e in events] == [rw.LOST]


def test_disarmed_watch_reports_nothing():
    w, events = watch()
    w.feed(status("PLAYING"))
    w.disarm()
    assert w.feed(status("IDLE", idle_reason="FINISHED")) is None and events == []


def test_next_item_follows_the_desktop_finish_plan():
    q = ["a", "b", "http://host/c.mp4"]
    assert rw.next_item("a", q, {"autonext": True}) == "b"
    assert rw.next_item("b", q, {"autonext": True}) == "http://host/c.mp4"  # URL intact
    assert rw.next_item("http://host/c.mp4", q, {"autonext": True}) is None
    assert rw.next_item("http://host/c.mp4", q, {"autonext": True, "loop_all": True}) == "a"
    assert rw.next_item("a", q, {"autonext": False, "loop": True}) == "a"
    assert rw.next_item("a", q, {}) is None  # desktop default: autonext off


def test_without_push_the_feed_polls_while_armed(monkeypatch):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: False)
    reads = iter([STALE, status("PLAYING")])
    done = threading.Event()
    w = rw.ReceiverWatch(lambda event: done.set())
    w.arm("a")
    feed = rw.StatusFeed(w, interval=0.01,
                         info=lambda device: next(reads, status("IDLE", idle_reason="FINISHED")))
    feed.start("dev")
    try:
        assert done.wait(2)
    finally:
        feed.close()


class FakePushWatch:
    instances: list = []

    def __init__(self, listener, dispatch=None):
        self.listener, self.closed = listener, False
        FakePushWatch.instances.append(self)

    def select(self, target, enabled):
        return True

    def close(self):
        self.closed = True


def test_with_push_reads_happen_only_to_confirm_a_suspected_loss(monkeypatch):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: True)
    monkeypatch.setattr(rw.castctl, "CastStatusWatch", FakePushWatch)
    reads, lost = [], threading.Event()
    w = rw.ReceiverWatch(lambda event: event.kind == rw.LOST and lost.set())
    w.arm("a")
    feed = rw.StatusFeed(w, confirm_interval=0.01,
                         info=lambda device: reads.append(device) or None)
    feed.start("dev")
    push = FakePushWatch.instances[-1]
    try:
        push.listener(STALE)
        push.listener(status("PLAYING"))
        assert not lost.wait(0.3) and reads == []  # no poll alongside push
        push.listener({})  # the link dropped: push goes quiet after this
        assert lost.wait(2) and reads
    finally:
        feed.close()
    assert push.closed


def test_a_raising_read_counts_as_unavailable(monkeypatch):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: False)
    lost = threading.Event()
    w = rw.ReceiverWatch(lambda event: event.kind == rw.LOST and lost.set())
    w.arm("a")

    def boom(device):
        raise OSError("gone")
    feed = rw.StatusFeed(w, interval=0.01, info=boom)
    feed.start("dev")
    try:
        assert lost.wait(2)
    finally:
        feed.close()


def test_receiver_status_starts_one_feed_and_close_stops_it(monkeypatch):
    monkeypatch.setattr(rw.castctl, "supports_push_status", lambda: False)
    events = []
    status = rw.ReceiverStatus(events.append, interval=0.01,
                               info=lambda device: status_reads.pop(0) if status_reads else None)
    status_reads = [STALE, status_dict("PLAYING"), status_dict("IDLE", idle_reason="FINISHED")]
    status.arm("a")
    status.start("dev")
    status.start("dev")  # idempotent: one feed per receiver
    try:
        deadline = __import__("time").monotonic() + 2
        while not events and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.01)
        assert [e.kind for e in events] == [rw.FINISHED]
    finally:
        status.close()
    assert status.watch.item is None


def status_dict(state, content=OURS, **extra):
    return {"player_state": state, "content_id": content, **extra}


def test_the_feed_uses_the_task_runtime_not_a_raw_thread():
    assert "threading.Thread(" not in Path(rw.__file__).read_text(encoding="utf-8")


def test_status_outcome_keeps_generation_at_classification():
    events = []
    w = rw.ReceiverWatch(events.append)
    w.arm("a", generation=41)
    w.feed(status("PLAYING"))
    assert w.feed(status("IDLE", idle_reason="FINISHED")).generation == 41
    w.arm("a", generation=42)
    assert events[0].generation == 41


@pytest.mark.parametrize("earlier,final,expected", [
    ({}, {}, rw.LOST),
    ({}, {"idle_reason": "UNRECOGNIZED"}, rw.LOST),
    ({}, {"idle_reason": "FINISHED", "is_active_input": False}, rw.LOST),
    ({}, {"idle_reason": "FINISHED", "is_stand_by": True}, rw.LOST),
    ({"is_active_input": False}, {"idle_reason": "FINISHED"}, rw.LOST),
    ({"is_stand_by": True}, {"idle_reason": "FINISHED"}, rw.LOST),
    ({"is_active_input": False}, {"idle_reason": "FINISHED", "is_active_input": True}, rw.FINISHED),
    ({"is_stand_by": True}, {"idle_reason": "FINISHED", "is_stand_by": False}, rw.FINISHED),
    ({}, {"idle_reason": "FINISHED"}, rw.FINISHED),
    ({}, {"idle_reason": "CANCELLED"}, rw.LOST),
    ({}, {"idle_reason": "INTERRUPTED"}, rw.LOST),
    ({}, {"idle_reason": "ERROR"}, rw.FAILED),
    ({"is_active_input": False}, {"idle_reason": "ERROR"}, rw.FAILED),
])
def test_cast_completion_must_not_reclaim_tv_input(earlier, final, expected):
    w, events = watch()
    assert w.feed(status("PLAYING")) is None
    assert w.feed({"player_state": "UNKNOWN", **earlier}) is None
    assert w.feed(status("IDLE", **final)).kind == expected
    assert [event.kind for event in events] == [expected]
    assert w.feed(status("IDLE", **final)) is None


def test_explicit_new_generation_does_not_inherit_old_input_evidence():
    w, _ = watch()
    w.feed(status("PLAYING"))
    w.feed({"player_state": "UNKNOWN", "is_active_input": False})
    assert w.feed(status("IDLE", idle_reason="FINISHED")).kind == rw.LOST
    w.arm("b", generation=2)
    w.feed(status("PLAYING", "new-url"))
    event = w.feed(status("IDLE", "new-url", idle_reason="FINISHED"))
    assert event.kind == rw.FINISHED and event.generation == 2
