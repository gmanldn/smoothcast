"""Evidence-led status storms through the real receiver watch (Refs #9599).

These are deliberately synthetic combinations, not certified model behaviour.
A seed identifies the exact sequence; no socket, process, sleep or real TV.
"""
from itertools import product
import random

import pytest

import receiver_watch as rw


OWN = "http://127.0.0.1:5000/current.m3u8"
OLD = "http://127.0.0.1:5000/previous.m3u8"
IDENTITY = {"app_id": "CC1AD845", "receiver_session_id": "app-current",
            "media_session_id": 7}
OUTCOMES = ("finished", "cancelled", "interrupted", "error",
            "app_replaced", "foreign_media", "disconnected", "ambiguous_idle")
POWER = ("normal", "other_input", "standby", "restored")
START_STATES = ("PLAYING", "BUFFERING", "PAUSED")
CASES = tuple(product(START_STATES, POWER, OUTCOMES))


def owned(state, **extra):
    return {"player_state": state, "content_id": OWN, **IDENTITY, **extra}


@pytest.mark.parametrize("seed", range(len(CASES)))
def test_seeded_receiver_status_storm(seed):
    initial, power, outcome = CASES[seed]
    rng = random.Random(seed)
    events = []
    watch = rw.ReceiverWatch(events.append)
    retired, live = object(), object()
    watch.arm("current", generation=seed + 1, require_content_identity=True)
    assert watch.bind_content(OWN, generation=seed + 1)
    watch.bind_feed(retired)
    watch.bind_feed(live)
    watch.retire_feed(retired)
    assert watch.feed(owned(initial, current_time=12.5), feed_token=live) is None

    # Two misses at most, then a good observation resets the miss budget.
    # Shuffled groups preserve this constraint while exercising different
    # orderings of stale status, incomplete payloads and real playhead updates.
    groups = [
        [{"player_state": "UNKNOWN", "app_id": IDENTITY["app_id"]}],
        [{"volume_level": .4}, {"player_state": "UNRECOGNIZED"}],
        [None, {}],
        [{"player_state": "IDLE", "content_id": OLD, "idle_reason": "FINISHED"}],
        [{"player_state": "PLAYING", "current_time": 0}],
    ]
    rng.shuffle(groups)
    for group in groups:
        for sample in group:
            assert watch.feed(sample, feed_token=live) is None
        # Retired subscriptions may deliver even a plausible terminal message.
        assert watch.feed(owned("IDLE", idle_reason="FINISHED"),
                          feed_token=retired) is None
        assert watch.feed(owned(initial, current_time=rng.randrange(15, 90) / 2),
                          feed_token=live) is None
        assert events == [] and watch.item == "current"

    # Sparse power reports survive later packets that omit those flags.
    if power in ("other_input", "restored"):
        assert watch.feed({"player_state": "UNKNOWN", "is_active_input": False},
                          feed_token=live) is None
    if power in ("standby", "restored"):
        assert watch.feed({"player_state": "UNKNOWN", "is_stand_by": True},
                          feed_token=live) is None
    if power == "restored":
        assert watch.feed({"player_state": "UNKNOWN", "is_active_input": True,
                           "is_stand_by": False}, feed_token=live) is None
    assert watch.feed(owned(initial, current_time=37.5), feed_token=live) is None

    if outcome in ("finished", "cancelled", "interrupted", "error"):
        terminal = owned("IDLE", idle_reason=outcome.upper())
        if outcome == "error" and power in ("normal", "restored"):
            terminal.update(is_active_input=True, is_stand_by=False)
    elif outcome == "app_replaced":
        terminal = {"player_state": "UNKNOWN", "app_id": "OTHER"}
    elif outcome == "foreign_media":
        terminal = {"player_state": "PLAYING", "content_id": OLD}
    elif outcome == "disconnected":
        assert watch.feed(None, feed_token=live) is None
        assert watch.feed({}, feed_token=live) is None
        terminal = None
    else:
        terminal = owned("IDLE")

    away = power in ("other_input", "standby")
    expected = (rw.FINISHED if outcome == "finished" and not away else
                rw.FAILED if outcome == "error" else rw.LOST)
    event = watch.feed(terminal, feed_token=live)
    assert event is not None and event.kind == expected
    assert event.item == "current" and event.generation == seed + 1
    assert event.allow_recovery == (outcome in ("error", "disconnected", "finished")
                                    and not (outcome == "finished" and away))
    if outcome == "error":
        assert event.tv_away == away
        if not away and initial != "BUFFERING":
            assert event.recovery is not None and event.recovery.elapsed == 37.5
            assert event.recovery.guard() == {"receiver_session_id": "app-current",
                                              "media_session_id": 7, "content_id": OWN}
        else:
            assert event.recovery is None
    if outcome == "cancelled":
        assert event.stopped_at_receiver == (not away)
    if outcome in ("app_replaced", "foreign_media", "ambiguous_idle",
                   "cancelled", "interrupted"):
        assert event.recovery is None
    for repeated in (terminal, owned("IDLE", idle_reason="FINISHED"), None):
        assert watch.feed(repeated, feed_token=live) is None
    assert events == [event] and watch.item is None


def test_seed_matrix_covers_every_combination():
    assert len(CASES) == len(set(CASES)) == 96
