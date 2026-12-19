"""Corrupt or hostile playback events/commands must fail atomically, never poison state (#695)."""
import copy
import math

import pytest

from room_playback import PlaybackEvent, PlaybackState, PlaybackStore, apply, replay


def snapshot(state):
    return copy.deepcopy(state.__dict__)


BAD_EVENTS = [
    ("claimed", ()), ("claimed", ("",)), ("claimed", (None,)), ("claimed", (7,)),
    ("poller_attached", ()), ("poller_attached", ("",)),
    ("playing", ("m.mp4",)), ("playing", (None, 0.0)), ("playing", ("", 0.0)),
    ("playing", ("m.mp4", float("nan"))), ("playing", ("m.mp4", -1.0)),
    ("playing", ("m.mp4", float("inf"))), ("playing", ("m.mp4", True)),
    ("playing", ("m.mp4", "3")), ("playing", ("m.mp4", 10 ** 400)),
    ("position", ()), ("position", (float("nan"),)), ("position", (-0.5,)),
    ("position", (None,)),
    ("reported", ("playing", "m", 1.0, 9)), ("reported", ("bogus", "m", 1.0)),
    ("reported", ("playing", 5, 1.0)), ("reported", ("playing", "m", float("nan"))),
    ("reported", ("playing", "m", -3)),
    ("nonsense", ()),
]


@pytest.mark.parametrize("kind,data", BAD_EVENTS)
def test_malformed_event_is_rejected_atomically(kind, data):
    state = PlaybackState(owner="tv", media="a.mp4", status="paused", position=4.0, revision=3)
    before = snapshot(state)
    with pytest.raises(ValueError):
        apply(state, PlaybackEvent(4, kind, data))
    assert snapshot(state) == before


def test_non_sequence_event_data_rejected():
    state = PlaybackState()
    with pytest.raises(ValueError):
        apply(state, PlaybackEvent(1, "claimed", None))
    assert state.revision == 0


def test_replay_of_corrupt_log_raises_without_returning_poisoned_state():
    log = [PlaybackEvent(1, "claimed", ("tv",)),
           PlaybackEvent(2, "playing", ("m.mp4", float("nan")))]
    with pytest.raises(ValueError):
        replay(log)
    with pytest.raises(ValueError):
        PlaybackStore.restore(log)


def test_replay_rejects_duplicate_and_out_of_order_sequence():
    first = PlaybackEvent(1, "claimed", ("tv",))
    with pytest.raises(ValueError):
        replay([first, first])
    with pytest.raises(ValueError):
        replay([PlaybackEvent(2, "claimed", ("tv",))])


@pytest.mark.parametrize("args", [
    (), (None,), ("",), (5,), ("m.mp4", float("nan")), ("m.mp4", -1),
    ("m.mp4", float("inf")), ("m.mp4", "abc"), ("m.mp4", None), ("m.mp4", 10 ** 400),
    ("m.mp4", True),
])
def test_bad_play_command_raises_value_error_and_changes_nothing(args):
    store = PlaybackStore()
    store.submit("1", "claim", "tv")
    before, log = snapshot(store.state), list(store.log)
    with pytest.raises(ValueError):
        store.submit("2", "play", "tv", *args)
    assert snapshot(store.state) == before and store.log == log
    assert not math.isnan(store.state.position)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, True, "5", None, 10 ** 400])
def test_bad_position_report_is_ignored(value):
    store = PlaybackStore()
    store.submit("1", "claim", "tv")
    store.submit("2", "play", "tv", "m.mp4", 2)
    store.submit("3", "attach_poller", "dev")
    before = snapshot(store.state)
    assert store.submit("4", "report", "dev", value) == ()
    assert snapshot(store.state) == before


def test_nan_position_cannot_loop_new_events():
    store = PlaybackStore()
    store.submit("1", "claim", "tv")
    store.submit("2", "play", "tv", "m.mp4", 2)
    store.submit("3", "attach_poller", "dev")
    for index in range(5):
        assert store.submit(f"n{index}", "report", "dev", float("nan")) == ()
    assert store.state.revision == 3 and store.state.position == 2.0


def test_valid_events_still_round_trip():
    store = PlaybackStore()
    store.submit("1", "claim", "tv")
    store.submit("2", "play", "tv", "m.mp4", 3)
    store.submit("3", "attach_poller", "dev")
    store.submit("4", "report", "dev", 7.5)
    store.submit("5", "report", "dev", "paused", "m.mp4", 8)
    assert replay(store.log) == store.state
    assert PlaybackStore.restore(store.log).state == store.state
