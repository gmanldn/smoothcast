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
    assert rw.next_item("a", q, {}) == "b"  # default: advance
    assert rw.next_item("a", q, {"autonext": False}) is None
    assert rw.next_item(q[-1], q, {}) is None
    assert rw.next_item("a", q, {"loop": True}) == "a"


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


def recovery_watch_fixture():
    w, events = watch()
    w.arm("a", generation=12, require_content_identity=True)
    assert w.bind_content(OURS, generation=12)
    identity = dict(app_id="CC1AD845", receiver_session_id="receiver-session",
                    media_session_id=7, is_stand_by=False, is_active_input=True)
    playing = status("PLAYING", current_time=14.5, **identity)
    failed = status("IDLE", idle_reason="ERROR", current_time=0, **identity)
    return w, events, playing, failed


def test_exact_error_retains_last_confirmed_position_and_private_identity():
    w, events, playing, failed = recovery_watch_fixture()
    assert w.feed(playing) is None
    assert w.feed(dict(playing, player_state="BUFFERING", current_time=0)) is None
    event = w.feed(failed)
    assert event.kind == rw.FAILED and event.generation == 12
    assert event.recovery.elapsed == 14.5
    assert event.recovery.guard() == {"receiver_session_id": "receiver-session",
                                      "media_session_id": 7, "content_id": OURS}
    assert OURS not in repr(event)
    assert "receiver-session" not in repr(event.recovery)
    assert w.feed(failed) is None and events == [event]


@pytest.mark.parametrize("change", ["session", "media", "app", "sparse", "standby",
                                   "input", "unknown_input", "cancelled", "finished"])
def test_recovery_evidence_refuses_changed_or_uncertain_failure(change):
    w, _, playing, failed = recovery_watch_fixture()
    w.feed(playing)
    if change == "session":
        failed["receiver_session_id"] = "replacement"
    elif change == "media":
        failed["media_session_id"] = 8
    elif change == "app":
        failed["app_id"] = "OTHER"
    elif change == "sparse":
        failed.pop("content_id")
    elif change == "standby":
        failed["is_stand_by"] = True
    elif change == "input":
        failed["is_active_input"] = False
    elif change == "unknown_input":
        failed.pop("is_active_input")
    else:
        failed["idle_reason"] = change.upper()
    event = w.feed(failed)
    assert event is None or event.recovery is None


@pytest.mark.parametrize("sample", ["buffering", "legacy", "unknown", "nonfinite", "changed_then_old"])
def test_recovery_requires_confirmed_playback_in_original_generation(sample):
    w, _, playing, failed = recovery_watch_fixture()
    if sample == "buffering":
        w.feed(dict(playing, player_state="BUFFERING"))
    elif sample == "legacy":
        w.arm("a", generation=12)
        w.feed(playing)
    elif sample == "unknown":
        w.feed(playing)
        w.feed({"player_state": "UNKNOWN"})
    elif sample == "nonfinite":
        w.feed(dict(playing, current_time=float("nan")))
    else:
        w.feed(playing)
        w.feed(dict(playing, media_session_id=8))
        w.feed(playing)
    event = w.feed(failed)
    assert event is None or event.recovery is None


def test_status_feed_transport_keeps_legacy_import_contract():
    from receiver_status_feed import CONFIRM_INTERVAL, POLL_INTERVAL, StatusFeed

    assert rw.StatusFeed is StatusFeed
    assert rw.POLL_INTERVAL == POLL_INTERVAL
    assert rw.CONFIRM_INTERVAL == CONFIRM_INTERVAL


@pytest.mark.parametrize("confirmed_state", ["PLAYING", "PAUSED", "BUFFERING"])
@pytest.mark.parametrize("update,lost", [
    ({}, False),
    ({"app_id": "CC1AD845"}, False),
    ({"receiver_session_id": "session-a"}, False),
    ({"app_id": None, "receiver_session_id": None}, False),
    ({"app_id": 123, "receiver_session_id": ""}, False),
    ({"receiver_session_id": "x" * 129}, False),
    ({"app_id": ""}, True),
    ({"app_id": "OTHER"}, True),
    ({"receiver_session_id": "session-b"}, True),
    ({"app_id": "CC1AD845", "receiver_session_id": "session-b"}, True),
])
def test_exact_stream_unknown_app_session_transition(confirmed_state, update, lost):
    events = []
    w = rw.ReceiverWatch(events.append)
    w.arm("a", generation=17, require_content_identity=True)
    assert w.bind_content(OURS, generation=17)
    assert w.feed(status(confirmed_state, app_id="CC1AD845",
                         receiver_session_id="session-a")) is None
    sample = {"player_state": "UNKNOWN", **update}
    event = w.feed(sample)
    if lost:
        assert event.kind == rw.LOST and event.generation == 17
        assert event.recovery is None
        assert events == [event] and w.item is None
        assert w.feed(sample) is None  # never emit another outcome
        assert w.feed(status("IDLE", idle_reason="FINISHED")) is None
    else:
        assert event is None and not events and w.item == "a"
        assert w.feed(status("IDLE", idle_reason="FINISHED")).kind == rw.FINISHED


def test_unconfirmed_or_rearmed_stream_does_not_inherit_receiver_identity():
    events = []
    w = rw.ReceiverWatch(events.append)
    w.arm("a", generation=17, require_content_identity=True)
    assert w.bind_content(OURS, generation=17)
    # Stale prior app status is not evidence for this LOAD.
    w.feed(status("PLAYING", "old-url", app_id="OLD", receiver_session_id="old"))
    assert w.feed({"player_state": "UNKNOWN", "app_id": ""}) is None
    w.feed(status("PLAYING", app_id="CC1AD845", receiver_session_id="session-a"))
    w.arm("b", generation=18, require_content_identity=True)
    assert w.bind_content(OURS + "?new", generation=18)
    assert w.feed({"player_state": "UNKNOWN", "app_id": "NEW",
                   "receiver_session_id": "session-b"}) is None
    # Exact content, but no receiver identity: do not infer a loss.
    w.feed(status("PLAYING", OURS + "?new"))
    assert w.feed({"player_state": "UNKNOWN", "app_id": "NEW",
                   "receiver_session_id": "session-b"}) is None
    assert events == [] and w.item == "b"


@pytest.mark.parametrize("terminal,kind,allow_recovery", [
    ({"player_state": "UNKNOWN", "app_id": "OTHER"}, rw.LOST, False),
    ({"player_state": "UNKNOWN", "receiver_session_id": "session-b"}, rw.LOST, False),
    (status("PLAYING", "other-url"), rw.LOST, False),
    (status("IDLE", idle_reason="CANCELLED"), rw.LOST, False),
    (status("IDLE", idle_reason="INTERRUPTED"), rw.LOST, False),
    (status("IDLE"), rw.LOST, False),
    (status("IDLE", idle_reason="FINISHED", is_active_input=False), rw.LOST, False),
    (status("IDLE", idle_reason="FINISHED", is_stand_by=True), rw.LOST, False),
    (status("IDLE", idle_reason="ERROR"), rw.FAILED, True),
    (None, rw.LOST, True),
])
def test_recovery_eligibility_follows_receiver_evidence(terminal, kind, allow_recovery):
    events = []
    w = rw.ReceiverWatch(events.append, miss_limit=1)
    w.arm("a", generation=17, require_content_identity=True)
    assert w.bind_content(OURS, generation=17)
    assert w.feed(status("PLAYING", app_id="CC1AD845",
                         receiver_session_id="session-a")) is None
    event = w.feed(terminal)
    assert event.kind == kind and event.generation == 17
    assert event.allow_recovery is allow_recovery
    assert events == [event] and w.item is None
    assert w.feed(terminal) is None


def test_youtube_session_replacement_never_offers_old_playback_recovery():
    import native_youtube

    video = "dQw4w9WgXcQ"
    w = rw.ReceiverWatch(lambda event: None)
    w.arm(native_youtube.item(video), generation=4)
    first = {"player_state": "PLAYING", "app_id": native_youtube.APP,
             "content_id": video, "receiver_session_id": "session-a", "media_session_id": 1}
    assert w.feed(first) is None
    event = w.feed(dict(first, media_session_id=2))
    assert event.kind == rw.LOST and event.generation == 4
    assert event.allow_recovery is False


def test_receiver_only_refresh_and_cached_empty_reply_do_not_end_confirmed_cast():
    now, events = [0.0], []
    w = rw.ReceiverWatch(events.append, clock=lambda: now[0])
    w.arm("a", generation=1, require_content_identity=True)
    assert w.bind_content(OURS, generation=1)
    assert w.feed(status("PLAYING", app_id="CC1AD845", receiver_session_id="session-a")) is None
    partial = status("UNKNOWN", "", app_id="CC1AD845", receiver_session_id="session-a",
                     media_absent=False)
    empty = dict(partial, media_absent=True, status_stamp=1.0)
    for _ in range(4):
        now[0] += rw.NO_MEDIA_S
        assert w.feed(partial) is None
    assert w.feed(empty) is None
    for _ in range(4):
        now[0] += rw.NO_MEDIA_S
        assert w.feed(empty) is None
        assert w.feed(partial) is None
    assert events == [] and w.item == "a"
    # Fresh, distinct actual empty replies still prove the quiet end.
    assert w.feed(dict(empty, status_stamp=2.0)) is None
    event = w.feed(dict(empty, status_stamp=3.0))
    assert event.kind == rw.LOST and event.allow_recovery is False
    assert events == [event]


def test_media_evidence_breaks_the_empty_reply_streak():
    now, events = [0.0], []
    w = rw.ReceiverWatch(events.append, clock=lambda: now[0])
    w.arm("a", generation=1, require_content_identity=True)
    assert w.bind_content(OURS, generation=1)
    playing = status("PLAYING", app_id="CC1AD845", receiver_session_id="session-a")
    assert w.feed(playing) is None
    empty = status("UNKNOWN", "", app_id="CC1AD845", media_absent=True)
    for stamp in (1.0, 2.0):
        now[0] += rw.NO_MEDIA_S
        assert w.feed(dict(empty, status_stamp=stamp)) is None
    # A sparse report carrying our media is contradictory to "no media".
    assert w.feed(dict(playing, player_state="UNKNOWN")) is None
    now[0] += rw.NO_MEDIA_S
    assert w.feed(dict(empty, status_stamp=3.0)) is None
    assert events == [] and w.item == "a"


def test_disconnect_push_burst_only_triggers_confirmation_reads():
    w, events = watch()
    w.feed(status("PLAYING"))
    feed = rw.StatusFeed(w)
    token = feed._token = object()
    w.bind_feed(token)
    for _ in range(10):
        feed._pushed({}, token)
    assert feed._suspect.is_set() and events == [] and w.item == "a"
    # A fresh playing update can arrive before any confirmation read.
    feed._pushed(status("PLAYING"), token)
    assert events == [] and w.item == "a"
    # A retired feed cannot signal loss or deliver a terminal event.
    feed._suspect.clear()
    feed._pushed({}, object())
    feed._pushed(status("IDLE", idle_reason="FINISHED"), object())
    assert not feed._suspect.is_set() and events == []
    # Sustained unavailability is still confirmed by the existing read path.
    for _ in range(2):
        assert w.feed(None, feed_token=token) is None
    event = w.feed(None, feed_token=token)
    assert event.kind == rw.LOST and events == [event]


def test_genuine_terminal_push_needs_no_confirmation_read():
    w, events = watch()
    w.feed(status("PLAYING"))
    feed = rw.StatusFeed(w)
    token = feed._token = object()
    w.bind_feed(token)
    feed._pushed(status("IDLE", idle_reason="FINISHED"), token)
    assert [event.kind for event in events] == [rw.FINISHED]
    assert not feed._suspect.is_set()


@pytest.mark.parametrize("noise", [
    status("IDLE", "old-url", idle_reason="FINISHED"),
    status("IDLE", "old-url", idle_reason="ERROR"),
    status("PAUSED", ""),
])
def test_unrelated_status_cannot_stop_confirmed_playback_probes(noise):
    w, events, playing, _ = recovery_watch_fixture()
    assert w.feed(playing) is None
    assert w.playing_ours
    assert w.feed(noise) is None
    assert w.playing_ours and not events
    assert w.feed(dict(playing, player_state="PAUSED")) is None
    assert not w.playing_ours
    assert w.feed(dict(playing, player_state="BUFFERING")) is None
    assert w.playing_ours
    assert w.feed(dict(playing, player_state="IDLE", idle_reason="FINISHED")).kind == rw.FINISHED
    assert not w.playing_ours


def test_confirmed_probe_state_is_reset_on_new_generation():
    w, _, playing, _ = recovery_watch_fixture()
    w.feed(playing)
    assert w.playing_ours
    w.arm("b", generation=13, require_content_identity=True)
    assert w.bind_content(OURS + "?new", generation=13)
    assert not w.playing_ours
    w.feed(status("PLAYING", OURS + "?new"))
    assert w.playing_ours
    w.disarm()
    assert not w.playing_ours


@pytest.mark.parametrize("flag,stamps", [
    (None, [1, 2, 3]),
    (True, [None, None, None]),
    (True, [10, 9, 8]),
    (True, [float("nan")] * 3),
    (True, [-3, -2, -1]),
    (True, [False, True, False]),
])
def test_inconclusive_empty_reports_cannot_terminate_confirmed_cast(flag, stamps):
    now, events = [0.0], []
    w = rw.ReceiverWatch(events.append, clock=lambda: now[0])
    w.arm("a", generation=1, require_content_identity=True)
    assert w.bind_content(OURS, generation=1)
    assert w.feed(status("PLAYING", app_id="CC1AD845", receiver_session_id="session-a")) is None
    for stamp in stamps:
        now[0] += rw.NO_MEDIA_S
        empty = status("UNKNOWN", "", app_id="CC1AD845", receiver_session_id="session-a",
                       status_stamp=stamp)
        if flag is not None:
            empty["media_absent"] = flag
        assert w.feed(empty) is None
    assert events == [] and w.item == "a"
    assert w.playing_ours


def test_three_fresh_confirmed_empty_replies_still_end_cast():
    now, events = [0.0], []
    w = rw.ReceiverWatch(events.append, clock=lambda: now[0])
    w.arm("a", generation=1, require_content_identity=True)
    assert w.bind_content(OURS, generation=1)
    assert w.feed(status("PLAYING", app_id="CC1AD845", receiver_session_id="session-a")) is None
    empty = status("UNKNOWN", "", app_id="CC1AD845", receiver_session_id="session-a",
                   media_absent=True)
    for stamp in (1, 2):
        now[0] += rw.NO_MEDIA_S
        assert w.feed(dict(empty, status_stamp=stamp)) is None
    now[0] += rw.NO_MEDIA_S
    event = w.feed(dict(empty, status_stamp=3))
    assert event.kind == rw.LOST and event.allow_recovery is False
    assert events == [event] and w.item is None
