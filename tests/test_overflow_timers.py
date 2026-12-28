"""JSON can carry integers of any size and floats like 1e999 (inf): float()/int() on them raises
OverflowError, which these readers did not catch. timer and sleep deadlines must degrade like any unusable value."""
import pytest

import playback_state
import sleep_fade

HUGE, INF = 10**400, float("inf")

def _tick(deadline):
    f = sleep_fade.SleepFader(lambda d: 50, lambda d, v: True, lambda w, done: done(w()))
    f.tick(now=1.0, deadline=deadline, fade_seconds=30, device="d", active=True)
    return f.phase


CASES = {
    "playback_state.timer_expired": lambda v: playback_state.timer_expired(v, 1.0),
    "sleep_fade.tick": _tick,
}


@pytest.mark.parametrize("name", sorted(CASES))
@pytest.mark.parametrize("hostile", [HUGE, -HUGE, INF], ids=["huge", "-huge", "inf"])
def test_huge_or_infinite_numbers_degrade_like_any_unusable_value(name, hostile):
    fn = CASES[name]
    try:
        fn(hostile)
    except OverflowError as exc:
        pytest.fail(f"{name} raised {exc!r}")
