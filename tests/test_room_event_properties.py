"""Property tests for the live room stores: replay, retries, interleaved actors, rejoin (#695)."""
import pytest

pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

import room_events as qe  # noqa: E402
import room_playback as pb  # noqa: E402

CFG = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
PATH = st.sampled_from(["a", "b", "c", "d", "e"])
QUEUE_CMD = st.one_of(
    st.tuples(st.just("add"), st.lists(PATH, max_size=3)),
    st.tuples(st.just("remove"), st.integers(-1, 5)),
    st.tuples(st.just("move"), st.integers(0, 5), st.integers(0, 5)),
    st.tuples(st.just("clear")),
)
ACTOR = st.sampled_from(["x", "y", "z"])
MEDIA = st.sampled_from(["m1", "m2"])
PLAY_CMD = st.one_of(
    st.tuples(st.sampled_from(["claim", "release", "pause", "stop", "attach_poller", "detach_poller"]), ACTOR),
    st.tuples(st.just("play"), ACTOR, MEDIA, st.integers(0, 50)),
    st.tuples(st.just("report"), ACTOR, st.sampled_from(["playing", "paused", "idle"]), MEDIA, st.integers(0, 90)),
)


def _run(store, commands, retry):
    """Submit with unique ids; ``retry`` re-delivers every command (at-least-once transport)."""
    for n, cmd in enumerate(commands):
        for _ in range(2 if retry else 1):
            try:
                store.submit(f"c{n}", *cmd)
            except ValueError:
                pass
    return store



@CFG
@given(st.lists(QUEUE_CMD, max_size=40), st.integers(0, 40))
def test_queue_replay_retry_and_rejoin_are_exact(commands, cut):
    once = _run(qe.QueueStore(), commands, retry=False)
    twice = _run(qe.QueueStore(), commands, retry=True)
    assert once.log == twice.log                                  # retries add no events
    assert len(set(once.state.items)) == len(once.state.items)    # never duplicates
    assert qe.replay(once.log) == once.state                      # log reproduces the state
    assert [e.seq for e in once.log] == list(range(1, len(once.log) + 1))
    # disconnect at any point, restore from the prefix, then catch up from the full log
    rejoined = qe.QueueStore.restore(once.log[:cut])
    for event in once.log[len(rejoined.log):]:
        qe.apply(rejoined.state, event)
        rejoined.log.append(event)
    assert rejoined.state == once.state
    # idempotency answers survive restore: re-sending a recorded command is a no-op
    restored = qe.QueueStore.restore(once.log)
    for n, cmd in enumerate(commands):
        if restored.has_command(f"c{n}"):
            restored.submit(f"c{n}", *cmd)
    assert restored.log == once.log


@CFG
@given(st.lists(PLAY_CMD, max_size=60), st.integers(0, 60))
def test_playback_interleaved_actors_retry_and_rejoin(commands, cut):
    def run(retry):
        store = pb.PlaybackStore()
        for n, (kind, actor, *args) in enumerate(commands):
            for _ in range(2 if retry else 1):
                store.submit(f"c{n}", kind, actor, *args)
        return store

    once, twice = run(False), run(True)
    assert once.log == twice.log
    assert pb.replay(once.log) == once.state
    rejoined = pb.PlaybackStore.restore(once.log[:cut])
    for event in once.log[len(rejoined.log):]:
        pb.apply(rejoined.state, event)
    assert rejoined.state == once.state
